import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { MetricStrip, PeriodPicker } from "./components";
import { TaskDialog } from "./dialogs";
import type { State } from "./types";
import { percent, points } from "./api";
import { SignalAudit } from "./Fundamentals";

function ConnectedSignalAudit(props: React.ComponentProps<typeof SignalAudit>) {
  return (
    <QueryClientProvider client={new QueryClient()}>
      <SignalAudit {...props} />
    </QueryClientProvider>
  );
}
const state: State = {
  allocation_policy: {
    positions: "20",
    max_weight: "0.06",
    sector_cap: "0.25",
    cash_reserve: "0.03",
  },
  version: "0.1.0",
  datasets: [],
  strategies: [
    {
      id: "momentum",
      name: "Momentum",
      version: "1.0.0",
      category: "Technical",
      description: "Relative strength.",
      risk: "Reversals.",
      inputs: "253 sessions.",
      implemented: true,
    },
    {
      id: "value_momentum",
      name: "Value + Momentum",
      version: "pending",
      category: "Technical + fundamental",
      description: "Blend signals.",
      risk: "Drawdowns.",
      inputs: "PIT filings.",
      implemented: false,
    },
  ],
  jobs: [],
  runs: [],
  reviews: [],
  account: { connected: false, planning_capital: "100000", mode: "research" },
};
function wrapper(
  children: React.ReactNode,
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } }),
) {
  return (
    <QueryClientProvider client={client}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>
  );
}
function mockState() {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue({ ok: true, json: async () => state }),
  );
}
afterEach(() => vi.unstubAllGlobals());

it("shows the current broker debit on Overview and Portfolio until cash recovers", async () => {
  const client = new QueryClient();
  const snapshot = {
    account_key: "fixture",
    checked_at: "2026-11-27T21:00:00Z",
    cash: "100",
    equity: "100000",
    buying_power: "200000",
    spendable_cash: "100",
    unsettled_sales: "0",
    issues: [],
    positions: [],
    open_orders: [],
  };
  let cash = "-123.45";
  let unavailable = false;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (path: string) => {
      if (path === "/api/paper/cash" && unavailable) {
        return { ok: false, status: 503, json: async () => ({}) };
      }
      const body =
        path === "/api/state"
          ? {
              ...state,
              account: {
                ...state.account,
                connected: true,
                mode: "paper",
                snapshot,
              },
            }
          : path === "/api/paper/cash"
            ? {
                account_key: snapshot.account_key,
                cash,
                checked_at: "2026-11-30T15:00:00Z",
              }
            : path === "/api/paper"
              ? { snapshot, plans: [], orders: [], events: [] }
              : {};
      return { ok: true, json: async () => body };
    }),
  );

  render(wrapper(<App />, client));
  expect(await screen.findByText("No live snapshot yet")).toBeVisible();
  expect(screen.queryByText("Paper portfolio value")).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "Paper" }));
  expect(await screen.findByText("Margin in use · $123.45")).toBeVisible();
  await userEvent.click(screen.getByRole("link", { name: "Paper" }));
  expect(await screen.findByText("Margin in use · $123.45")).toBeVisible();
  expect(screen.getByText("-$123.45")).toBeVisible();

  unavailable = true;
  await client.invalidateQueries({ queryKey: ["paper-cash"] });
  expect(
    await screen.findByText("Last reported margin use · $123.45"),
  ).toBeVisible();
  expect(screen.getByText(/Cash check unavailable/)).toBeVisible();

  unavailable = false;
  cash = "0.00";
  await client.invalidateQueries({ queryKey: ["paper-cash"] });
  await waitFor(() =>
    expect(
      screen.queryByText(/reported margin use|Margin in use/),
    ).not.toBeInTheDocument(),
  );
  await userEvent.click(screen.getByRole("link", { name: "Overview" }));
  expect(
    screen.queryByText(/reported margin use|Margin in use/),
  ).not.toBeInTheDocument();
});

describe("honest research workspace", () => {
  it("shows planning capital without fabricated account returns", async () => {
    mockState();
    render(wrapper(<App />));
    expect(await screen.findByText("$100,000.00")).toBeVisible();
    expect(
      screen.getByText("Research only · No brokerage account connected"),
    ).toBeVisible();
    expect(screen.getAllByText("—")).toHaveLength(3);
    expect(screen.queryByText(/approve orders/i)).not.toBeInTheDocument();
  });
  it("guides weekly preparation to Data when no dataset exists", async () => {
    mockState();
    render(wrapper(<App />));
    await userEvent.click(
      await screen.findByRole("button", { name: "Prepare weekly review" }),
    );
    expect(screen.getByRole("heading", { name: "Data" })).toBeVisible();
    expect(screen.getByText("Download research data to begin.")).toBeVisible();
  });
  it("explains fundamental gating instead of offering a fake runnable strategy", async () => {
    mockState();
    render(wrapper(<App />));
    await userEvent.click(
      await screen.findByRole("link", { name: "Research" }),
    );
    expect(await screen.findByText("Fundamentals milestone")).toBeVisible();
    const details = screen.getAllByRole("button", { name: /How it works/ });
    await userEvent.click(details[1]);
    expect(screen.getByRole("dialog")).toHaveTextContent(
      "Historical filing availability",
    );
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
  it("recovers connection failures through Retry", async () => {
    const fetch = vi
      .fn()
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue({ ok: true, json: async () => state });
    vi.stubGlobal("fetch", fetch);
    render(wrapper(<App />));
    await userEvent.click(
      await screen.findByRole("button", { name: "Retry connection" }),
    );
    expect(await screen.findByText("$100,000.00")).toBeVisible();
  });
  it("queues a real task with chosen inputs and keeps synthetic labeling", async () => {
    const fetch = vi
      .fn()
      .mockResolvedValue({ ok: true, json: async () => ({ id: "job" }) });
    vi.stubGlobal("fetch", fetch);
    const dataset = {
      id: "data",
      name: "Practice",
      kind: "synthetic" as const,
      start: "2022-01-03",
      end: "2025-12-31",
      symbols: ["ABC"],
      row_count: 1000,
      symbol_count: 1,
      source: "test",
      digest: "hash",
      warnings: [],
      created_at: "",
    };
    const queued = vi.fn();
    render(
      wrapper(
        <TaskDialog
          kind="backtest"
          state={{ ...state, datasets: [dataset] }}
          onClose={() => {}}
          onQueued={queued}
        />,
      ),
    );
    expect(screen.getByText(/Synthetic practice data/)).toBeVisible();
    fireEvent.change(screen.getByLabelText("Start date"), {
      target: { value: "2024-01-02" },
    });
    // A native date editor/autofill can update the visible DOM before React's
    // change callback. Submit must use what the user actually sees.
    const input = screen.getByLabelText("Start date") as HTMLInputElement;
    Object.getOwnPropertyDescriptor(
      HTMLInputElement.prototype,
      "value",
    )!.set!.call(input, "2024-02-01");
    await userEvent.click(screen.getByRole("button", { name: "Run backtest" }));
    await waitFor(() => expect(queued).toHaveBeenCalled());
    expect(JSON.parse(fetch.mock.calls[0][1].body)).toMatchObject({
      dataset_id: "data",
      strategy_id: "momentum",
      start: "2024-02-01",
      capital: "100000",
    });
    expect(fetch.mock.calls[0][1].headers["X-Aperture-Client"]).toBe("1");
  });
  it("shows actionable server errors inside the task dialog", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: false,
        status: 422,
        json: async () => ({
          detail: "Dataset is stale. Import updated data.",
        }),
      }),
    );
    const dataset = {
      id: "d",
      name: "Market",
      kind: "imported" as const,
      start: "2022-01-03",
      end: "2025-12-31",
      symbols: ["ABC"],
      row_count: 1000,
      symbol_count: 1,
      source: "test",
      digest: "hash",
      warnings: [],
      created_at: "",
    };
    render(
      wrapper(
        <TaskDialog
          kind="review"
          state={{ ...state, datasets: [dataset] }}
          onClose={() => {}}
          onQueued={() => {}}
        />,
      ),
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Prepare review" }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Dataset is stale",
    );
  });
});

it("offers every approved chart period and preserves selection semantics", async () => {
  const change = vi.fn();
  render(<PeriodPicker value="YTD" onChange={change} />);
  for (const name of ["1W", "1M", "3M", "6M", "YTD", "1Y", "All"])
    expect(screen.getByRole("button", { name })).toBeVisible();
  expect(screen.getByRole("button", { name: "YTD" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await userEvent.click(screen.getByRole("button", { name: "1W" }));
  expect(change).toHaveBeenCalledWith("1W");
});
it("keeps percentage-point comparison distinct from percentage return", () => {
  expect(percent(0.12, true)).toBe("+12.00%");
  expect(points(0.025)).toBe("+2.50 pp");
  render(
    <MetricStrip
      metrics={{
        return: 0.12,
        difference: 0.025,
        drawdown: -0.18,
        benchmark_return: 0.095,
        volatility: null,
        cagr: null,
      }}
    />,
  );
  expect(screen.getByText("+12.00%")).toBeVisible();
  expect(screen.getByText("+2.50 pp")).toBeVisible();
  expect(screen.getByText("-18.00%")).toBeVisible();
});

it("downloads a custom stock list from the interface without exposing credentials", async () => {
  const fetch = vi.fn(async (path: string) => ({
    ok: true,
    json: async () =>
      path === "/api/providers"
        ? {
            alpaca_configured: true,
            sec_configured: true,
            latest_session: "2025-12-31",
            first_session: "2016-01-04",
            watchlist: {
              name: "My stocks",
              symbols: ["AAPL", "SPY"],
              start: "2022-01-03",
            },
          }
        : state,
  }));
  vi.stubGlobal("fetch", fetch);
  render(wrapper(<App />));
  await userEvent.click(await screen.findByRole("link", { name: "Data" }));
  const downloadButton = await screen.findByRole("button", {
    name: "Download & validate",
  });
  await waitFor(() => expect(downloadButton).toBeEnabled());
  expect(
    screen.queryByRole("button", { name: "Import CSV" }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Create practice data" }),
  ).not.toBeInTheDocument();
  await userEvent.selectOptions(
    screen.getByLabelText("Stock universe"),
    "custom",
  );
  fireEvent.change(screen.getByLabelText("Stock symbols"), {
    target: { value: "AAPL, CUSTOM" },
  });
  await userEvent.click(
    screen.getByRole("button", { name: "Download & validate" }),
  );
  await screen.findByRole("heading", { name: "Activity" });
  const call = vi
    .mocked(globalThis.fetch)
    .mock.calls.find((call) => call[0] === "/api/downloads")!;
  expect(JSON.parse(String(call[1]?.body))).toMatchObject({
    symbols: ["AAPL", "CUSTOM"],
    start: "2016-01-04",
    end: "2025-12-31",
  });
  expect(String(call[1]?.body)).not.toMatch(/secret|api_key/i);
});

it("opens Data for a completed download rather than treating it as a portfolio review", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        ...state,
        jobs: [
          {
            id: "download",
            kind: "download",
            state: "complete",
            progress: 100,
            message: "Saved bars",
            created_at: "2025-12-31T12:00:00Z",
            updated_at: "2025-12-31T12:00:00Z",
            result_id: "snapshot",
          },
        ],
      }),
    }),
  );
  render(wrapper(<App />));
  await userEvent.click(await screen.findByRole("link", { name: "Activity" }));
  await userEvent.click(screen.getByRole("button", { name: "Open data" }));
  expect(screen.getByRole("heading", { name: "Data" })).toBeVisible();
});

it("identifies each queued backtest by strategy in Activity", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        ...state,
        jobs: ["momentum", "value_momentum"].map((id) => ({
          id,
          kind: "backtest",
          strategy_id: id,
          state: "queued",
          progress: 0,
          message: "Waiting for the local worker",
          created_at: "2025-12-31T12:00:00Z",
          updated_at: "2025-12-31T12:00:00Z",
          result_id: null,
        })),
      }),
    }),
  );
  render(wrapper(<App />));
  await userEvent.click(await screen.findByRole("link", { name: "Activity" }));
  expect(
    screen.getByRole("heading", { name: "Run backtest · Momentum" }),
  ).toBeVisible();
  expect(
    screen.getByRole("heading", { name: "Run backtest · Value + Momentum" }),
  ).toBeVisible();
});

it("blocks fundamental runs until the selected dataset includes SEC statements", async () => {
  const dataset = {
    id: "prices",
    name: "Prices",
    kind: "imported" as const,
    start: "2022-01-03",
    end: "2025-12-31",
    symbols: ["ABC"],
    row_count: 1000,
    symbol_count: 1,
    source: "Fixture",
    digest: "hash",
    warnings: [],
    created_at: "",
  };
  const strategies = state.strategies.map((s) => ({ ...s, implemented: true }));
  render(
    wrapper(
      <TaskDialog
        kind="backtest"
        state={{ ...state, strategies, datasets: [dataset] }}
        initial="value_momentum"
        onClose={() => {}}
        onQueued={() => {}}
      />,
    ),
  );
  expect(screen.getByRole("button", { name: "Run backtest" })).toBeDisabled();
  expect(
    screen.getByText(/Select a downloaded market and SEC snapshot/),
  ).toBeVisible();
  await userEvent.click(
    screen.getByRole("checkbox", { name: "Value + Momentum" }),
  );
  await userEvent.click(screen.getByRole("checkbox", { name: "Momentum" }));
  expect(screen.getByRole("button", { name: "Run backtest" })).toBeEnabled();
});

it("shows the actual selected decision's filing and excluded-stock audit", async () => {
  const components = {
    profitability: "0.2",
    earnings_yield: "0.04",
    momentum: 0.12,
    filing: {
      start: "2022-01-01",
      end: "2022-12-31",
      filed: "2023-02-10",
      available_at: "2023-02-13T21:15:00Z",
      accession: "0000000001-23-000001",
      url: "https://www.sec.gov/Archives/edgar/data/1/000000000123000001/",
      sources: { gross_profit: "Revenues - CostOfRevenue" },
      issues: [],
    },
  };
  render(
    <ConnectedSignalAudit
      decisions={[
        {
          session: "2023-08-25",
          execute_session: "2023-08-28",
          eligible: 1,
          signals: [{ symbol: "ABC", score: 0.5, components }],
          exclusions: [
            { symbol: "MISSING", reason: "No annual filing available." },
          ],
        },
        {
          session: "2023-09-01",
          execute_session: "2023-09-05",
          eligible: 1,
          signals: [{ symbol: "XYZ", score: 0.5, components }],
          exclusions: [],
        },
      ]}
    />,
  );
  expect(screen.getByText("XYZ")).toBeVisible();
  await userEvent.selectOptions(
    screen.getByLabelText("Signal decision"),
    "2023-08-25",
  );
  expect(screen.getByText("ABC")).toBeVisible();
  expect(screen.queryByText("XYZ")).not.toBeInTheDocument();
  expect(screen.getByText("20.00%")).toBeVisible();
  await userEvent.click(
    screen.getByText("Fiscal end 2022-12-31 · filed 2023-02-10"),
  );
  expect(screen.getByRole("link", { name: /SEC filing/ })).toHaveAttribute(
    "href",
    components.filing.url,
  );
  await userEvent.click(screen.getByText("Excluded stocks (1)"));
  expect(screen.getByText(/No annual filing available/)).toBeVisible();
});

it("keeps zero-eligible fundamental decisions inspectable", async () => {
  render(
    <ConnectedSignalAudit
      fundamental
      decisions={[
        {
          session: "2023-01-09",
          execute_session: "2023-01-10",
          eligible: 0,
          signals: [],
          exclusions: [{ symbol: "ABC", reason: "No filing was available." }],
        },
      ]}
    />,
  );
  expect(
    screen.getByRole("heading", { name: "Why these stocks?" }),
  ).toBeVisible();
  expect(screen.getByLabelText("Signal decision")).toHaveValue("2023-01-09");
  await userEvent.click(screen.getByText("Excluded stocks (1)"));
  expect(screen.getByText(/No filing was available/)).toBeVisible();
});

it("queues SEC enrichment for the chosen saved dataset through Data", async () => {
  const dataset = {
    id: "prices",
    name: "Prices",
    kind: "imported" as const,
    start: "2022-01-03",
    end: "2025-12-31",
    symbols: ["ABC"],
    row_count: 1000,
    symbol_count: 1,
    source: "Fixture",
    digest: "hash",
    warnings: [],
    created_at: "",
  };
  const fetch = vi.fn(async (path: string) => ({
    ok: true,
    json: async () =>
      path === "/api/providers"
        ? {
            sec_configured: true,
            alpaca_configured: false,
            latest_session: "2025-12-31",
            first_session: "2016-01-04",
            watchlist: {
              name: "My list",
              symbols: ["ABC"],
              start: "2022-01-03",
            },
          }
        : { ...state, datasets: [dataset] },
  }));
  vi.stubGlobal("fetch", fetch);
  render(wrapper(<App />));
  await userEvent.click(await screen.findByRole("link", { name: "Data" }));
  const add = await screen.findByRole("button", { name: "Complete snapshot" });
  await waitFor(() => expect(add).toBeEnabled());
  await userEvent.click(add);
  expect(
    await screen.findByRole("heading", { name: "Activity" }),
  ).toBeVisible();
  const call = fetch.mock.calls.find(
    (c) => c[0] === "/api/fundamentals/prices",
  );
  expect(call).toBeDefined();
});

it("starts with Live, keeps the chosen account in Performance and leaves trading controls out", async () => {
  const makeSnapshot = (account_key: string, equity: string) => ({
    account_key,
    equity,
    checked_at: "2026-11-27T21:00:00Z",
    cash: equity,
    buying_power: equity,
    spendable_cash: equity,
    unsettled_sales: "0",
    issues: [],
    positions: [],
    open_orders: [],
  });
  const live = makeSnapshot("funded", "2567"),
    paper = makeSnapshot("simulated", "9876");
  const fetcher = vi.fn(async (path: string) => {
    const snapshot = path.startsWith("/api/live") ? live : paper;
    const body =
      path === "/api/state"
        ? {
            ...state,
            live_snapshot: live,
            account: {
              ...state.account,
              connected: true,
              mode: "paper",
              snapshot: paper,
            },
          }
        : path.endsWith("/cash")
          ? snapshot
          : { snapshot, plans: [], orders: [], events: [] };
    return { ok: true, json: async () => body };
  });
  vi.stubGlobal("fetch", fetcher);
  render(wrapper(<App />));
  expect(await screen.findByText("$2,567.00")).toBeVisible();
  expect(screen.queryByText("Attribution")).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "Paper" }));
  expect(await screen.findByText("$9,876.00")).toBeVisible();
  await userEvent.click(
    await screen.findByRole("link", { name: "View performance" }),
  );
  expect(screen.getByRole("button", { name: "Paper" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await userEvent.click(screen.getByRole("button", { name: "Execution" }));
  expect(await screen.findByText("Paper execution")).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "Live" }));
  expect(await screen.findByText("Live execution")).toBeVisible();
  expect(screen.queryByText("Paper execution")).toBeNull();
  expect(fetcher.mock.calls.some(([path]) => path.includes("/actions/"))).toBe(
    false,
  );
});

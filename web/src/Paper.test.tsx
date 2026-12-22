import {
  render,
  screen,
  fireEvent,
  act,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { PerformancePage } from "./Performance";
import PaperWorkspace, { TradingEnvironment } from "./Paper";
import { SignalAudit } from "./Fundamentals";
import type { State } from "./types";
const state = {
  allocation_policy: {
    positions: "20",
    max_weight: "0.06",
    sector_cap: "0.25",
    cash_reserve: "0.03",
  },
  strategies: [
    {
      id: "momentum",
      version: "1.0.0",
      name: "Momentum",
      paper_enabled: true,
      live_enabled: true,
    },
  ],
} as State;
const cfg = {
  hash: "h",
  strategy_id: "momentum",
  strategy_version: "1.0.0",
  mode: "manual",
  paused: false,
  symbols: ["AAPL", "SPY"],
  data_start: "2022-01-03",
  max_drift: ".03",
  policy: {
    positions: "25",
    max_weight: ".05",
    sector_cap: ".25",
    cash_reserve: ".02",
  },
};
const snapshot = {
  account_key: "test",
  checked_at: new Date().toISOString(),
  cash: "100000",
  equity: "100000",
  spendable_cash: "95000",
  unsettled_sales: "5000",
  issues: [],
  positions: [],
  open_orders: [],
};
function mount(
  paper: unknown,
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } }),
  workspace = state,
  monitor?: string,
) {
  const fetch = vi.fn().mockImplementation(async (path: string) => ({
    ok: true,
    json: async () =>
      path === "/api/paper"
        ? paper
        : path === "/api/providers"
          ? { watchlist: { symbols: ["AAPL", "SPY"], start: "2022-01-03" } }
          : {},
  }));
  vi.stubGlobal("fetch", fetch);
  render(
    <QueryClientProvider client={client}>
      {monitor ? (
        <MemoryRouter initialEntries={[monitor]}>
          <PerformancePage
            accountKey={snapshot.account_key}
            period="All"
            setPeriod={() => {}}
          />
        </MemoryRouter>
      ) : (
        <PaperWorkspace state={workspace} />
      )}
    </QueryClientProvider>,
  );
  return fetch;
}
afterEach(() => vi.unstubAllGlobals());

it("limits the shareholder-yield strategies to index members and restores the custom universe on switch", async () => {
  const indexStrategy = {
    ...state.strategies[0],
    id: "buffered_yield_faster_rotation",
    name: "Buffered Shareholder Yield - Faster Rotation",
    paper_sp500_only: true,
    requires_filing_signals: true,
  };
  const fetch = mount({ plans: [], orders: [], events: [] }, undefined, {
    ...state,
    strategies: [...state.strategies, indexStrategy],
  });
  const strategy = await screen.findByLabelText("Paper strategy");
  const universe = screen.getByLabelText("Stock universe");
  await userEvent.selectOptions(universe, "custom");
  await userEvent.selectOptions(strategy, indexStrategy.id);
  expect(universe).toBeDisabled();
  expect(universe).toHaveValue("sp500");
  expect(screen.getByText(/at most one share class/)).toBeVisible();
  await userEvent.selectOptions(strategy, "momentum");
  expect(universe).toHaveValue("custom");
  expect(universe).toBeEnabled();
  await userEvent.selectOptions(strategy, indexStrategy.id);
  await userEvent.click(
    screen.getByRole("button", { name: "Save paper settings" }),
  );
  const request = fetch.mock.calls.find((c) => c[0] === "/api/paper/config");
  expect(JSON.parse(request![1].body)).toMatchObject({
    strategy_id: indexStrategy.id,
    universe: "sp500",
    symbols: [],
    mode: "manual",
  });
});

it("shows approval and execution status independently of worker health", async () => {
  const client = new QueryClient();
  const paper = {
    config: cfg,
    worker_seen: new Date().toISOString(),
    plans: [],
    orders: [],
    events: [],
  };
  mount(paper, client);
  expect(await screen.findByText("Worker online")).toHaveClass("green");
  expect(screen.getByText("Manual mode")).toHaveClass("green");
  expect(screen.getByText("Strategy approval needed")).toHaveClass("amber");

  const approval = {
    created_at: new Date().toISOString(),
    allow_automatic: false,
  };
  await act(async () => {
    client.setQueryData(["paper"], {
      ...paper,
      config: { ...cfg, mode: "automatic" },
      approval,
    });
  });
  expect(await screen.findByText("Automatic mode needs approval")).toHaveClass(
    "amber",
  );
  expect(screen.getByText("Strategy approved for paper")).toHaveClass("green");

  await act(async () => {
    client.setQueryData(["paper"], {
      ...paper,
      config: { ...cfg, paused: true },
      approval,
      worker_seen: "2000-01-01T00:00:00Z",
    });
  });
  expect(await screen.findByText("Execution paused")).toHaveClass("amber");
  expect(screen.getByText("Worker unavailable or delayed")).toHaveClass(
    "amber",
  );
  expect(screen.getByText("Strategy approved for paper")).toHaveClass("green");
});

it("defaults to manual and saves exact policy and dates without activation", async () => {
  const fetch = mount({ plans: [], orders: [], events: [] });
  expect(
    await screen.findByRole("combobox", { name: "Rebalance mode" }),
  ).toHaveValue("manual");
  fireEvent.change(screen.getByRole("combobox", { name: "Stock universe" }), {
    target: { value: "custom" },
  });
  fireEvent.change(screen.getByRole("textbox", { name: "US stock universe" }), {
    target: { value: "AAPL SPY" },
  });
  fireEvent.change(screen.getByLabelText("Backfill history starts"), {
    target: { value: "2023-01-03" },
  });
  await userEvent.click(
    screen.getByRole("button", { name: "Save paper settings" }),
  );
  const request = fetch.mock.calls.find((c) => c[0] === "/api/paper/config");
  const settings = JSON.parse(request![1].body);
  expect(settings).toMatchObject({
    mode: "manual",
    data_start: "2023-01-03",
    execution: "broker_market",
    universe: "custom",
  });
  expect(settings).not.toHaveProperty("cash_reserve");
  expect(settings).not.toHaveProperty("positions");
  expect(
    screen.getByText(/up to 20 stocks.*3% cash floor/i),
  ).toBeInTheDocument();
  expect(fetch.mock.calls.some((c) => String(c[0]).includes("/approval"))).toBe(
    false,
  );
});

function savedPlan(id: string, planState = "prepared", message = "Ready") {
  return {
    id,
    state: planState,
    account_key: snapshot.account_key,
    message,
    strategy: { id: "momentum", name: "Momentum", version: "1.0.0" },
    decision_session: "2026-11-02",
    execute_session: "2026-11-03",
    last_execution_session: "2026-11-04",
    cash_weight: ".2",
    account: snapshot,
    dataset_name: "Test snapshot",
    changes: [],
    targets: [],
    notes: [],
    signals: [],
    excluded: [],
  };
}

it("keeps unavailable plans visible without offering approval or a silent replacement", async () => {
  mount(
    {
      config: cfg,
      settings_issue: "Choose an available Paper strategy.",
      plans: [savedPlan("past")],
      orders: [],
      events: [],
    },
    undefined,
    {
      ...state,
      strategies: [
        { ...state.strategies[0], paper_enabled: false },
        { ...state.strategies[0], id: "another", name: "Another" },
      ],
    },
  );
  expect(
    await screen.findByText(/Momentum is unavailable for Paper trading/),
  ).toBeVisible();
  expect(screen.queryByText("Strategy approval needed")).toBeNull();
  expect(
    screen.getByRole("button", { name: "Prepare weekly paper review" }),
  ).toBeDisabled();
  expect(
    screen.getByRole("button", { name: "Stop future submissions" }),
  ).toBeEnabled();
  await userEvent.click(screen.getByRole("button", { name: "Edit settings" }));
  expect(screen.getByLabelText("Paper strategy")).toHaveValue("");
  expect(
    within(screen.getByLabelText("Paper strategy")).queryByRole("option", {
      name: /Momentum/,
    }),
  ).toBeNull();
});

it("requires a fresh acknowledgement when a new prepared plan arrives", async () => {
  const client = new QueryClient();
  const paper = {
    config: cfg,
    snapshot,
    approval: { created_at: new Date().toISOString(), allow_automatic: false },
    plans: [savedPlan("first")],
    orders: [],
    events: [],
  };
  mount(paper, client);
  const ack = await screen.findByRole("checkbox", {
    name: /I reviewed this plan/,
  });
  await userEvent.click(ack);
  expect(
    screen.getByRole("button", { name: "Approve paper rebalance" }),
  ).toBeEnabled();
  await act(async () => {
    client.setQueryData(["paper"], { ...paper, plans: [savedPlan("next")] });
  });
  await waitFor(() =>
    expect(
      screen.getByRole("checkbox", { name: /I reviewed this plan/ }),
    ).not.toBeChecked(),
  );
  expect(
    screen.getByRole("button", { name: "Approve paper rebalance" }),
  ).toBeDisabled();
});

it("offers same-plan quote recovery only for quote blocks and with acknowledgement", async () => {
  const fetch = mount({
    config: cfg,
    snapshot,
    approval: { created_at: new Date().toISOString(), allow_automatic: false },
    plans: [savedPlan("held", "blocked", "AAPL: quote is stale")],
    orders: [],
    events: [],
  });
  const retry = await screen.findByRole("button", {
    name: "Recheck quotes & resume this plan",
  });
  expect(retry).toBeDisabled();
  await userEvent.click(
    screen.getByRole("checkbox", { name: /I rechecked this frozen plan/ }),
  );
  await userEvent.click(retry);
  expect(fetch).toHaveBeenCalledWith(
    "/api/paper/plans/held/retry-quote",
    expect.objectContaining({
      method: "POST",
      body: JSON.stringify({ acknowledge: true }),
    }),
  );
});
it("requires acknowledgement and exact strategy phrase with automatic permission separate", async () => {
  const fetch = mount({
    config: cfg,
    snapshot,
    plans: [],
    orders: [],
    events: [],
    worker_seen: new Date().toISOString(),
  });
  const submit = await screen.findByRole("button", {
    name: "Record paper strategy approval",
  });
  expect(submit).toBeDisabled();
  expect(
    screen.getByRole("checkbox", { name: /Also permit automatic/ }),
  ).not.toBeChecked();
  await userEvent.type(
    screen.getByLabelText("Approval rationale"),
    "Reviewed the limitations and validation.",
  );
  await userEvent.type(
    screen.getByLabelText("Type APPROVE PAPER momentum 1.0.0"),
    "APPROVE PAPER momentum 1.0.0",
  );
  await userEvent.click(
    screen.getByRole("checkbox", { name: /I accept these research/ }),
  );
  await userEvent.click(submit);
  const request = fetch.mock.calls.find((c) => c[0] === "/api/paper/approval");
  expect(JSON.parse(request![1].body)).toMatchObject({
    config_hash: "h",
    confirmation: "APPROVE PAPER momentum 1.0.0",
    allow_automatic: false,
    acknowledge_limits: true,
  });
});
it("prepares read-only data through one action and exposes cash settlement separately", async () => {
  const fetch = mount({
    config: cfg,
    snapshot,
    plans: [],
    orders: [],
    events: [],
  });
  await userEvent.click(
    await screen.findByRole("button", { name: "Prepare weekly paper review" }),
  );
  expect(fetch).toHaveBeenCalledWith(
    "/api/paper/actions/prepare",
    expect.objectContaining({ method: "POST" }),
  );
  expect(screen.getByText("$95,000.00")).toBeVisible();
  expect(screen.getByText("$5,000.00")).toBeVisible();
  expect(
    fetch.mock.calls.some(
      (c) =>
        String(c[0]).includes("/plans/") || String(c[0]).includes("/approval"),
    ),
  ).toBe(false);
});

it("shows staged dollar orders, actual fill checks and gap acknowledgement", async () => {
  const paper = {
    config: {
      ...cfg,
      execution_version: "paper-broker-market-day-v1",
      universe: "sp500",
    },
    snapshot,
    fill_check: {
      status: "checked",
      checked_at: new Date().toISOString(),
      counts: { filled: 1 },
      issues: [],
    },
    plans: [
      {
        ...savedPlan("market"),
        staged_orders: [{ symbol: "AAPL", side: "buy", notional: "4995" }],
        deferred_buys: [
          { symbol: "MSFT", amount: "2000", reason: "Cash wait" },
        ],
      },
    ],
    orders: [
      {
        client_id: "one",
        plan_id: "market",
        symbol: "AAPL",
        side: "buy",
        state: "filled",
        updated_at: new Date().toISOString(),
        request: { notional: "4995", type: "market" },
        broker: { filled_qty: "39.96", filled_avg_price: "125" },
      },
    ],
    events: [],
  };
  mount(paper);
  expect(await screen.findByText("Broker fill check: checked")).toBeVisible();
  expect(screen.getByText(/1 filled/)).toBeVisible();
  expect(screen.getByText("$125.00")).not.toBeVisible();
  await userEvent.click(screen.getByText("Paper order lifecycle"));
  expect(screen.getByText("$125.00")).toBeVisible();
  expect(
    screen.getByRole("checkbox", { name: /I accept price gaps/ }),
  ).not.toBeChecked();
  expect(screen.getByText(/Deferred buys: MSFT/)).toBeVisible();
  expect(
    screen.getByRole("button", { name: "Approve & stage at Alpaca" }),
  ).toBeDisabled();
});

it("collapses plan instructions at broker staging and keeps them accessible after refresh", async () => {
  const client = new QueryClient();
  const prepared = {
    ...savedPlan("first"),
    staged_orders: [{ symbol: "AAPL", side: "buy", notional: "2000" }],
    notes: ["Saved plan note"],
  };
  const paper = {
    config: cfg,
    snapshot,
    plans: [prepared, savedPlan("second")],
    orders: [],
    events: [],
  };
  mount(paper, client);
  const title = await screen.findByText("Plan details");
  expect(title.closest("details")).toHaveAttribute("open");
  const instructions = screen.getByText(/1 instructions to stage/);
  expect(instructions).toBeVisible();

  const staged = {
    ...paper,
    plans: [
      { ...prepared, state: "broker_staged", message: "Accepted by Alpaca" },
      paper.plans[1],
    ],
  };
  await act(async () => client.setQueryData(["paper"], staged));
  expect(await screen.findByText("Accepted by Alpaca")).toBeVisible();
  expect(title.closest("details")).not.toHaveAttribute("open");
  expect(instructions).not.toBeVisible();
  expect(screen.getByText("Saved plan note")).not.toBeVisible();

  await userEvent.click(title);
  expect(instructions).toBeVisible();
  await act(async () =>
    client.setQueryData(["paper"], { ...staged, events: [] }),
  );
  expect(instructions).toBeVisible();

  await userEvent.selectOptions(
    screen.getByLabelText("Saved paper plan"),
    "second",
  );
  expect(screen.getByText("Plan details").closest("details")).toHaveAttribute(
    "open",
  );
  await userEvent.selectOptions(
    screen.getByLabelText("Saved paper plan"),
    "first",
  );
  expect(
    screen.getByText("Plan details").closest("details"),
  ).not.toHaveAttribute("open");
});

it("starts both order lists collapsed and sorts lifecycle by broker submission time", async () => {
  const order = {
    plan_id: "plan",
    side: "buy",
    state: "accepted",
    request: { notional: "100", type: "market" },
  };
  mount({
    config: cfg,
    snapshot: {
      ...snapshot,
      positions: [
        {
          symbol: "AAPL",
          qty: "1",
          market_value: "200",
          unrealized_pl: "19.50",
        },
        {
          symbol: "MSFT",
          qty: "1",
          market_value: "330",
          unrealized_pl: "-10.50",
        },
        { symbol: "SPY", qty: "1", market_value: "650", unrealized_pl: "0" },
      ],
      open_orders: [
        {
          id: "one",
          symbol: "AAPL",
          side: "buy",
          status: "accepted",
          filled_qty: "0",
          qty: "1",
        },
      ],
    },
    plans: [],
    orders: [
      {
        ...order,
        client_id: "earlier",
        symbol: "MSFT",
        updated_at: "2026-12-06T20:00:00Z",
        broker: { submitted_at: "2026-12-04T16:00:00-05:00" },
      },
      {
        ...order,
        client_id: "undated",
        symbol: "SPY",
        updated_at: "2026-12-06T21:00:00Z",
        broker: null,
      },
      {
        ...order,
        client_id: "later",
        symbol: "AAPL",
        updated_at: "2026-12-05T00:00:00Z",
        broker: { submitted_at: "2026-12-04T22:00:00Z" },
      },
    ],
    events: [],
  });
  const positions = within(
    await screen.findByRole("region", { name: "Current positions" }),
  );
  expect(positions.getByText("+$19.50")).toHaveClass("positive");
  expect(positions.getByText("-$10.50")).toHaveClass("paper-loss");
  expect(positions.getByText("$0.00")).not.toHaveClass("positive");
  expect(positions.getByText("$0.00")).not.toHaveClass("paper-loss");

  const openOrders = screen.getByText("1 open at last account check");
  expect(openOrders.closest("details")).not.toHaveAttribute("open");
  await userEvent.click(openOrders);
  expect(
    screen.getByRole("region", { name: "Current broker orders" }),
  ).toBeVisible();

  const lifecycle = screen.getByText("Paper order lifecycle");
  expect(lifecycle.closest("details")).not.toHaveAttribute("open");
  await userEvent.click(lifecycle);
  const history = within(
    screen.getByRole("region", { name: "Recorded paper orders" }),
  );
  expect(
    history.getByRole("columnheader", { name: "Submitted" }),
  ).toHaveAttribute("aria-sort", "descending");
  expect(
    history
      .getAllByRole("row")
      .slice(1)
      .map((row) => row.firstElementChild?.textContent),
  ).toEqual(["AAPL", "MSFT", "SPY"]);
  expect(history.getByText("Unavailable")).toBeVisible();
});

it("offers a fresh review after expired orders and never directly resends them", async () => {
  const fetch = mount({
    config: cfg,
    snapshot,
    plans: [savedPlan("expired", "blocked", "An order expired")],
    orders: [
      {
        client_id: "old",
        plan_id: "expired",
        symbol: "AAPL",
        side: "buy",
        state: "expired",
        request: { notional: "100", type: "market" },
      },
    ],
    events: [],
  });
  const review = await screen.findByRole("button", {
    name: "Review remaining trades",
  });
  expect(review).toBeEnabled();
  await userEvent.click(review);
  expect(fetch).toHaveBeenCalledWith(
    "/api/paper/actions/prepare",
    expect.objectContaining({ method: "POST" }),
  );
  expect(fetch.mock.calls.some((c) => String(c[0]).includes("/approve"))).toBe(
    false,
  );
});

it("requires completed new-member backfill before adopting a changed roster", async () => {
  const client = new QueryClient();
  const paper = {
    config: cfg,
    snapshot,
    plans: [],
    orders: [],
    events: [],
    membership_update: {
      reference: "a".repeat(64),
      added: ["NEW"],
      removed: ["OLD"],
      backfill_dataset_id: null,
    },
  };
  const fetch = mount(paper, client);
  const adopt = await screen.findByRole("button", {
    name: "Use updated roster in settings",
  });
  expect(adopt).toBeDisabled();
  await act(async () => {
    client.setQueryData(["paper"], {
      ...paper,
      membership_update: {
        ...paper.membership_update,
        backfill_dataset_id: "history",
      },
    });
  });
  await waitFor(() => expect(adopt).toBeEnabled());
  await userEvent.click(adopt);
  expect(fetch).toHaveBeenCalledWith(
    "/api/paper/membership/apply",
    expect.objectContaining({
      method: "POST",
      body: JSON.stringify({ reference: "a".repeat(64) }),
    }),
  );
  expect(fetch.mock.calls.some((c) => String(c[0]).includes("/approval"))).toBe(
    false,
  );
});

it("keeps Live credentials out of the query cache and excludes Paper actions and automatic mode", async () => {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const fetch = vi.fn().mockImplementation(async (path: string) => ({
    ok: true,
    json: async () =>
      path === "/api/live"
        ? { plans: [], orders: [], events: [], connected: false }
        : path === "/api/providers"
          ? { watchlist: { symbols: [], start: "2022-01-03" } }
          : {},
  }));
  vi.stubGlobal("fetch", fetch);
  render(
    <QueryClientProvider client={client}>
      <TradingEnvironment value="live">
        <PaperWorkspace
          state={{
            ...state,
            strategies: [
              {
                ...state.strategies[0],
                id: "paper_only",
                name: "Paper only",
                live_enabled: false,
              },
              ...state.strategies,
            ],
          }}
        />
      </TradingEnvironment>
    </QueryClientProvider>,
  );
  expect(await screen.findByText("Connect Alpaca Live")).toBeVisible();
  expect(screen.queryByRole("option", { name: /Automatic/ })).toBeNull();
  expect(screen.queryByRole("option", { name: /Paper only/ })).toBeNull();
  await userEvent.type(screen.getByLabelText("Live API key ID"), "example-key");
  await userEvent.type(
    screen.getByLabelText("Live secret key"),
    "example-secret",
  );
  await userEvent.click(screen.getByText("Verify & save Live keys"));
  expect(screen.getByLabelText("Live secret key")).toHaveValue("");
  expect(
    fetch.mock.calls.some(([path]) => path === "/api/live/connection"),
  ).toBe(true);
  expect(client.getMutationCache().getAll()).toHaveLength(0);
  expect(JSON.stringify(client.getQueriesData({}))).not.toContain(
    "example-secret",
  );
  await userEvent.click(screen.getByText("Save live settings"));
  const request = fetch.mock.calls.find(
    ([path]) => path === "/api/live/config",
  );
  expect(JSON.parse(request![1].body)).toMatchObject({
    mode: "manual",
    funding_policy: "live_staging",
  });
  expect(fetch.mock.calls.some(([path]) => path.startsWith("/api/paper"))).toBe(
    false,
  );
});

it("shows the frozen yield plan and refreshes unresolved Live orders independently of cash", async () => {
  const strategy = {
    ...state.strategies[0],
    id: "drawdown_buffer_coverage_capped_yield",
    name: "Buffered Shareholder Yield",
    version: "1.1.0",
  };
  const plan = {
    ...savedPlan("audit", "broker_staged"),
    strategy,
    targets: [
      { symbol: "ABC", weight: ".06", sector: "Energy" },
      { symbol: "DEF", weight: ".04", sector: "Utilities" },
    ],
    factor_coverage: {
      roster: 500,
      covered: 490,
      labeled: 495,
      filings: 485,
      complete_filings: 480,
      anchors: ["ABC"],
      satellites: ["DEF"],
      size_ranks: { ABC: 1, DEF: 45 },
      yield_ranks: { DEF: 8 },
      ka: 14,
      ks: 36,
    },
    excluded: [{ symbol: "ZZZ", reason: "Incomplete annual filing inputs." }],
    staged_orders: [{ symbol: "ABC", side: "buy", notional: "500" }],
    batch_status: {
      accepted: 1,
      filled: 0,
      unsent: 0,
      unresolved: 0,
      ended: 0,
    },
  };
  const stale = { ...snapshot, checked_at: "2020-01-02T16:00:00Z" };
  const data = {
    plans: [plan],
    orders: [],
    events: [],
    connected: true,
    snapshot: stale,
    config: {
      ...cfg,
      strategy_id: strategy.id,
      strategy_version: strategy.version,
    },
  };
  const fetch = vi.fn().mockImplementation(async (path: string) => ({
    ok: true,
    json: async () =>
      path === "/api/live"
        ? data
        : path === "/api/live/cash"
          ? snapshot
          : path === "/api/providers"
            ? { watchlist: { symbols: [], start: "2022-01-03" } }
            : {},
  }));
  vi.stubGlobal("fetch", fetch);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <TradingEnvironment value="live">
        <PaperWorkspace state={{ ...state, strategies: [strategy] }} />
      </TradingEnvironment>
    </QueryClientProvider>,
  );
  await userEvent.click(
    await screen.findByText("Signals, filings & excluded stocks"),
  );
  expect(screen.getByText(/480 of 500 members/)).toBeVisible();
  expect(screen.getByText(/Incomplete annual filing inputs/)).toBeVisible();
  const audit = within(
    screen.getByRole("region", { name: "Reviewed holdings and orders" }),
  );
  expect(audit.getByText("Satellite")).toBeVisible();
  expect(audit.getByText("Buy $500.00")).toBeVisible();
  expect(audit.getByText("No order")).toBeVisible();
  expect(screen.getByText("Orders and positions may be stale.")).toBeVisible();
  expect(
    fetch.mock.calls.some(([path]) => path === "/api/live/reconcile"),
  ).toBe(true);
  expect(
    fetch.mock.calls.some(
      ([path]) => path.startsWith("/api/paper") || path.includes("approve"),
    ),
  ).toBe(false);
});

it("separates missing sleeve data from observed payout ineligibility", () => {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <SignalAudit
        strategyId="diversified_earnings_size"
        decisions={[
          {
            session: "2023-01-06",
            execute_session: "2023-01-09",
            eligible: 20,
            signals: [],
            factor_coverage: {
              roster: 50,
              members: 50,
              assessed: 50,
              joint_complete: 49,
              factors: {
                periodic_net_income: {
                  positive: 50,
                  nonpositive: 0,
                  unavailable: 0,
                },
              },
              sleeves: {
                earnings_size: {
                  complete: 49,
                  target_count: 30,
                  pool_unavailable: ["XYZ"],
                },
                liquidity: { complete: 50, target_count: 22 },
                payout: {
                  complete: 50,
                  target_count: 0,
                  usable: 50,
                  dividend_pattern_eligible: 0,
                },
              },
            },
          },
        ]}
      />
    </QueryClientProvider>,
  );
  expect(
    screen.getByText(/49 of 50 members with complete inputs/),
  ).toBeVisible();
  expect(screen.getByText(/Missing pool inputs for XYZ/)).toBeVisible();
  expect(
    screen.getByText(/Budget held in cash.*50 did not meet the payout rule/),
  ).toBeVisible();
});

it("identifies the missed broker session and shows corporate actions from saved history", async () => {
  mount(
    {
      config: cfg,
      plans: [],
      orders: [],
      events: [],
      snapshot,
      performance: {
        available: false,
        windows: {
          All: {
            start: "2023-01-03",
            end: "2023-01-05",
            missing_sessions: ["2023-01-04"],
            metrics: {
              return: null,
              drawdown: null,
              volatility: null,
              cagr: null,
            },
          },
        },
        curve: [],
        notes: [],
        actions: [{ type: "MA", date: "2023-01-05" }],
      },
    },
    undefined,
    state,
    "/performance",
  );
  await userEvent.click(await screen.findByText(/1 missing daily valuation/));
  expect(screen.getByText(/Missing sessions include 2023-01-04/)).toBeVisible();
  await userEvent.click(screen.getByText("Sources, cash flows & comparison"));
  expect(screen.getByText(/MA on 2023-01-05/)).toBeVisible();
});

it("reports automatic weekly changes without an adoption action", async () => {
  mount({
    config: cfg,
    snapshot,
    plans: [],
    orders: [],
    events: [],
    worker_ready: true,
    worker_busy: true,
    worker_seen: new Date().toISOString(),
    roster_notice: {
      session: "2026-12-18",
      added: ["NEW"],
      removed: ["OLD"],
      exit_symbols: ["OLD"],
      upcoming: [
        { effective: "2026-12-21", action: "Addition", symbol: "NEXT" },
      ],
    },
  });
  expect(
    await screen.findByText(
      /Membership updated automatically. Added NEW. Removed OLD/,
    ),
  ).toBeInTheDocument();
  expect(screen.getByText(/Held for exit only.*OLD/)).toBeInTheDocument();
  expect(
    screen.getByText(/Upcoming.*2026-12-21.*Adding NEXT/),
  ).toBeInTheDocument();
  expect(screen.getByText("Worker busy")).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Use updated roster in settings" }),
  ).toBeNull();
});

it("switches from the stress test to a historical execution report without approving a plan", async () => {
  const data = {
    config: cfg,
    snapshot,
    events: [],
    orders: [],
    plans: [
      {
        ...savedPlan("new"),
        cash_stress: {
          largest: "ABC",
          buy_budget: "1200",
          sales: "500",
          floor: "300",
          reserved: "50",
          cushion: "0",
          buy_gap_cost: "57.14",
          scenarios: [
            { kind: "reference", cash: "300", status: "covered" },
            { kind: "gap", cash: "275", status: "below" },
            { kind: "failed", cash: "-200", status: "debit" },
          ],
        },
      },
      {
        ...savedPlan("old", "blocked"),
        execution_report: {
          pending: false,
          unknown: false,
          filled: 0,
          partial: 1,
          missed: 0,
          buy: "0",
          sell: "-5",
          net: "-5",
          rows: [
            {
              symbol: "ABC",
              side: "sell",
              planned: "10",
              qty: "5",
              price: "101",
              reference: "100",
              state: "canceled",
              outcome: "partial",
              cost: "-5",
            },
          ],
          allocation: {
            cash: "1505",
            weight: ".25",
            holdings: [{ symbol: "ABC", qty: "5", weight: ".08", target: "0" }],
          },
        },
      },
    ],
  };
  const fetch = mount(data);
  const table = within(
    await screen.findByRole("table", { name: "Projected cash by scenario" }),
  );
  expect(table.getByText("Largest sale fails (ABC)")).toBeVisible();
  expect(table.getByText("-$200.00")).toBeVisible();
  expect(table.getByText("Below reserve")).toBeVisible();
  expect(screen.queryByText("Execution report")).toBeNull();
  await userEvent.selectOptions(
    screen.getByLabelText("Saved paper plan"),
    "old",
  );
  expect(screen.queryByText("Cash stress test")).toBeNull();
  const link = screen.getByRole("link", { name: "View execution report" });
  expect(link).toHaveAttribute(
    "href",
    "#/performance?account=paper&view=execution&plan=old",
  );
  expect(screen.queryByText("Partial · canceled")).toBeNull();
  mount(data, undefined, state, link.getAttribute("href")!.slice(1));
  expect(await screen.findByText("Partial · canceled")).toBeVisible();
  expect(screen.getAllByText("$5.00 better")).toHaveLength(3);
  await userEvent.click(screen.getByText("Holdings vs. targets"));
  expect(
    within(
      screen.getByRole("region", { name: "Holdings vs. targets" }),
    ).getByText("+8.00 pp"),
  ).toBeVisible();
  expect(
    fetch.mock.calls.some(
      ([path]) => path.includes("approve") || path.includes("stage"),
    ),
  ).toBe(false);
});

it("withholds batch totals when replacement fills need verification", async () => {
  mount(
    {
      config: cfg,
      snapshot,
      events: [],
      orders: [],
      plans: [
        {
          ...savedPlan("replacement", "blocked"),
          execution_report: {
            pending: true,
            unknown: true,
            filled: 0,
            partial: 0,
            missed: 0,
            rows: [
              {
                symbol: "ABC",
                side: "sell",
                planned: "10",
                reference: "100",
                state: "replacement_pending",
                outcome: "unknown",
              },
            ],
          },
        },
      ],
    },
    undefined,
    state,
    "/performance?view=execution",
  );
  expect(await screen.findByText(/Totals unavailable/)).toBeVisible();
  expect(screen.getByText("replacement pending")).toBeVisible();
  expect(screen.queryByText("Net vs. reference")).toBeNull();
  expect(screen.queryByText("Holdings vs. targets")).toBeNull();
});

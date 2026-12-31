import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { TaskDialog } from "./dialogs";
import type { State } from "./types";

const state: State = {
  allocation_policy: {
    positions: "20",
    max_weight: "0.06",
    sector_cap: "0.25",
    cash_reserve: "0.03",
  },
  version: "test",
  datasets: [
    {
      id: "saved",
      name: "Captured prices",
      kind: "imported",
      start: "2022-01-03",
      end: "2025-12-31",
      symbols: ["ABC"],
      symbol_count: 1,
      row_count: 1000,
      source: "Fixture",
      digest: "digest",
      warnings: [],
      created_at: "",
    },
  ],
  strategies: [
    { id: "momentum", name: "Momentum", category: "Technical" },
    { id: "low_volatility", name: "Low volatility", category: "Technical" },
    { id: "quality", name: "Quality", category: "Fundamental" },
  ].map((s) => ({
    ...s,
    version: "1.0.0",
    inputs: "Captured data",
    risk: "Research",
    description: "Fixture",
    implemented: true,
  })),
  jobs: [],
  runs: [],
  reviews: [],
  account: { connected: false, planning_capital: "100000", mode: "research" },
};

function setup(next = state, kind: "backtest" | "review" = "backtest") {
  const fetcher = vi.fn().mockResolvedValue({
    ok: true,
    json: async () => ({ count: 2, jobs: [{ id: "one" }, { id: "two" }] }),
  });
  vi.stubGlobal("fetch", fetcher);
  const queued = vi.fn();
  render(
    <QueryClientProvider client={new QueryClient()}>
      <TaskDialog
        kind={kind}
        state={next}
        initial={next.strategies[0].id}
        onClose={() => {}}
        onQueued={queued}
      />
    </QueryClientProvider>,
  );
  return { fetcher, queued };
}

afterEach(() => vi.unstubAllGlobals());

it("submits selected strategies once with Strict coverage and Higher costs by default", async () => {
  const { fetcher, queued } = setup();
  expect(screen.getByRole("checkbox", { name: "Momentum" })).toBeChecked();
  expect(screen.getByLabelText("Data coverage policy")).toHaveValue("strict");
  expect(screen.getByLabelText("Trading costs")).toHaveValue("higher");
  await userEvent.click(
    screen.getByRole("checkbox", { name: "Low volatility" }),
  );
  await userEvent.clear(screen.getByLabelText("Starting capital · USD"));
  await userEvent.type(
    screen.getByLabelText("Starting capital · USD"),
    "125000",
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Run 2 backtests" }),
  );
  await waitFor(() => expect(queued).toHaveBeenCalledOnce());
  expect(fetcher).toHaveBeenCalledOnce();
  expect(fetcher.mock.calls[0][0]).toBe("/api/tasks/backtests");
  expect(JSON.parse(fetcher.mock.calls[0][1].body)).toEqual({
    dataset_id: "saved",
    strategy_ids: ["momentum", "low_volatility"],
    start: "2023-01-01",
    end: "2025-12-31",
    capital: "125000",
    dividend_model: "ex_date",
    coverage_mode: "strict",
    cost_profile: "higher",
  });
});

it("submits explicit coverage and cost choices for a single backtest", async () => {
  const { fetcher, queued } = setup();
  await userEvent.selectOptions(
    screen.getByLabelText("Data coverage policy"),
    "coverage_limited",
  );
  await userEvent.selectOptions(
    screen.getByLabelText("Trading costs"),
    "standard",
  );
  await userEvent.click(screen.getByRole("button", { name: "Run backtest" }));
  await waitFor(() => expect(queued).toHaveBeenCalledOnce());
  expect(fetcher.mock.calls[0][0]).toBe("/api/tasks/backtest");
  expect(JSON.parse(fetcher.mock.calls[0][1].body)).toMatchObject({
    strategy_id: "momentum",
    coverage_mode: "coverage_limited",
    cost_profile: "standard",
  });
});

it("keeps empty or unsupported fundamental selections out of the queue", async () => {
  const { fetcher } = setup();
  await userEvent.click(screen.getByRole("button", { name: "Select all" }));
  expect(
    screen.getByRole("button", { name: "Run 3 backtests" }),
  ).toBeDisabled();
  expect(screen.getByText(/This selection needs/)).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "Clear" }));
  expect(screen.getByText("0 selected")).toBeVisible();
  expect(screen.getByRole("button", { name: "Run backtest" })).toBeDisabled();
  expect(fetcher).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("checkbox", { name: "Momentum" }));
  expect(screen.getByRole("button", { name: "Run backtest" })).toBeEnabled();
});

it("keeps selected strategies when a larger catalog is filtered", async () => {
  const strategies = Array.from({ length: 10 }, (_, i) => ({
    ...state.strategies[0],
    id: `candidate${i}`,
    name: `Candidate ${i}`,
  }));
  const { fetcher, queued } = setup({ ...state, strategies });
  await userEvent.click(screen.getByRole("button", { name: "Select all" }));
  await userEvent.type(
    screen.getByRole("searchbox", { name: "Find strategies" }),
    "Candidate 9",
  );
  expect(screen.getAllByRole("checkbox")).toHaveLength(1);
  expect(screen.getByText("10 selected")).toBeVisible();
  await userEvent.click(
    screen.getByRole("button", { name: "Run 10 backtests" }),
  );
  await waitFor(() => expect(queued).toHaveBeenCalledOnce());
  expect(JSON.parse(fetcher.mock.calls[0][1].body).strategy_ids).toEqual(
    strategies.map((s) => s.id),
  );
});

it("retains a single strategy for an allocation review", async () => {
  const { fetcher, queued } = setup(state, "review");
  expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  await userEvent.selectOptions(
    screen.getByLabelText("Strategy"),
    "low_volatility",
  );
  await userEvent.click(screen.getByRole("button", { name: "Prepare review" }));
  await waitFor(() => expect(queued).toHaveBeenCalledOnce());
  expect(fetcher.mock.calls[0][0]).toBe("/api/tasks/review");
  expect(JSON.parse(fetcher.mock.calls[0][1].body).strategy_id).toBe(
    "low_volatility",
  );
});

it("selects historical research data instead of newer Paper universe captures for 2017–2023 backtests", async () => {
  const periodicStrategies = [
    {
      ...state.strategies[0],
      id: "operating_efficiency_volatility",
      name: "Operating Efficiency and Volatility Budgeting",
      requires_periodic_income: true,
    },
    {
      ...state.strategies[0],
      id: "liquidity_volatility_rotation",
      name: "Liquidity and Volatility Rotation",
      requires_periodic_income: true,
    },
  ];
  const sp500 = {
    ...state.datasets[0],
    id: "sp500",
    name: "S&P 500",
    start: "2016-01-04",
    end: "2026-11-23",
    created_at: "2026-11-24T17:07:16Z",
    metadata: {
      provider: "alpaca",
      series_id: "hist",
      membership: { kind: "combined" },
      fundamentals: {
        record_count: 1,
        has_periodic_captures: true,
        coverage: [],
        availability: "Fixture",
        retrieved_at: "2026-11-24T17:07:16Z",
      },
    },
  };
  const paperUniverse = {
    ...state.datasets[0],
    id: "paper-u",
    name: "Paper universe",
    start: "2024-11-18",
    end: "2026-11-27",
    created_at: "2026-11-28T01:03:23Z",
    metadata: {
      provider: "alpaca",
      series_id: "paper",
      membership: { kind: "current" },
      fundamentals: {
        record_count: 1,
        has_periodic_captures: true,
        coverage: [],
        availability: "Fixture",
        retrieved_at: "2026-11-28T01:03:23Z",
      },
    },
  };
  const { fetcher, queued } = setup({
    ...state,
    datasets: [
      {
        ...sp500,
        id: "backfill",
        name: "New S&P members — approval pending",
        end: "2026-12-04",
      },
      { ...paperUniverse, id: "fixed-paper", metadata: {} },
      paperUniverse,
      {
        ...sp500,
        id: "old-research",
        end: "2026-11-22",
        created_at: "2026-11-26T23:00:00Z",
        metadata: { ...sp500.metadata, series_id: "different-research-family" },
      },
      {
        ...sp500,
        id: "unfinished",
        end: "2026-12-05",
        metadata: { ...sp500.metadata, bundle_role: "prices" },
      },
      sp500,
    ],
    strategies: periodicStrategies,
  });
  expect(screen.getByLabelText("Dataset")).toHaveValue("sp500");
  expect(screen.getAllByRole("option", { name: /through/ })).toHaveLength(2);
  expect(
    screen.getByRole("group", { name: "Latest snapshot" }),
  ).toHaveTextContent("2026-11-23");
  expect(
    screen.getByRole("group", { name: /Older snapshots/ }),
  ).toHaveTextContent("2026-11-22");
  await userEvent.selectOptions(
    screen.getByLabelText("Dataset"),
    "old-research",
  );
  expect(screen.getByLabelText("End date")).toHaveValue("2026-11-22");
  await userEvent.selectOptions(screen.getByLabelText("Dataset"), "sp500");
  expect(screen.getByLabelText("Start date")).toHaveAttribute(
    "min",
    "2016-01-04",
  );
  await userEvent.click(
    screen.getByRole("checkbox", { name: "Liquidity and Volatility Rotation" }),
  );
  await userEvent.clear(screen.getByLabelText("Start date"));
  await userEvent.type(screen.getByLabelText("Start date"), "2017-01-03");
  await userEvent.clear(screen.getByLabelText("End date"));
  await userEvent.type(screen.getByLabelText("End date"), "2023-12-29");
  await userEvent.click(
    screen.getByRole("button", { name: "Run 2 backtests" }),
  );
  await waitFor(() => expect(queued).toHaveBeenCalledOnce());
  expect(JSON.parse(fetcher.mock.calls[0][1].body)).toMatchObject({
    dataset_id: "sp500",
    strategy_ids: [
      "operating_efficiency_volatility",
      "liquidity_volatility_rotation",
    ],
    start: "2017-01-03",
    end: "2023-12-29",
  });
});

it("explains when only current-only Paper universe captures exist in backtest setup", () => {
  const onlyPaper = {
    ...state.datasets[0],
    id: "paper-u",
    name: "Paper universe",
    start: "2024-11-18",
    end: "2026-11-27",
    metadata: { membership: { kind: "current" } },
  };
  setup({ ...state, datasets: [onlyPaper] });
  expect(screen.getByText(/Current-only S&P 500 captures/)).toBeVisible();
  expect(screen.getByRole("button", { name: "Run backtest" })).toBeDisabled();
});

it("explains dated sectors and SEC financial data requirements for cash-flow strategies", () => {
  const next: State = {
    ...state,
    strategies: [
      {
        id: "fundamental_momentum_quality",
        name: "Fundamental Momentum & Cash Quality",
        category: "Quality",
        version: "1.0.0",
        inputs: "SEC companyfacts and dated sectors",
        risk: "Research",
        description: "Fixture",
        implemented: true,
        research_only: true,
        requires_dated_sectors: true,
        requires_cashflow_facts: true,
      },
    ],
  };
  setup(next);
  expect(
    screen.getByText(
      /Fundamental Momentum & Cash Quality also needs SEC financial data on the selected snapshot\./,
    ),
  ).toBeVisible();
});

it.each([
  [
    "expected_shortfall_filtered_index",
    "Expected Shortfall Filtered Enhanced Index",
  ],
  ["downside_semicov_index", "Downside Semi-Covariance Enhanced Index"],
  ["patient_holders_index", "Patient Institutional Holders Enhanced Index"],
  [
    "volume_spike_index_quarterly",
    "Volume Spike Enhanced Index - Quarterly refit",
  ],
  [
    "trading_depth_index_quarterly",
    "Trading Depth Enhanced Index - Quarterly refit",
  ],
  [
    "extra_trees_volume_spike_index",
    "Extra-Trees Volume Spike Enhanced Index",
  ],
  ["share_discipline_index", "Share-Count Discipline Enhanced Index"],
  ["pinball_gbdt_tail_index", "Quantile GBDT Tail-Risk Enhanced Index"],
  ["volume_spike_index", "Volume Spike Enhanced Index"],
  ["trading_depth_index", "Trading Depth Enhanced Index"],
  ["volatility_filtered_index", "Volatility-Filtered Enhanced Index"],
  ["low_accrual_enhanced_index", "Low-Accrual Enhanced Index"],
])(
  "starts %s in its covered period and pins the research assumptions",
  async (id, name) => {
    const { fetcher, queued } = setup({
      ...state,
      datasets: [
        { ...state.datasets[0], start: "2016-01-04", end: "2023-12-29" },
      ],
      strategies: [
        {
          ...state.strategies[0],
          id,
          name,
          requires_dated_sectors: true,
          requires_share_discipline: id === "share_discipline_index",
          issuer_cap: id === "share_discipline_index",
          requires_accruals: id === "low_accrual_enhanced_index",
          research_only: true,
          backtest_inputs: {
            cost_profile: "higher",
            coverage_mode: "strict",
            dividend_model: "ex_date",
          },
        },
      ],
    });
    expect(screen.getByLabelText("Start date")).toHaveValue("2019-01-02");
    expect(
      screen.getByText(/Enhanced indexing needs complete inputs/),
    ).toBeVisible();
    if (id === "share_discipline_index") {
      await userEvent.click(screen.getByText("How this calculation works"));
      expect(screen.getByText(/6% issuer cap/)).toBeVisible();
      expect(screen.getByText(/all selected share classes/)).toBeVisible();
    }
    if (
      id.endsWith("_quarterly") ||
      id === "extra_trees_volume_spike_index" ||
      id === "pinball_gbdt_tail_index"
    ) {
      expect(
        screen.getByText(/Quarterly refits need dated membership/),
      ).toBeVisible();
    }
    expect(screen.queryByLabelText("Trading costs")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Run backtest" }));
    await waitFor(() => expect(queued).toHaveBeenCalled());
    expect(JSON.parse(fetcher.mock.calls[0][1].body)).toMatchObject({
      strategy_id: id,
      start: "2019-01-02",
      end: "2023-12-29",
      coverage_mode: "strict",
      dividend_model: "ex_date",
      cost_profile: "higher",
    });
  },
);

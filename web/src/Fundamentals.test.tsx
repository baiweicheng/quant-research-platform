import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it } from "vitest";
import {
  FactorAvailability,
  FundamentalDetails,
  SignalAudit,
} from "./Fundamentals";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

it("renders sector and issuer coverage without a fundamental-factor map", () => {
  render(
    <FactorAvailability
      start="2023-01-01"
      end="2023-12-29"
      expected={false}
      decisions={[
        {
          session: "2023-06-30",
          execute_session: "2023-07-03",
          eligible: 20,
          factor_coverage: { members: 501, dated_identity_and_sector: 487 },
        },
      ]}
    />,
  );
  expect(screen.getByText(/487 of 501 stock\/date checks/)).toBeVisible();
});

it("labels structured EPS as usable assumptions rather than verified classes", async () => {
  render(
    <FundamentalDetails
      data={{
        eps_policy: "structured-eps-v1",
        share_basis:
          "Share-class comparability is assumed; known unequal shares are excluded.",
        refresh_policy: "New annual filings trigger refresh.",
        record_count: 12,
        availability: "After the recorded filing date",
        retrieved_at: "2026-11-09T17:00:00Z",
        coverage: [
          {
            symbol: "ABC",
            records: 12,
            quality_ready: true,
            value_ready: true,
            reason: "",
            eps_checks: 10,
            eps_accepted: 9,
          },
          {
            symbol: "UNMAPPED",
            records: 0,
            quality_ready: false,
            value_ready: false,
            reason: "No unique SEC issuer mapping.",
          },
        ],
      }}
    />,
  );
  await userEvent.click(screen.getByText(/SEC filing coverage/));
  expect(screen.getByText(/Unavailable · see coverage notes/)).toBeVisible();
  expect(screen.queryByText(/Legacy snapshot/)).not.toBeInTheDocument();
  expect(screen.getByText(/9 \/ 10 accessions usable/)).toBeVisible();
  expect(
    screen.getByText(/Share-class comparability is assumed/),
  ).toBeVisible();
  expect(
    screen.queryByText(/supported filings|verified classes/),
  ).not.toBeInTheDocument();
});

it("separates factor availability from price coverage and negative inputs", () => {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <SignalAudit
        fundamental
        decisions={[
          {
            session: "2023-08-31",
            execute_session: "2023-09-01",
            eligible: 1,
            factor_coverage: {
              members: 3,
              assessed: 3,
              factors: {
                profitability: { positive: 1, nonpositive: 1, unavailable: 1 },
              },
            },
            signals: [],
            exclusions: [
              { symbol: "NEG", reason: "Nonpositive profitability" },
              { symbol: "MISSING", reason: "Missing gross profit" },
            ],
          },
        ]}
      />
    </QueryClientProvider>,
  );
  expect(
    screen.getByText(/1 positive · 1 nonpositive · 1 unavailable/),
  ).toBeVisible();
  expect(
    screen.getByText(
      /Price\/action coverage and factor eligibility are separate/,
    ),
  ).toBeVisible();
  expect(
    screen.getByText(/Factor eligibility · 1 ranked stocks/),
  ).toBeVisible();
});

it("renders operating efficiency signals and filing details", () => {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <SignalAudit
        strategyId="operating_efficiency_volatility"
        decisions={[
          {
            session: "2017-12-29",
            execute_session: "2018-01-02",
            eligible: 1,
            factor_coverage: {
              members: 2,
              assessed: 2,
              retained_weights: 4,
              factors: {
                periodic_net_income: {
                  positive: 2,
                  nonpositive: 0,
                  unavailable: 0,
                },
                operating_efficiency: {
                  positive: 1,
                  nonpositive: 0,
                  unavailable: 1,
                },
              },
            },
            signals: [
              {
                symbol: "MSFT",
                score: 0.8125,
                components: {
                  form: "10-Q",
                  filed: "2017-10-26",
                  period_end: "2017-09-30",
                  income: "6576000000",
                  prior_income: "5667000000",
                  median_dollar_volume: "520000000",
                  net_operating_asset_turnover: 1.42,
                  cash_to_assets: 0.56,
                  revenue_growth: 0.12,
                  kaufman_efficiency_ratio: 0.48,
                  volatility_compression: -0.82,
                  intraday_minus_overnight: 0.031,
                },
              },
            ],
            exclusions: [],
          },
        ]}
      />
    </QueryClientProvider>,
  );
  expect(
    screen.getByText(
      /Operating balance-sheet & revenue factors: 1 positive · 0 nonpositive · 1 unavailable/,
    ),
  ).toBeVisible();
  expect(screen.getByText(/63-session median dollar volume/)).toBeVisible();
  expect(screen.getByText(/NOAT 1\.42/)).toBeVisible();
  expect(screen.getByText(/KER63 0\.48/)).toBeVisible();
  expect(screen.getByText("4 small weight changes avoided.")).toBeVisible();
  expect(screen.queryByText(/SPY budget/)).not.toBeInTheDocument();
});

it("renders both sleeve contributions with the held target", () => {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <SignalAudit
        strategyId="liquidity_payout_balance"
        decisions={[
          {
            session: "2023-08-31",
            execute_session: "2023-09-01",
            eligible: 1,
            targets: { AAB: "0.039" },
            factor_coverage: {
              members: 3,
              assessed: 3,
              factors: {
                periodic_net_income: {
                  positive: 2,
                  nonpositive: 1,
                  unavailable: 0,
                },
              },
            },
            signals: [
              {
                symbol: "AAB",
                score: 0.039,
                components: {
                  sleeve_contributions: {
                    AAA: { liquidity: "0.025" },
                    AAB: { payout: "0.015" },
                  },
                },
              },
            ],
          },
        ]}
      />
    </QueryClientProvider>,
  );
  expect(
    screen.getByRole("columnheader", { name: "Liquidity contribution" }),
  ).toBeVisible();
  expect(
    screen.getByRole("columnheader", { name: "Payout contribution" }),
  ).toBeVisible();
  expect(screen.getByRole("cell", { name: "2.50%" })).toBeVisible();
  expect(screen.getByRole("cell", { name: "3.90%" })).toBeVisible();
});

it.each([
  [
    "volume_spike_index_quarterly",
    "Spike avoidance score",
    "smaller predicted spikes",
  ],
  [
    "trading_depth_index_quarterly",
    "Trading depth score",
    "greater predicted median",
  ],
  ["volume_spike_index", "Spike avoidance score", "smaller predicted spikes"],
  ["trading_depth_index", "Trading depth score", "greater predicted median"],
  [
    "extra_trees_volume_spike_index",
    "Extra-Trees spike score",
    "smaller predicted spikes",
  ],
  ["pinball_gbdt_tail_index", "Quantile downside score", "10th-percentile"],
])("shows the dated, unitless model score for %s", (id, label, meaning) => {
  const isQuarterly =
    id.endsWith("_quarterly") ||
    id === "extra_trees_volume_spike_index" ||
    id === "pinball_gbdt_tail_index";
  render(
    <QueryClientProvider client={new QueryClient()}>
      <SignalAudit
        strategyId={id}
        decisions={[
          {
            session: "2022-05-06",
            execute_session: "2022-05-09",
            eligible: 1,
            factor_coverage: {
              members: 10,
              model_effective: isQuarterly ? "2022-04-01" : "2022-04-29",
              ...(isQuarterly
                ? { refit_schedule: "quarterly", training_omitted: 45 }
                : {}),
              trained_through: "2022-03-31",
              training_months: 60,
              training_observations: 29848,
            },
            signals: [
              {
                symbol: "ABC",
                score: -0.12345,
                components: {
                  sector_rank: 1,
                  sector_count: 4,
                  target_weight: 0.05,
                },
              },
            ],
          },
        ]}
      />
    </QueryClientProvider>,
  );
  expect(screen.getByText(label)).toBeVisible();
  expect(screen.getByText(new RegExp(meaning))).toHaveTextContent(
    "trained through 2022-03-31 on 60 months (29,848 listing-months)",
  );
  if (isQuarterly) {
    expect(screen.getByText(/retrains each quarter/)).toHaveTextContent(
      "Omitted 45 incomplete training outcomes.",
    );
  } else {
    expect(screen.queryByText(/retrains each quarter/)).toBeNull();
  }
  expect(screen.getByText("-0.123")).toBeVisible();
});

it.each([true, false])(
  "keeps saved share counts and issuer targets distinct (issuer cap %s)",
  (capped) => {
    render(
      <QueryClientProvider client={new QueryClient()}>
        <SignalAudit
          strategyId="share_discipline_index"
          decisions={[
            {
              session: "2023-02-03",
              execute_session: "2023-02-06",
              eligible: 2,
              factor_coverage: {
                members: 100,
                assessed: 97,
                selection_refresh: false,
              },
              signals: [null, 0].map((share_reduction, i) => ({
                symbol: "ZZ" + i,
                score: 0.7,
                components: {
                  mean_roe: 0.15,
                  share_reduction,
                  discipline_rank: i ? 0.5 : 0.35,
                  target_weight: i ? 0.035 : 0.025,
                  issuer_target: capped ? 0.06 : undefined,
                },
              })),
            },
          ]}
        />
      </QueryClientProvider>,
    );
    expect(screen.getByText("Resizing week")).toBeVisible();
    expect(screen.queryAllByText("6.00%")).toHaveLength(capped ? 2 : 0);
    expect(screen.queryAllByText("Issuer target")).toHaveLength(capped ? 1 : 0);
    expect(screen.getByText(/97 of 100 members/)).toBeVisible();
    expect(screen.getByText("0.350")).toBeVisible();
    expect(screen.getAllByText("Missing")).toHaveLength(3);
  },
);

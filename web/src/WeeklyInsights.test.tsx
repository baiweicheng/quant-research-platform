import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";
import {
  exposure,
  PortfolioDrift,
  SplitAdvice,
  weeklyChanges,
  WeeklyChanges,
} from "./WeeklyInsights";
import type { Plan, PaperSnapshot } from "./Paper";

const position = (symbol: string, value: number) => ({
  symbol,
  asset_id: symbol,
  market_value: String(value),
  current_price: String(value),
  qty: "1",
  unrealized_pl: "0",
});
const target = (symbol: string, weight: string) => ({
  symbol,
  weight,
  sector: "Tech",
});
const snap = {
  account_key: "acct",
  checked_at: "2026-12-17T15:00:00Z",
  equity: "1000",
  cash: "20",
  positions: [position("ABC", 70), position("DEF", 50), position("OTHER", 860)],
} as PaperSnapshot;
const prior = {
  id: "one",
  account_key: "acct",
  config_hash: "same",
  state: "complete",
  decision_session: "2026-12-11",
  account: snap,
  config: {
    policy: { max_weight: ".06", sector_cap: ".25", cash_reserve: ".03" },
  },
  targets: [target("ABC", ".05"), target("DEF", ".04"), target("OLD", ".05")],
  cash_weight: ".86",
  changes: [],
  asset_ids: { ABC: "ABC" },
  strategy: { id: "buffered_yield_faster_rotation" },
  factor_coverage: {
    anchors: ["DEF"],
    satellites: ["ABC", "OLD"],
    yield_ranks: { ABC: 2, OLD: 3 },
  },
} as unknown as Plan;
const current = {
  ...prior,
  id: "two",
  state: "prepared",
  decision_session: "2026-12-18",
  targets: [target("NEW", ".06"), target("DEF", ".04"), target("OLD", ".035")],
  changes: [{ symbol: "DEF", side: "sell", before_weight: ".05" }],
  factor_coverage: {
    anchors: ["DEF", "NEW"],
    satellites: ["OLD"],
    ks: 18,
    ka: 14,
    size_ranks: { NEW: 3 },
    yield_ranks: { ABC: 21, OLD: 5 },
  },
} as unknown as Plan;
it("compares matching completed decisions and separates sizing trades from changes", () => {
  const { rows } = weeklyChanges(current, [
    current,
    { ...prior, config_hash: "old", targets: [] },
    { ...prior, account_key: "other", targets: [] },
    { ...prior, state: "blocked", targets: [] },
    prior,
  ]);
  const by = (symbol: string) => rows.find((r) => r.symbol === symbol)!;
  expect(by("ABC").kind).toBe("Exit");
  expect(by("ABC").reason).toContain(
    "Yield rank 2 → 21 · Outside retention cutoff 18",
  );
  expect(by("NEW").reason).toContain("Anchor · Size rank 3 · At the stock cap");
  expect(by("DEF").kind).toBe("Rebalance");
  expect(by("OLD").kind).toBe("Reduce");
  expect(by("OLD").reason).toContain("Yield rank 3 → 5");
});
it("labels exclusions and keeps incomplete rank evidence explicit", () => {
  const p = { ...current, factor_coverage: prior.factor_coverage };
  const rows = weeklyChanges(
    { ...p, excluded: [{ symbol: "ABC", reason: "No qualifying filing" }] },
    [prior],
  ).rows;
  expect(rows.find((r) => r.symbol === "ABC")?.reason).toBe(
    "No qualifying filing",
  );
  expect(
    weeklyChanges(
      {
        ...current,
        factor_coverage: { anchors: [] } as unknown as Plan["factor_coverage"],
      },
      [prior],
    ).rows.find((r) => r.symbol === "ABC")?.reason,
  ).toContain("No specific exclusion");
});
it("shows initial, hold and recovery states without inventing a prior decision", () => {
  const { rerender } = render(
    <WeeklyChanges
      plan={current}
      plans={[{ ...prior, decision_session: current.decision_session }]}
    />,
  );
  expect(screen.getByText(/Starting allocation/)).toBeInTheDocument();
  rerender(
    <WeeklyChanges
      plan={{
        ...prior,
        decision_session: current.decision_session,
        factor_coverage: { hold: true } as unknown as Plan["factor_coverage"],
      }}
      plans={[prior]}
    />,
  );
  expect(screen.getByText(/Monthly targets kept/)).toBeInTheDocument();
  rerender(
    <WeeklyChanges
      plan={{ ...current, recovery_of: prior.id }}
      plans={[prior]}
    />,
  );
  expect(screen.getByText(/Remaining trades use/)).toBeVisible();
});
it("uses actual cash, includes missing targets, aggregates sectors and flags an unknown holding", () => {
  const result = exposure(snap, [current, prior], "same")!;
  expect(result.cash.current).toBe(0.02);
  expect(result.stocks.find((s) => s.name === "OLD")?.current).toBe(0);
  expect(result.sectors.find((s) => s.name === "Tech")?.current).toBeCloseTo(
    0.12,
  );
  expect(result.flags.map((r) => r.name).sort()).toEqual([
    "ABC",
    "Cash",
    "OTHER",
    "Unknown",
  ]);
  render(
    <PortfolioDrift snapshot={snap} plans={[current, prior]} hash="same" />,
  );
  expect(screen.getByText(/Sector coverage incomplete/)).toBeInTheDocument();
  expect(screen.getByText("Below floor")).toBeInTheDocument();
});
it("uses inclusive limits and rejects stale identities, other settings and broken values", () => {
  const account = { ...snap, positions: [position("ABC", 60)], cash: "940" };
  expect(exposure(account, [prior], "same")?.flags).toHaveLength(0);
  for (const s of [
    { ...account, equity: "0" },
    { ...account, account_key: "another" },
    {
      ...account,
      positions: [{ ...account.positions[0], asset_id: "different" }],
    },
    { ...account, cash: "bad" },
  ])
    expect(exposure(s, [prior], "same")).toBeUndefined();
  expect(exposure(account, [prior], "another")).toBeUndefined();
  expect(exposure(account, [current], "same")).toBeUndefined();
});
afterEach(() => vi.unstubAllGlobals());
it("checks split evidence separately and isolates failed comparisons by review", async () => {
  const fetch = vi
    .fn()
    .mockResolvedValueOnce({
      ok: true,
      json: async () => [
        {
          symbol: "ABC",
          date: "2026-12-17",
          status: "difference",
          before: "100",
          factor: "2",
          after: "0",
          expected: "200",
          actual: "190",
        },
      ],
    })
    .mockRejectedValueOnce(Error("offline"));
  vi.stubGlobal("fetch", fetch);
  const client = new QueryClient();
  const view = (ref: string) => (
    <QueryClientProvider client={client}>
      <SplitAdvice env="live" account="acct" reference={ref} />
    </QueryClientProvider>
  );
  const { rerender } = render(view("initial"));
  expect(
    await screen.findByText(/Expected 200 shares · Alpaca 190/),
  ).toBeVisible();
  rerender(view("new"));
  expect(await screen.findByText(/Comparison unavailable/)).toBeVisible();
  expect(screen.queryByText(/Expected 200/)).toBeNull();
  expect(fetch.mock.calls.map((a) => a[0])).toEqual([
    "/api/live/adjustments/split-advice?reference=initial",
    "/api/live/adjustments/split-advice?reference=new",
  ]);
});

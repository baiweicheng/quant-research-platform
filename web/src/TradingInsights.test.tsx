import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";
import {
  LiveRehearsal,
  ModelComparison,
  RelativeRisk,
} from "./TradingInsights";
import type { Run } from "./types";

vi.mock("./Chart", () => ({ default: () => <div>Comparison chart</div> }));
afterEach(() => vi.unstubAllGlobals());

const curve = [100, 90, 100, 95].map((equity, index) => ({
  session: "2026-12-1" + (4 + index),
  equity: String(equity),
  benchmark: "100",
  cash: "0",
  receivable: "0",
  model: "1",
}));
const view = {
  start: curve[0].session,
  end: curve[3].session,
  start_index: 0,
  limited: false,
  metrics: { return: -0.05, benchmark_return: 0, relative_drawdown: -0.1 },
} as Run["windows"]["All"];
it("counts sessions since the most recent equal peak, using signed declines and complete periods only", () => {
  const { rerender } = render(<RelativeRisk curve={curve} window={view} />);
  expect(screen.getByText("-5.00%")).toBeVisible();
  expect(screen.getByText("-10.00%")).toBeVisible();
  expect(screen.getByText("1 session")).toBeVisible();
  rerender(<RelativeRisk curve={curve.slice(0, 3)} window={view} />);
  expect(screen.getByText("0 sessions")).toBeVisible();
  rerender(
    <RelativeRisk
      curve={curve}
      window={{ ...view, missing_sessions: ["2026-12-15"] }}
    />,
  );
  expect(screen.queryByText("-10.00%")).toBeNull();
  expect(screen.getByText(/matching daily closes/)).toBeVisible();
});
it("runs dry checks only on request and clears results on a failed retry", async () => {
  const fetch = vi
    .fn()
    .mockResolvedValueOnce({
      ok: true,
      json: async () => ({
        checked_at: new Date().toISOString(),
        buying_power: "5000",
        checks: [
          { label: "Funding", detail: "Insufficient cash.", passed: false },
        ],
      }),
    })
    .mockResolvedValueOnce({
      ok: false,
      status: 422,
      json: async () => ({ detail: "Refresh the plan." }),
    });
  vi.stubGlobal("fetch", fetch);
  const user = userEvent.setup();
  render(
    <QueryClientProvider client={new QueryClient()}>
      <LiveRehearsal id="example" disabled={false} />
    </QueryClientProvider>,
  );
  expect(fetch).not.toHaveBeenCalled();
  await user.click(screen.getByText("Check plan"));
  expect(await screen.findByText("Insufficient cash.")).toBeVisible();
  await user.click(screen.getByText("Check again"));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Refresh the plan.",
  );
  expect(screen.queryByText("Insufficient cash.")).toBeNull();
  expect(fetch.mock.calls.map((c) => c[0])).toEqual(
    Array(2).fill("/api/live/plans/example/rehearse"),
  );
});
it("keeps account vs model and model vs benchmark separate and shows Paper dividend sensitivity", async () => {
  const fetch = vi.fn().mockResolvedValue({
    ok: true,
    json: async () => ({
      name: "Sample",
      account_key: "test",
      version: "1",
      reviews: ["2026-12-14"],
      missing: ["2026-12-07"],
      unsubmitted: ["2026-12-14"],
      curve,
      windows: {
        All: { ...view, model_return: 0.04, without_dividends_return: 0.03 },
      },
    }),
  });
  vi.stubGlobal("fetch", fetch);
  const user = userEvent.setup();
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ModelComparison
        revision="1"
        accountKey="test"
        env="paper"
        eligible
        period="All"
        accountStart={view.start}
      />
    </QueryClientProvider>,
  );
  expect(fetch).not.toHaveBeenCalled();
  await user.click(screen.getByText("Compare returns"));
  expect(await screen.findByText("-9.00 pp")).toBeVisible();
  expect(screen.getByText("+4.00 pp")).toBeVisible();
  expect(
    within(screen.getByText(/Without dividends/)).getByText("-8.00 pp"),
  ).toBeVisible();
  expect(screen.getByText(/No weekly targets/)).toBeVisible();
  expect(fetch.mock.calls[0][0]).toBe("/api/paper/performance/model");
});

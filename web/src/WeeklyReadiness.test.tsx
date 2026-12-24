import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { WeeklyReadiness } from "./Paper";

it("distinguishes missing checks from a dated review and a known cutoff", () => {
  const status = {
    opens: "2026-11-27T18:15:00Z",
    deadline: "2026-11-30T14:30:00Z",
    action: "Review",
    latest: "2026-11-27",
    exact: false,
    stale: true,
    checked: null,
    broker: null,
    unresolved: null,
  };
  const { rerender } = render(<WeeklyReadiness status={status} />);
  expect(screen.getByText("Next open")).toBeVisible();
  expect(screen.getByText(/Last input checks · Unknown/)).toBeVisible();
  expect(screen.queryByText(/0 open/)).toBeNull();
  rerender(
    <WeeklyReadiness
      status={{
        ...status,
        exact: true,
        checked: status.opens,
        broker: 1,
        unresolved: 2,
        inputs: {
          market: "2026-11-20",
          roster: null,
          needs_filings: false,
          filings: null,
        },
      }}
    />,
  );
  expect(screen.getByText("Stage before")).toBeVisible();
  expect(screen.getByText(/Last input checks .*prior/)).toBeVisible();
  expect(screen.getByText(/1 open · 2 pending locally/)).toBeVisible();
  expect(screen.getByText(/ET · stale/)).toBeVisible();
  expect(screen.getByText("Not required")).toBeInTheDocument();
  expect(screen.queryByRole("button")).toBeNull();
});

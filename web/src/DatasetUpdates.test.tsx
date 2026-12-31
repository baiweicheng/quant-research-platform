import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import DatasetUpdates from "./DatasetUpdates";
import { needsAnnualRefresh } from "./snapshots";
import type { Dataset, Strategy } from "./types";

const price = {
  id: "prices",
  name: "S&P 500",
  kind: "imported",
  start: "2016-01-04",
  end: "2026-11-03",
  symbols: ["ABC"],
  row_count: 100,
  symbol_count: 1,
  source: "Alpaca",
  digest: "digest",
  warnings: [],
  created_at: "2026-11-04T10:00:00Z",
  metadata: { provider: "alpaca", membership: { kind: "historical" } },
} as Dataset;
const sec = {
  ...price,
  id: "sec",
  name: "S&P 500 + SEC",
  metadata: {
    ...price.metadata,
    price_dataset_id: "prices",
    fundamentals: {
      record_count: 1,
      coverage: [],
      availability: "Fixture",
      retrieved_at: "2026-11-04T10:00:00Z",
    },
  },
} as Dataset;
function setup(
  datasets = [sec, price],
  fail = false,
  strategies: Strategy[] = [],
) {
  const fetcher = vi.fn(async () => ({
    ok: !fail,
    status: fail ? 400 : 202,
    json: async () =>
      fail
        ? { detail: "Provider unavailable; existing snapshots preserved." }
        : { id: "job" },
  }));
  vi.stubGlobal("fetch", fetcher);
  render(
    <QueryClientProvider
      client={
        new QueryClient({ defaultOptions: { queries: { retry: false } } })
      }
    >
      <MemoryRouter>
        <DatasetUpdates datasets={datasets} strategies={strategies} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return fetcher;
}
afterEach(() => vi.unstubAllGlobals());

it("updates the selected SEC vintage and explains sharing and older history", async () => {
  const fetcher = setup();
  expect(screen.getByLabelText("Dataset to update")).toHaveValue("sec");
  expect(screen.getByText(/Market data \+ SEC filings/)).toBeVisible();
  await userEvent.click(screen.getByText("More refresh options"));
  expect(screen.getByText(/reuses unchanged inputs/)).toBeVisible();
  expect(screen.getByText(/records reviewed corrections/)).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "Update dataset" }));
  await waitFor(() =>
    expect(fetcher).toHaveBeenCalledWith(
      "/api/datasets/sec/update",
      expect.anything(),
    ),
  );
});

it("preserves selection and displays a provider failure", async () => {
  const fetcher = setup([sec, price], true);
  expect(screen.getAllByRole("option")).toHaveLength(1);
  await userEvent.click(screen.getByRole("button", { name: "Update dataset" }));
  await screen.findByText(
    "Provider unavailable; existing snapshots preserved.",
  );
  expect(screen.getByLabelText("Dataset to update")).toHaveValue("sec");
  expect(fetcher).toHaveBeenCalledTimes(1);
});

it("offers only the same latest Research and Paper captures shown in Data", async () => {
  const latestResearch = { ...sec, end: "2026-12-04" };
  const paper = {
    ...sec,
    id: "paper",
    name: "Paper universe",
    end: "2026-12-04",
    metadata: {
      provider: "alpaca",
      bundle_role: "complete",
      membership: { kind: "current" },
      series_id: "paper-latest",
    },
  } as Dataset;
  const fetcher = setup([
    {
      ...sec,
      id: "backfill",
      name: "New S&P members — approval pending + SEC",
    },
    {
      ...paper,
      id: "old-paper",
      end: "2026-11-27",
      metadata: { ...paper.metadata, series_id: "paper-old" },
    },
    {
      ...price,
      id: "unfinished",
      end: "2026-12-05",
      metadata: { ...price.metadata, bundle_role: "prices" },
    },
    { ...sec, id: "old-research", end: "2026-11-27" },
    price,
    paper,
    latestResearch,
  ]);
  const select = screen.getByLabelText("Dataset to update");
  expect(select).toHaveValue("sec");
  expect(
    Array.from((select as HTMLSelectElement).options, (option) => option.value),
  ).toEqual(["sec", "paper"]);
  await userEvent.selectOptions(select, "paper");
  await userEvent.click(screen.getByRole("button", { name: "Update dataset" }));
  await waitFor(() =>
    expect(fetcher).toHaveBeenCalledWith(
      "/api/datasets/paper/update",
      expect.anything(),
    ),
  );
});

it("does not offer downloaded updates for practice or CSV snapshots", () => {
  setup([
    { ...price, metadata: {} },
    { ...price, id: "practice", kind: "synthetic", metadata: {} },
  ]);
  expect(
    screen.queryByRole("button", { name: "Update dataset" }),
  ).not.toBeInTheDocument();
});

it("offers sector-only repair and explains automatic acquisition", async () => {
  const fetcher = setup();
  await userEvent.click(screen.getByText("More refresh options"));
  expect(
    screen.getByText(/included in every download and update/),
  ).toBeVisible();
  await userEvent.click(
    screen.getByRole("button", { name: "Refresh sectors" }),
  );
  await waitFor(() =>
    expect(fetcher).toHaveBeenCalledWith(
      "/api/datasets/sec/sectors",
      expect.anything(),
    ),
  );
});

it("refreshes filed share units against saved prices without a market download", async () => {
  const fetcher = setup();
  await userEvent.click(screen.getByText("More refresh options"));
  await userEvent.click(
    screen.getByRole("button", { name: "Refresh SEC financial data" }),
  );
  await waitFor(() =>
    expect(fetcher).toHaveBeenCalledWith(
      "/api/fundamentals/sec",
      expect.anything(),
    ),
  );
  expect(fetcher).toHaveBeenCalledTimes(1);
});

it("hides standalone dated sectors when no visible strategy requires them", async () => {
  const fetcher = setup([sec, price], false, [
    {
      id: "recent_insider_investment",
      name: "Recent Insider Investment",
      version: "1.0.0",
      category: "Fundamental",
      description: "Fixture",
      inputs: "Fixture",
      risk: "Fixture",
      implemented: true,
      requires_dated_sectors: true,
      requires_insider_research: true,
    },
  ]);
  await userEvent.click(screen.getByText("More refresh options"));
  expect(
    screen.queryByRole("button", { name: "Add dated sectors" }),
  ).not.toBeInTheDocument();
  expect(screen.queryByText(/Sector Peer Catch-up/)).not.toBeInTheDocument();
  await userEvent.click(
    screen.getByRole("button", { name: "Add insider research inputs" }),
  );
  await waitFor(() =>
    expect(fetcher).toHaveBeenCalledWith(
      "/api/datasets/sec/insider-research",
      expect.anything(),
    ),
  );
});

it("adds dated sectors to the selected Research snapshot when a visible strategy needs them", async () => {
  const fetcher = setup([sec, price], false, [
    {
      id: "sector_peer_catchup",
      name: "Sector Peer Catch-up",
      version: "1.0.0",
      category: "Technical",
      description: "Fixture",
      inputs: "Fixture",
      risk: "Fixture",
      implemented: true,
      requires_dated_sectors: true,
    },
  ]);
  await userEvent.click(screen.getByText("More refresh options"));
  expect(screen.getByText(/historical sector and issuer labels/)).toBeVisible();
  await userEvent.click(
    screen.getByRole("button", { name: "Add dated sectors" }),
  );
  await waitFor(() =>
    expect(fetcher).toHaveBeenCalledWith(
      "/api/datasets/sec/dated-sectors",
      expect.anything(),
    ),
  );
});

it("offers refresh for installed inputs and describes each action with its coverage", async () => {
  const fetcher = setup([
    {
      ...sec,
      metadata: {
        ...sec.metadata,
        dated_sector_history: { through: sec.end, revision_count: 1 },
        annual_signal_history: {
          through: sec.end,
          record_count: 1,
          coverage: {},
        },
        insider_research: {
          through: "2026-11-02",
          form4_count: 1,
          share_count: 1,
        },
      },
    },
  ]);
  await userEvent.click(screen.getByText("More refresh options"));
  expect(
    screen.getByRole("button", { name: "Refresh dated sectors" }),
  ).toHaveAccessibleDescription(`Dated sectors through ${sec.end}.`);
  expect(
    screen.getByRole("button", { name: "Refresh annual filing signals" }),
  ).toBeEnabled();
  const insider = screen.getByRole("button", {
    name: "Refresh insider research inputs",
  });
  expect(insider).toHaveAccessibleDescription(
    "Insider research inputs through 2026-11-02.",
  );
  await userEvent.click(insider);
  await waitFor(() =>
    expect(fetcher).toHaveBeenCalledWith(
      "/api/datasets/sec/insider-research",
      expect.anything(),
    ),
  );
});

it("recognizes legacy snapshots even when their old filing dates are current", () => {
  const snapshot = (version: string) => ({
    ...sec,
    metadata: {
      ...sec.metadata,
      annual_signal_history: {
        version,
        through: sec.end,
        record_count: 1,
        coverage: {},
      },
    },
  });
  expect(
    needsAnnualRefresh(snapshot("original-annual-signal-facts-v1"), sec.end),
  ).toBe(true);
  expect(
    needsAnnualRefresh(snapshot("original-annual-signal-facts-v2"), sec.end),
  ).toBe(true);
  expect(
    needsAnnualRefresh(
      snapshot("original-annual-signal-facts-v2"),
      "2026-11-04",
    ),
  ).toBe(true);
  expect(needsAnnualRefresh(undefined, "2023-12-29")).toBe(true);
  expect(
    needsAnnualRefresh(
      snapshot("original-annual-signal-facts-v4"),
      "2023-12-29",
    ),
  ).toBe(true);
  expect(
    needsAnnualRefresh(
      snapshot("original-annual-signal-facts-v3"),
      "2023-12-29",
    ),
  ).toBe(true);
});

it("accepts a listing-aware Research filing snapshot only through its capture date", () => {
  const captured = {
    ...sec,
    metadata: {
      ...sec.metadata,
      annual_signal_history: {
        version: "original-annual-signal-facts-v5",
        through: sec.end,
        record_count: 1,
        coverage: {},
      },
    },
  };
  expect(needsAnnualRefresh(captured, sec.end)).toBe(false);
  expect(needsAnnualRefresh(captured, "2026-11-04")).toBe(true);
});

it("offers the original filing refresh on a historical snapshot ending in 2023", async () => {
  const fetcher = setup([{ ...sec, end: "2023-12-29" }], false, [
    {
      id: "drawdown_state_buffer",
      name: "Drawdown-State Buffer Widening",
      version: "1.1.0",
      category: "Technical + fundamental",
      description: "Fixture",
      inputs: "Fixture",
      risk: "Fixture",
      implemented: true,
      requires_filing_signals: true,
    },
  ]);
  await userEvent.click(screen.getByText("More refresh options"));
  await userEvent.click(
    screen.getByRole("button", { name: "Add annual filing signals" }),
  );
  await waitFor(() =>
    expect(fetcher).toHaveBeenCalledWith(
      "/api/datasets/sec/annual-filing-signals",
      expect.anything(),
    ),
  );
});

it("offers patient-holder 13F inputs after 2023 and calls its refresh endpoint", async () => {
  const fetcher = setup([sec, price], false, [
    {
      id: "patient_holders_index",
      name: "Patient Institutional Holders Enhanced Index",
      version: "1.0.0",
      category: "Technical + fundamental",
      description: "Fixture",
      inputs: "Fixture",
      risk: "Fixture",
      implemented: true,
      requires_dated_sectors: true,
      requires_patient_holders: true,
    },
  ]);
  await userEvent.click(screen.getByText("More refresh options"));
  await userEvent.click(
    screen.getByRole("button", { name: "Add patient-holder 13F inputs" }),
  );
  await waitFor(() =>
    expect(fetcher).toHaveBeenCalledWith(
      "/api/datasets/sec/patient-holders",
      expect.anything(),
    ),
  );
});

it("offers macro and factor inputs after 2023 and calls its refresh endpoint", async () => {
  const fetcher = setup([sec, price], false, [
    {
      id: "extra_trees_volume_spike_index",
      name: "Extra-Trees Volume Spike Enhanced Index",
      version: "1.0.0",
      category: "Technical + macro",
      description: "Fixture",
      inputs: "Fixture",
      risk: "Fixture",
      implemented: true,
      requires_dated_sectors: true,
      requires_macro_factors: true,
    },
  ]);
  await userEvent.click(screen.getByText("More refresh options"));
  await userEvent.click(
    screen.getByRole("button", { name: "Add macro and factor inputs" }),
  );
  await waitFor(() =>
    expect(fetcher).toHaveBeenCalledWith(
      "/api/datasets/sec/macro-factors",
      expect.anything(),
    ),
  );
});

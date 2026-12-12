import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { RefreshCw } from "lucide-react";
import { api } from "./api";
import { savedSnapshotGroups, snapshotLabel } from "./snapshots";
import { Notice } from "./components";
import type { Dataset, Strategy } from "./types";

export default function DatasetUpdates({
  datasets,
  preparing = false,
  strategies = [],
}: {
  datasets: Dataset[];
  preparing?: boolean;
  strategies?: Strategy[];
}) {
  const needsFilingSignals = strategies.some(
    (s) => s.implemented && s.requires_filing_signals,
  );
  const needsDatedSectors = strategies.some(
    (s) =>
      s.implemented && s.requires_dated_sectors && !s.requires_insider_research,
  );
  const needsInsiderResearch =
    !strategies.length ||
    strategies.some((s) => s.implemented && s.requires_insider_research);
  const { research, paper } = savedSnapshotGroups(datasets);
  const available = [research, paper].filter(
    (d): d is Dataset => d?.metadata?.provider === "alpaca",
  );
  const [selected, setSelected] = useState("");
  const id = available.some((dataset) => dataset.id === selected)
    ? selected
    : available[0]?.id || "";
  const chosen = available.find((d) => d.id === id);
  const client = useQueryClient();
  const navigate = useNavigate();
  const task = useMutation({
    mutationFn: () => api(`/datasets/${id}/update`, {}),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["state"] });
      navigate("/activity");
    },
  });
  const sectors = useMutation({
    mutationFn: () => api(`/datasets/${id}/sectors`, {}),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["state"] });
      navigate("/activity");
    },
  });
  const datedSectors = useMutation({
    mutationFn: () => api(`/datasets/${id}/dated-sectors`, {}),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["state"] });
      navigate("/activity");
    },
  });
  const annualSignals = useMutation({
    mutationFn: () => api(`/datasets/${id}/annual-filing-signals`, {}),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["state"] });
      navigate("/activity");
    },
  });
  const insider = useMutation({
    mutationFn: () => api(`/datasets/${id}/insider-research`, {}),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["state"] });
      navigate("/activity");
    },
  });
  const filings = useMutation({
    mutationFn: () => api(`/fundamentals/${id}`, {}),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["state"] });
      navigate("/activity");
    },
  });
  if (!available.length) return null;
  return (
    <section className="card market-data">
      <div className="card-header">
        <div>
          <h2>Update a saved dataset</h2>
          <p>
            Refresh prices, corporate actions, membership, sectors and SEC
            filings.
          </p>
        </div>
      </div>
      <div className="card-body">
        <form
          className="form"
          onSubmit={(event) => {
            event.preventDefault();
            task.mutate();
          }}
        >
          <div className="snapshot-update-controls">
            <label>
              Dataset to update
              <select
                value={id}
                onChange={(event) => {
                  setSelected(event.target.value);
                  task.reset();
                  sectors.reset();
                  datedSectors.reset();
                  annualSignals.reset();
                  insider.reset();
                }}
              >
                {available.map((dataset) => (
                  <option key={dataset.id} value={dataset.id}>
                    {snapshotLabel(dataset)}
                  </option>
                ))}
              </select>
            </label>
            <div className="form-action">
              <button
                className="button"
                disabled={preparing || !id || task.isPending}
              >
                <RefreshCw size={16} />
                {preparing
                  ? "Preparing data…"
                  : task.isPending
                    ? "Queueing update…"
                    : "Update dataset"}
              </button>
            </div>
          </div>
        </form>
        {chosen && (
          <p className="field-hint">
            Currently through {chosen.end} ·{" "}
            {preparing
              ? "Checks are in progress and complete automatically"
              : chosen.metadata?.fundamentals
                ? "Market data + SEC filings"
                : "Legacy snapshot · SEC filings will be added"}
          </p>
        )}
        {task.error && <Notice error>{task.error.message}</Notice>}
        <details className="details">
          <summary>More refresh options</summary>
          <p>
            Normal updates backfill new members and check share-class data. A
            new snapshot reuses unchanged inputs and records reviewed
            corrections. A full download revalidates older prices.
          </p>
          <p>
            Use these only to retry a stage or refresh one input separately.
          </p>
          <div className="form-action">
            <button
              type="button"
              className="button secondary"
              disabled={preparing || !id || sectors.isPending || task.isPending}
              onClick={() => sectors.mutate()}
            >
              {sectors.isPending ? "Queueing sectors…" : "Refresh sectors"}
            </button>
          </div>
          <p className="field-hint">
            Sector information is included in every download and update. Refresh
            sectors alone reuses saved prices and filings in a new snapshot.
            Current or last-known labels are used where complete historical
            classifications are unavailable.
          </p>
          {sectors.error && <Notice error>{sectors.error.message}</Notice>}
          {chosen &&
            chosen.id === research?.id &&
            chosen.end > "2023-12-29" && (
              <>
                {needsDatedSectors && (
                  <>
                    <div className="form-action">
                      <button
                        type="button"
                        className="button secondary"
                        disabled={
                          preparing ||
                          datedSectors.isPending ||
                          insider.isPending ||
                          (chosen.metadata?.dated_sector_history?.through ??
                            "") >= chosen.end
                        }
                        onClick={() => datedSectors.mutate()}
                      >
                        {datedSectors.isPending
                          ? "Queueing dated sectors…"
                          : "Add dated sectors"}
                      </button>
                    </div>
                    <p className="field-hint">
                      {chosen.metadata?.dated_sector_history?.through
                        ? `Dated sectors through ${chosen.metadata.dated_sector_history.through}.`
                        : "Use dated sectors for strategies that need historical sector and issuer labels after 2023."}
                    </p>
                    {datedSectors.error && (
                      <Notice error>{datedSectors.error.message}</Notice>
                    )}
                  </>
                )}
                {needsFilingSignals && (
                  <>
                    <div className="form-action">
                      <button
                        type="button"
                        className="button secondary"
                        disabled={
                          preparing ||
                          annualSignals.isPending ||
                          datedSectors.isPending
                        }
                        onClick={() => annualSignals.mutate()}
                      >
                        {annualSignals.isPending
                          ? "Queueing filing signals…"
                          : "Prepare annual filing signals"}
                      </button>
                    </div>
                    <p className="field-hint">
                      {chosen.metadata?.annual_signal_history?.through
                        ? `Annual filing signals prepared through ${chosen.metadata.annual_signal_history.through}. See Snapshot details for coverage.`
                        : "Prepare original SEC filing signals and dated sectors in one Research snapshot. The preparation reports signal coverage without running a backtest."}
                    </p>
                    {annualSignals.error && (
                      <Notice error>{annualSignals.error.message}</Notice>
                    )}
                  </>
                )}
                {needsInsiderResearch && (
                  <>
                    <div className="form-action">
                      <button
                        type="button"
                        className="button secondary"
                        disabled={
                          preparing ||
                          insider.isPending ||
                          datedSectors.isPending ||
                          (chosen.metadata?.insider_research?.through ?? "") >=
                            chosen.end
                        }
                        onClick={() => insider.mutate()}
                      >
                        {insider.isPending
                          ? "Queueing insider inputs…"
                          : "Add insider research inputs"}
                      </button>
                    </div>
                    <p className="field-hint">
                      {chosen.metadata?.insider_research?.through
                        ? `Insider research inputs through ${chosen.metadata.insider_research.through}.`
                        : "Prepare Form 4 disclosures, annual shares and dated sectors for Recent Insider Investment. This creates a new Research snapshot."}
                    </p>
                    {insider.error && (
                      <Notice error>{insider.error.message}</Notice>
                    )}
                  </>
                )}
              </>
            )}
          <div className="form-action">
            <button
              className="button secondary"
              disabled={preparing || filings.isPending || !id}
              onClick={() => filings.mutate()}
            >
              Refresh SEC financial data
            </button>
          </div>
          <p className="field-hint">
            Force a fresh capture of SEC annual financial data using saved
            prices. Normal updates check for new annual filings and reuse
            unchanged histories. Lightweight EPS checks run automatically;
            complete historical reports are not required. Earlier snapshots and
            results stay available.
          </p>
          {filings.error && <Notice error>{filings.error.message}</Notice>}
        </details>
      </div>
    </section>
  );
}

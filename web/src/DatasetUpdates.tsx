import { useId, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { RefreshCw } from "lucide-react";
import { api } from "./api";
import {
  needsAnnualRefresh,
  savedSnapshotGroups,
  snapshotFamily,
  snapshotLabel,
} from "./snapshots";
import { Notice } from "./components";
import type { Dataset, Strategy } from "./types";

type RefreshOption = {
  action: string;
  label: string;
  hint: string;
};

function inputOption(
  action: string,
  name: string,
  through: string | undefined,
  hint: string,
): RefreshOption {
  return {
    action,
    label: `${through ? "Refresh" : "Add"} ${name}`,
    hint: through
      ? `${name[0].toUpperCase()}${name.slice(1)} through ${through}.`
      : hint,
  };
}

export default function DatasetUpdates({
  datasets,
  preparing = false,
  strategies = [],
}: {
  datasets: Dataset[];
  preparing?: boolean;
  strategies?: Strategy[];
}) {
  const { research, paper } = savedSnapshotGroups(datasets);
  const available = [research, paper].filter(
    (d): d is Dataset => d?.metadata?.provider === "alpaca",
  );
  const [selected, setSelected] = useState("");
  const chosen =
    available.find((dataset) => dataset.id === selected) ?? available[0];
  const metadata = chosen?.metadata;
  const hintId = useId();
  const client = useQueryClient();
  const navigate = useNavigate();
  const request = useMutation({
    mutationFn: ({ id, action }: { id: string; action: string }) => {
      const path =
        action === "fundamentals"
          ? `/fundamentals/${id}`
          : `/datasets/${id}/${action}`;
      return api(path, {});
    },
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["state"] });
      navigate("/activity");
    },
  });
  if (!chosen) return null;

  const membership = metadata?.membership as
    { kind?: string; historical?: unknown } | undefined;
  const supportsResearchInputs =
    chosen.id === research?.id &&
    (membership?.kind === "historical" ||
      (membership?.kind === "combined" && Boolean(membership.historical)));
  const recipes = strategies.filter((strategy) => strategy.implemented);
  const savedFamily = snapshotFamily(chosen);
  const hadInput = (key: string) =>
    datasets.some(
      (d) => d.metadata?.[key] && snapshotFamily(d) === savedFamily,
    );
  const options: RefreshOption[] = [
    {
      action: "sectors",
      label: "Refresh sectors",
      hint: "Sector labels are included in every download and update. This checks current and last-known labels using saved prices and filings.",
    },
  ];
  if (supportsResearchInputs) {
    const afterArchive = chosen.end > "2023-12-29";
    if (
      afterArchive &&
      (hadInput("dated_sector_history") ||
        recipes.some(
          (s) => s.requires_dated_sectors && !s.requires_insider_research,
        ))
    ) {
      options.push(
        inputOption(
          "dated-sectors",
          "dated sectors",
          metadata?.dated_sector_history?.through,
          "Add historical sector and issuer labels after 2023.",
        ),
      );
    }
    if (
      hadInput("annual_signal_history") ||
      recipes.some((s) => s.requires_filing_signals)
    ) {
      const annual = inputOption(
        "annual-filing-signals",
        "annual filing signals",
        metadata?.annual_signal_history?.through,
        "Add earnings, diluted EPS and comparable share counts from original SEC filings.",
      );
      if (
        metadata?.annual_signal_history &&
        needsAnnualRefresh(chosen, chosen.end)
      ) {
        annual.hint =
          "Refresh annual filings for the selected dates with diluted EPS and comparable share counts.";
      }
      options.push(annual);
    }
    if (
      afterArchive &&
      (hadInput("insider_research") ||
        recipes.some((s) => s.requires_insider_research))
    ) {
      options.push(
        inputOption(
          "insider-research",
          "insider research inputs",
          metadata?.insider_research?.through,
          "Add Form 4 disclosures and annual share counts for Recent Insider Investment.",
        ),
      );
    }
    if (
      afterArchive &&
      (hadInput("patient_holders") ||
        recipes.some((s) => s.requires_patient_holders))
    ) {
      options.push(
        inputOption(
          "patient-holders",
          "patient-holder 13F inputs",
          metadata?.patient_holders?.through,
          "Add SEC Form 13F churn scores and CUSIP bridge for Patient Institutional Holders Enhanced Index.",
        ),
      );
    }
    if (
      afterArchive &&
      (hadInput("macro_factors") ||
        recipes.some((s) => s.requires_macro_factors))
    ) {
      options.push(
        inputOption(
          "macro-factors",
          "macro and factor inputs",
          metadata?.macro_factors?.through,
          "Add free FRED daily macro series and Ken French FF5 daily returns for quarterly ML strategies.",
        ),
      );
    }
  }
  options.push({
    action: "fundamentals",
    label: metadata?.fundamentals
      ? "Refresh SEC financial data"
      : "Add SEC financial data",
    hint: metadata?.fundamentals
      ? "Force a fresh SEC capture using saved prices. Routine updates check for new filings and reuse unchanged histories."
      : "Download SEC annual financial data using the saved prices.",
  });

  const busy = preparing || request.isPending;
  return (
    <section className="card market-data">
      <div className="card-header">
        <div>
          <h2>Update a saved dataset</h2>
          <p>
            Refresh market data, SEC filings and the strategy inputs this
            dataset supports.
          </p>
        </div>
      </div>
      <div className="card-body">
        <form
          className="form"
          onSubmit={(event) => {
            event.preventDefault();
            if (!busy) request.mutate({ id: chosen.id, action: "update" });
          }}
        >
          <div className="snapshot-update-controls">
            <label>
              Dataset to update
              <select
                value={chosen.id}
                disabled={request.isPending}
                onChange={(event) => {
                  setSelected(event.target.value);
                  request.reset();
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
              <button className="button" disabled={busy}>
                <RefreshCw size={16} />
                {preparing
                  ? "Preparing data…"
                  : request.isPending && request.variables?.action === "update"
                    ? "Queueing update…"
                    : "Update dataset"}
              </button>
            </div>
          </div>
        </form>
        <p className="field-hint">
          Currently through {chosen.end} ·{" "}
          {metadata?.fundamentals
            ? "Market data + SEC filings"
            : "Legacy snapshot · SEC filings will be added"}
        </p>
        {request.variables?.action === "update" && request.error && (
          <Notice error>{request.error.message}</Notice>
        )}
        <details className="details dataset-refresh-options">
          <summary>More refresh options</summary>
          <p className="dataset-refresh-intro">
            Update dataset checks all applicable inputs and downloads missing
            inputs for newly available strategies. It reuses unchanged inputs,
            backfills new members and records reviewed corrections. Use the
            options below to retry or refresh one input.
          </p>
          <ul className="dataset-refresh-list">
            {options.map(({ action, label, hint }) => (
              <li key={action}>
                <button
                  type="button"
                  className="button secondary"
                  disabled={busy}
                  aria-describedby={`${hintId}-${action}`}
                  onClick={() => request.mutate({ id: chosen.id, action })}
                >
                  {request.isPending && request.variables?.action === action
                    ? "Queueing…"
                    : label}
                </button>
                <p className="field-hint" id={`${hintId}-${action}`}>
                  {hint}
                </p>
                {request.variables?.action === action && request.error && (
                  <Notice error>{request.error.message}</Notice>
                )}
              </li>
            ))}
          </ul>
        </details>
      </div>
    </section>
  );
}

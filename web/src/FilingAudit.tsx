import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, download } from "./api";
import { Notice } from "./components";

type Session = {
  date: string;
  covered: number;
  eligible: number;
  before_covered: number;
  before_eligible: number;
  revised: string[];
};
type Audit = {
  decisions: Record<string, Session[]>;
  share_pairs?: { accession: string; tag: string }[];
  listing_eps_recoveries?: { accession: string; symbol: string }[];
  corrections: {
    cik: string;
    accession: string;
    filed: string;
    skipped: string | null;
  }[];
};

export default function FilingAudit({
  id,
  strategies,
  corrections,
  skipped,
}: {
  id: string;
  strategies: { id: string; name: string }[];
  corrections: number;
  skipped: number;
}) {
  const [open, setOpen] = useState(false);
  const [selection, setSelection] = useState("");
  const [changedOnly, setChangedOnly] = useState(false);
  const selected = strategies.find((s) => s.id === selection) ?? strategies[0];
  const { data, error, isFetching } = useQuery({
    queryKey: ["filing-audit", id],
    queryFn: () => api<Audit>(`/datasets/${id}/annual-filing-audit`),
    enabled: open,
  });
  const recovered = data?.listing_eps_recoveries?.length;
  const rows = data?.decisions[selected?.id] ?? [];
  const affected = rows.filter(
    (row) =>
      row.revised.length ||
      row.covered !== row.before_covered ||
      row.eligible !== row.before_eligible,
  );
  return (
    <details
      className="details"
      onToggle={(e) => setOpen(e.currentTarget.open)}
    >
      <summary>Review filing corrections and decision dates</summary>
      {isFetching && <p>Loading saved coverage…</p>}
      {error && <Notice error>{error.message}</Notice>}
      {open && data && (
        <>
          <p>
            {corrections} corrected {corrections === 1 ? "filing" : "filings"} ·{" "}
            {skipped} skipped.{" "}
            {recovered !== undefined
              ? `${recovered} listing-specific diluted EPS ${recovered === 1 ? "value" : "values"} recovered from original filings. Before and after use identical market inputs.`
              : "Compare identical market inputs before and after replacing bundled filings."}{" "}
            Dates with revised inputs may have unchanged coverage.
          </p>
          {data.share_pairs && (
            <p>
              The export includes{" "}
              {data.share_pairs.length.toLocaleString("en-US")} annual
              share-count pairs with their filing dates, source and calculation
              method.
            </p>
          )}
          <label>
            Coverage strategy
            <select
              value={selected.id}
              onChange={(e) => setSelection(e.target.value)}
            >
              {strategies.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name}
                </option>
              ))}
            </select>
          </label>
          <label>
            <input
              type="checkbox"
              checked={changedOnly}
              onChange={(e) => setChangedOnly(e.target.checked)}
            />{" "}
            Show only affected dates ({affected.length} of {rows.length})
          </label>
          <div
            className="table-scroll"
            style={{ maxHeight: "20rem" }}
            role="region"
            aria-label="Dated filing coverage"
            tabIndex={0}
          >
            <table>
              <thead>
                <tr>
                  <th>Decision</th>
                  <th>Before</th>
                  <th>After</th>
                  <th>Revised accessions</th>
                </tr>
              </thead>
              <tbody>
                {(changedOnly ? affected : rows).map((r) => (
                  <tr key={r.date}>
                    <td>{r.date}</td>
                    <td>
                      {r.before_covered}/{r.before_eligible}
                    </td>
                    <td>
                      {r.covered}/{r.eligible}
                    </td>
                    <td style={{ whiteSpace: "normal", minWidth: "14rem" }}>
                      {r.revised.join(", ") || "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <button
            type="button"
            className="button small secondary"
            onClick={() => download(`filing-audit-${id}.json`, data)}
          >
            Export coverage and filing evidence
          </button>
        </>
      )}
    </details>
  );
}

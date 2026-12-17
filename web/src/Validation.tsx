import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { allocationPolicySummary, api, download, percent, points } from "./api";
import { Badge, Notice } from "./components";
import {
  needsAnnualRefresh,
  backtestSnapshotGroups,
  SnapshotOptions,
} from "./snapshots";
import { afterWarmup, ResearchCoverageChoice } from "./dialogs";
import { RunDetail } from "./Research";
import type { Metrics, Period, Run, State } from "./types";
import { DeleteResearchButton } from "./ResearchManager";

type Protocol = {
  id: string;
  name: string;
  hypothesis: string;
  dataset_name: string;
  strategy: {
    id: string;
    name: string;
    version: string;
    fixed_construction?: boolean;
  };
  start: string;
  development_end: string;
  folds?: { start: string; end: string }[];
  holdout_start: string;
  end: string;
  holdout_state: string;
  holdout_label: string;
  coverage_mode?: string;
  dividend_model?: string;
  cost_profile?: "standard" | "higher";
  prior_exposures: string[];
  fingerprint: string;
};
type Trial = {
  id: string;
  protocol_id: string;
  job_id: string;
  label: string;
  phase: string;
  state: string;
  start: string;
  end: string;
  metrics?: Metrics;
  trade_count?: number;
  entry?: Run["entry"];
  error?: string;
};
type Registry = {
  protocols: Protocol[];
  hidden_holdouts?: Pick<Protocol, "id" | "holdout_start" | "end">[];
  trials: Trial[];
  workspace_attempts: number;
};

function defaults(start: string, end: string) {
  const a = new Date(`${afterWarmup(start, end)}T12:00:00Z`);
  const b = new Date(`${end}T12:00:00Z`);
  b.setUTCDate(b.getUTCDate() - 180);
  return {
    start: a.toISOString().slice(0, 10),
    split: b.toISOString().slice(0, 10),
  };
}
export default function Validation({ state }: { state: State }) {
  const client = useQueryClient();
  const registry = useQuery({
    queryKey: ["protocols"],
    queryFn: () => api<Registry>("/research/protocols"),
    refetchInterval: 2500,
  });
  const snapshotOptions = backtestSnapshotGroups(state.datasets);
  const { latest, older } = snapshotOptions;
  const [requestedDataset, setDataset] = useState("");
  const datasetId = [...latest, ...older].some((d) => d.id === requestedDataset)
    ? requestedDataset
    : (latest[0]?.id ?? "");
  const ds = state.datasets.find((d) => d.id === datasetId);
  const validationStrategies = state.strategies.filter(
    (strategy) => strategy.validation_available !== false,
  );
  const [requestedStrategy, setRequestedStrategy] = useState("");
  const strategy =
    validationStrategies.find((s) => s.id === requestedStrategy) ??
    validationStrategies[0];
  const fixedInputs = strategy?.validation_inputs;
  const [selected, setSelected] = useState("");
  const [trialId, setTrial] = useState("");
  const [period, setPeriod] = useState<Period>("All");
  const [acknowledge, setAcknowledge] = useState(false);
  const protocol =
    registry.data?.protocols.find((p) => p.id === selected) ??
    registry.data?.protocols[0];
  const forwardStart = protocol?.folds?.[0]?.start;
  const forwardEnd = protocol?.folds?.at(-1)?.end;
  const archived =
    protocol && !state.strategies.some((s) => s.id === protocol.strategy.id);
  const trials =
    registry.data?.trials.filter((t) => t.protocol_id === protocol?.id) ?? [];
  const result = useQuery({
    queryKey: ["trial", trialId],
    queryFn: () => api<Run>(`/research/trials/${trialId}?view=true`),
    enabled: !!trialId && trials.some((t) => t.id === trialId),
  });
  const create = useMutation({
    mutationFn: (body: unknown) => api<Protocol>("/research/protocols", body),
    onSuccess: async (p) => {
      setSelected(p.id);
      await client.invalidateQueries({ queryKey: ["protocols"] });
    },
  });
  const evaluate = useMutation({
    mutationFn: (phase: string) =>
      api(`/research/protocols/${protocol?.id}/evaluate`, {
        phase,
        acknowledge,
      }),
    onSuccess: async () => {
      setAcknowledge(false);
      await Promise.all([
        client.invalidateQueries({ queryKey: ["protocols"] }),
        client.invalidateQueries({ queryKey: ["state"] }),
      ]);
    },
  });
  const retire = useMutation({
    mutationFn: (id: string) => api(`/research/protocols/${id}/retire`, {}),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["protocols"] });
    },
  });
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const values = Object.fromEntries(new FormData(e.currentTarget));
    create.mutate({ ...values, capital: "100000" });
  }
  return (
    <div className="validation-workspace">
      <section className="card">
        <div className="card-header">
          <div>
            <span className="eyebrow">RESEARCH VALIDATION</span>
            <h2>Separate discovery from confirmation.</h2>
            <p>
              Freeze one recipe, test chronological windows, then release a
              final period once.
            </p>
          </div>
          <Badge>
            {registry.data?.workspace_attempts ?? 0} workspace attempts
          </Badge>
        </div>
        <div className="card-body">
          <Notice>
            Fixed-list history remains exploratory. Validation cannot repair
            missing departed stocks or prove profitability. An already viewed
            period is labelled as explored. Tests outside this workspace are
            unknown.
          </Notice>
          <details className="details" open={!registry.data?.protocols.length}>
            <summary>Create a frozen research protocol</summary>
            <form className="form" onSubmit={submit} key={datasetId}>
              <label>
                Protocol name
                <input
                  name="name"
                  required
                  maxLength={100}
                  placeholder="Momentum robustness review"
                />
              </label>
              <label>
                Research hypothesis
                <textarea
                  name="hypothesis"
                  required
                  minLength={10}
                  maxLength={2000}
                  placeholder="Write what you expect and what would make you reject the idea before seeing the final test."
                />
              </label>
              <label>
                Dataset
                <select
                  name="dataset_id"
                  value={datasetId}
                  onChange={(e) => setDataset(e.target.value)}
                  required
                >
                  <option value="" disabled>
                    Choose saved data
                  </option>
                  <SnapshotOptions {...snapshotOptions} />
                </select>
              </label>
              <label>
                Strategy
                <select
                  name="strategy_id"
                  value={strategy?.id ?? ""}
                  onChange={(e) => setRequestedStrategy(e.target.value)}
                >
                  {validationStrategies.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.name} · v{s.version}
                    </option>
                  ))}
                </select>
              </label>
              {strategy?.requires_filing_signals &&
                ds &&
                needsAnnualRefresh(ds, ds.end) && (
                  <Notice>
                    Use Update dataset in Data to refresh annual filing signals,
                    then select the resulting Research snapshot for the dates
                    you plan to validate.
                  </Notice>
                )}
              {fixedInputs ? (
                <div>
                  {Object.entries(fixedInputs).map(([name, value]) => (
                    <input key={name} type="hidden" name={name} value={value} />
                  ))}
                  <p className="field-hint">
                    Frozen settings: Strict coverage, ex-date total-return
                    accounting, and Higher modeled costs.
                  </p>
                </div>
              ) : (
                <>
                  <ResearchCoverageChoice />
                  <label>
                    Dividend accounting
                    <select name="dividend_model" defaultValue="ex_date">
                      <option value="ex_date">
                        Total-return research · ex-date
                      </option>
                      <option value="pay_date">
                        Cash-flow simulation · payment dates
                      </option>
                    </select>
                  </label>
                </>
              )}
              <div className="form-row">
                <label>
                  Development start
                  <input
                    name="start"
                    type="date"
                    required
                    defaultValue={ds ? defaults(ds.start, ds.end).start : ""}
                  />
                </label>
                <label>
                  Final test starts
                  <input
                    name="holdout_start"
                    type="date"
                    required
                    defaultValue={ds ? defaults(ds.start, ds.end).split : ""}
                  />
                </label>
                <label>
                  Final test ends
                  <input
                    name="end"
                    type="date"
                    required
                    defaultValue={ds?.end}
                  />
                </label>
              </div>
              <p className="field-hint">
                At least 252 development sessions and 63 final-test sessions,
                plus earlier warm-up history.{" "}
                {allocationPolicySummary(state.allocation_policy)}
              </p>
              <button
                className="button"
                disabled={create.isPending || !ds || !strategy}
              >
                {create.isPending ? "Freezing…" : "Freeze protocol"}
              </button>
              {create.error && <Notice error>{create.error.message}</Notice>}
            </form>
          </details>
        </div>
      </section>
      {registry.error && <Notice error>{registry.error.message}</Notice>}
      {registry.data?.hidden_holdouts?.map((p) => (
        <Notice key={p.id}>
          A hidden strategy reserved the final-test dates from {p.holdout_start}{" "}
          through {p.end}.{" "}
          <button
            className="text-link"
            disabled={retire.isPending}
            onClick={() => retire.mutate(p.id)}
          >
            Retire protocol and lift its date reservation
          </button>
        </Notice>
      ))}
      {protocol && (
        <section className="card">
          <div className="card-header">
            <div>
              <h2>Your validation record</h2>
              <p>Review saved protocols and their trials.</p>
            </div>
            <button
              className="button small secondary"
              onClick={() =>
                download(`protocol-${protocol.id}.json`, { protocol, trials })
              }
            >
              Export protocol & registry
            </button>
          </div>
          <div className="card-body">
            <label className="review-select">
              Frozen protocol
              <select
                value={protocol.id}
                onChange={(e) => {
                  setSelected(e.target.value);
                  setTrial("");
                  setAcknowledge(false);
                  evaluate.reset();
                }}
              >
                {registry.data?.protocols.map((p) => (
                  <option value={p.id} key={p.id}>
                    {p.name}
                  </option>
                ))}
              </select>
            </label>
            <DeleteResearchButton
              kind="protocol"
              id={protocol.id}
              name={`${protocol.name} validation protocol`}
              onDeleted={() => {
                setSelected("");
                setTrial("");
              }}
            />
            <p>
              <strong>
                {protocol.strategy.name} v{protocol.strategy.version}
              </strong>{" "}
              · {protocol.dataset_name}
            </p>
            <p>{protocol.hypothesis}</p>
            <p>
              Development: {protocol.start} – {protocol.development_end}
              <br />
              {forwardStart && forwardEnd && (
                <>
                  Forward scoring: {forwardStart} – {forwardEnd}
                  <br />
                </>
              )}
              Final test: {protocol.holdout_start} – {protocol.end}
            </p>
            <Notice>
              {protocol.coverage_mode === "coverage_limited"
                ? "Coverage-limited exploratory research; data exclusions can bias every evaluation. "
                : "Strict coverage of in-period prices and actions for dated S&P 500 members. Supplemental and custom stocks are screened at each decision. "}
              {protocol.dividend_model === "ex_date"
                ? "Ex-date total-return accounting. "
                : "Payment-date cash-flow accounting. "}
              {protocol.cost_profile === "higher"
                ? "Higher modeled costs. "
                : "Standard modeled costs. "}
              {protocol.holdout_label}. {protocol.prior_exposures.length} prior
              overlapping attempts recorded. Final test:{" "}
              {protocol.holdout_state}.
            </Notice>
            {archived ? (
              <Notice>
                {protocol.strategy.name} is archived. Saved trials remain
                available for review.
              </Notice>
            ) : (
              <>
                <p>
                  Development includes the baseline, three nonoverlapping
                  forward windows and a higher trading-cost replay.
                  {protocol.strategy.fixed_construction
                    ? " The portfolio limits and weekly schedule stay fixed."
                    : " It also tests a 3% stock cap, 15 positions and an alternate rebalancing frequency."}{" "}
                  Each window starts with cash. Earlier observations supply
                  signal warm-up.
                </p>
                <div className="validation-actions">
                  <button
                    className="button secondary"
                    disabled={
                      evaluate.isPending || protocol.holdout_state !== "locked"
                    }
                    onClick={() => evaluate.mutate("development")}
                  >
                    Run development validation
                  </button>
                  {protocol.holdout_state === "locked" && (
                    <>
                      <label className="check-label">
                        <input
                          type="checkbox"
                          checked={acknowledge}
                          onChange={(e) => setAcknowledge(e.target.checked)}
                        />
                        I have finished development. Release consumes the final
                        test, including a failed attempt.
                      </label>
                      <button
                        className="button"
                        disabled={!acknowledge || evaluate.isPending}
                        onClick={() => evaluate.mutate("holdout")}
                      >
                        Release final test once
                      </button>
                    </>
                  )}
                </div>
              </>
            )}
            {evaluate.error && <Notice error>{evaluate.error.message}</Notice>}
            {evaluate.isSuccess && (
              <Notice>
                Evaluation queued. Progress is saved in Activity; trials appear
                below as they finish.
              </Notice>
            )}
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    <th>Trial</th>
                    <th>Dates</th>
                    <th>Status</th>
                    <th>Return</th>
                    <th>vs SPY</th>
                    <th>Drawdown</th>
                    <th>Fills</th>
                    <th>Review</th>
                  </tr>
                </thead>
                <tbody>
                  {trials.map((t) => (
                    <tr key={t.id}>
                      <td>
                        {t.label}
                        <small>{t.phase}</small>
                      </td>
                      <td>
                        {t.start} – {t.end}
                        {t.entry && (
                          <small>
                            First purchases · Strategy{" "}
                            {t.entry.strategy ?? "none"} · SPY{" "}
                            {t.entry.spy ?? "none"} ·{" "}
                            {t.entry.initial_cash_sessions} sessions in cash
                          </small>
                        )}
                      </td>
                      <td>
                        {t.state}
                        {t.error && <small>{t.error}</small>}
                      </td>
                      <td>{percent(t.metrics?.return, true)}</td>
                      <td>{points(t.metrics?.difference)}</td>
                      <td>{percent(t.metrics?.drawdown)}</td>
                      <td>{t.trade_count ?? "—"}</td>
                      <td>
                        {t.state === "complete" && (
                          <button
                            className="button small secondary"
                            onClick={() => {
                              setTrial(t.id);
                              setPeriod("All");
                            }}
                          >
                            Inspect trial
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="field-hint">
              Trial counts expose repeated searching; no statistical
              significance or multiple-testing correction is claimed. Failure to
              trade is not evidence of robustness. Final-test results never
              activate a strategy.
            </p>
            {protocol.holdout_state === "locked" && (
              <button
                className="text-link"
                disabled={retire.isPending}
                onClick={() => retire.mutate(protocol.id)}
              >
                Retire protocol and lift its date reservation
              </button>
            )}
            <p className="digest">
              Protocol fingerprint: {protocol.fingerprint}
            </p>
          </div>
        </section>
      )}
      {retire.error && <Notice error>{retire.error.message}</Notice>}
      {result.error && <Notice error>{result.error.message}</Notice>}
      {result.data && (
        <RunDetail run={result.data} period={period} setPeriod={setPeriod} />
      )}
    </div>
  );
}

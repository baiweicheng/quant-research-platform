import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { ArrowRight } from "lucide-react";
import { api, download, shortDate } from "./api";
import { Badge, MetricStrip, Notice, PeriodPicker } from "./components";
import { type Plan, useAccountData, useEnvironment } from "./Paper";
import { ModelComparison, RelativeRisk } from "./TradingInsights";
import { PlanExecution, performancePath } from "./TradingReports";
import type { Period } from "./types";

const Analytics = lazy(async () => ({
  default: (await import("./PerformanceAnalytics")).Analytics,
}));
const ComparisonView = lazy(async () => ({
  default: (await import("./PerformanceAnalytics")).ComparisonView,
}));
const Chart = lazy(() => import("./Chart"));

export type RangeProps = {
  period: Period;
  setPeriod: (period: Period) => void;
};

export function AccountSwitch() {
  const { env } = useEnvironment();
  const [params, update] = useSearchParams();
  return (
    <div className="account-switch" role="group" aria-label="Trading account">
      {(["live", "paper"] as const).map((value) => (
        <button
          key={value}
          type="button"
          aria-pressed={env === value}
          onClick={() => {
            if (value === env) return;
            const next = new URLSearchParams(params);
            next.set("account", value);
            next.delete("plan");
            update(next, { replace: true });
          }}
        >
          {value === "live" ? "Live" : "Paper"}
        </button>
      ))}
    </div>
  );
}

const views = [
  "Returns",
  "Calendar",
  "Risk",
  "Attribution",
  "Execution",
  "Compare",
];

export function PerformancePage({
  accountKey,
  liveKey,
  paperKey,
  ...range
}: RangeProps & { accountKey?: string; liveKey?: string; paperKey?: string }) {
  const { env, label } = useEnvironment();
  const [params, update] = useSearchParams();
  const view =
    views.find((v) => v.toLowerCase() === params.get("view"))?.toLowerCase() ??
    "returns";
  return (
    <>
      <div className="page-heading monitor-heading">
        <div>
          <span className="eyebrow">Account history</span>
          <h1>Performance</h1>
        </div>
        {view === "compare" ? (
          <Badge>Live + Paper · Read only</Badge>
        ) : (
          <AccountSwitch />
        )}
      </div>
      <div
        className="subnav monitor-nav"
        role="group"
        aria-label="Performance views"
      >
        {views.map((v) => (
          <button
            key={v}
            aria-pressed={view === v.toLowerCase()}
            onClick={() => update({ account: env, view: v.toLowerCase() })}
          >
            {v}
          </button>
        ))}
      </div>
      {view === "compare" ? (
        <Suspense fallback={<p>Loading comparison…</p>}>
          <ComparisonView liveKey={liveKey} paperKey={paperKey} {...range} />
        </Suspense>
      ) : accountKey ? (
        <AccountPerformance
          key={env + accountKey}
          accountKey={accountKey}
          view={view}
          {...range}
        />
      ) : (
        <section className="card card-body">
          <h2>No {env} snapshot yet</h2>
          <p>
            Connect or refresh the {env} account to start tracking performance.
          </p>
          <Link
            className="text-link"
            to={env === "live" ? "/live" : "/portfolio"}
          >
            Open {label} portfolio <ArrowRight size={15} />
          </Link>
        </section>
      )}
    </>
  );
}

function EvidenceExport({ accountKey }: { accountKey: string }) {
  const { env } = useEnvironment();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function save() {
    setBusy(true);
    setError("");
    try {
      const evidence = await api<{ account_key: string; environment: string }>(
        `/${env}/performance/evidence`,
      );
      if (evidence.account_key !== accountKey || evidence.environment !== env)
        throw Error("Account changed. Refresh before exporting.");
      download(`aperture-${env}-trading-evidence.json`, evidence);
    } catch (e) {
      setError(
        e instanceof Error ? e.message : "Unable to export trading evidence.",
      );
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <p>
        Trading evidence includes time-stamped positions and balances, order
        history, fills and split checks. Keep this account file private.
      </p>
      <button className="button small secondary" disabled={busy} onClick={save}>
        {busy ? "Exporting…" : "Export trading evidence"}
      </button>
      {error && <Notice error>{error}</Notice>}
    </>
  );
}

export function AccountPerformance({
  accountKey,
  summary = false,
  view = "returns",
  ...range
}: RangeProps & { accountKey: string; summary?: boolean; view?: string }) {
  const { label, env } = useEnvironment();
  const [params] = useSearchParams();
  const q = useAccountData();
  const data = q.data;
  if (q.isPending)
    return (
      <div className="card loading" role="status">
        Loading {label} history…
      </div>
    );
  if (!data)
    return (
      <Notice error>
        Couldn’t load {label} history.{" "}
        <button className="text-link" onClick={() => q.refetch()}>
          Retry
        </button>
      </Notice>
    );
  const perf = data.performance;
  if (
    data.snapshot?.account_key !== accountKey ||
    (perf?.account_key && perf.account_key !== accountKey)
  )
    return (
      <Notice error>
        Account changed. Waiting for matching {label} history.
      </Notice>
    );
  const plans = data.plans.filter((p) => p.account_key === accountKey);
  const revision = [
    env,
    accountKey,
    perf?.checked_at,
    perf?.end,
    perf?.spy_as_of,
    plans[0]?.id,
    plans[0]?.state,
    data.fill_check?.checked_at,
  ].join("/");
  const eligible = plans.some(
    (p) =>
      !p.recovery_of &&
      p.staged_orders &&
      p.decision_session >= (perf?.start ?? "") &&
      p.execute_session <= (perf?.end ?? ""),
  );
  const reports = plans.filter((p) => p.execution_report !== undefined);
  return (
    <>
      {q.isError && (
        <Notice error>
          Showing saved {label} history. The latest update failed.
        </Notice>
      )}
      {view !== "returns" && perf?.refresh_issue && (
        <Notice error>{perf.refresh_issue}</Notice>
      )}
      {view === "returns" && (
        <AccountReport
          key={accountKey}
          data={data}
          summary={summary}
          revision={revision}
          eligible={eligible}
          {...range}
        />
      )}
      {view === "execution" && params.has("plan") && (
        <ExecutionHistory plans={reports} />
      )}
      {!summary &&
        (perf?.available ? (
          <Suspense fallback={<p>Loading analytics…</p>}>
            <Analytics
              view={view}
              source={{
                accountKey,
                revision,
                eligible,
                checked: perf.checked_at,
              }}
              {...range}
            />
          </Suspense>
        ) : (
          view !== "returns" && (
            <Notice>
              Performance analytics require two funded closes. Refresh the {env}{" "}
              account after trading.
            </Notice>
          )
        ))}
      {view === "execution" && !params.has("plan") && (
        <ExecutionHistory plans={reports} />
      )}
    </>
  );
}

function ExecutionHistory({ plans }: { plans: Plan[] }) {
  const { env, label } = useEnvironment();
  const [params, update] = useSearchParams();
  const id = params.get("plan");
  const plan = id === null ? plans[0] : plans.find((p) => p.id === id);
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    if (id) {
      heading.current?.focus();
      heading.current?.scrollIntoView?.({ block: "nearest" });
    }
  }, [id]);
  return (
    <section className="card card-body execution-history">
      <div className="execution-heading">
        <div>
          <h2 ref={heading} tabIndex={-1}>
            {label} execution
          </h2>
          <p>
            Each report covers one saved plan. Remaining trades have their own
            report.
          </p>
        </div>
        {!!plans.length && (
          <label className="paper-plan-picker">
            Saved {env} plan
            <select
              value={plan?.id ?? ""}
              onChange={(e) =>
                update(
                  { account: env, view: "execution", plan: e.target.value },
                  { replace: true },
                )
              }
            >
              {!plan && (
                <option value="" disabled>
                  Choose a plan
                </option>
              )}
              {plans.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.execute_session} ·{" "}
                  {p.hidden_strategy ? "Hidden strategy" : p.strategy.name} ·{" "}
                  {p.recovery_of ? "Remaining trades · " : ""}
                  {p.state.replaceAll("_", " ")} · {p.id.slice(-6)}
                </option>
              ))}
            </select>
          </label>
        )}
      </div>
      {plan ? (
        <PlanExecution key={plan.id} plan={plan} />
      ) : (
        <Notice>
          {id !== null
            ? "The selected report is unavailable for this account."
            : "No execution reports yet. Results appear when a plan has order records or closes."}
        </Notice>
      )}
      <Link className="text-link" to={env === "live" ? "/live" : "/portfolio"}>
        Open {label} portfolio <ArrowRight size={15} />
      </Link>
    </section>
  );
}

function AccountReport({
  data,
  summary,
  period,
  setPeriod,
  revision,
  eligible,
}: RangeProps & {
  data: NonNullable<ReturnType<typeof useAccountData>["data"]>;
  summary: boolean;
  revision: string;
  eligible: boolean;
}) {
  const { env, label } = useEnvironment();
  const perf = data.performance;
  const window = perf?.windows?.[period];
  const chartData =
    perf && window
      ? {
          curve: perf.curve,
          windows: perf.windows,
          strategy: { name: `${label} account` },
        }
      : null;
  return (
    <section
      className={
        summary
          ? "card overview-performance account-summary"
          : "card overview-performance"
      }
      id="account-performance"
      aria-labelledby="account-performance-title"
      tabIndex={-1}
    >
      <div className="card-header">
        <div>
          {!summary && (
            <span className="eyebrow">{label} · Completed sessions</span>
          )}
          <h2 id="account-performance-title">
            {summary ? label + " returns" : "Account returns"}
          </h2>
          <p>
            {window
              ? `${shortDate(window.start)} – ${shortDate(window.end)}`
              : "Completed daily sessions appear after account refresh."}
            {!summary &&
              perf?.checked_at &&
              " · Checked " + new Date(perf.checked_at).toLocaleString()}
          </p>
        </div>
        {summary ? (
          <Link className="text-link" to={performancePath(env)}>
            View performance <ArrowRight size={15} />
          </Link>
        ) : (
          <Badge>Broker valuations</Badge>
        )}
      </div>
      {perf?.refresh_issue && (
        <p className="range-note" role="status">
          {perf.refresh_issue}
        </p>
      )}
      {!!window?.missing_sessions?.length && (
        <details className="details">
          <summary>
            {window.missing_sessions.length} missing daily{" "}
            {window.missing_sessions.length === 1 ? "valuation" : "valuations"}{" "}
            · Drawdowns and annualized figures unavailable
          </summary>
          <p>
            Returns use observed endpoints and net cash flows. Missing sessions
            include {window.missing_sessions.join(", ")}.
          </p>
        </details>
      )}
      <MetricStrip
        account
        metrics={window?.metrics}
        spyAsOf={
          window && perf?.spy_as_of && perf.spy_as_of >= window.start
            ? perf.spy_as_of
            : undefined
        }
      />
      <p className="account-basis">
        {env === "live"
          ? "Live equity includes broker-reported dividends, fees and interest. SPY uses total return."
          : "Paper excludes dividends. SPY includes them, which affects the comparison."}
      </p>
      {perf?.available && chartData && window ? (
        <>
          <div className="chart-toolbar">
            <div className="legend">
              <span>
                <i />
                {label} account
              </span>
              <span>
                <i className="spy" />
                {window.metrics.benchmark_return == null
                  ? "SPY · incomplete"
                  : "SPY"}
              </span>
            </div>
            <PeriodPicker value={period} onChange={setPeriod} />
          </div>
          {window.limited && (
            <p className="range-note">
              Showing available history: {window.start} – {window.end}.
            </p>
          )}
          <Suspense fallback={<p>Loading chart…</p>}>
            <Chart run={chartData} period={period} label={`${label} account`} />
          </Suspense>
          {!summary && (
            <>
              <RelativeRisk curve={chartData.curve} window={window} />
              <ModelComparison
                env={env}
                period={period}
                accountStart={window.start}
                key={revision}
                revision={revision}
                accountKey={data.snapshot!.account_key}
                eligible={eligible}
              />
            </>
          )}
        </>
      ) : (
        <div className="card-body">
          <p>
            Returns will appear after two funded closes. Refresh the account in{" "}
            {label} to update history.
          </p>
        </div>
      )}
      {!summary && perf && (
        <details className="details paper-performance-notes">
          <summary>Sources, cash flows & comparison</summary>
          {perf.notes.map((n) => (
            <p key={n}>{n}</p>
          ))}
          {!!perf.actions?.length && (
            <p>
              Corporate actions in broker equity ·{" "}
              {perf.actions.map((a) => a.type + " on " + a.date).join(", ")}. No
              external funding adjustment.
            </p>
          )}
          <p>{perf.benchmark_model}</p>
          <p>
            Deposits/withdrawals are removed using an end-of-day convention.
            Intraday flows make this an estimate. The benchmark uses completed
            daily SPY prices. The percentage-point comparison requires SPY and
            broker valuations through the same date. The requested broker
            history is the latest year.
          </p>
          <button
            className="button small secondary"
            onClick={() => download(`aperture-${env}-performance.json`, perf)}
          >
            Export account history
          </button>
          <p>
            Cash was observed within 15 minutes after the close for{" "}
            {
              perf.curve.filter((r) => r.balance_status === "after_close")
                .length
            }{" "}
            of {perf.curve.length} sessions. Later readings stay separate.
            Missing balances and unverified receivables appear as null in the
            export.
          </p>
          {data.snapshot?.account_key && (
            <EvidenceExport
              key={env + data.snapshot.account_key}
              accountKey={data.snapshot.account_key}
            />
          )}
        </details>
      )}
    </section>
  );
}

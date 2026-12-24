import { lazy, Suspense, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { CheckCircle2, CircleAlert, ShieldCheck } from "lucide-react";
import { api, money, percent, points, shortDate } from "./api";
import type { Period, Run } from "./types";

const Chart = lazy(() => import("./Chart"));

type Rehearsal = {
  checked_at: string;
  buying_power: string;
  checks: { label: string; passed: boolean; detail: string }[];
};

export function LiveRehearsal({
  id,
  disabled,
}: {
  id: string;
  disabled: boolean;
}) {
  const check = useMutation({
    mutationKey: ["live-rehearsal"],
    mutationFn: () => api<Rehearsal>(`/live/plans/${id}/rehearse`, {}),
    retry: false,
  });
  const report = check.data;
  const issues = report?.checks.filter((item) => !item.passed) ?? [];
  const stale = report && Date.now() - Date.parse(report.checked_at) > 90000;
  return (
    <section className="trade-insight rehearsal" aria-label="Live dry run">
      <div className="insight-heading">
        <h3>
          <ShieldCheck size={19} aria-hidden />
          Live dry run
        </h3>
        <button
          type="button"
          className="button secondary small"
          disabled={disabled || check.isPending}
          onClick={() => check.mutate()}
        >
          {check.isPending
            ? "Checking Alpaca…"
            : report
              ? "Check again"
              : "Check plan"}
        </button>
      </div>
      <p>
        Read-only check of this plan against Alpaca. No approval, submission or
        cancellation.
      </p>
      <div aria-live="polite">
        {check.error && (
          <p role="alert">Check unavailable. {check.error.message}</p>
        )}
        {report && (
          <>
            <div className="insight-heading">
              <strong className={issues.length || stale ? "attention" : ""}>
                {stale
                  ? "Previous check is stale"
                  : issues.length
                    ? `${issues.length} of ${report.checks.length} checks to review`
                    : `All ${report.checks.length} checks passed`}
              </strong>
              <span>
                Checked {new Date(report.checked_at).toLocaleString()} · Buying
                power {money(report.buying_power)}
              </span>
            </div>
            <ul className="check-results">
              {[...issues, ...report.checks.filter((i) => i.passed)].map(
                (item) => (
                  <li
                    key={item.label}
                    className={item.passed ? "" : "attention"}
                  >
                    {item.passed ? (
                      <CheckCircle2 aria-label="Passed" size={17} />
                    ) : (
                      <CircleAlert aria-label="Needs attention" size={17} />
                    )}
                    <div>
                      <strong>{item.label}</strong>
                      <p>{item.detail}</p>
                    </div>
                  </li>
                ),
              )}
            </ul>
            <p>
              Conditions can change. Submission repeats checks and Alpaca can
              still reject orders.
            </p>
          </>
        )}
      </div>
    </section>
  );
}

export function RelativeRisk({
  curve,
  window,
}: {
  curve: Run["curve"];
  window: Run["windows"][Period];
}) {
  const rows = curve.slice(window.start_index);
  const worst = window.metrics.relative_drawdown;
  if (
    worst == null ||
    rows.length < 2 ||
    window.missing_sessions?.length ||
    rows.some((r) => !(Number(r.benchmark) > 0 && Number(r.equity) > 0))
  )
    return (
      <p className="range-note">
        Drawdown vs. SPY needs matching daily closes throughout this period.
      </p>
    );
  const ratios = rows.map((r) => Number(r.equity) / Number(r.benchmark));
  let peak = 0;
  ratios.forEach((v, i) => {
    if (v >= ratios[peak] * (1 - 1e-13)) peak = i;
  });
  const elapsed = rows.length - 1 - peak;
  const current = ratios[rows.length - 1] / ratios[peak] - 1;
  return (
    <section
      className="trade-insight risk-insight"
      aria-label="Drawdown vs. SPY"
    >
      <div className="insight-heading">
        <h3>Drawdown vs. SPY</h3>
        <span>
          {shortDate(window.start)} - {shortDate(window.end)}
        </span>
      </div>
      <dl className="insight-values">
        <div>
          <dt>Current decline</dt>
          <dd>{percent(current)}</dd>
        </div>
        <div>
          <dt>Worst decline</dt>
          <dd>{percent(worst)}</dd>
        </div>
        <div>
          <dt>Below peak</dt>
          <dd>
            {elapsed} {elapsed === 1 ? "session" : "sessions"}
          </dd>
        </div>
      </dl>
      <p>
        Measured from the peak of account growth divided by SPY growth within
        this period.{" "}
        {elapsed
          ? `Last peak on ${shortDate(rows[peak].session)}.`
          : "Currently at the relative peak."}
      </p>
    </section>
  );
}

function gapPoints(value: number) {
  return points(Math.abs(value) < 0.00005 ? 0 : value);
}
const gapLabels = {
  fills: "Fill prices vs. open",
  incomplete: "Missed and partial orders",
  cash: "Cash exposure",
  mix: "Other weight differences",
  dividends: "Dividend difference",
  fees: "Posted fees",
  other: "Interest and other cash",
  residual: "Unexplained",
};
export type Comparison = {
  gap_issue?: string | null;
  account_key: string;
  name: string;
  version: string;
  reviews: string[];
  missing: string[];
  unsubmitted: string[];
  curve: (Run["curve"][number] & { model: string })[];
  windows: Record<
    Period,
    Run["windows"][Period] & {
      gap?: Record<keyof typeof gapLabels, number>;
      model_return?: number;
      without_dividends_return?: number;
    }
  >;
};

export function useModel(
  env: "paper" | "live",
  revision: string,
  accountKey: string,
) {
  return useQuery({
    queryKey: ["performance-model", env, accountKey, revision],
    queryFn: async () => {
      const report = await api<Comparison>(`/${env}/performance/model`, {});
      if (report.account_key !== accountKey)
        throw new Error("The trading account changed. Reload the comparison.");
      return report;
    },
    enabled: false,
    retry: false,
  });
}

export function ModelComparison({
  revision,
  accountKey,
  env,
  eligible,
  period,
  accountStart,
}: {
  env: "live" | "paper";
  eligible: boolean;
  period: Period;
  accountStart: string;
  revision: string;
  accountKey: string;
}) {
  const [expanded, show] = useState(true);
  const query = useModel(env, revision, accountKey);
  const report = query.isError ? undefined : query.data;
  const window = report?.windows[period];
  const actual = window?.metrics.return;
  const model = window?.model_return;
  const spy = window?.metrics.benchmark_return;
  const without = window?.without_dividends_return;
  const label = env === "live" ? "Live" : "Paper";
  return (
    <section
      className="trade-insight comparison-insight"
      aria-label="Actual vs. model"
    >
      <div className="insight-heading">
        <h3>Actual vs. model</h3>
        {eligible && (
          <button
            type="button"
            className="button secondary small"
            disabled={query.isFetching}
            onClick={() => {
              show(true);
              void query.refetch();
            }}
          >
            {query.isFetching
              ? "Loading daily prices…"
              : report
                ? "Refresh comparison"
                : "Compare returns"}
          </button>
        )}
      </div>
      {!report && (
        <p>
          {eligible
            ? "Load market prices to compare this account with the same weekly targets filled at the next open."
            : "Available after a saved weekly review and funded account closes covering the decision and execution dates."}
        </p>
      )}
      {query.error && <p role="alert">{query.error.message}</p>}
      {report && window && (
        <>
          <div className="insight-heading">
            <strong>
              {report.name} · v{report.version}
            </strong>
            <button
              className="text-link"
              aria-expanded={expanded}
              onClick={() => show(!expanded)}
            >
              {expanded ? "Hide details" : "Show details"}
            </button>
          </div>
          {expanded && (
            <>
              <div className="insight-heading">
                <span>
                  {shortDate(window.start)} - {shortDate(window.end)}
                </span>
                <span>{period} · Matching closes</span>
              </div>
              {window.start !== accountStart && (
                <p className="attention">
                  The model starts later. This comparison uses only the matching
                  dates above. The account chart keeps the full selected period.
                </p>
              )}
              {actual != null && model != null ? (
                <>
                  <dl className="insight-values model-values">
                    <div>
                      <dt>
                        <i />
                        {label} account
                      </dt>
                      <dd>{percent(actual, true)}</dd>
                    </div>
                    <div>
                      <dt>
                        <i />
                        Model
                      </dt>
                      <dd>{percent(model, true)}</dd>
                    </div>
                    <div>
                      <dt>
                        <i />
                        SPY
                      </dt>
                      <dd>{percent(spy, true)}</dd>
                    </div>
                  </dl>
                  <div className="model-gaps">
                    <span>
                      Account minus model{" "}
                      <strong>{gapPoints(actual - model)}</strong>
                    </span>
                    <span>
                      Model minus SPY{" "}
                      <strong>
                        {points(spy == null ? null : model - spy)}
                      </strong>
                    </span>
                  </div>
                  {window?.gap ? (
                    <details className="gap-detail" open>
                      <summary>What explains the gap?</summary>
                      <dl>
                        {(
                          Object.keys(gapLabels) as (keyof typeof gapLabels)[]
                        ).map((k) => (
                          <div key={k}>
                            <dt>{gapLabels[k]}</dt>
                            <dd>{gapPoints(window.gap![k])}</dd>
                          </div>
                        ))}
                        <div>
                          <dt>Account minus model</dt>
                          <dd>{gapPoints(actual - model)}</dd>
                        </div>
                      </dl>
                      <p>
                        Positive values helped the account. Missed and partial
                        orders include weight differences in those stocks until
                        the next rebalance, including recovery effects. The
                        remaining exposure is split between cash and stock
                        weights. Estimates include timing differences and may
                        round.
                      </p>
                      {env === "paper" && (
                        <p>
                          Paper omits dividend credits. The model accrues them
                          on the ex-date.
                        </p>
                      )}
                    </details>
                  ) : report.gap_issue ? (
                    <p>Gap breakdown unavailable. {report.gap_issue}</p>
                  ) : null}
                  <Suspense fallback={<p>Loading comparison chart…</p>}>
                    <Chart
                      run={{
                        curve: report.curve,
                        windows: report.windows,
                        strategy: { name: label + " account" },
                      }}
                      period={period}
                      label={label + " model comparison"}
                      model={report.curve.map((r) => Number(r.model))}
                    />
                  </Suspense>
                  {spy == null && (
                    <p>SPY needs complete matching closes for this period.</p>
                  )}
                  {without != null && (
                    <p>
                      Paper omits dividends. Without dividends, the model
                      returned <strong>{percent(without, true)}</strong> and the
                      account gap was{" "}
                      <strong>{points(actual - without)}</strong>.
                    </p>
                  )}
                </>
              ) : (
                <p>Select a longer period to compare two or more closes.</p>
              )}
              {report.unsubmitted.length > 0 && (
                <p className="attention">
                  The model includes {report.unsubmitted.length} original{" "}
                  {report.unsubmitted.length === 1 ? "plan" : "plans"} with no
                  order records. Review order history for any later recovery.
                </p>
              )}
              {report.missing.length > 0 && (
                <p className="attention">
                  No weekly targets for{" "}
                  {report.missing.map(shortDate).join(", ")}. The model kept its
                  holdings.
                </p>
              )}
              <details>
                <summary>How the comparison works</summary>
                <p>
                  Started {shortDate(report.curve[0].session)} with the
                  account’s holdings and equity. The full simulation uses{" "}
                  {report.reviews.length} weekly{" "}
                  {report.reviews.length === 1 ? "review" : "reviews"} for the
                  latest strategy version with completed sessions. Selecting a
                  period keeps the earlier holdings.
                </p>
                <p>
                  The model uses the last saved original targets each week, even
                  if you skipped submission. It fills fractional shares at the
                  next opening prices with no fees or slippage. Scheduled hold
                  weeks keep the existing shares. Recovery orders do not trigger
                  a second rebalance.
                </p>
                <p>
                  Splits adjust shares. Dividends enter model cash on the
                  ex-date. Deposits and withdrawals enter at the close.
                  Differences can include skipped trades, timing, fees and other
                  account activity. The gap alone cannot determine execution
                  quality.
                </p>
              </details>
            </>
          )}
        </>
      )}
    </section>
  );
}

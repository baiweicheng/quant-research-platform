import { lazy, Suspense, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { api, money, percent, points, shortDate } from "./api";
import { Notice, PeriodPicker } from "./components";
import { useEnvironment } from "./Paper";
import { useModel, type Comparison } from "./TradingInsights";
import type { RangeProps } from "./Performance";
import { Attribution } from "./PerformanceAttribution";
const Plot = lazy(() => import("./MonitorChart"));

type Interval = {
  start: string;
  end: string;
  value: number | null;
  lead: number | null;
};
type Month = Interval & { month: string; complete: boolean; weeks: Interval[] };
type Decline = {
  path: number[];
  peak: string | null;
  trough: string | null;
  recovered: string | null;
  recovery_sessions: number | null;
  below: number;
  current: number;
  worst: number;
};
type Risk = {
  days: string[];
  account: Decline;
  relative: Decline | null;
  volatility: number | null;
  tracking_error: number | null;
  wins: number;
  months: number;
  rolling: { day: string; value: number }[];
};
type Counts = {
  filled: number;
  partial: number;
  missed: number;
  turnover: number | null;
  difference: number | null;
  bps: number | null;
};
type Week = Counts & {
  decision: string;
  session: string;
  plans: string[];
  status: string;
  cumulative: number | null;
  drift: number | null;
};
type Execution = Counts & { weeks: Week[]; unknown: number; traded: number };
type Analysis = {
  account_key: string;
  checked_at?: string;
  start: string;
  end: string;
  calendar: Month[];
  risk: Risk | null;
  execution: Execution;
  account: Interval;
  strategy:
    | (Interval & {
        name: string;
        version: string;
        limited: boolean;
        first_fill: string;
        drawdown?: number;
        relative_drawdown?: number | null;
      })
    | null;
  balance: { opening: number; closing: number; funding: number; gain: number };
  missing: string[];
  missing_spy: string[];
  observed: number;
  expected: number;
  spy: number;
};
type Side = {
  account_key: string;
  start: string;
  end: string;
  last_close: string;
  opening: number;
  value: number;
  drawdown: number;
  execution: Execution;
  path: number[];
  dates: string[];
  issue?: string;
  starting_symbols: string[] | null;
  limited: boolean;
};
type Pair = {
  allocation: {
    day: string;
    rows: {
      symbol: string;
      live: number;
      paper: number;
      gap: number;
      target_gap: number;
    }[];
  } | null;
  name: string;
  version: string;
  live: Side;
  paper: Side;
};
type Source = {
  accountKey: string;
  revision: string;
  checked?: string;
  eligible: boolean;
};
const cash = (v: number | null) => (v == null ? "—" : money(v));
const bp = (v: number | null) => (v == null ? "—" : v.toFixed(2) + " bp");
const ratio = (v: number, n: number) => (n ? percent(v / n) : "—");
const count = (e: Counts) => e.filled + e.partial + e.missed;
const dates = (m: { start: string; end: string }) =>
  shortDate(m.start) + " - " + shortDate(m.end);

export function Facts({ items }: { items: [string, ReactNode][] }) {
  return (
    <dl className="monitor-facts">
      {items.map(([title, value]) => (
        <div key={title}>
          <dt>{title}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}
function Mode({
  options,
  value,
  select,
  label,
}: {
  options: string[];
  value: string;
  select: (v: string) => void;
  label: string;
}) {
  return (
    <div className="monitor-mode" role="group" aria-label={label}>
      {options.map((o) => (
        <button key={o} aria-pressed={value === o} onClick={() => select(o)}>
          {o}
        </button>
      ))}
    </div>
  );
}
function modelGap(m: Interval, model?: Comparison) {
  if (!model || m.value == null) return null;
  const a = model.curve.find((r) => r.session === m.start),
    b = model.curve.find((r) => r.session === m.end);
  if (!a || !b) return null;
  const gap = m.value - (Number(b.model) / Number(a.model) - 1);
  return Math.abs(gap) < 1e-12 ? 0 : gap;
}
function LoadModel({
  query,
  eligible,
}: {
  query: ReturnType<typeof useModel>;
  eligible: boolean;
}) {
  return (
    <div className="model-request">
      {eligible ? (
        <button
          className="button small secondary"
          disabled={query.isFetching}
          onClick={() => void query.refetch()}
        >
          {query.isFetching
            ? "Loading prices…"
            : query.data
              ? "Refresh model"
              : "Load model returns"}
        </button>
      ) : (
        <p>Model returns need a saved weekly review and matching closes.</p>
      )}
      {query.error && <Notice error>{query.error.message}</Notice>}
      {query.data && (
        <p>
          Ideal opening fills before costs · {query.data.name} v
          {query.data.version} · {dates(query.data.windows.All)}.{" "}
          {query.data.missing.length} missing reviews and{" "}
          {query.data.unsubmitted.length} unsubmitted plans.
        </p>
      )}
    </div>
  );
}
function CalendarView({
  data,
  source,
  query,
}: {
  data: Analysis;
  source: Source;
  query: ReturnType<typeof useModel>;
}) {
  const [mode, setMode] = useState("Account");
  const [selected, choose] = useState("");
  const model = query.isError ? undefined : query.data;
  const current =
    data.calendar.find((m) => m.month === selected) ?? data.calendar.at(-1);
  const years = Array.from(
    new Set(data.calendar.map((m) => m.month.slice(0, 4))),
  ).reverse();
  const value = (m: Interval) =>
    mode === "Account"
      ? m.value
      : mode === "vs. SPY"
        ? m.lead
        : modelGap(m, model);
  const label = (m: Interval) =>
    mode === "Account" ? percent(m.value, true) : points(value(m));
  const max = Math.max(
    0.00001,
    ...data.calendar.map((m) => Math.abs(value(m) ?? 0)),
  );
  const [, update] = useSearchParams();
  const { env } = useEnvironment();
  const weeks = current
    ? data.execution.weeks.filter(
        (w) => w.session > current.start && w.session <= current.end,
      )
    : [];
  return (
    <>
      <section className="card monitor-panel">
        <div className="monitor-line">
          <h2>Monthly returns</h2>
          <Mode
            label="Calendar metric"
            options={["Account", "vs. SPY", "vs. model"]}
            value={mode}
            select={setMode}
          />
        </div>
        {mode === "vs. model" && (
          <LoadModel query={query} eligible={source.eligible} />
        )}
        {years.map((y) => (
          <div key={y}>
            <h3>{y}</h3>
            <div className="return-calendar">
              {Array.from({ length: 12 }, (_, i) => {
                const key = y + "-" + String(i + 1).padStart(2, "0");
                const month = data.calendar.find((m) => m.month === key);
                const v = month ? value(month) : null;
                return (
                  <button
                    key={key}
                    disabled={!month}
                    aria-pressed={current?.month === key}
                    aria-label={
                      key + " " + (month ? label(month) : "Unavailable")
                    }
                    onClick={() => choose(key)}
                    style={
                      v
                        ? {
                            backgroundColor:
                              "color-mix(in srgb, " +
                              (v > 0 ? "#57b58b" : "#e38666") +
                              " " +
                              (9 + (Math.abs(v) / max) * 33) +
                              "%, white)",
                          }
                        : undefined
                    }
                  >
                    <span>
                      {
                        [
                          "Jan",
                          "Feb",
                          "Mar",
                          "Apr",
                          "May",
                          "Jun",
                          "Jul",
                          "Aug",
                          "Sep",
                          "Oct",
                          "Nov",
                          "Dec",
                        ][i]
                      }
                      {month && !month.complete ? " *" : ""}
                    </span>
                    <strong>{month ? label(month) : "—"}</strong>
                  </button>
                );
              })}
            </div>
          </div>
        ))}
        <p>
          * Partial month or incomplete history. A dash indicates missing
          coverage. Each month starts at the prior closing mark. Model gaps
          require both dates.
        </p>
      </section>
      {current && (
        <section className="card monitor-panel">
          <div className="monitor-line">
            <h2>
              {shortDate(current.month + "-01").replace(" 1,", "")} ·{" "}
              {label(current)}
            </h2>
            <span>{dates(current)}</span>
          </div>
          <div className="month-weeks">
            {current.weeks.map((w) => (
              <div key={w.end}>
                <span>Through {shortDate(w.end)}</span>
                <strong>{label(w)}</strong>
              </div>
            ))}
          </div>
          <h3>Weekly execution</h3>
          {weeks.length ? (
            weeks.map((w) => (
              <div className="monitor-line" key={w.decision}>
                <span>
                  {shortDate(w.session)} · {w.status} · {w.partial} partial ·{" "}
                  {w.missed} missed
                </span>
                {w.plans.length > 0 && w.status !== "Unverified" && (
                  <button
                    className="text-link"
                    onClick={() =>
                      update({
                        view: "execution",
                        account: env,
                        plan: w.plans[0],
                      })
                    }
                  >
                    View report
                  </button>
                )}
              </div>
            ))
          ) : (
            <p>No weekly plan outcomes in this interval.</p>
          )}
          <Attribution
            key={current.month}
            start={current.start}
            end={current.end}
            {...source}
            compact
          />
        </section>
      )}
    </>
  );
}
function RiskView({
  risk,
  strategy,
}: {
  risk: Risk | null;
  strategy: Analysis["strategy"];
}) {
  const [mode, select] = useState("Account");
  if (!risk)
    return (
      <Notice>
        Risk requires at least two closes and an uninterrupted daily history.
      </Notice>
    );
  const d = mode === "Account" ? risk.account : risk.relative;
  const roll = risk.rolling;
  return (
    <>
      <section className="card monitor-panel">
        <h2>Consistency</h2>
        <Facts
          items={[
            ["Annualized volatility", percent(risk.volatility)],
            ["Tracking error", percent(risk.tracking_error)],
            [
              "Months ahead of SPY",
              risk.months
                ? risk.wins +
                  " of " +
                  risk.months +
                  " · " +
                  ratio(risk.wins, risk.months)
                : "—",
            ],
            ["13-week lead", points(roll.at(-1)?.value)],
          ]}
        />
        <p>
          Annualized sample deviation of daily returns and daily differences
          from SPY requires 20 returns. Win rate counts only complete months
          with matching SPY closes.
        </p>
      </section>
      <section className="card monitor-panel">
        <div className="monitor-line">
          <h2>Drawdown and recovery</h2>
          <Mode
            label="Drawdown series"
            options={["Account", "Relative to SPY"]}
            value={mode}
            select={select}
          />
        </div>
        {d ? (
          <>
            <Facts
              items={[
                ["Current decline", percent(d.current)],
                ["Worst decline", percent(d.worst)],
                ["Below peak", d.below + " sessions"],
                [
                  "Trough to recovery",
                  d.recovery_sessions != null
                    ? d.recovery_sessions + " sessions"
                    : d.trough
                      ? "Still recovering"
                      : "No decline",
                ],
              ]}
            />
            <Plot
              days={risk.days}
              series={[{ name: mode, values: d.path }]}
              underwater
            />
            <p>
              {d.peak && d.trough
                ? "Worst episode · Peak " +
                  shortDate(d.peak) +
                  " · Trough " +
                  shortDate(d.trough) +
                  (d.recovered
                    ? " · Recovered " + shortDate(d.recovered)
                    : " · Unrecovered") +
                  ". "
                : ""}
              Peaks reset at the start of the selected period. Relative drawdown
              tracks account growth divided by SPY growth.
            </p>
            {strategy && (
              <div className="monitor-line">
                <span>
                  Worst since {shortDate(strategy.start)} · {strategy.name} v
                  {strategy.version}
                  {strategy.limited ? " (tracked portion)" : ""}
                </span>
                <strong>
                  {percent(
                    mode === "Account"
                      ? strategy.drawdown
                      : strategy.relative_drawdown,
                  )}
                </strong>
              </div>
            )}
          </>
        ) : (
          <Notice>SPY needs matching daily closes.</Notice>
        )}
      </section>
      <section className="card monitor-panel">
        <h2>Rolling 13-week performance</h2>
        {roll.length ? (
          <Plot
            days={roll.map((x) => x.day)}
            series={[
              { name: "Account minus SPY", values: roll.map((x) => x.value) },
            ]}
            unit="points"
          />
        ) : (
          <p>
            Requires 13 weeks of matching account and SPY history within this
            period.
          </p>
        )}
      </section>
    </>
  );
}
function ExecutionView({
  data,
  source,
  query,
}: {
  data: Analysis;
  source: Source;
  query: ReturnType<typeof useModel>;
}) {
  const e = data.execution,
    n = count(e);
  const model = query.isError ? undefined : query.data;
  const start = model?.curve.findIndex((r) => r.session >= data.start) ?? -1;
  const rows = model && start >= 0 ? model.curve.slice(start) : [];
  const [, update] = useSearchParams();
  const { env } = useEnvironment();
  return (
    <>
      <section className="card monitor-panel">
        <h2>Execution quality</h2>
        <Facts
          items={[
            ["Net vs. reference", cash(e.difference)],
            ["Average difference", bp(e.bps)],
            ["Gross turnover", percent(e.turnover)],
            ["Complete fills", ratio(e.filled, n)],
            ["Partial fills", ratio(e.partial, n)],
            ["Missed instructions", String(e.missed)],
            [
              "Skipped / missing weeks",
              e.weeks.filter((w) => w.status === "Skipped").length +
                " / " +
                e.weeks.filter((w) => w.status === "Missing review").length,
            ],
            ["Unverified weeks", String(e.unknown)],
          ]}
        />
        <p>
          Positive differences are adverse. Reference moves include overnight
          changes and exclude fees. Basis points use filled reference value.
          Turnover sums buys plus sales divided by each plan’s starting equity.
          Counts cover {n} instructions across verified plans, including
          remaining trades. Unverified weeks are excluded.
        </p>
        {e.traded > 0 && e.difference === null && (
          <p>
            Fills and turnover are recorded. Reference differences and affected
            weights await verified split data.
          </p>
        )}
        {e.traded > 0 && e.difference !== null && (
          <Plot
            days={e.weeks.map((w) => w.session)}
            series={[
              {
                name: "Cumulative difference",
                values: e.weeks.map((w) => w.cumulative),
              },
            ]}
            unit="dollars"
          />
        )}
        <Attribution
          {...source}
          start={data.start}
          end={data.end}
          executionOnly
        />
        <details open={e.weeks.length <= 6}>
          <summary>Weekly execution trends ({e.weeks.length})</summary>
          <div className="table-scroll">
            <table aria-label="Weekly execution trends">
              <thead>
                <tr>
                  {[
                    "Execution",
                    "Outcome",
                    "Full / partial / missed",
                    "Difference",
                    "Average",
                    "Turnover",
                    "Drift",
                    "Reports",
                  ].map((t) => (
                    <th key={t}>{t}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {e.weeks
                  .slice()
                  .reverse()
                  .map((w) => (
                    <tr key={w.decision}>
                      <td>{shortDate(w.session)}</td>
                      <td>{w.status}</td>
                      <td>
                        {w.filled} / {w.partial} / {w.missed}
                      </td>
                      <td>{cash(w.difference)}</td>
                      <td>{bp(w.bps)}</td>
                      <td>{percent(w.turnover)}</td>
                      <td>{percent(w.drift)}</td>
                      <td>
                        {w.plans.map((id, i) => (
                          <button
                            key={id}
                            className="text-link"
                            onClick={() =>
                              update({
                                account: env,
                                view: "execution",
                                plan: id,
                              })
                            }
                          >
                            Plan {i + 1}
                          </button>
                        ))}
                      </td>
                    </tr>
                  ))}
              </tbody>
            </table>
          </div>
        </details>
        <p>
          Drift is half the sum of absolute weight differences, including cash,
          at the last verified plan’s marks. A missing review means no saved
          weekly plan for that decision, including periods before trading.
        </p>
      </section>
      <section className="card monitor-panel">
        <h2>Account vs. model over time</h2>
        <LoadModel query={query} eligible={source.eligible} />
        {rows.length > 1 && (
          <Plot
            unit="points"
            days={rows.map((x) => x.session)}
            series={[
              {
                name: "Account minus model",
                values: rows.map(
                  (x) =>
                    Number(x.equity) / Number(rows[0].equity) -
                    Number(x.model) / Number(rows[0].model),
                ),
              },
            ]}
          />
        )}
        <p>
          Rebased on the first common close. Cash, missed plans, dividend
          treatment and fill prices can all affect this gap.
        </p>
      </section>
    </>
  );
}
export function ComparisonView({
  period,
  setPeriod,
  liveKey,
  paperKey,
}: RangeProps & { liveKey?: string; paperKey?: string }) {
  const q = useQuery({
    queryKey: ["matched-accounts", liveKey, paperKey, period],
    queryFn: () => api<Pair>("/performance/compare?period=" + period),
    retry: false,
    refetchInterval: 30000,
    enabled: !!liveKey && !!paperKey,
  });
  const pair = q.data;
  const a = pair?.live,
    b = pair?.paper;
  return (
    <section className="card monitor-panel">
      <div className="monitor-line">
        <h2>Live vs. Paper</h2>
        <PeriodPicker value={period} onChange={setPeriod} />
      </div>
      {!liveKey || !paperKey ? (
        <Notice>Both accounts need funded history for comparison.</Notice>
      ) : q.error ? (
        <Notice>{q.error.message}</Notice>
      ) : !a || !b ? (
        <p>Checking common dates…</p>
      ) : a.account_key !== liveKey || b.account_key !== paperKey ? (
        <Notice>Account changed. Refresh both histories.</Notice>
      ) : (
        <>
          <p>
            {pair.name} v{pair.version} · {dates(a)} · {a.dates.length} matching
            closes
          </p>
          {(a.issue || b.issue || a.last_close !== b.last_close) && (
            <Notice>
              Live through {a.last_close} · Paper through {b.last_close}.{" "}
              {a.issue} {b.issue}
            </Notice>
          )}
          <Suspense fallback={<p>Loading chart…</p>}>
            <Plot
              days={a.dates}
              series={[
                { name: "Live", values: a.path },
                { name: "Paper", values: b.path },
              ]}
            />
          </Suspense>
          <div className="table-scroll">
            <table aria-label="Matched account results">
              <thead>
                <tr>
                  <th>Metric</th>
                  <th>Live</th>
                  <th>Paper</th>
                </tr>
              </thead>
              <tbody>
                {(
                  [
                    ["Opening equity", (x: Side) => money(x.opening)],
                    ["Return", (x: Side) => percent(x.value, true)],
                    ["Worst decline", (x: Side) => percent(x.drawdown)],
                    ["Reference difference", (x: Side) => bp(x.execution.bps)],
                    [
                      "Full fills",
                      (x: Side) =>
                        ratio(x.execution.filled, count(x.execution)),
                    ],
                    [
                      "Gross turnover",
                      (x: Side) => percent(x.execution.turnover),
                    ],
                    [
                      "Unverified weeks",
                      (x: Side) => String(x.execution.unknown),
                    ],
                  ] as [string, (s: Side) => string][]
                ).map(([k, f]) => (
                  <tr key={k}>
                    <td>{k}</td>
                    <td>{f(a)}</td>
                    <td>{f(b)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {pair.allocation ? (
            <>
              <h3>Allocation differences · {shortDate(pair.allocation.day)}</h3>
              <p>
                Latest common execution in this range. Weights use each plan’s
                own marks after recorded fills. Gaps are Live minus Paper.
              </p>
              <div className="table-scroll">
                <table aria-label="Allocation differences">
                  <thead>
                    <tr>
                      <th>Holding</th>
                      <th>Live</th>
                      <th>Paper</th>
                      <th>Weight gap</th>
                      <th>Target gap</th>
                    </tr>
                  </thead>
                  <tbody>
                    {pair.allocation.rows.map((r) => (
                      <tr key={r.symbol}>
                        <td>{r.symbol}</td>
                        <td>{percent(r.live)}</td>
                        <td>{percent(r.paper)}</td>
                        <td>{points(r.gap)}</td>
                        <td>{points(r.target_gap)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          ) : (
            <p>
              No common verified execution for an allocation comparison in this
              period.
            </p>
          )}
          <p>
            {a.starting_symbols && b.starting_symbols
              ? a.starting_symbols.join() === b.starting_symbols.join()
                ? "Same opening names. Weights can differ."
                : "Opening holdings differ."
              : "Opening holdings could not be matched."}{" "}
            {a.opening !== b.opening ? "Starting capital differs. " : ""}Only
            the overlapping history of the same traded version is shown. Paper
            simulates fills and excludes dividends. Live includes posted fees,
            interest and distributions. The difference is not a measure of
            execution alone.
          </p>
        </>
      )}
    </section>
  );
}
export function Analytics({
  view,
  source,
  period,
  setPeriod,
}: { view: string; source: Source } & RangeProps) {
  const { env, label } = useEnvironment();
  const query = useModel(env, source.revision, source.accountKey);
  const q = useQuery({
    queryKey: ["analytics", env, source.accountKey, source.revision, period],
    queryFn: () =>
      api<Analysis>("/" + env + "/performance/monitor?period=" + period),
    retry: false,
    refetchInterval: view === "execution" ? 10000 : false,
  });
  const data = q.data;
  if (!data || q.error)
    return <Notice>{q.error?.message ?? "Loading history…"}</Notice>;
  if (
    data.account_key !== source.accountKey ||
    data.checked_at !== source.checked
  )
    return (
      <Notice>History changed. Waiting for matching account records.</Notice>
    );
  const b = data.balance;
  const gaps =
    data.missing.length || data.missing_spy.length ? (
      <details>
        <summary>Missing daily data</summary>
        {!!data.missing.length && <p>Account · {data.missing.join(", ")}</p>}
        {!!data.missing_spy.length && (
          <p>SPY · {data.missing_spy.join(", ")}</p>
        )}
      </details>
    ) : null;
  if (view === "returns")
    return (
      <section className="card monitor-panel">
        <div className="monitor-line">
          <h2>Balance change</h2>
          <span>{dates(data)}</span>
        </div>
        <Facts
          items={[
            ["Starting equity", money(b.opening)],
            ["Net external flows", money(b.funding)],
            ["Investment gain", money(b.gain)],
            ["Ending equity", money(b.closing)],
          ]}
        />
        {gaps}
        <h3>Since inception</h3>
        <div className="monitor-line">
          <span>Account tracking · {dates(data.account)}</span>
          <strong>
            {percent(data.account.value, true)} · {points(data.account.lead)}{" "}
            vs. SPY
          </strong>
        </div>
        {data.strategy ? (
          <div className="monitor-line">
            <span>
              {data.strategy.name} v{data.strategy.version} ·{" "}
              {dates(data.strategy)}
            </span>
            <strong>
              {percent(data.strategy.value, true)} ·{" "}
              {points(data.strategy.lead)} vs. SPY
            </strong>
          </div>
        ) : (
          <p>Strategy tracking starts with confirmed fills in a saved plan.</p>
        )}
        <p>
          {data.observed} of {data.expected} closes · {data.spy} with SPY.
          Strategy history uses account performance since the close before the
          first confirmed trading session of the latest continuous version.{" "}
          {data.strategy?.limited
            ? "Only the tracked portion is available."
            : ""}
        </p>
      </section>
    );
  return (
    <div className="monitor-stack">
      <div className="monitor-line monitor-period">
        <div>
          <strong>
            {label} · {dates(data)}
          </strong>
          <p>
            {data.observed} of {data.expected} closes · {data.spy} with SPY
          </p>
        </div>
        <PeriodPicker value={period} onChange={setPeriod} />
      </div>
      {gaps}
      <Suspense fallback={<p>Loading chart…</p>}>
        {view === "calendar" && (
          <CalendarView data={data} source={source} query={query} />
        )}
        {view === "risk" && (
          <RiskView risk={data.risk} strategy={data.strategy} />
        )}
        {view === "execution" && (
          <ExecutionView data={data} source={source} query={query} />
        )}
        {view === "attribution" && (
          <Attribution
            key={data.start + data.end}
            {...source}
            start={data.start}
            end={data.end}
          />
        )}
      </Suspense>
    </div>
  );
}

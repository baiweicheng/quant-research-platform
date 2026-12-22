import {
  createContext,
  useContext,
  lazy,
  Suspense,
  useEffect,
  useState,
  type FormEvent,
  type ReactNode,
} from "react";
import {
  useIsMutating,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import {
  ArrowRight,
  Check,
  ChevronDown,
  CircleAlert,
  Download,
  RefreshCw,
  ShieldCheck,
} from "lucide-react";
import {
  allocationPolicySummary,
  api,
  download,
  money,
  percent,
  shortDate,
} from "./api";
import {
  Badge,
  DisclosureCard,
  Empty,
  MarginStatus,
  MetricStrip,
  Notice,
  PeriodPicker,
} from "./components";
import { TradingReports, type ReviewReports } from "./TradingReports";
import {
  LiveRehearsal,
  RelativeRisk,
  ModelComparison,
} from "./TradingInsights";
import { SignalAudit } from "./Fundamentals";
import type {
  AccountCash,
  Decision,
  Period,
  Run,
  State,
  Strategy,
} from "./types";
const Chart = lazy(() => import("./Chart"));
export type PaperSnapshot = AccountCash & {
  source?: string;
  account_suffix?: string;
  equity: string;
  spendable_cash: string;
  buying_power?: string;
  margin_debit?: string;
  unsettled_sales: string;
  recent_funding_reserve?: string;
  issues: string[];
  positions: {
    symbol: string;
    qty: string;
    market_value: string;
    current_price: string;
    unrealized_pl: string;
  }[];
  open_orders: {
    id: string;
    symbol: string;
    side: string;
    status: string;
    qty?: string | null;
    notional?: string | null;
    filled_qty: string;
    client_order_id: string;
  }[];
};
type Config = {
  hash: string;
  strategy_id: string;
  strategy_version: string;
  mode: "manual" | "automatic";
  paused: boolean;
  symbols: string[];
  data_start: string;
  max_drift: string;
  policy: Record<string, string>;
  execution_version?: string;
  universe?: "sp500" | "custom";
  supplements?: string[];
  exit_symbols?: string[];
  funding_policy?: "cash_only" | "paper_margin" | "live_staging";
};
type Plan = ReviewReports & {
  id: string;
  state: string;
  message: string;
  created_at: string;
  dataset_name: string;
  source_digest: string;
  decision_session: string;
  execute_session: string;
  stage_before?: string;
  deadline_passed?: boolean;
  batch_status?: Record<
    "accepted" | "filled" | "unresolved" | "unsent" | "ended",
    number
  >;
  recovery_of?: string;
  reference_session?: string;
  catch_up?: { original_execution_session: string; reference_session: string };
  last_execution_session: string;
  strategy: Pick<Strategy, "id" | "name" | "version" | "variant_of">;
  hidden_strategy?: boolean;
  cash_weight: string;
  account: PaperSnapshot;
  targets: { symbol: string; weight: string; sector: string }[];
  changes: {
    symbol: string;
    side: string;
    quantity: string;
    max_notional: string;
    before_weight: string;
    target_weight: string;
    sector: string;
    reference_price: string;
    reason: string;
  }[];
  notes: string[];
  signals: Decision["signals"];
  excluded: { symbol: string; reason: string }[];
  preparation_exclusions?: Plan["excluded"];
  factor_coverage?: Decision["factor_coverage"];
  config?: Config;
  staged_orders?: {
    symbol: string;
    side: string;
    notional?: string;
    qty?: string;
  }[];
  deferred_buys?: { symbol: string; amount: string; reason: string }[];
  funding?: {
    reference_cash_after: string;
    debit_if_buys_fill_first: string;
    buy_budget: string;
  };
};
type Order = {
  client_id: string;
  plan_id: string;
  symbol: string;
  side: string;
  state: string;
  updated_at: string;
  request: {
    qty?: string;
    notional?: string;
    limit_price?: string;
    type?: string;
  };
  broker?: {
    id?: string;
    submitted_at?: string | null;
    filled_qty?: string;
    filled_avg_price?: string;
    reason?: string;
  } | null;
  resolution?: { reason: string };
};
const terminalOrderStates = [
  "filled",
  "canceled",
  "expired",
  "rejected",
  "replaced",
  "not_sent",
  "closed_unconfirmed",
];
type Performance = {
  available: boolean;
  curve: Run["curve"];
  windows: Run["windows"];
  start?: string;
  end?: string;
  notes: string[];
  benchmark_model?: string;
  spy_as_of?: string | null;
  checked_at?: string;
  refresh_issue?: string;
  actions?: { date: string; type: string }[];
};
type PaperState = {
  connected?: boolean;
  config?: Config | null;
  frequency?: "monthly" | "weekly";
  catch_up?: { decision_session: string; execute_session: string } | null;
  weekly_recovery?: { plan_id: string; execute_session: string } | null;
  archived_strategy?: string | null;
  settings_issue?: string | null;
  hidden_strategy?: boolean;
  snapshot?: PaperSnapshot | null;
  approval?: {
    id: string;
    created_at: string;
    allow_automatic: boolean;
    rationale: string;
  } | null;
  plans: Plan[];
  orders: Order[];
  events: { id: number; created_at: string; message: string }[];
  performance?: Performance | null;
  last_error?: string | null;
  worker_seen?: string | null;
  worker_ready?: boolean;
  worker_busy?: boolean;
  roster_notice?: {
    session: string;
    added: string[];
    removed: string[];
    exit_symbols: string[];
    upcoming: {
      effective: string;
      action: string;
      symbol: string;
      source: string;
    }[];
  } | null;
  automatic_status: string;
  fill_check?: {
    status: string;
    checked_at: string | null;
    counts: Record<string, number>;
    issues: string[];
    adjustment_review?: {
      reference: string;
      cash: string;
      positions: Record<string, string>;
      activities: {
        id: string;
        activity_type: string;
        date: string;
        symbol?: string;
        net_amount?: string;
      }[];
    };
  } | null;
  cancellation?: { status: string; message: string } | null;
  uncertain_order_ids?: string[];
  membership_update?: {
    reference: string;
    added: string[];
    removed: string[];
    backfill_dataset_id: string | null;
  } | null;
  quote_waits?: { plan_id: string; reasons: string[] } | null;
};
export const TradingEnvironment = createContext<"paper" | "live">("paper");

function useEnvironment() {
  const env = useContext(TradingEnvironment);
  return {
    env,
    live: env === "live",
    label: env === "live" ? "Live" : "Paper",
  };
}

export function usePaper() {
  const { env } = useEnvironment();
  const query = useQuery({
    queryKey: [env],
    queryFn: () => api<PaperState>(`/${env}`),
    refetchInterval: 2500,
  });
  const checked = query.data?.fill_check?.checked_at;
  const pendingLive =
    env === "live" &&
    !!query.data?.connected &&
    (query.data.orders.some((o) => !terminalOrderStates.includes(o.state)) ||
      query.data.plans.some(
        (p) =>
          p.deadline_passed ||
          [
            "scheduled",
            "staging",
            "broker_staged",
            "waiting_reconciliation",
          ].includes(p.state),
      ) ||
      ["pending", "requested", "attention"].includes(
        query.data.cancellation?.status ?? "",
      ));
  const refresh = useQuery({
    queryKey: ["live-order-reconciliation", query.data?.snapshot?.account_key],
    queryFn: () => api("/live/reconcile", {}),
    enabled: pendingLive,
    refetchInterval: 30000,
    refetchIntervalInBackground: true,
    retry: false,
  });
  const launchCheck = useQuery({
    queryKey: [`${env}-launch-fill-check`],
    queryFn: () => api(`/${env}/actions/sync`, {}),
    enabled:
      !pendingLive &&
      !!query.data?.orders.some((o) => o.state !== "planned") &&
      (!checked || Date.now() - new Date(checked).getTime() >= 60000),
    staleTime: Infinity,
    retry: false,
  });
  return {
    ...query,
    launchError: launchCheck.error,
    pendingLive,
    refreshError: pendingLive ? refresh.error : null,
  };
}
export function useDailyPaperPerformance(
  accountKey?: string,
  env: "paper" | "live" = "paper",
) {
  const client = useQueryClient();
  useQuery({
    queryKey: [`${env}-daily-performance`, accountKey],
    queryFn: async () => {
      await api(`/${env}/performance/refresh`, {});
      await client.invalidateQueries({ queryKey: [env] });
      return null;
    },
    enabled: !!accountKey,
    refetchOnMount: "always",
    refetchOnWindowFocus: "always",
    retry: false,
  });
}
export function usePaperCash(snapshot?: PaperSnapshot | null) {
  const { env, label } = useEnvironment();
  const accountKey = snapshot?.account_key;
  const query = useQuery({
    queryKey: [`${env}-cash`, accountKey],
    queryFn: async () => {
      const balance = await api<AccountCash>(`/${env}/cash`, {});
      if (balance.account_key !== accountKey) {
        throw new Error(`${label} account changed during the cash check.`);
      }
      return balance;
    },
    enabled: !!accountKey,
    refetchInterval: 30000,
    retry: false,
  });
  const checked = query.data;
  const balance =
    checked &&
    snapshot &&
    Date.parse(checked.checked_at) >= Date.parse(snapshot.checked_at)
      ? checked
      : snapshot;
  return {
    balance,
    status: query.isError ? "unavailable" : checked ? "checked" : "checking",
  } as const;
}
function useAction() {
  const { env } = useEnvironment();
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ path, body = {} }: { path: string; body?: unknown }) =>
      api<{ state?: string }>(`/${env}${path}`, body),
    onSettled: async (_, _error, { path }) => {
      await Promise.all([
        client.invalidateQueries({ queryKey: [env] }),
        client.invalidateQueries({ queryKey: ["state"] }),
        path === "/actions/sync" &&
          client.invalidateQueries({ queryKey: [`${env}-cash`] }),
      ]);
    },
  });
}

export function PaperPerformance() {
  const { env, label } = useEnvironment();
  const q = usePaper();
  const perf = q.data?.performance;
  const [period, setPeriod] = useState<Period>("All");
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
      className="card overview-performance"
      id="paper-performance"
      aria-labelledby="paper-performance-title"
      tabIndex={-1}
    >
      <div className="card-header">
        <div>
          <span className="eyebrow">
            {env.toUpperCase()} ACCOUNT PERFORMANCE
          </span>
          <h2 id="paper-performance-title">Your actual {env} history.</h2>
          <p>
            {window
              ? `${shortDate(window.start)} – ${shortDate(window.end)}`
              : "Completed daily sessions appear after account refresh."}
          </p>
        </div>
        <Badge>Broker valuations</Badge>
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
      <p className="range-note">
        {env === "live"
          ? "Live equity includes broker-reported dividends, fees and interest. SPY uses total return."
          : "Alpaca paper does not credit dividends. SPY includes them; the gap includes this simulator difference."}
      </p>
      {perf?.available && chartData && window ? (
        <>
          <div className="chart-toolbar">
            <span>Daily flow-adjusted estimate · regular-session history</span>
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
          <RelativeRisk curve={chartData.curve} window={window} />
          <ModelComparison
            env={env}
            key={[
              env,
              q.data?.snapshot?.account_key,
              perf?.checked_at,
              perf?.end,
              perf?.spy_as_of,
              q.data?.plans[0]?.id,
            ].join("/")}
            eligible={
              !!q.data?.plans.some(
                (p) =>
                  !p.recovery_of &&
                  p.staged_orders &&
                  p.decision_session >= (perf?.start ?? "") &&
                  p.execute_session <= (perf?.end ?? ""),
              )
            }
          />
        </>
      ) : (
        <div className="card-body">
          <p>
            No complete return history yet. Refresh the {env} account after
            funded market sessions; no history is fabricated.
          </p>
        </div>
      )}
      {perf && (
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
        </details>
      )}
    </section>
  );
}

export function PaperWeekly({ onPortfolio }: { onPortfolio: () => void }) {
  const { env, label } = useEnvironment();
  const q = usePaper();
  const act = useAction();
  const data = q.data;
  const cfg = data?.config;
  const monthly = data?.frequency === "monthly";
  const catchUp = data?.catch_up;
  const latest = data?.plans?.[0];
  const reviewExisting =
    data?.weekly_recovery ||
    data?.plans.some(
      (p) =>
        !["complete", "blocked", "stopped", "expired", "superseded"].includes(
          p.state,
        ),
    );
  return (
    <section className="weekly-card">
      <div className="weekly-overline">
        <span className="eyebrow">
          {`YOUR ${env.toUpperCase()} ${monthly ? "MONTH" : "WEEK"}`}
        </span>
        <Badge tone="light">
          {data?.archived_strategy
            ? "Archived strategy"
            : data?.settings_issue
              ? "Update settings"
              : cfg?.paused
                ? "Paused"
                : (cfg?.mode ?? "Set up")}
        </Badge>
      </div>
      <h2>{monthly ? `Month-end ${env} review` : `Weekly ${env} review`}</h2>
      <p>
        Reconcile the account and refresh market data to prepare proposed
        orders.
        {monthly &&
          " Manual catch-up is available for up to seven calendar days after the scheduled open."}
      </p>
      {latest && (
        <p>
          Latest plan: {latest.state.replaceAll("_", " ")} · {latest.message}
        </p>
      )}
      <div className="weekly-bottom">
        <button
          className="button light"
          disabled={act.isPending}
          onClick={() =>
            cfg &&
            !data?.archived_strategy &&
            !data?.settings_issue &&
            !reviewExisting
              ? act.mutate({
                  path: catchUp ? "/actions/catch-up" : "/actions/prepare",
                })
              : onPortfolio()
          }
        >
          {data?.settings_issue
            ? `Update ${label} settings`
            : data?.weekly_recovery
              ? "Review remaining trades"
              : reviewExisting
                ? `Review current ${env} plan`
                : data?.archived_strategy
                  ? `Choose a ${env} strategy`
                  : cfg
                    ? catchUp
                      ? "Prepare month-end catch-up"
                      : monthly
                        ? `Prepare month-end ${env} review`
                        : `Prepare weekly ${env} review`
                    : `Set up ${env} trading`}
          <ArrowRight size={16} />
        </button>
        <button className="text-link" onClick={onPortfolio}>
          Open Portfolio
        </button>
      </div>
      {act.error && <Notice error>{act.error.message}</Notice>}
      {act.isSuccess && (
        <p role="status">
          Preparation queued. Open Portfolio for the saved review; no orders
          submitted by preparation.
        </p>
      )}
    </section>
  );
}

function PaperStatusBadge({
  attention,
  children,
}: {
  attention: boolean;
  children: string;
}) {
  const Icon = attention ? CircleAlert : Check;
  return (
    <Badge tone={attention ? "amber" : "green"}>
      <Icon size={14} aria-hidden="true" />
      {children}
    </Badge>
  );
}

type YieldAudit = {
  roster: number;
  labeled: number;
  covered: number;
  filings?: number;
  complete_filings: number;
  anchors: string[];
  satellites: string[];
  size_ranks?: Record<string, number>;
  yield_ranks?: Record<string, number>;
  ranked_issuers?: number;
  net_share_reduction?: Record<string, { tag: string; value: number }>;
  ka: number;
  ks: number;
};

function isYieldAudit(value: unknown): value is YieldAudit {
  return (
    !!value &&
    typeof value === "object" &&
    "anchors" in value &&
    Array.isArray(value.anchors) &&
    "satellites" in value &&
    Array.isArray(value.satellites)
  );
}

function YieldReview({ plan, audit }: { plan: Plan; audit: YieldAudit }) {
  const exclusions = plan.excluded ?? [];
  const orders = new Map(plan.staged_orders?.map((o) => [o.symbol, o]));
  const names = new Set([
    ...plan.targets.map((t) => t.symbol),
    ...orders.keys(),
    ...plan.account.positions.map((p) => p.symbol),
  ]);
  return (
    <div className="card-body">
      <p>
        <strong>
          {audit.complete_filings} of {audit.roster} members with complete
          inputs
        </strong>{" "}
        · {audit.labeled} labeled · {audit.covered} with market data{" "}
        {audit.filings != null && <> · {audit.filings} with annual inputs</>}
      </p>
      <p>
        {audit.ranked_issuers != null && (
          <>
            {audit.ranked_issuers} companies ranked. One share class per
            company.{" "}
          </>
        )}
        Target cash {percent(Number(plan.cash_weight))}.{" "}
        {audit.ka
          ? `Retention cutoffs are size rank ${audit.ka} and yield rank ${audit.ks}.`
          : "Both baskets are selected afresh."}
      </p>
      <div
        className="table-scroll"
        role="region"
        aria-label="Reviewed holdings and orders"
        tabIndex={0}
      >
        <table>
          <thead>
            <tr>
              <th>Stock</th>
              <th>Basket</th>
              <th>Size rank</th>
              <th>Yield rank</th>
              {audit.net_share_reduction && <th>Net share reduction</th>}
              <th>Target</th>
              <th>Instruction</th>
            </tr>
          </thead>
          <tbody>
            {Array.from(names, (symbol) => {
              const target = plan.targets.find((t) => t.symbol === symbol);
              const order = orders.get(symbol);
              const reduction = audit.net_share_reduction?.[symbol];
              return (
                <tr key={symbol}>
                  <td>
                    {symbol}
                    <small>{target?.sector}</small>
                  </td>
                  <td>
                    {audit.anchors.includes(symbol)
                      ? "Anchor"
                      : audit.satellites.includes(symbol)
                        ? "Satellite"
                        : target
                          ? "Substitute"
                          : "Exit"}
                  </td>
                  <td>{audit.size_ranks?.[symbol] ?? "—"}</td>
                  <td>{audit.yield_ranks?.[symbol] ?? "—"}</td>
                  {audit.net_share_reduction && (
                    <td>
                      {reduction ? (
                        <>
                          {percent(reduction.value)}
                          <small>
                            {reduction.tag.includes("DilutedShares")
                              ? "Diluted average"
                              : reduction.tag.startsWith("Weighted") ||
                                  reduction.tag === "BasicCommonClassTotal"
                                ? "Annual average"
                                : "Year-end"}
                          </small>
                        </>
                      ) : (
                        "—"
                      )}
                    </td>
                  )}
                  <td>{percent(Number(target?.weight ?? 0))}</td>
                  <td>
                    {order
                      ? order.side === "buy"
                        ? `Buy ${money(order.notional!)}`
                        : `Sell ${order.qty} shares`
                      : "No order"}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <h4>Exclusions</h4>
      {exclusions.length ? (
        <ul>
          {exclusions.map((e, i) => (
            <li key={i}>
              <strong>{e.symbol}</strong> · {e.reason}
            </li>
          ))}
        </ul>
      ) : (
        <p>No exclusions recorded.</p>
      )}
    </div>
  );
}

function PaperPlanDetails({ plan: p }: { plan: Plan }) {
  const { live } = useEnvironment();
  const trades = p.changes.length;
  return (
    <DisclosureCard
      title="Plan details"
      summary={`${trades} proposed ${trades === 1 ? "trade" : "trades"} · Order instructions & notes`}
      open={p.state !== "broker_staged" && p.state !== "complete"}
    >
      <div className="card-body paper-plan-detail-body">
        <div
          className="table-scroll paper-plan-trades"
          role="region"
          aria-label="Proposed trades"
          tabIndex={0}
        >
          <table>
            <thead>
              <tr>
                <th>Stock</th>
                <th>Action</th>
                <th>Before</th>
                <th>Target</th>
                <th>
                  {p.staged_orders ? "Reference shares" : "Maximum shares"}
                </th>
                <th>Reference dollars</th>
              </tr>
            </thead>
            <tbody>
              {p.changes.map((c) => (
                <tr key={`${c.symbol}-${c.side}`}>
                  <td>
                    {c.symbol}
                    <small>{c.sector}</small>
                  </td>
                  <td>{c.side}</td>
                  <td>{percent(Number(c.before_weight))}</td>
                  <td>{percent(Number(c.target_weight))}</td>
                  <td>{c.quantity}</td>
                  <td>{money(c.max_notional)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {!p.changes.length && (
          <p>No orders are needed under this allocation.</p>
        )}
        {p.staged_orders && (
          <Notice>
            {p.staged_orders.length} instructions to stage:{" "}
            {p.staged_orders
              .map(
                (o) =>
                  `${o.side} ${o.symbol} ${o.notional ? money(o.notional) : `${o.qty} shares`}`,
              )
              .join(" · ")}
            .{" "}
            {p.deferred_buys?.length
              ? `Deferred buys: ${p.deferred_buys.map((o) => `${o.symbol} ${money(o.amount)}`).join(" · ")}. Prepare a fresh review when cash/capacity is available.`
              : live || p.config?.funding_policy === "paper_margin"
                ? "All reviewed dollar budgets are included. Margin may bridge sale proceeds."
                : "No sale-dependent buy amounts are included."}
          </Notice>
        )}
        {p.funding && (live || p.config?.funding_policy === "paper_margin") && (
          <Notice>
            Cash after all trades at reference prices:{" "}
            {money(p.funding.reference_cash_after)}.{" "}
            {live ? "Potential" : "Simulated"} debit if all buys fill before
            sells: {money(p.funding.debit_if_buys_fill_first)}. These are
            estimates; failed sells or price gaps can leave an overnight debit.
            No running app is required for accepted orders, and no automatic
            liquidation is scheduled.
          </Notice>
        )}
        {!!p.preparation_exclusions?.length && (
          <Notice>
            Unavailable for this review{" "}
            {p.preparation_exclusions
              .slice(0, 5)
              .map((entry) => entry.symbol)
              .join(", ")}
            {p.preparation_exclusions.length > 5 &&
              ` and ${p.preparation_exclusions.length - 5} more`}
            . See <strong>Signals, filings &amp; excluded stocks</strong> for
            details.
          </Notice>
        )}
        {p.notes.map((n) => (
          <p className="field-hint" key={n}>
            {n}
          </p>
        ))}
        <Notice>
          Free-source inputs remain exploratory. Inspect excluded stocks and
          filings.{" "}
          {p.staged_orders
            ? "Market buys use the displayed dollar budgets; actual shares and portfolio weights depend on fills. Closing Aperture does not cancel accepted orders. Deferred amounts require a fresh review."
            : "Buy quantities may shrink within the reviewed dollar/target/cash bounds; material changes require a fresh review."}
        </Notice>
      </div>
    </DisclosureCard>
  );
}

function PaperLayout({
  sections,
  children,
}: {
  sections: { id: string; label: string }[];
  children: ReactNode;
}) {
  const { label } = useEnvironment();
  const [menuOpen, setMenuOpen] = useState(false);
  return (
    <div className="paper-layout">
      <nav
        className="paper-section-nav"
        aria-label={`${label} portfolio sections`}
        onBlur={(event) => {
          if (!event.currentTarget.contains(event.relatedTarget)) {
            setMenuOpen(false);
          }
        }}
        onKeyDown={(event) => {
          if (event.key === "Escape" && menuOpen) {
            setMenuOpen(false);
            event.currentTarget.querySelector("button")?.focus();
          }
        }}
      >
        <p>On this page</p>
        <button
          className="paper-section-toggle"
          aria-expanded={menuOpen}
          aria-controls="paper-section-links"
          onClick={() => setMenuOpen(!menuOpen)}
        >
          Jump to section <ChevronDown size={16} aria-hidden="true" />
        </button>
        <ul id="paper-section-links">
          {sections.map(({ id, label }) => (
            <li key={id}>
              <button
                onClick={() => {
                  const section = document.getElementById(id);
                  if (!section) return;
                  const target =
                    section.querySelector<HTMLElement>(":scope > summary") ??
                    section;
                  setMenuOpen(false);
                  target.focus({ preventScroll: true });
                  section.scrollIntoView({ block: "start" });
                }}
              >
                {label}
              </button>
            </li>
          ))}
        </ul>
      </nav>
      <div className="paper-workspace">{children}</div>
    </div>
  );
}

export default function PaperWorkspace({ state }: { state: State }) {
  const { live, env, label } = useEnvironment();
  const [confirmation, setConfirmation] = useState("");
  const query = usePaper();
  const action = useAction();
  const rehearsing = useIsMutating({ mutationKey: ["live-rehearsal"] }) > 0;
  const data = query.data;
  const cfg = data?.config;
  const selectedStrategy = state.strategies.find(
    (s) => s.id === cfg?.strategy_id,
  );
  const monthly = data?.frequency === "monthly";
  const catchUp = data?.catch_up;
  const availableStrategies = state.strategies.filter((s) =>
    live ? s.live_enabled : s.paper_enabled,
  );
  const savedStrategyUnavailable =
    !!cfg && !availableStrategies.some((s) => s.id === cfg.strategy_id);
  const archivedStrategy = data?.archived_strategy;
  const settingsIssue = data?.settings_issue;
  const canPrepare =
    !savedStrategyUnavailable && !archivedStrategy && !settingsIssue;
  const needsApproval = !!cfg && canPrepare && !data?.approval;
  const canResume = cfg?.paused && canPrepare;
  const snap = data?.snapshot;
  const cash = usePaperCash(snap);
  const accountCash = cash.balance?.cash;
  const providers = useQuery({
    queryKey: ["providers"],
    queryFn: () =>
      api<{
        watchlist: { symbols: string[]; start: string };
        paper_default_symbols?: string[];
      }>("/providers"),
  });
  const [editing, setEditing] = useState(false);
  const [draftStrategy, setDraftStrategy] = useState<string>();
  const strategyId =
    draftStrategy ??
    (savedStrategyUnavailable
      ? ""
      : (cfg?.strategy_id ?? availableStrategies[0]?.id ?? ""));
  const draftRecipe = availableStrategies.find((s) => s.id === strategyId);
  const indexOnly = draftRecipe?.paper_sp500_only;
  const [chosenUniverse, setUniverse] = useState<
    "sp500" | "sp500_plus" | "custom"
  >("sp500");
  const universe = indexOnly ? "sp500" : chosenUniverse;
  useEffect(() => {
    setDraftStrategy(undefined);
    setUniverse(
      cfg
        ? cfg.universe === "sp500"
          ? cfg.supplements?.length
            ? "sp500_plus"
            : "sp500"
          : "custom"
        : "sp500",
    );
  }, [cfg?.hash, editing]);
  const [selected, setSelected] = useState("");
  const [confirmedAdjustment, setConfirmedAdjustment] = useState<string | null>(
    null,
  );
  const [acknowledgedPlan, setAcknowledgedPlan] = useState<string | null>(null);
  const p = data?.plans?.find((p) => p.id === selected) ?? data?.plans?.[0];
  const ack = !!p && acknowledgedPlan === p.id;
  const planArchived =
    p && !state.strategies.some((s) => s.id === p.strategy.id);
  const planUnavailable =
    p &&
    !planArchived &&
    !availableStrategies.some((s) => s.id === p.strategy.id);
  const canUsePlan = canPrepare && !planArchived && !planUnavailable;
  const latest = data?.plans?.[0];
  const weeklyRecovery = data?.weekly_recovery;
  const adjustment = data?.fill_check?.adjustment_review;
  const unfinished = data?.orders.filter(
    (o) =>
      o.plan_id === latest?.id &&
      o.state !== "filled" &&
      terminalOrderStates.includes(o.state),
  );
  const canReviewRemaining =
    !!unfinished?.length &&
    !!latest &&
    ["blocked", "stopped", "expired", "complete"].includes(latest.state) &&
    data?.orders.every((o) => terminalOrderStates.includes(o.state));
  const references = new Map(
    data?.plans.flatMap((plan) =>
      plan.changes.map(
        (change) =>
          [
            `${plan.id}:${change.symbol}:${change.side}`,
            Number(change.reference_price),
          ] as const,
      ),
    ),
  );
  const orderHistory = (data?.orders ?? [])
    .map((order) => {
      const date = new Date(order.broker?.submitted_at ?? "");
      return { order, submittedAt: Number.isNaN(date.getTime()) ? null : date };
    })
    .sort(
      (a, b) =>
        (b.submittedAt?.getTime() ?? 0) - (a.submittedAt?.getTime() ?? 0),
    );
  const sections = [
    { id: "paper-account", label: "Account overview" },
    { id: "paper-policy", label: "Strategy & policy" },
  ];
  if (needsApproval)
    sections.push({ id: "paper-approval", label: "Strategy approval" });
  if (cfg)
    sections.push({
      id: "paper-review",
      label: monthly ? "Month-end review" : "Weekly review",
    });
  if (snap)
    sections.push(
      { id: "paper-positions", label: "Current positions" },
      { id: "paper-open-orders", label: "Open broker orders" },
    );
  if (orderHistory.length)
    sections.push({ id: "paper-order-lifecycle", label: "Order lifecycle" });
  if (snap)
    sections.push({ id: "paper-performance", label: "Account performance" });
  if (data?.events?.length)
    sections.push({ id: "paper-activity", label: `${label} activity` });
  useEffect(() => {
    setAcknowledgedPlan(null);
    setConfirmation("");
  }, [p?.id, p?.state]);
  const workerFresh =
    data?.worker_ready !== false &&
    !!data?.worker_seen &&
    Date.now() - new Date(data.worker_seen).getTime() < 20000;
  const executionIssue = archivedStrategy
    ? "Strategy archived"
    : settingsIssue
      ? `Update ${env} settings`
      : !cfg
        ? `${label} setup needed`
        : cfg.paused
          ? "Execution paused"
          : cfg.mode === "automatic" && !data?.approval?.allow_automatic
            ? "Automatic mode needs approval"
            : null;
  if (query.isPending)
    return (
      <div className="card loading" role="status">
        Loading {env} workspace…
      </div>
    );
  function save(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    action.mutate({
      path: "/config",
      body: {
        strategy_id: f.get("strategy_id"),
        mode: f.get("mode"),
        execution: "broker_market",
        funding_policy: live ? "live_staging" : "paper_margin",
        universe: universe === "custom" ? "custom" : "sp500",
        symbols: (universe === "sp500" ? "" : String(f.get("symbols")))
          .split(/[\s,]+/)
          .filter(Boolean),
        data_start: f.get("data_start"),
        max_drift: cfg?.max_drift ?? "0.03",
      },
    });
  }
  return (
    <PaperLayout sections={sections}>
      <div className="page-heading">
        <h1 id="paper-account" tabIndex={-1}>
          {label} portfolio
        </h1>
        <button
          className="button secondary"
          disabled={action.isPending || (live && !data?.connected)}
          onClick={() => action.mutate({ path: "/actions/sync" })}
        >
          <RefreshCw size={16} />
          Refresh {env} account
        </button>
      </div>
      {live && <LiveConnection connected={!!data?.connected} />}
      <MarginStatus {...cash} />
      {snap && (
        <Notice
          error={
            !!query.refreshError ||
            !Number.isFinite(Date.parse(snap.checked_at)) ||
            Date.now() - Date.parse(snap.checked_at) > 90000
          }
        >
          <strong>
            {query.refreshError ||
            !Number.isFinite(Date.parse(snap.checked_at)) ||
            Date.now() - Date.parse(snap.checked_at) > 90000
              ? "Orders and positions may be stale."
              : "Broker snapshot."}
          </strong>{" "}
          Orders and positions checked{" "}
          {new Date(snap.checked_at).toLocaleString()}. Cash checked{" "}
          {new Date(
            cash.balance?.checked_at ?? snap.checked_at,
          ).toLocaleString()}
          .
          {query.pendingLive &&
            " Checking outstanding Live orders every 30 seconds while this view is open."}
          {query.refreshError &&
            " Refresh failed. Verify outstanding orders directly at Alpaca."}
          {Number(snap.recent_funding_reserve) > 0 && (
            <>
              {" "}
              Funding held in reserve: {money(snap.recent_funding_reserve!)}.
            </>
          )}
        </Notice>
      )}
      {query.error && <Notice error>{query.error.message}</Notice>}
      {query.launchError && (
        <Notice error>
          Automatic broker fill check could not be queued:{" "}
          {query.launchError.message}. Refresh the {env} account before
          preparing another rebalance.
        </Notice>
      )}
      {action.error && <Notice error>{action.error.message}</Notice>}
      {action.isSuccess && (
        <Notice>
          {action.variables?.path.endsWith("/approve") &&
          action.data?.state === "broker_staged"
            ? "Alpaca acceptance confirmed. You may close Aperture; accepted orders remain active. Check actual fills next time you open the platform."
            : "Action saved or queued. Check the current status below and task progress in Activity."}
        </Notice>
      )}
      {data?.last_error && <Notice error>{data.last_error}</Notice>}
      {data?.cancellation && (
        <Notice error={data.cancellation.status === "attention"}>
          {data.cancellation.message}
        </Notice>
      )}
      {data?.fill_check && (
        <Notice error={data.fill_check.status === "attention"}>
          <strong>Broker fill check: {data.fill_check.status}</strong>{" "}
          {data.fill_check.checked_at
            ? `Checked ${new Date(data.fill_check.checked_at).toLocaleString()}. `
            : "Checking is required before another rebalance. "}
          {[
            ...Object.entries(data.fill_check.counts).map(
              ([status, count]) => `${count} ${status}`,
            ),
            ...data.fill_check.issues,
          ].join(" · ")}
        </Notice>
      )}
      {live && data?.connected && !workerFresh && (
        <Notice error>
          Live submission is unavailable while the cancellation worker is
          offline or delayed. Check open orders and fills directly at Alpaca.
          Restart Aperture if needed.
        </Notice>
      )}
      {data?.roster_notice && (
        <Notice>
          <strong>S&amp;P 500 · {data.roster_notice.session}</strong>
          {(data.roster_notice.added.length > 0 ||
            data.roster_notice.removed.length > 0) && (
            <p>
              Membership updated automatically. Added{" "}
              {data.roster_notice.added.join(", ") || "none"}. Removed{" "}
              {data.roster_notice.removed.join(", ") || "none"}.
            </p>
          )}
          {data.roster_notice.exit_symbols.length > 0 && (
            <p>
              Held for exit only — {data.roster_notice.exit_symbols.join(", ")}.
            </p>
          )}
          {data.roster_notice.upcoming.map((e) => (
            <div key={e.effective + e.action + e.symbol}>
              Upcoming {e.effective} ·{" "}
              {e.action === "Addition" ? "Adding" : "Removing"} {e.symbol}
            </div>
          ))}
        </Notice>
      )}
      {data?.membership_update && (
        <Notice>
          <strong>S&P 500 membership changed.</strong> Added:{" "}
          {data.membership_update.added.join(", ") || "none"}. Removed:{" "}
          {data.membership_update.removed.join(", ") || "none"}.{" "}
          {data.membership_update.backfill_dataset_id
            ? "New-member history was captured in Data. "
            : "Inspect the backfill task in Activity. "}
          Trading settings stay frozen until you adopt the roster and obtain new
          matching approval.
          <button
            className="button secondary"
            disabled={
              !canPrepare ||
              action.isPending ||
              (!!data.membership_update.added.length &&
                !data.membership_update.backfill_dataset_id)
            }
            onClick={() =>
              action.mutate({
                path: "/membership/apply",
                body: { reference: data.membership_update!.reference },
              })
            }
          >
            Use updated roster in settings
          </button>
        </Notice>
      )}
      {adjustment && (
        <Notice>
          <strong>Review broker adjustments</strong>
          <p>
            Compare the activity references and account changes below with
            Alpaca.
          </p>
          <ul>
            {adjustment.activities.map((entry) => (
              <li key={entry.id}>
                {entry.date} · {entry.activity_type} {entry.symbol}{" "}
                {entry.net_amount && money(entry.net_amount)} ·{" "}
                <code>{entry.id}</code>
              </li>
            ))}
          </ul>
          <p>
            Cash adjustment {money(adjustment.cash)}.
            {Object.entries(adjustment.positions).map(([symbol, qty]) => (
              <span key={symbol}>
                {" "}
                {symbol} {Number(qty) > 0 ? "+" : ""}
                {Number(qty)} shares.
              </span>
            ))}
          </p>
          <label className="check-label">
            <input
              type="checkbox"
              checked={confirmedAdjustment === adjustment.reference}
              onChange={(e) =>
                setConfirmedAdjustment(
                  e.target.checked ? adjustment.reference : null,
                )
              }
            />
            I verified at Alpaca that these activities explain the account
            changes.
          </label>
          <button
            className="button secondary"
            disabled={
              confirmedAdjustment !== adjustment.reference || action.isPending
            }
            onClick={() =>
              action.mutate({
                path: "/adjustments/confirm",
                body: { acknowledge: true, reference: adjustment.reference },
              })
            }
          >
            Confirm broker adjustments
          </button>
        </Notice>
      )}
      {canPrepare && (weeklyRecovery || !!unfinished?.length) && (
        <Notice>
          {weeklyRecovery
            ? `Some weekly instructions remain unfinished. Prepare a new review for ${shortDate(weeklyRecovery.execute_session)} using current holdings and prices. The new review requires your approval.`
            : data?.frequency === "weekly"
              ? "Some weekly instructions remain unfinished. Refresh and resolve outstanding orders or account discrepancies before requesting recovery. If the recovery window has closed, prepare the next regular weekly review."
              : "Some orders finished without filling completely. Reconcile open or uncertain orders before preparing a fresh review."}
          {(weeklyRecovery || data?.frequency !== "weekly") && (
            <button
              className="button secondary"
              disabled={
                (!weeklyRecovery && !canReviewRemaining) ||
                action.isPending ||
                data?.fill_check?.status === "checking"
              }
              onClick={() =>
                action.mutate(
                  weeklyRecovery
                    ? {
                        path: `/plans/${weeklyRecovery.plan_id}/recover`,
                        body: { acknowledge: true },
                      }
                    : { path: "/actions/prepare" },
                )
              }
            >
              Review remaining trades
            </button>
          )}
        </Notice>
      )}
      {data && (
        <div
          className="paper-status"
          role="group"
          aria-label={`${label} status`}
        >
          <PaperStatusBadge attention={!workerFresh}>
            {workerFresh
              ? data?.worker_busy
                ? "Worker busy"
                : "Worker online"
              : "Worker unavailable or delayed"}
          </PaperStatusBadge>
          <PaperStatusBadge attention={!!executionIssue}>
            {executionIssue ??
              (cfg?.mode === "automatic" ? "Automatic mode" : "Manual mode")}
          </PaperStatusBadge>
          {cfg && canPrepare && (
            <PaperStatusBadge attention={!data.approval}>
              {data.approval
                ? `Strategy approved for ${env}`
                : "Strategy approval needed"}
            </PaperStatusBadge>
          )}
        </div>
      )}
      {snap ? (
        <>
          <div className="card portfolio-summary">
            <div>
              <span className="eyebrow">{env.toUpperCase()} ACCOUNT VALUE</span>
              <strong>{money(snap.equity)}</strong>
            </div>
            <div>
              <Badge>
                USD · {label}
                {live &&
                  snap.account_suffix &&
                  ` · •••• ${snap.account_suffix}`}
              </Badge>
              <p>{snap.source ?? `Alpaca ${env} broker`}</p>
              <p>
                Last checked {new Date(snap.checked_at).toLocaleString()}.
                Startup checks owned orders automatically. Refresh to reconcile
                subsequent broker changes.
              </p>
            </div>
          </div>
          <div className="paper-cash-grid">
            <div className="card">
              <h3>Account cash</h3>
              <strong>{money(accountCash ?? snap.cash)}</strong>
              {Number(accountCash) < 0 && (
                <p>
                  Check open sells at Alpaca and review any debit that remains
                  after they finish.
                </p>
              )}
            </div>
            <div className="card">
              <h3>
                {live || cfg?.funding_policy === "paper_margin"
                  ? `${label} buying power`
                  : "Conservative spendable cash"}
              </h3>
              <strong>
                {money(
                  live || cfg?.funding_policy === "paper_margin"
                    ? (snap.buying_power ?? "0")
                    : snap.spendable_cash,
                )}
              </strong>
              <p>
                {live || cfg?.funding_policy === "paper_margin"
                  ? "Broker-reported regular buying power; orders remain subject to Alpaca checks."
                  : "Before the policy cash reserve and order-level checks."}
              </p>
            </div>
            <div className="card">
              <h3>Unsettled sale proceeds</h3>
              <strong>{money(snap.unsettled_sales)}</strong>
              <p>
                {live || cfg?.funding_policy === "paper_margin"
                  ? `Shown separately; ${env} margin can bridge funding before sales settle.`
                  : "Reserved until the next exchange session."}
              </p>
            </div>
          </div>
          {snap.issues.map((n) => (
            <Notice error key={n}>
              {n}
            </Notice>
          ))}
        </>
      ) : live ? null : (
        <div className="card">
          <Empty
            title="Connect your paper workspace"
            action={
              <button
                className="button"
                onClick={() => action.mutate({ path: "/actions/sync" })}
              >
                Check configured paper account
              </button>
            }
          >
            Your private paper keys are read locally. Begin with a read-only
            refresh, then choose a strategy and review its risk policy.
          </Empty>
        </div>
      )}
      <section
        className="card paper-policy"
        id="paper-policy"
        aria-labelledby="paper-policy-title"
        tabIndex={-1}
      >
        <div className="card-header">
          <div>
            <h2 id="paper-policy-title">Strategy & operating policy</h2>
            <p>
              Strategy and policy changes require matching {env} approval.
              Weekly S&amp;P 500 membership updates apply automatically. Use a
              dedicated long-only stock account.
            </p>
          </div>
          {cfg && (
            <button
              className="button small secondary"
              onClick={() => setEditing(!editing)}
              aria-expanded={editing}
            >
              {editing ? "Close settings" : "Edit settings"}
            </button>
          )}
        </div>
        <div className="card-body">
          {archivedStrategy && (
            <Notice>
              {archivedStrategy} is archived. Choose an available strategy in
              settings to prepare new {env} reviews or orders.
            </Notice>
          )}
          {settingsIssue && <Notice>{settingsIssue}</Notice>}
          {!cfg || editing ? (
            <form className="form" onSubmit={save} key={cfg?.hash ?? "new"}>
              <label>
                {label} strategy
                <select
                  name="strategy_id"
                  required
                  value={strategyId}
                  onChange={(e) => setDraftStrategy(e.target.value)}
                >
                  <option value="" disabled>
                    Choose a strategy
                  </option>
                  {availableStrategies.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.name} · v{s.version}
                      {s.frequency === "monthly" && " · Month-end"}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Rebalance mode
                <select name="mode" defaultValue={cfg?.mode ?? "manual"}>
                  <option value="manual">
                    Manual — approve each prepared rebalance
                  </option>
                  {!live && (
                    <option value="automatic">
                      Automatic — prepare and stage while Aperture is open
                    </option>
                  )}
                </select>
              </label>
              <label>
                Stock universe
                <select
                  value={universe}
                  disabled={indexOnly}
                  onChange={(e) =>
                    setUniverse(
                      e.target.value as "sp500" | "sp500_plus" | "custom",
                    )
                  }
                >
                  <option value="sp500">S&P 500 only</option>
                  <option value="sp500_plus">S&P 500 + custom list</option>
                  <option value="custom">Custom list only</option>
                </select>
              </label>
              {indexOnly && (
                <Notice>
                  {draftRecipe.name} uses the S&P 500 only.{" "}
                  {draftRecipe.requires_filing_signals ? (
                    <>
                      Original annual SEC filings inform the rankings. Each
                      company gets at most one share class and a 6% target
                      weight limit.
                    </>
                  ) : draftRecipe.requires_insider_research ||
                    draftRecipe.requires_filed_shares ? (
                    <>
                      Review weekly. Rebalance on the first review of each month
                      or when a holding loses eligibility. Sizing uses original
                      SEC filings.
                      {draftRecipe.requires_insider_research &&
                        " Preparation also checks Form 4 disclosures."}
                    </>
                  ) : (
                    <>
                      Refit quarterly and rebalance weekly. The 6% stock cap
                      applies separately to each share class.
                    </>
                  )}
                </Notice>
              )}
              {universe !== "sp500" && (
                <label>
                  {universe === "sp500_plus"
                    ? "Additional stock symbols"
                    : "US stock universe"}
                  <textarea
                    name="symbols"
                    key={universe}
                    required
                    defaultValue={(universe === "sp500_plus"
                      ? (cfg?.supplements ?? [])
                      : (cfg?.symbols ??
                        providers.data?.paper_default_symbols ??
                        providers.data?.watchlist.symbols ??
                        [])
                    ).join(" ")}
                    placeholder="AAPL MSFT … SPY"
                  />
                </label>
              )}
              <label>
                Backfill history starts
                <input
                  name="data_start"
                  type="date"
                  required
                  defaultValue={cfg?.data_start ?? "2016-01-04"}
                />
              </label>
              <p className="field-hint">
                <strong>Shared Research and {label} allocation policy</strong>
                <br />
                {allocationPolicySummary(state.allocation_policy)}
              </p>
              <Notice>
                {live ? (
                  "Manual Market DAY orders use real money. Targets use equity and retain a cash reserve. Margin only bridges timing. Fills can differ from estimates and failed sales can leave an interest-bearing debit. Review actual cash after execution."
                ) : (
                  <>
                    Broker-staged Market DAY orders execute in the next regular
                    session while your Mac may be off. There is no price cap:
                    actual fill prices, shares and weights can differ from
                    references. Buys use fixed dollar budgets and paper margin
                    buying power so buys and sells can be staged together. A
                    simulated debit can remain overnight if sales fail or fall
                    short. Saving replaces a legacy limit or cash-funded policy
                    and requires matching paper approval.
                  </>
                )}
              </Notice>
              <button className="button" disabled={action.isPending}>
                Save {env} settings
              </button>
            </form>
          ) : (
            <>
              <div className="paper-policy-summary">
                <div className="paper-strategy-name">
                  <h3>
                    {archivedStrategy ??
                      selectedStrategy?.name ??
                      cfg.strategy_id}
                  </h3>
                  <Badge>v{cfg.strategy_version}</Badge>
                </div>
                <dl className="paper-facts">
                  <div>
                    <dt>Rebalance</dt>
                    <dd>
                      {monthly
                        ? "Month-end"
                        : selectedStrategy?.requires_insider_research ||
                            selectedStrategy?.requires_filed_shares
                          ? "Monthly or eligibility change"
                          : "Weekly"}{" "}
                      · {cfg.mode === "automatic" ? "Automatic" : "Manual"}
                    </dd>
                  </div>
                  <div>
                    <dt>Universe</dt>
                    <dd>{cfg.symbols.length - 1} stocks</dd>
                  </div>
                  <div>
                    <dt>Order type</dt>
                    <dd>
                      {cfg.execution_version === `${env}-broker-market-day-v1`
                        ? "Broker-staged Market DAY"
                        : `${percent(Number(cfg.max_drift))} legacy limit price band`}
                    </dd>
                  </div>
                  <div>
                    <dt>Funding</dt>
                    <dd>
                      {live
                        ? "Margin for staging only"
                        : cfg.funding_policy === "paper_margin"
                          ? "Paper margin"
                          : "Cash-funded"}
                    </dd>
                  </div>
                </dl>
                <p>
                  {live
                    ? "Cash-sized targets. Sales can fill late or fail and leave a real debit."
                    : cfg.funding_policy === "paper_margin"
                      ? "Buys and sells can be staged together. A simulated debit can remain overnight."
                      : "Buys that depend on sale proceeds are deferred."}
                </p>
              </div>
              <div className="paper-policy-limits">
                <h3>Portfolio limits</h3>
                <dl className="paper-facts">
                  <div>
                    <dt>Max positions</dt>
                    <dd>{cfg.policy.positions}</dd>
                  </div>
                  <div>
                    <dt>Per-stock cap</dt>
                    <dd>{percent(Number(cfg.policy.max_weight))}</dd>
                  </div>
                  <div>
                    <dt>Sector cap</dt>
                    <dd>{percent(Number(cfg.policy.sector_cap))}</dd>
                  </div>
                  <div>
                    <dt>Target cash floor</dt>
                    <dd>{percent(Number(cfg.policy.cash_reserve))}</dd>
                  </div>
                </dl>
              </div>
              <details className="details paper-policy-details">
                <summary>Rebalance timing & account requirements</summary>
                <p>
                  Use a dedicated long-only stock {env} account. Planned
                  starting balance {live ? "$30,000" : "$100,000"}. Refresh for
                  the actual balance.
                </p>
                {!archivedStrategy && (
                  <p>
                    {monthly
                      ? "Ideally, prepare at month-end after the final session’s data is available and stage before the next regular open. If you miss it, prepare a manual catch-up after a later session’s data is available, for an open within seven calendar days of the originally scheduled open."
                      : selectedStrategy?.variant_of
                        ? "Prepare and approve after data is available for the final trading session of the week and before the next regular open. Automatic preparation uses the same window and requires separate approval."
                        : cfg.execution_version ===
                            `${env}-broker-market-day-v1`
                          ? "Prepare and approve outside market hours. Keep Aperture open until every instruction is confirmed accepted at Alpaca, then you may close the app. Closing does not cancel broker-held orders. The next launch checks actual fills before another rebalance."
                          : cfg.mode === "automatic"
                            ? "Automatic weekly preparation runs after the week’s final market close and submits in the next regular session, only under explicit automatic paper approval. Keep the worker running through execution and any settlement wait."
                            : "Manual mode: prepare after a completed close, inspect the plan and separately approve the following session’s paper orders. Keep Aperture running through fills and settlement."}
                  </p>
                )}
                {!!cfg.exit_symbols?.length && (
                  <p>
                    Exit-only holdings: {cfg.exit_symbols.join(", ")}. They can
                    be reduced, and are excluded from new-buy ranking.
                  </p>
                )}
              </details>
            </>
          )}
        </div>
        {cfg && (
          <div className="card-body paper-policy-controls">
            <h3>Execution controls</h3>
            <div className="paper-controls">
              <button
                className="button secondary"
                disabled={canResume && data?.cancellation?.status === "pending"}
                onClick={() =>
                  action.mutate({
                    path: canResume ? "/actions/resume" : "/actions/stop",
                  })
                }
              >
                {canResume
                  ? "Resume approved execution"
                  : "Stop future submissions"}
              </button>
              <button
                className="button secondary"
                disabled={data?.cancellation?.status === "pending"}
                onClick={() => action.mutate({ path: "/actions/cancel" })}
              >
                Stop & cancel Aperture orders
              </button>
              {data?.approval && (
                <button
                  className="text-link"
                  onClick={() => action.mutate({ path: "/revoke" })}
                >
                  Revoke strategy approval
                </button>
              )}
            </div>
            <p className="field-hint">
              Cancellation applies to Aperture orders. Fills may occur before
              the broker confirms cancellation. Check open orders and fills
              directly at Alpaca if confirmation is delayed.
            </p>
          </div>
        )}
      </section>
      {cfg && needsApproval && (
        <Approval
          key={cfg.hash}
          cfg={cfg}
          connected={!!snap}
          onApprove={(body) => action.mutate({ path: "/approval", body })}
          busy={action.isPending}
          monthly={monthly}
        />
      )}
      {data?.approval && (
        <Notice>
          <ShieldCheck size={16} />
          {archivedStrategy
            ? `Historical ${env} approval recorded`
            : `${label} approval recorded`}{" "}
          {new Date(data.approval.created_at).toLocaleString()}.{" "}
          {!archivedStrategy &&
            `Automatic execution: ${data.approval.allow_automatic ? "permitted" : "not permitted"}. `}
          {!data.hidden_strategy && data.approval.rationale}
        </Notice>
      )}
      {cfg && (
        <section
          className="card paper-review"
          id="paper-review"
          aria-labelledby="paper-review-title"
          tabIndex={-1}
        >
          <div className="card-header">
            <h2 id="paper-review-title">
              {monthly ? "Your month-end review" : "Your weekly review"}
            </h2>
            {!archivedStrategy && (
              <button
                className="button"
                disabled={
                  !canPrepare ||
                  action.isPending ||
                  data?.fill_check?.status === "checking"
                }
                onClick={() =>
                  action.mutate({
                    path: catchUp ? "/actions/catch-up" : "/actions/prepare",
                  })
                }
              >
                {catchUp
                  ? "Prepare month-end catch-up"
                  : monthly
                    ? `Prepare month-end ${env} review`
                    : `Prepare weekly ${env} review`}
                <ArrowRight size={16} aria-hidden="true" />
              </button>
            )}
          </div>
          <div className="card-body">
            <div className="paper-review-workflow">
              <div>
                <h3>Prepare the plan</h3>
                <p>
                  Preparation reconciles fills, refreshes stock membership and
                  market data, and saves a review.
                </p>
              </div>
              <div>
                <h3>Review &amp; approve</h3>
                <p>
                  Aperture confirms acceptance at Alpaca, which handles accepted
                  orders while the app is closed.
                </p>
              </div>
            </div>
            {data?.automatic_status && (
              <p className="paper-review-mode">{data.automatic_status}</p>
            )}
            {catchUp && (
              <Notice>
                Manual catch-up is available for the {catchUp.decision_session}{" "}
                month-end signal and targets the {catchUp.execute_session}{" "}
                regular open.
              </Notice>
            )}
            {p &&
              data?.quote_waits?.plan_id === p.id &&
              data.quote_waits.reasons.length > 0 && (
                <Notice>
                  Waiting quotes for affected stocks; other approved targets can
                  proceed after each fill. {data.quote_waits.reasons.join(" ")}
                </Notice>
              )}
            {p ? (
              <>
                <div className="paper-plan-summary">
                  <label className="paper-plan-picker">
                    Saved {env} plan
                    <select
                      value={p.id}
                      onChange={(e) => {
                        setSelected(e.target.value);
                        setAcknowledgedPlan(null);
                        setConfirmation("");
                      }}
                    >
                      {data?.plans?.map((plan) => (
                        <option key={plan.id} value={plan.id}>
                          {plan.hidden_strategy
                            ? "Hidden strategy"
                            : plan.strategy.name}{" "}
                          · {plan.decision_session} ·{" "}
                          {plan.state.replaceAll("_", " ")}
                        </option>
                      ))}
                    </select>
                  </label>
                  <div className="paper-plan-status">
                    <Badge
                      tone={
                        [
                          "blocked",
                          "expired",
                          "stopped",
                          "waiting_reconciliation",
                          "waiting_settlement",
                        ].includes(p.state)
                          ? "amber"
                          : ["broker_staged", "complete"].includes(p.state)
                            ? "green"
                            : ""
                      }
                    >
                      {p.state.replaceAll("_", " ")}
                    </Badge>
                    <p>{p.message}</p>
                  </div>
                  <dl className="paper-facts">
                    <div>
                      <dt>Signals after close</dt>
                      <dd>{shortDate(p.decision_session)}</dd>
                    </div>
                    <div>
                      <dt>Regular-session execution</dt>
                      <dd>{shortDate(p.execute_session)}</dd>
                    </div>
                    <div>
                      <dt>Target cash</dt>
                      <dd>{percent(Number(p.cash_weight))}</dd>
                    </div>
                    <div>
                      <dt>Frozen account value</dt>
                      <dd>{money(p.account.equity)}</dd>
                    </div>
                  </dl>
                  <p className="paper-plan-source">
                    <strong>Data snapshot</strong> {p.dataset_name}
                  </p>
                </div>
                {planArchived && (
                  <Notice>
                    {p.hidden_strategy ? "This strategy" : p.strategy.name} is
                    archived. This saved plan remains available for review.
                  </Notice>
                )}
                {planUnavailable && (
                  <Notice>
                    {p.strategy.name} is unavailable for {label} trading. This
                    saved plan remains available for review.
                  </Notice>
                )}
                {p.catch_up && (
                  <Notice>
                    Manual catch-up for the missed{" "}
                    {p.catch_up.original_execution_session} open. Orders use
                    reconciled holdings and {p.catch_up.reference_session}{" "}
                    closing prices. Aim to rebalance at month-end.
                  </Notice>
                )}
                {p.batch_status && p.state !== "prepared" && (
                  <Notice
                    error={
                      !!p.batch_status.unresolved || !!p.batch_status.unsent
                    }
                  >
                    {p.batch_status.accepted} accepted and open ·{" "}
                    {p.batch_status.filled} filled · {p.batch_status.unsent}{" "}
                    unsent · {p.batch_status.unresolved} unresolved ·{" "}
                    {p.batch_status.ended} other terminal outcomes
                  </Notice>
                )}
                {p.stage_before && p.state === "prepared" && (
                  <Notice error={!!p.deadline_passed}>
                    {p.deadline_passed
                      ? "Staging window closed. The cutoff was"
                      : "Start staging before"}{" "}
                    <strong>
                      {new Date(p.stage_before).toLocaleString(undefined, {
                        timeZoneName: "short",
                      })}
                    </strong>{" "}
                    for this batch. Unexpected delays can still interrupt
                    submissions.
                  </Notice>
                )}
                <TradingReports key={`reports-${p.id}`} plan={p} />
                <PaperPlanDetails key={p.id} plan={p} />
                {live &&
                  canUsePlan &&
                  p.state === "prepared" &&
                  !!p.staged_orders?.length && (
                    <LiveRehearsal
                      key={[
                        p.id,
                        p.deadline_passed,
                        snap?.account_key,
                        snap?.checked_at,
                        cfg?.hash,
                        cfg?.paused,
                        data?.approval?.id,
                        workerFresh,
                      ].join("/")}
                      id={p.id}
                      disabled={action.isPending}
                    />
                  )}
                {canUsePlan && p.state === "prepared" && (
                  <div className="validation-actions">
                    <label className="check-label">
                      <input
                        type="checkbox"
                        checked={ack}
                        onChange={(e) =>
                          setAcknowledgedPlan(e.target.checked ? p.id : null)
                        }
                      />
                      {p.staged_orders?.length === 0
                        ? "I reviewed the plan and confirm there are no orders to stage."
                        : live
                          ? "I reviewed these real Market DAY orders and accept price gaps, partial fills and potential margin interest."
                          : p.staged_orders
                            ? `I reviewed this plan and approve its Market DAY PAPER orders. I accept price gaps, fixed dollar buys and ${live || p.config?.funding_policy === "paper_margin" ? "paper margin use, including a possible overnight debit" : "the deferred amounts shown"}.`
                            : "I reviewed this plan and approve its following-session PAPER orders within the displayed policy and price bounds."}
                    </label>
                    {live && (
                      <label className="live-phrase">
                        Type STAGE LIVE {p.id.slice(0, 8)} to confirm this
                        review
                        <input
                          autoComplete="off"
                          value={confirmation}
                          onChange={(e) => setConfirmation(e.target.value)}
                        />
                      </label>
                    )}
                    <button
                      className="button"
                      disabled={
                        (live &&
                          (rehearsing ||
                            !workerFresh ||
                            confirmation !== `STAGE LIVE ${p.id.slice(0, 8)}` ||
                            !!p.deferred_buys?.length)) ||
                        !!p.deadline_passed ||
                        !ack ||
                        !data?.approval ||
                        !!cfg.paused ||
                        action.isPending
                      }
                      onClick={() =>
                        action.mutate({
                          path: `/plans/${p.id}/approve`,
                          body: live
                            ? { acknowledge: ack, confirmation }
                            : { acknowledge: ack },
                        })
                      }
                    >
                      {p.staged_orders?.length === 0
                        ? "Close review without orders"
                        : action.isPending && p.staged_orders
                          ? "Confirming acceptance at Alpaca…"
                          : p.staged_orders
                            ? live
                              ? "Submit real orders to Alpaca"
                              : "Approve & stage at Alpaca"
                            : `Approve ${env} rebalance`}
                    </button>
                  </div>
                )}
                {canUsePlan &&
                  p.state === "blocked" &&
                  p.message.toLowerCase().includes("quote") && (
                    <div className="validation-actions">
                      <label className="check-label">
                        <input
                          type="checkbox"
                          checked={ack}
                          onChange={(e) =>
                            setAcknowledgedPlan(e.target.checked ? p.id : null)
                          }
                        />
                        I rechecked this frozen plan. Retry its quote validation
                        under the same bounds, retaining confirmed fills.
                      </label>
                      <button
                        className="button"
                        disabled={
                          !ack ||
                          action.isPending ||
                          !data?.approval ||
                          !!cfg.paused
                        }
                        onClick={() =>
                          action.mutate({
                            path: `/plans/${p.id}/retry-quote`,
                            body: { acknowledge: ack },
                          })
                        }
                      >
                        Recheck quotes & resume this plan
                      </button>
                    </div>
                  )}
                {!p.hidden_strategy && (
                  <details className="details">
                    <summary>Signals, filings & excluded stocks</summary>
                    {isYieldAudit(p.factor_coverage) ? (
                      <YieldReview audit={p.factor_coverage} plan={p} />
                    ) : (
                      <SignalAudit
                        strategyId={p.strategy.variant_of ?? p.strategy.id}
                        fundamental={[
                          "quality",
                          "quality_value",
                          "value_momentum",
                        ].includes(p.strategy.id)}
                        decisions={[
                          {
                            session: p.decision_session,
                            execute_session: p.execute_session,
                            eligible: p.signals?.length ?? 0,
                            factor_coverage: p.factor_coverage,
                            signals: p.signals,
                            exclusions: p.excluded,
                          },
                        ]}
                      />
                    )}
                  </details>
                )}
                <button
                  className="button small secondary"
                  onClick={() => download(`${env}-plan-${p.id}.json`, p)}
                >
                  <Download size={15} />
                  Export frozen {env} plan
                </button>
                <p className="digest">Source fingerprint: {p.source_digest}</p>
              </>
            ) : (
              <p className="paper-review-empty">No saved {env} plans yet.</p>
            )}
          </div>
        </section>
      )}
      {snap && (
        <section
          className="card"
          id="paper-positions"
          aria-labelledby="paper-positions-title"
          tabIndex={-1}
        >
          <div className="card-header">
            <div>
              <h2 id="paper-positions-title">Current positions</h2>
              <p>
                Broker records are authoritative. Refresh after manual account
                changes.
              </p>
            </div>
            <Badge>{snap.positions.length} positions</Badge>
          </div>
          {snap.positions.length ? (
            <div
              className="table-scroll"
              role="region"
              aria-label="Current position holdings"
              tabIndex={0}
            >
              <table>
                <thead>
                  <tr>
                    <th>Stock</th>
                    <th>Shares</th>
                    <th>Market value</th>
                    <th>Weight</th>
                    <th>Unrealized P/L</th>
                  </tr>
                </thead>
                <tbody>
                  {snap.positions.map((position) => {
                    const pnl = Number(position.unrealized_pl);
                    return (
                      <tr key={position.symbol}>
                        <td>{position.symbol}</td>
                        <td>{position.qty}</td>
                        <td>{money(position.market_value)}</td>
                        <td>
                          {percent(
                            Number(position.market_value) / Number(snap.equity),
                          )}
                        </td>
                        <td
                          className={
                            pnl > 0
                              ? "positive"
                              : pnl < 0
                                ? "paper-loss"
                                : undefined
                          }
                        >
                          {pnl > 0 ? "+" : ""}
                          {money(pnl)}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="card-body">
              No stock positions at the last account check.
            </p>
          )}
        </section>
      )}
      {snap && (
        <DisclosureCard
          id="paper-open-orders"
          title="Open broker orders"
          summary={
            snap.open_orders.length
              ? `${snap.open_orders.length} open at last account check`
              : "None at last account check"
          }
        >
          {snap.open_orders.length ? (
            <div
              className="table-scroll"
              role="region"
              aria-label="Current broker orders"
              tabIndex={0}
            >
              <table>
                <thead>
                  <tr>
                    <th>Stock</th>
                    <th>Side</th>
                    <th>Status</th>
                    <th>Filled / requested</th>
                  </tr>
                </thead>
                <tbody>
                  {snap.open_orders.map((o) => (
                    <tr key={o.id}>
                      <td>{o.symbol}</td>
                      <td>{o.side}</td>
                      <td>{o.status}</td>
                      <td>
                        {o.filled_qty} shares /{" "}
                        {o.notional
                          ? money(o.notional)
                          : `${o.qty ?? "—"} shares`}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="card-body">
              No open broker orders at the last check.
            </p>
          )}
        </DisclosureCard>
      )}
      {data && !!orderHistory.length && (
        <DisclosureCard
          id="paper-order-lifecycle"
          title={`${label} order lifecycle`}
          summary={`${orderHistory.length} recorded · ${data.uncertain_order_ids?.length ? `${data.uncertain_order_ids.length} uncertain` : "Fills, prices & broker status"}`}
        >
          <p className="card-body">
            Partial, rejected and uncertain orders remain in this record across
            restarts.
          </p>
          <div
            className="table-scroll"
            role="region"
            aria-label={`Recorded ${env} orders`}
            tabIndex={0}
          >
            <table>
              <thead>
                <tr>
                  <th>Stock</th>
                  <th aria-sort="descending">Submitted</th>
                  <th>Action</th>
                  <th>Status</th>
                  <th>Order type</th>
                  <th>Requested</th>
                  <th>Filled</th>
                  <th>Average fill</th>
                  <th>Reference price</th>
                  <th>Fill vs reference</th>
                  <th>Client reference</th>
                </tr>
              </thead>
              <tbody>
                {orderHistory.map(({ order: o, submittedAt }) => (
                  <tr key={o.client_id}>
                    <td>{o.symbol}</td>
                    <td>
                      {submittedAt ? (
                        <time dateTime={submittedAt.toISOString()}>
                          {submittedAt.toLocaleString()}
                        </time>
                      ) : (
                        "Unavailable"
                      )}
                    </td>
                    <td>{o.side}</td>
                    <td>
                      {o.state === "closed_unconfirmed"
                        ? "Closed after review"
                        : o.state === "not_sent"
                          ? "Unsent"
                          : o.state}
                      <small>{o.resolution?.reason ?? o.broker?.reason}</small>
                    </td>
                    <td>
                      {o.request.type === "market" ? "Market DAY" : "Limit DAY"}
                    </td>
                    <td>
                      {o.request.notional
                        ? money(o.request.notional)
                        : `${o.request.qty ?? "—"} shares`}
                    </td>
                    <td>{o.broker?.filled_qty ?? "0"}</td>
                    <td>
                      {o.broker?.filled_avg_price
                        ? money(o.broker.filled_avg_price)
                        : "—"}
                    </td>
                    <td>
                      {references.get(`${o.plan_id}:${o.symbol}:${o.side}`)
                        ? money(
                            references.get(
                              `${o.plan_id}:${o.symbol}:${o.side}`,
                            )!,
                          )
                        : "—"}
                    </td>
                    <td>
                      {references.get(`${o.plan_id}:${o.symbol}:${o.side}`) &&
                      o.broker?.filled_avg_price
                        ? percent(
                            Number(o.broker.filled_avg_price) /
                              references.get(
                                `${o.plan_id}:${o.symbol}:${o.side}`,
                              )! -
                              1,
                            true,
                          )
                        : "—"}
                    </td>
                    <td>
                      <code>{o.client_id}</code>
                      {data.uncertain_order_ids?.includes(o.client_id) && (
                        <button
                          className="text-link"
                          disabled={action.isPending}
                          onClick={() => {
                            if (
                              window.confirm(
                                `Check ${o.client_id}, cash and positions directly at Alpaca first. Close this reference if Aperture confirms it is still absent after the DAY window?`,
                              )
                            ) {
                              action.mutate({
                                path: `/orders/${o.client_id}/close-uncertain`,
                                body: { acknowledge: true },
                              });
                            }
                          }}
                        >
                          Review uncertain order
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </DisclosureCard>
      )}
      {snap && <PaperPerformance />}
      {!!data?.events?.length && (
        <DisclosureCard
          id="paper-activity"
          title={`${label} activity`}
          summary="Latest account and order events"
        >
          <div className="card-body">
            {data.events.slice(0, 20).map((e) => (
              <p key={e.id}>
                <small>{new Date(e.created_at).toLocaleString()}</small>
                <br />
                {e.message}
              </p>
            ))}
          </div>
        </DisclosureCard>
      )}
    </PaperLayout>
  );
}
function Approval({
  cfg,
  connected,
  onApprove,
  busy,
  monthly,
}: {
  cfg: Config;
  connected: boolean;
  onApprove: (body: unknown) => void;
  busy: boolean;
  monthly: boolean;
}) {
  const [ack, setAck] = useState(false);
  const { env, live } = useEnvironment();
  const phrase = `APPROVE ${env.toUpperCase()} ${cfg.strategy_id} ${cfg.strategy_version}`;
  return (
    <section
      className="card"
      id="paper-approval"
      aria-labelledby="paper-approval-title"
      tabIndex={-1}
    >
      <div className="card-header">
        <div>
          <span className="eyebrow">YOUR EXPLICIT DECISION</span>
          <h2 id="paper-approval-title">Approve this strategy for {env} use</h2>
          <p>
            Approval binds this strategy version, risk policy, universe and
            checked {env} account.
          </p>
        </div>
      </div>
      <form
        className="form card-body"
        onSubmit={(e) => {
          e.preventDefault();
          const f = new FormData(e.currentTarget);
          onApprove({
            config_hash: cfg.hash,
            confirmation: f.get("confirmation"),
            rationale: f.get("rationale"),
            acknowledge_limits: ack,
            allow_automatic: f.get("allow_automatic") === "on",
          });
        }}
      >
        <Notice>
          Research results do not prove profitability. Historical membership,
          departed stocks, annual-filing timing/share basis and static sectors
          remain limited.{" "}
          {live
            ? "This authorizes a strategy for a dedicated Live account. Each real batch requires separate confirmation. Market orders have no price cap and failed sales can cause margin interest."
            : "This permission manages the dedicated paper account’s approved universe. No live approval is included."}
          {!live &&
            cfg.execution_version === `${env}-broker-market-day-v1` &&
            ` This policy stages Market DAY orders before the open without a price cap. Fills can gap beyond references. ${cfg.funding_policy === "paper_margin" ? "Paper margin may fund buys before sales fill, and a simulated debit can remain overnight. The cash reserve is a reference target, not a guaranteed final balance." : "Buy dollar budgets use available cash; sale-dependent amounts remain deferred."}`}
        </Notice>
        <label>
          Approval rationale
          <textarea
            name="rationale"
            minLength={10}
            maxLength={2000}
            required
            placeholder="Record the research and validation you reviewed, risks and reasons for this strategy."
          />
        </label>
        <label>
          Type {phrase}
          <input
            name="confirmation"
            autoComplete="off"
            required
            pattern={phrase}
            placeholder={phrase}
          />
        </label>
        <label className="check-label">
          <input
            type="checkbox"
            checked={ack}
            onChange={(e) => setAck(e.target.checked)}
          />
          I accept these research/data limits and the displayed policy for this
          dedicated, long-only {env.toUpperCase()} account
          {live
            ? ", including real losses and possible margin interest"
            : cfg.funding_policy === "paper_margin"
              ? ", including simulated margin and possible overnight debit"
              : ", without margin borrowing"}
          .
        </label>
        {!live && (
          <label className="check-label">
            <input type="checkbox" name="allow_automatic" />
            Also permit automatic {monthly ? "month-end" : "weekly"} PAPER
            preparation and staging under this exact policy while Aperture is
            open.
          </label>
        )}
        <button className="button" disabled={!connected || !ack || busy}>
          Record {env} strategy approval
        </button>
      </form>
    </section>
  );
}

function LiveConnection({ connected }: { connected: boolean }) {
  const client = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function connect(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const fields = new FormData(form);
    setError("");
    setBusy(true);
    form.reset();
    try {
      // Keep secrets out of mutation caches, URLs and local storage.
      await api("/live/connection", {
        key: fields.get("key"),
        secret: fields.get("secret"),
      });
      await Promise.all(
        ["live", "state"].map((key) =>
          client.invalidateQueries({ queryKey: [key] }),
        ),
      );
    } catch (e) {
      setError(e instanceof Error ? e.message : "Connection failed.");
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="card live-connection">
      <div className="card-header">
        <div>
          <span className="eyebrow">LIVE · REAL MONEY</span>
          <h2>{connected ? "Alpaca Live" : "Connect Alpaca Live"}</h2>
          <p>
            Manual trading only. Connecting starts a read-only account refresh.
            Every rebalance requires separate confirmation.
          </p>
        </div>
        <Badge>{connected ? "Keys saved" : "Not connected"}</Badge>
      </div>
      <details className="card-body details" open={!connected}>
        <summary>
          {connected
            ? "Replace keys for the same account"
            : "Live API credentials"}
        </summary>
        <form className="form" onSubmit={connect} autoComplete="off">
          <p>
            Generate a key pair in the Live account on your Alpaca dashboard.
            Aperture stores it in macOS Keychain. Your Paper keys stay separate.
          </p>
          <label>
            Live API key ID
            <input
              type="password"
              name="key"
              minLength={8}
              maxLength={256}
              required
              autoComplete="off"
            />
          </label>
          <label>
            Live secret key
            <input
              name="secret"
              type="password"
              required
              minLength={8}
              maxLength={256}
              autoComplete="new-password"
            />
          </label>
          <button className="button" disabled={busy}>
            {busy ? "Verifying account…" : "Verify & save Live keys"}
          </button>
          {error && <Notice error>{error}</Notice>}
        </form>
      </details>
    </section>
  );
}

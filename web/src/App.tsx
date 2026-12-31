import { useEffect, useState } from "react";
import { NavLink, useLocation, useNavigate } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import {
  Activity,
  ArrowRight,
  ArrowUpRight,
  Check,
  Download,
  Leaf,
  LoaderCircle,
  ShieldCheck,
} from "lucide-react";
import { api, download, money, percent, shortDate } from "./api";
import {
  Badge,
  DisclosureCard,
  Empty,
  MarginStatus,
  MetricStrip,
  Notice,
  Step,
  TextLink,
} from "./components";
import { StrategyDialog, TaskDialog } from "./dialogs";
import Research from "./Research";
import MarketData from "./MarketData";
import DatasetUpdates from "./DatasetUpdates";
import FilingAudit from "./FilingAudit";
import SectorCoverage from "./Sectors";
import HistoricalIssuers from "./HistoricalIssuers";
import {
  isMembershipBackfill,
  isPaperSnapshot,
  savedSnapshotGroups,
  snapshotName,
  aliasActionGaps,
  mergerActionGaps,
  reviewedActionCorrections,
} from "./snapshots";
import PaperWorkspace, {
  TradingEnvironment,
  useEnvironment,
  PaperWeekly,
  useDailyPaperPerformance,
  usePaperCash,
} from "./Paper";
import {
  FundamentalsPanel,
  FundamentalDetails,
  SignalAudit,
} from "./Fundamentals";
import {
  AccountPerformance,
  AccountSwitch,
  PerformancePage,
  type RangeProps,
} from "./Performance";
import { performancePath } from "./TradingReports";
import type { Period, Review, State, Strategy } from "./types";
import ResearchManager, { DeleteResearchButton } from "./ResearchManager";
import WorkspaceReset from "./WorkspaceReset";

const tabs = [
  ["/", "Overview"],
  ["/performance", "Performance"],
  ["/research", "Research"],
  ["/portfolio", "Paper"],
  ["/live", "Live"],
  ["/activity", "Activity"],
  ["/data", "Data"],
];

export default function App() {
  const navigate = useNavigate();
  const location = useLocation();
  const [dialog, setDialog] = useState<"backtest" | "review" | null>(null);
  const [strategy, setStrategy] = useState<string>();
  const [info, setInfo] = useState<Strategy | null>(null);
  const [period, setPeriod] = useState<Period>("All");
  const [toast, setToast] = useState("");
  const query = useQuery({
    queryKey: ["state"],
    queryFn: () => api<State>("/state"),
    refetchInterval: (q) =>
      q.state.data?.jobs.some(
        (j) => j.state === "queued" || j.state === "running",
      )
        ? 1000
        : 10000,
  });
  const state = query.data;
  useDailyPaperPerformance(state?.account.snapshot?.account_key);
  useDailyPaperPerformance(state?.live_snapshot?.account_key, "live");
  const route = tabs.some(([path]) => path === location.pathname)
    ? location.pathname
    : "/";
  const monitoring = route === "/" || route === "/performance";
  const account =
    monitoring &&
    new URLSearchParams(location.search).get("account") === "paper"
      ? "paper"
      : "live";
  const snapshot =
    account === "live" ? state?.live_snapshot : state?.account.snapshot;
  const researchOnly = !state?.live_snapshot && !state?.account.snapshot;
  function tabPath(path: string) {
    if (path === "/performance")
      return performancePath(route === "/portfolio" ? "paper" : account);
    if (path === "/" && account === "paper") return "/?account=paper";
    return path;
  }
  useEffect(() => {
    window.scrollTo(0, 0);
  }, [location.pathname]);
  function start(kind: "review" | "backtest", id?: string) {
    if (!state?.datasets.length) {
      navigate("/data");
      setToast("Download research data to begin.");
      return;
    }
    setStrategy(id);
    setDialog(kind);
  }
  return (
    <div className="app">
      <a
        className="skip-link"
        href="#main"
        onClick={(e) => {
          e.preventDefault();
          document.getElementById("main")?.focus();
        }}
      >
        Skip to content
      </a>
      <header className="topbar">
        <div className="topbar-inner">
          <NavLink to="/" className="brand" aria-label="Aperture home">
            <span className="brand-mark">A</span>
            <span>
              aperture<span className="brand-dot">.</span>
            </span>
          </NavLink>
          <nav aria-label="Main navigation">
            {tabs.map(([path, title]) => (
              <NavLink end={path === "/"} to={tabPath(path)} key={path}>
                {title}
              </NavLink>
            ))}
          </nav>
          <div className="environment">
            <span className="status-dot" />
            Local <span className="environment-divider" />
            <Badge>
              {route === "/performance" &&
              new URLSearchParams(location.search).get("view") === "compare"
                ? "Live + Paper"
                : route === "/live" ||
                    (monitoring &&
                      account === "live" &&
                      !(route === "/" && researchOnly))
                  ? "Live · Real money"
                  : route === "/portfolio" ||
                      (monitoring &&
                        account === "paper" &&
                        !(route === "/" && researchOnly))
                    ? "Paper"
                    : "Research"}
            </Badge>
          </div>
        </div>
      </header>
      <main id="main" tabIndex={-1}>
        {toast && (
          <div className="toast" role="status">
            <span>{toast}</span>
            <button
              onClick={() => setToast("")}
              aria-label="Dismiss notification"
            >
              ×
            </button>
          </div>
        )}
        {!state ? (
          query.isError ? (
            <Notice error>
              Couldn’t reach the local service. Start Aperture and try again.{" "}
              <button className="text-link" onClick={() => query.refetch()}>
                Retry connection
              </button>
            </Notice>
          ) : (
            <div className="loading full" role="status">
              <LoaderCircle size={22} className="spin" />
              Opening your workspace…
            </div>
          )
        ) : (
          <>
            {query.isError && (
              <Notice error>
                The connection was interrupted. Showing the last saved
                workspace; actions may need a retry.
              </Notice>
            )}
            {state.jobs.some(
              (j) => j.state === "running" || j.state === "queued",
            ) && (
              <div className="job-banner" role="status">
                <LoaderCircle className="spin" size={16} />
                <span>
                  Working in the background. Your workspace remains available.
                </span>
                <button
                  className="text-link"
                  onClick={() => navigate("/activity")}
                >
                  View progress <ArrowRight size={14} />
                </button>
              </div>
            )}
            {monitoring && (
              <TradingEnvironment value={account}>
                {route === "/performance" ? (
                  <PerformancePage
                    liveKey={state.live_snapshot?.account_key}
                    paperKey={state.account.snapshot?.account_key}
                    accountKey={snapshot?.account_key}
                    period={period}
                    setPeriod={setPeriod}
                  />
                ) : (
                  <Overview
                    period={period}
                    setPeriod={setPeriod}
                    state={state}
                    onPrepare={() => start("review")}
                    onResearch={() => navigate("/research")}
                    onData={() => navigate("/data")}
                    onPortfolio={() =>
                      navigate(account === "live" ? "/live" : "/portfolio")
                    }
                  />
                )}
              </TradingEnvironment>
            )}
            {route === "/research" && (
              <Research
                state={state}
                onRun={(id) => start("backtest", id)}
                onInfo={setInfo}
                onData={() => navigate("/data")}
              />
            )}
            {route === "/live" && (
              <TradingEnvironment value="live">
                <PaperWorkspace key="live" state={state} />
              </TradingEnvironment>
            )}
            {route === "/portfolio" && (
              <Portfolio state={state} onPrepare={() => start("review")} />
            )}
            {route === "/activity" && (
              <ActivityPage
                state={state}
                onResearch={(id) => navigate(`/research?run=${id}`)}
                onReview={(id) => navigate(`/portfolio?review=${id}`)}
                onData={() => navigate("/data")}
              />
            )}
            {route === "/data" && <DataPage state={state} />}
            {(dialog === "backtest" || dialog === "review") && (
              <TaskDialog
                key={`${dialog}-${strategy}`}
                kind={dialog}
                state={state}
                initial={strategy}
                onClose={() => setDialog(null)}
                onQueued={() => {
                  setToast(
                    "Task submitted. Activity shows its current status; saved results stay available.",
                  );
                  navigate("/activity");
                }}
              />
            )}
            {info && (
              <StrategyDialog strategy={info} onClose={() => setInfo(null)} />
            )}
          </>
        )}
      </main>
      <footer>
        <span>Aperture</span>
        <span>Local research workspace · v{state?.version ?? "0.1.0"}</span>
      </footer>
    </div>
  );
}

function Overview({
  state,
  onPrepare,
  onResearch,
  onData,
  onPortfolio,
  period,
  setPeriod,
}: RangeProps & {
  state: State;
  onPrepare: () => void;
  onResearch: () => void;
  onData: () => void;
  onPortfolio: () => void;
}) {
  const { env, label, live } = useEnvironment();
  const snapshot = live ? state.live_snapshot : state.account.snapshot;
  const researchOnly = !state.live_snapshot && !state.account.snapshot;
  const navigate = useNavigate();
  const connected = !!snapshot;
  const latest = state.reviews[0];
  const cash = usePaperCash(snapshot);
  return (
    <>
      <div className="hero">
        <div>
          <span className="eyebrow">
            <span className="tiny-line" /> THE WEEKLY VIEW
          </span>
          <h1>
            Your week, in focus<span>.</span>
          </h1>
          <AccountSwitch />
        </div>
        <div className="portfolio-value">
          <span>
            {researchOnly ? "Planning capital" : label + " portfolio value"}{" "}
            <Badge>USD</Badge>
          </span>
          <strong>
            {snapshot
              ? money(snapshot.equity)
              : researchOnly
                ? money(state.account.planning_capital)
                : "—"}
          </strong>
          <small>
            {connected
              ? `${label} · ${snapshot?.source ?? "Alpaca"} · last synced ${new Date(snapshot!.checked_at).toLocaleString()}`
              : researchOnly
                ? "Research only · No brokerage account connected"
                : "No " + env + " snapshot yet"}
          </small>
          <MarginStatus {...cash} />
        </div>
      </div>
      {connected ? (
        <AccountPerformance
          summary
          accountKey={snapshot.account_key}
          period={period}
          setPeriod={setPeriod}
        />
      ) : (
        <section className="card overview-performance">
          <MetricStrip account />
          <div className="performance-empty">
            <span className="empty-chart-icon">
              <Activity size={25} />
            </span>
            <div>
              <h3>{label} performance</h3>
              <p>Connect or refresh the {env} account to see returns here.</p>
            </div>
            <button
              className="button small secondary"
              onClick={researchOnly ? onResearch : onPortfolio}
            >
              {researchOnly
                ? "Explore research"
                : "Open " + label + " portfolio"}{" "}
              <ArrowUpRight size={14} />
            </button>
          </div>
        </section>
      )}
      <div className="overview-grid">
        {connected ? (
          <PaperWeekly
            key={env + snapshot.account_key}
            onPortfolio={onPortfolio}
          />
        ) : (
          <section className="weekly-card">
            <div className="weekly-overline">
              <span className="eyebrow">YOUR NEXT STEP</span>
            </div>
            <div className="weekly-title">
              <span className="weekly-icon">
                <Leaf size={24} />
              </span>
              <h2>
                {latest
                  ? "Allocation review ready"
                  : "Prepare an allocation review"}
              </h2>
            </div>
            <p>
              {latest
                ? `Your ${latest.strategy.name} review is saved. Inspect the targets, cash allocation and exclusions before taking the next step.`
                : "Use the latest market data to calculate signals and build a target allocation."}
            </p>
            <div className="weekly-bottom">
              <button
                className="button light"
                onClick={
                  latest
                    ? () =>
                        navigate(
                          "/portfolio?review=" + encodeURIComponent(latest.id),
                        )
                    : onPrepare
                }
              >
                {latest ? "View allocation review" : "Prepare weekly review"}
                <ArrowRight size={16} />
              </button>
              <span>Read-only · No orders submitted</span>
            </div>
          </section>
        )}
        <section className="card readiness">
          <div className="card-header">
            <div>
              <h2>Your workspace</h2>
            </div>
            <ShieldCheck size={21} />
          </div>
          <div className="card-body">
            <Step
              complete={state.datasets.length > 0}
              title="Download research data"
              detail={
                state.datasets.length
                  ? `${state.datasets.length} saved snapshots`
                  : "Get market prices and SEC filings"
              }
            />
            <Step
              complete={state.runs.length > 0}
              title="Test an existing strategy"
              detail={
                state.runs.length
                  ? `${state.runs.length} reproducible experiments saved`
                  : "Explore strategies and their input requirements"
              }
            />
            <Step
              complete={state.reviews.length > 0}
              title="Review a target allocation"
              detail="A plan is separate from permission to trade"
            />
            <TextLink onClick={onData}>Manage your data</TextLink>
          </div>
        </section>
      </div>
    </>
  );
}

function DataPage({ state }: { state: State }) {
  const [showOlder, setShowOlder] = useState(false);
  const { research, paper, other } = savedSnapshotGroups(state.datasets);
  const latest = [research, paper].filter((dataset) => dataset !== undefined);
  const preparingData = state.jobs.some(
    (job) =>
      [
        "download",
        "fundamentals",
        "dataset_update",
        "sector_update",
        "dated_sector_update",
        "annual_signal_update",
        "insider_research_update",
        "patient_holders_update",
        "macro_factors_update",
      ].includes(job.kind) &&
      (job.state === "queued" || job.state === "running"),
  );
  const hasDownload = state.datasets.some(
    (d) => d.metadata?.provider === "alpaca",
  );
  const visible = showOlder ? [...latest, ...other] : latest;
  return (
    <>
      <div className="page-heading">
        <h1>Data</h1>
        {state.datasets.length > 0 && <ResearchManager category="Datasets" />}
      </div>
      <DatasetUpdates
        datasets={state.datasets}
        preparing={preparingData}
        strategies={state.strategies}
      />
      <MarketData open={!hasDownload} />
      {!preparingData && <FundamentalsPanel datasets={state.datasets} />}
      {!!state.datasets.length && (
        <>
          <div className="section-heading">
            <h2>Saved snapshots</h2>
          </div>
          <div className="dataset-list">
            {visible.map((dataset) => {
              const unavailable = Object.keys(
                dataset.metadata?.unavailable_symbols ?? {},
              ).length;
              const filingHistory = dataset.metadata?.annual_signal_history;
              const filingCoverage = state.strategies.flatMap((strategy) => {
                const entry = filingHistory?.coverage[strategy.id];
                return entry?.worst
                  ? [{ strategy, entry, worst: entry.worst }]
                  : [];
              });
              return (
                <article className="card dataset-card" key={dataset.id}>
                  <div className="card-header">
                    <div>
                      <div className="inline">
                        <h2>{snapshotName(dataset)}</h2>
                        {dataset === research ? (
                          <Badge>Latest research</Badge>
                        ) : dataset === paper ? (
                          <Badge>Latest trading</Badge>
                        ) : isMembershipBackfill(dataset) ? (
                          <Badge>Membership backfill</Badge>
                        ) : isPaperSnapshot(dataset) ? (
                          <Badge>Earlier trading capture</Badge>
                        ) : null}
                        <Badge
                          tone={
                            dataset.kind === "synthetic" ? "amber" : "green"
                          }
                        >
                          {dataset.kind === "synthetic"
                            ? "Synthetic practice"
                            : dataset.metadata?.provider === "alpaca"
                              ? "Downloaded · Alpaca SIP"
                              : "Imported · as-traded declared"}
                        </Badge>
                      </div>
                      <p>
                        {dataset.symbol_count} symbols ·{" "}
                        {dataset.row_count.toLocaleString()} rows ·{" "}
                        {shortDate(dataset.start)} – {shortDate(dataset.end)}
                      </p>
                      {unavailable > 0 && (
                        <p>{unavailable} securities with input limitations</p>
                      )}
                    </div>
                    <div className="heading-actions">
                      <DeleteResearchButton
                        kind="dataset"
                        id={dataset.id}
                        name={`${snapshotName(dataset)} snapshot ${dataset.id.slice(0, 8)}`}
                      />
                      <button
                        className="icon-button"
                        aria-label={`Export ${dataset.name} metadata`}
                        onClick={() =>
                          window.location.assign(
                            `/api/datasets/${dataset.id}/metadata`,
                          )
                        }
                      >
                        <Download size={18} />
                      </button>
                    </div>
                  </div>
                  {dataset.metadata?.validation_issues?.length ? (
                    <div className="card-body">
                      {dataset.metadata.validation_issues.map((reason) => (
                        <Notice error key={reason}>
                          {reason}
                        </Notice>
                      ))}
                    </div>
                  ) : null}
                  <details className="snapshot-details">
                    <summary>Snapshot details</summary>
                    <div className="card-body">
                      <p className="data-source">
                        <strong>Source</strong> {dataset.source}
                      </p>
                      {filingHistory && filingCoverage.length > 0 && (
                        <div>
                          <h3>Annual filing signal coverage</h3>
                          <p>
                            Prepared through {filingHistory.through}. Coverage
                            checks earnings, diluted EPS,{" "}
                            {filingHistory.version ===
                              "original-annual-signal-facts-v4" ||
                            filingHistory.version ===
                              "original-annual-signal-facts-v5"
                              ? "comparable share counts"
                              : "asset growth"}{" "}
                            and dividend history{" "}
                            {filingHistory.audit_format
                              ? "across the saved decision dates"
                              : "since January 2024"}
                            . Non-payers count when their data is complete.
                          </p>
                          <ul>
                            {filingCoverage.map(
                              ({ strategy, entry, worst }) => (
                                <li key={strategy.id}>
                                  {strategy.name}
                                  {" · "}
                                  {worst.covered}/{worst.eligible} (
                                  {(100 * worst.fraction).toFixed(1)}%) on{" "}
                                  {worst.date}
                                  {" · "}
                                  {entry.below_95}/{entry.decisions} decisions
                                  below 95%
                                </li>
                              ),
                            )}
                          </ul>
                          {filingHistory.audit_format && (
                            <FilingAudit
                              id={dataset.id}
                              strategies={filingCoverage.map(
                                (row) => row.strategy,
                              )}
                              corrections={filingHistory.corrections ?? 0}
                              skipped={filingHistory.skipped ?? 0}
                            />
                          )}
                        </div>
                      )}
                      {unavailable > 0 && (
                        <Notice>
                          {unavailable} securities have dated input limitations,
                          including historical payment dates. Total-return and
                          cash-flow modes have different requirements.
                          Coverage-limited research records every exclusion;
                          strict full-index calculations require complete
                          inputs. See coverage below for reasons.
                        </Notice>
                      )}
                      {!!aliasActionGaps(dataset).length && (
                        <Notice>
                          Historical ticker transitions still need
                          corporate-action reconciliation:{" "}
                          {aliasActionGaps(dataset).join(", ")}. Their affected
                          periods are excluded in coverage-limited research.
                        </Notice>
                      )}
                      {!!mergerActionGaps(dataset).length && (
                        <Notice>
                          Merger consideration still needs verified recipient,
                          ratio or valuation terms:{" "}
                          {mergerActionGaps(dataset).join(", ")}. These affected
                          dates cannot be simulated at an assumed zero recovery.
                        </Notice>
                      )}
                      {!!reviewedActionCorrections(dataset).length && (
                        <details className="details">
                          <summary>
                            Reviewed corporate actions ·{" "}
                            {reviewedActionCorrections(dataset).length} verified
                            corrections
                          </summary>
                          <p>
                            Dated primary sources reconcile these corporate
                            actions. Captured provider inputs and filings are
                            retained in the metadata export.
                          </p>
                          <ul>
                            {reviewedActionCorrections(dataset).map(
                              (action) => (
                                <li
                                  key={`${action.symbol}-${action.effective}`}
                                >
                                  <strong>
                                    {action.symbol} · {action.effective}
                                  </strong>
                                  <p>
                                    {action.basis}{" "}
                                    <a
                                      href={action.url}
                                      target="_blank"
                                      rel="noreferrer"
                                    >
                                      Primary filing
                                    </a>
                                  </p>
                                </li>
                              ),
                            )}
                          </ul>
                        </details>
                      )}
                      <HistoricalIssuers dataset={dataset} />
                      <SectorCoverage dataset={dataset} />
                      {dataset.metadata?.fundamentals && (
                        <FundamentalDetails
                          data={dataset.metadata.fundamentals}
                        />
                      )}
                      <details className="details">
                        <summary>Coverage, symbols & limitations</summary>
                        <p>{dataset.symbols.join(" · ")}</p>
                        {dataset.metadata?.coverage && (
                          <div className="table-scroll">
                            <table>
                              <thead>
                                <tr>
                                  <th>Stock</th>
                                  <th>Bars</th>
                                  <th>Missing sessions</th>
                                  <th>Coverage</th>
                                </tr>
                              </thead>
                              <tbody>
                                {dataset.metadata.coverage.map((row) => (
                                  <tr key={row.symbol}>
                                    <td>{row.symbol}</td>
                                    <td>
                                      {row.rows} / {row.expected}
                                    </td>
                                    <td>{row.missing_count}</td>
                                    <td>
                                      {row.rows
                                        ? `${row.start} – ${row.end}`
                                        : "No prices returned"}
                                      {row.reason && (
                                        <small>{row.reason}</small>
                                      )}
                                    </td>
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                          </div>
                        )}
                        {dataset.warnings.map((w) => (
                          <p key={w}>{w}</p>
                        ))}
                        <p className="digest">
                          Source fingerprint: {dataset.digest}
                        </p>
                      </details>
                    </div>
                  </details>
                </article>
              );
            })}
          </div>
        </>
      )}
      {!!other.length && (
        <button
          className="button secondary snapshot-archive-toggle"
          onClick={() => setShowOlder(!showOlder)}
          aria-expanded={showOlder}
        >
          {showOlder
            ? "Hide other snapshots"
            : `Show other snapshots (${other.length})`}
        </button>
      )}
      <DisclosureCard title="Research and trading data">
        <div className="card-body notes-list">
          <h3>Which stocks should I start with?</h3>
          <p>
            Start with the full S&P 500. Additional symbols supplement the
            index; SPY is reserved for comparisons. One download includes
            current and recorded historical members; backtests apply dated
            membership automatically within supported coverage. Public
            historical rosters and delisted-security coverage still need
            independent verification.
          </p>
          <h3>What about automatic downloads?</h3>
          <p>
            Paper and Live share matching market and filing captures.
            Preparation refreshes S&P membership, backfills new members and
            updates prices and required SEC filings. Trading preparation needs
            no separate Data download. Membership changes pause for your review
            and new approval. Keep Aperture open through preparation and
            confirmed order acceptance; Alpaca then holds the orders while your
            Mac is off.
          </p>
        </div>
      </DisclosureCard>
      <WorkspaceReset />
    </>
  );
}

function Portfolio({
  state,
  onPrepare,
}: {
  state: State;
  onPrepare: () => void;
}) {
  const location = useLocation();
  const [tab, setTab] = useState(
    new URLSearchParams(location.search).has("review") ? "research" : "paper",
  );
  return (
    <>
      <div className="subnav" role="tablist" aria-label="Portfolio sections">
        <button
          role="tab"
          aria-selected={tab === "paper"}
          onClick={() => setTab("paper")}
        >
          Paper portfolio
        </button>
        <button
          role="tab"
          aria-selected={tab === "research"}
          onClick={() => setTab("research")}
        >
          Research allocations
        </button>
      </div>
      {tab === "paper" ? (
        <PaperWorkspace state={state} />
      ) : (
        <ResearchAllocations state={state} onPrepare={onPrepare} />
      )}
    </>
  );
}

function ResearchAllocations({
  state,
  onPrepare,
}: {
  state: State;
  onPrepare: () => void;
}) {
  const location = useLocation();
  const [selected, setSelected] = useState(
    new URLSearchParams(location.search).get("review") ?? "",
  );
  const id = state.reviews.some((r) => r.id === selected)
    ? selected
    : state.reviews[0]?.id;
  const review = useQuery({
    queryKey: ["review", id],
    queryFn: () => api<Review>(`/results/${id}`),
    enabled: !!id,
  });
  return (
    <>
      <div className="page-heading">
        <div>
          <span className="eyebrow">FROM IDEAS TO ALLOCATIONS</span>
          <h1>Research allocations</h1>
          <p>
            Explore target allocations before a strategy is approved to trade.
          </p>
        </div>
        <div className="heading-actions">
          <ResearchManager category="Allocation reviews" />
          <button className="button" onClick={onPrepare}>
            Prepare weekly review <ArrowRight size={16} />
          </button>
        </div>
      </div>
      <div className="card portfolio-summary">
        <div>
          <span className="eyebrow">PLANNING CAPITAL</span>
          <strong>{money(state.account.planning_capital)}</strong>
        </div>
        <div>
          <Badge>Research only</Badge>
          <p>
            Research targets use planning capital. Actual account holdings and
            orders appear in Paper portfolio.
          </p>
        </div>
      </div>
      {!id ? (
        <div className="card">
          <Empty
            title="Your first allocation is ahead"
            action={
              <button className="button secondary" onClick={onPrepare}>
                Prepare a review <ArrowRight size={15} />
              </button>
            }
          >
            Use current saved data and an existing strategy to see an allocation
            under the default risk policy.
          </Empty>
        </div>
      ) : (
        <>
          <label className="review-select">
            Saved allocation review
            <select value={id} onChange={(e) => setSelected(e.target.value)}>
              {state.reviews.map((r, i) => (
                <option key={r.id} value={r.id}>
                  {r.strategy.name} · {r.decision_session} · Review{" "}
                  {state.reviews.length - i}
                </option>
              ))}
            </select>
          </label>
          <DeleteResearchButton
            kind="result"
            id={id}
            name="selected allocation review"
          />
          {review.isPending ? (
            <div className="card loading">Loading review…</div>
          ) : review.error ? (
            <Notice error>{review.error.message}</Notice>
          ) : (
            review.data && <ReviewDetail review={review.data} />
          )}
        </>
      )}
      <Notice>
        These are read-only research allocations. Use Paper portfolio for
        account reconciliation, explicit approvals and actual paper orders.
        Preparing a research review grants no trading approval.
      </Notice>
    </>
  );
}

function ReviewDetail({ review }: { review: Review }) {
  return (
    <section className="card">
      <div className="card-header">
        <div>
          <span className="eyebrow">READ-ONLY ALLOCATION REVIEW</span>
          <h2>{review.strategy.name}</h2>
          <p>
            Signals as of {shortDate(review.decision_session)} · Intended
            following session: {shortDate(review.execute_session)}
          </p>
        </div>
        <button
          className="button secondary small"
          onClick={() => download(`aperture-review-${review.id}.json`, review)}
        >
          <Download size={15} />
          Export
        </button>
      </div>
      <div className="card-body">
        {review.dataset_kind === "synthetic" && (
          <Notice>
            Synthetic practice allocation. The symbols and their returns are
            fictional.
          </Notice>
        )}
        <div className="review-stats">
          <div>
            <strong>{review.targets.length}</strong>
            <span>Target stocks</span>
          </div>
          <div>
            <strong>{percent(Number(review.cash_weight))}</strong>
            <span>Target cash</span>
          </div>
          <div>
            <strong>{review.eligible}</strong>
            <span>Eligible stocks</span>
          </div>
        </div>
        {review.notes.map((note) => (
          <p key={note} className="field-hint">
            {note}
          </p>
        ))}
      </div>
      {review.targets.length > 0 && (
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Stock</th>
                <th>Sector</th>
                <th>Target weight</th>
                <th>Indicative allocation</th>
              </tr>
            </thead>
            <tbody>
              {review.targets.map((t) => (
                <tr key={t.symbol}>
                  <td>
                    <strong>{t.symbol}</strong>
                  </td>
                  <td>{t.sector}</td>
                  <td>{percent(Number(t.weight))}</td>
                  <td>{money(Number(t.weight) * Number(review.capital))}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <div className="card-body">
        <p className="field-hint">
          Dollar values use planning capital and are illustrative allocations,
          not order sizes. Actual orders require current account state, prices
          and cash checks.
        </p>
        <SignalAudit
          strategyId={review.strategy.variant_of ?? review.strategy.id}
          fundamental={["quality", "quality_value", "value_momentum"].includes(
            review.strategy.id,
          )}
          decisions={[
            {
              session: review.decision_session,
              execute_session: review.execute_session,
              eligible: review.eligible,
              factor_coverage: review.factor_coverage,
              signals: review.signals || [],
              exclusions: review.excluded,
            },
          ]}
        />
        <details className="details">
          <summary>Excluded stocks ({review.excluded.length})</summary>
          {review.excluded.length ? (
            review.excluded.map((stock) => (
              <p key={stock.symbol}>
                <strong>{stock.symbol}</strong> — {stock.reason}
              </p>
            ))
          ) : (
            <p>
              Every stock in this dataset has the required input history and
              qualifies under this signal.
            </p>
          )}
        </details>
      </div>
    </section>
  );
}

function ActivityPage({
  state,
  onResearch,
  onReview,
  onData,
}: {
  state: State;
  onResearch: (id: string) => void;
  onReview: (id: string) => void;
  onData: () => void;
}) {
  const navigate = useNavigate();
  const visibleJobs = state.jobs.filter(
    (job, index) => index < 6 || job.state !== "complete",
  );
  const earlierJobs = state.jobs.filter(
    (job, index) => index >= 6 && job.state === "complete",
  );
  function taskList(jobs: State["jobs"]) {
    return (
      <div className="activity-list">
        {jobs.map((job) => (
          <article className="activity-item" key={job.id}>
            <span className={`activity-icon ${job.state}`}>
              {job.state === "running" || job.state === "queued" ? (
                <LoaderCircle className="spin" size={19} />
              ) : job.state === "complete" ? (
                <Check size={19} />
              ) : (
                <Activity size={19} />
              )}
            </span>
            <div className="activity-content">
              <div className="inline">
                <h3>
                  {{
                    practice: "Prepare practice data",
                    download: "Download research data",
                    dataset_update: "Update saved dataset",
                    connection: "Check paper/data access",
                    membership: "Refresh S&P 500 membership",
                    fundamentals: "Complete SEC download",
                    sector_update: "Refresh sector classifications",
                    dated_sector_update: "Update dated sectors",
                    annual_signal_update: "Update annual filing signals",
                    insider_research_update: "Update insider research inputs",
                    patient_holders_update: "Update patient-holder 13F inputs",
                    macro_factors_update: "Update macro and factor inputs",
                    backtest: "Run backtest",
                    review: "Prepare allocation review",
                    validation: "Evaluate frozen research protocol",
                    live_sync: "Reconcile Live account",
                    live_prepare: "Prepare Live review",
                    live_cancel: "Cancel Aperture Live orders",
                    paper_sync: "Reconcile paper account",
                    paper_prepare: "Prepare paper review",
                    paper_cancel: "Cancel Aperture paper orders",
                  }[job.kind] ?? job.kind}
                  {job.strategy_id &&
                    ` · ${state.strategies.find((s) => s.id === job.strategy_id)?.name ?? job.strategy_id}`}
                </h3>
                <Badge
                  tone={
                    job.state === "failed"
                      ? "amber"
                      : job.state === "complete"
                        ? "green"
                        : ""
                  }
                >
                  {job.state === "complete"
                    ? "Complete"
                    : job.state === "failed"
                      ? "Needs attention"
                      : job.state === "queued"
                        ? "Queued"
                        : "In progress"}
                </Badge>
              </div>
              <p>{job.message}</p>
              <small>{new Date(job.created_at).toLocaleString()}</small>
              {job.state === "running" && (
                <progress
                  value={job.progress}
                  max="100"
                  aria-label="Task progress"
                />
              )}
              {job.state === "queued" && (
                <p className="field-hint">
                  If this stays queued, make sure Aperture’s local worker is
                  running.
                </p>
              )}
            </div>
            {job.state === "complete" && job.kind !== "practice" && (
              <button
                className="button small secondary"
                onClick={() =>
                  job.kind.startsWith("live_")
                    ? navigate("/live")
                    : job.kind.startsWith("paper_")
                      ? navigate("/portfolio")
                      : job.kind === "validation"
                        ? navigate("/research?section=validation")
                        : job.kind === "backtest"
                          ? onResearch(job.result_id ?? "")
                          : job.kind === "review"
                            ? onReview(job.result_id ?? "")
                            : onData()
                }
              >
                Open{" "}
                {job.kind.startsWith("live_")
                  ? "Live portfolio"
                  : job.kind.startsWith("paper_")
                    ? "paper portfolio"
                    : job.kind === "validation"
                      ? "validation"
                      : job.kind === "backtest"
                        ? "research"
                        : job.kind === "review"
                          ? "review"
                          : "data"}
                <ArrowRight size={14} />
              </button>
            )}
          </article>
        ))}
      </div>
    );
  }
  return (
    <>
      <div className="page-heading">
        <h1>Activity</h1>
        <div className="heading-actions">
          <ResearchManager category="Task history" />
          <Badge>{state.jobs.length} recent tasks</Badge>
        </div>
      </div>
      <div className="card">
        {!state.jobs.length ? (
          <Empty
            title="A quiet workspace"
            action={
              <button
                className="button secondary"
                onClick={() => onResearch("")}
              >
                Explore strategies <ArrowRight size={15} />
              </button>
            }
          >
            Data preparation, backtests and allocation reviews will appear here
            when you run them.
          </Empty>
        ) : (
          taskList(visibleJobs)
        )}
      </div>
      {earlierJobs.length > 0 && (
        <DisclosureCard
          title="Earlier completed tasks"
          summary={
            earlierJobs.length === 1 ? "1 task" : earlierJobs.length + " tasks"
          }
        >
          {taskList(earlierJobs)}
        </DisclosureCard>
      )}
    </>
  );
}

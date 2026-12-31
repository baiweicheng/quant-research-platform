import { volumeForecast } from "./volumeForecasts";
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { FileText, ArrowRight } from "lucide-react";
import { api, datasetLabel, money, percent, shortDate } from "./api";
import { snapshotGroups } from "./snapshots";
import { Badge, DisclosureCard, Notice } from "./components";
import type { Dataset, Decision, FundamentalCoverage } from "./types";

export function FundamentalsPanel({ datasets }: { datasets: Dataset[] }) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const config = useQuery({
    queryKey: ["providers"],
    queryFn: () => api<{ sec_configured: boolean }>("/providers"),
    staleTime: 30000,
  });
  const completed = new Set(
    datasets.flatMap((d) => [
      d.metadata?.price_dataset_id,
      d.metadata?.sector_parent_dataset_id,
    ]),
  );
  const available = snapshotGroups(
    datasets.filter(
      (d) =>
        d.kind !== "synthetic" &&
        !d.metadata?.fundamentals &&
        !completed.has(d.id),
    ),
  ).latest;
  const [selected, setSelected] = useState("");
  const id = available.some((d) => d.id === selected)
    ? selected
    : available[0]?.id || "";
  const task = useMutation({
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
          <h2>Complete SEC download</h2>
          <p>Annual financial statements, with the filing date preserved.</p>
        </div>
        <Badge tone={config.data?.sec_configured ? "green" : ""}>
          {config.data?.sec_configured
            ? "SEC contact configured"
            : "SEC contact needed"}
        </Badge>
      </div>
      <div className="card-body">
        <p>Add SEC filings to an existing price snapshot.</p>
        {!config.isPending && !config.data?.sec_configured && (
          <Notice>
            Add SEC_USER_AGENT with your name and contact email to the local
            .env file. SEC data is free and needs no API key.
          </Notice>
        )}
        <form
          className="form"
          onSubmit={(e) => {
            e.preventDefault();
            task.mutate();
          }}
        >
          <label>
            Price dataset
            <select
              value={id}
              onChange={(e) => {
                setSelected(e.target.value);
                task.reset();
              }}
            >
              {available.map((d) => (
                <option value={d.id} key={d.id}>
                  {datasetLabel(d, available)}
                </option>
              ))}
            </select>
          </label>
          <div>
            <button
              type="submit"
              className="button secondary"
              disabled={!config.data?.sec_configured || task.isPending}
            >
              <FileText size={16} /> Complete snapshot <ArrowRight size={15} />
            </button>
          </div>
        </form>
        {task.error && <Notice error>{task.error.message}</Notice>}
        <details className="details">
          <summary>What is supported?</summary>
          <p>
            Annual US-GAAP 10-K and 10-K/A filings, with matching periods and
            USD units. A filing becomes usable after close on the first exchange
            session following its filing date. Amendments affect only later
            decisions.
          </p>
          <p>
            Some sectors use different accounting. Missing, stale, ambiguous and
            unsupported inputs exclude a stock. Lightweight EPS checks retain
            dates, units, conflicting-value checks and known unequal-share
            exclusions. Ordinary share comparability is an approximation;
            differences between share classes may remain. These are annual
            metrics, not estimates of trailing twelve months.
          </p>
        </details>
      </div>
    </section>
  );
}

export function FundamentalDetails({ data }: { data: FundamentalCoverage }) {
  return (
    <details className="details">
      <summary>
        SEC filing coverage ·{" "}
        {data.coverage.filter((r) => r.quality_ready).length} /{" "}
        {data.coverage.length} positive profitability inputs
      </summary>
      <p>
        {data.coverage.filter((r) => r.quality_ready).length} stocks with
        positive profitability ·{" "}
        {data.coverage.filter((r) => r.value_ready).length} with positive
        compatible EPS at the dataset end. Historical eligibility varies by
        decision.
      </p>
      <p>
        {data.record_count.toLocaleString()} annual records. These counts apply
        at the dataset end; historical eligibility varies by decision.
        Price/action coverage does not establish factor availability.
      </p>
      <p>{data.availability}</p>
      {!!data.annual_income_count && (
        <p>
          {data.coverage.filter((r) => r.annual_income_ready).length} stocks
          with comparable annual net income at the snapshot end.
        </p>
      )}
      {data.eps_policy && <p>{data.share_basis}</p>}
      {data.refresh_policy && <p>{data.refresh_policy}</p>}
      <div className="table-scroll">
        <table className="fundamental-table">
          <thead>
            <tr>
              <th>Stock</th>
              <th>Annual periods / filings</th>
              <th>Profitability</th>
              <th>Valuation</th>
              <th>EPS input checks</th>
              <th>Latest fiscal end / filed</th>
              <th>Coverage notes</th>
            </tr>
          </thead>
          <tbody>
            {data.coverage.map((row) => (
              <tr key={row.symbol}>
                <td>
                  <strong>{row.symbol}</strong>
                </td>
                <td>{row.records}</td>
                <td>{row.quality_ready ? "Eligible input" : "Excluded"}</td>
                <td>{row.value_ready ? "Eligible input" : "Excluded"}</td>
                <td>
                  {row.eps_checks !== undefined
                    ? `${row.eps_accepted ?? 0} / ${row.eps_checks} accessions usable · lightweight checks`
                    : row.share_class_filings !== undefined
                      ? `${row.share_class_verified ?? 0} / ${row.share_class_filings} supported filings`
                      : data.eps_policy
                        ? "Unavailable · see coverage notes"
                        : "Legacy snapshot · refresh SEC filings"}
                </td>
                <td>
                  {row.latest_period || "—"}
                  <br />
                  {row.latest_filed || "—"}
                </td>
                <td>
                  {row.reason ||
                    "Exact annual units and periods required; see decision audit for actual eligibility."}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  );
}

export function FactorAvailability({
  decisions,
  start,
  end,
  expected,
}: {
  decisions: Decision[];
  start: string;
  end: string;
  expected: boolean;
}) {
  const selected = decisions.filter(
    (d) => d.session >= start && d.session <= end,
  );
  const audited = selected.filter((d) => d.factor_coverage?.factors);
  const dated = selected.flatMap(({ factor_coverage: coverage }) =>
    coverage?.dated_identity_and_sector === undefined
      ? []
      : [
          {
            total: coverage.members,
            labeled: coverage.dated_identity_and_sector,
          },
        ],
  );
  if (!audited.length && dated.length) {
    const labeled = dated.reduce((sum, row) => sum + row.labeled, 0);
    const total = dated.reduce((sum, row) => sum + row.total, 0);
    return (
      <Notice>
        <strong>Dated sector and issuer coverage · selected period</strong>
        <p>
          {labeled.toLocaleString()} of {total.toLocaleString()} stock/date
          checks had visible classifications. The strategy also requires
          complete signal prices and dollar liquidity.
        </p>
      </Notice>
    );
  }
  if (!audited.length)
    return expected ? (
      <Notice>
        <strong>
          Factor data coverage is unavailable for this saved period.
        </strong>{" "}
        Price/action coverage does not establish usable fundamentals.
      </Notice>
    ) : null;
  const totals: Record<
    string,
    { positive: number; nonpositive: number; unavailable: number }
  > = {};
  for (const decision of audited) {
    for (const [key, counts] of Object.entries(
      decision.factor_coverage!.factors!,
    )) {
      const sum = (totals[key] ??= {
        positive: 0,
        nonpositive: 0,
        unavailable: 0,
      });
      sum.positive += counts.positive;
      sum.nonpositive += counts.nonpositive;
      sum.unavailable += counts.unavailable;
    }
  }
  const missing = Object.values(totals).some((t) => t.unavailable > 0);
  return (
    <Notice>
      <strong>Factor data coverage · selected period</strong>
      {Object.entries(totals).map(([key, counts]) => {
        const total = counts.positive + counts.nonpositive + counts.unavailable;
        return (
          <p key={key}>
            {factorLabel(key)}:{" "}
            {total
              ? `${percent(counts.positive / total)} positive · ${percent(counts.nonpositive / total)} nonpositive · ${percent(counts.unavailable / total)} unavailable`
              : "No stocks assessed"}
            .
          </p>
        );
      })}
      <p>
        These are stock/date checks after price-history and liquidity filters,
        across {audited.length} of {selected.length} decision dates. Eligibility
        follows the strategy's rules. Price and corporate-action coverage is
        separate.
      </p>
      {missing && (
        <p>
          Missing fundamentals reduce the ranking universe and can bias
          comparisons with SPY.
        </p>
      )}
    </Notice>
  );
}

const factorLabels: Record<string, string> = {
  profitability: "Gross profit / assets",
  earnings_yield: "Annual earnings yield",
  annual_net_income: "Annual net income",
  periodic_net_income: "Comparable 10-Q/10-K net income",
  operating_efficiency: "Operating balance-sheet & revenue factors",
  capital_discipline_inputs: "Cash, assets and sector strength",
};

function factorLabel(key: string) {
  return factorLabels[key] ?? key;
}

const payoutSleeves = [
  { key: "liquidity", label: "Liquidity" },
  { key: "payout", label: "Payout" },
] as const;

const balanceSheetSleeves = [
  { key: "cash", label: "Cash reserves" },
  { key: "sector", label: "Sector discipline" },
  { key: "stable", label: "Stable liquidity" },
] as const;

const earningsWeightedSleeves = [
  { key: "earnings_size", label: "Earnings size" },
  ...payoutSleeves,
] as const;

function BlendedDecisionTable({
  decision,
  sleeves,
}: {
  decision: Decision;
  sleeves:
    | typeof payoutSleeves
    | typeof balanceSheetSleeves
    | typeof earningsWeightedSleeves;
}) {
  return (
    <table className="fundamental-table">
      <thead>
        <tr>
          <th>Stock</th>
          {sleeves.map(({ key, label }) => (
            <th key={key}>{label} contribution</th>
          ))}
          <th>Target weight</th>
        </tr>
      </thead>
      <tbody>
        {decision.signals?.map((stock) => {
          const weights = Object.values(
            stock.components.sleeve_contributions ?? {},
          );
          return (
            <tr key={stock.symbol}>
              <th scope="row">{stock.symbol}</th>
              {sleeves.map(({ key }) => (
                <td key={key}>
                  {percent(
                    weights.reduce(
                      (sum, weight) => sum + Number(weight[key] ?? 0),
                      0,
                    ),
                  )}
                </td>
              ))}
              <td>{percent(Number(decision.targets?.[stock.symbol]))}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

function CapitalDisciplineTable({ decision }: { decision: Decision }) {
  return (
    <table className="fundamental-table">
      <thead>
        <tr>
          <th>Stock</th>
          <th>Cash / assets</th>
          <th>Return on assets</th>
          <th>Annual asset growth</th>
          <th>63-session sector return vs SPY</th>
          <th>Target weight</th>
          <th>Filing</th>
        </tr>
      </thead>
      <tbody>
        {decision.signals?.map(({ symbol, components }) => (
          <tr key={symbol}>
            <th scope="row">{symbol}</th>
            <td>{percent(components.cash_to_assets)}</td>
            <td>{percent(components.return_on_assets)}</td>
            <td>{percent(components.asset_growth, true)}</td>
            <td>{percent(components.sector_excess_return, true)}</td>
            <td>{percent(Number(decision.targets?.[symbol]))}</td>
            <td>
              {components.source_url ? (
                <a
                  href={components.source_url}
                  target="_blank"
                  rel="noreferrer"
                >
                  {components.form} · {components.filed}
                </a>
              ) : (
                components.filed
              )}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function SignalAudit({
  decisions,
  fundamental = false,
  auditPath,
  collapsed = false,
  strategyId,
}: {
  auditPath?: string;
  collapsed?: boolean;
  decisions: Decision[];
  fundamental?: boolean;
  strategyId?: string;
}) {
  const marketCapture = strategyId === "earnings_market_capture";
  const liquidityBreadth = strategyId === "liquidity_breadth";
  const pullbackRotation = strategyId === "earnings_pullback_rotation";
  const liquidityVolatility = strategyId === "liquidity_volatility_rotation";
  const sleeves =
    strategyId === "liquidity_payout_balance"
      ? payoutSleeves
      : strategyId === "balance_sheet_and_stable_liquidity"
        ? balanceSheetSleeves
        : strategyId === "diversified_earnings_size"
          ? earningsWeightedSleeves
          : undefined;
  const capitalDiscipline = strategyId === "cash_backed_sector_leaders";
  const operatingEfficiency = strategyId === "operating_efficiency_volatility";
  const discipline = strategyId === "share_discipline_index";
  const lowAccrual = strategyId === "low_accrual_sector_sampler";
  const shortfall = strategyId === "expected_shortfall_filtered_index";
  const volatility = strategyId === "volatility_filtered_index";
  const accrualIndex = strategyId === "low_accrual_enhanced_index";
  const downsideBeta = strategyId === "downside_beta_filtered_index";
  const downsideSemicov = strategyId === "downside_semicov_index";
  const forecast = volumeForecast(strategyId);
  const patientHolders = strategyId === "patient_holders_index";
  const available =
    discipline ||
    lowAccrual ||
    shortfall ||
    volatility ||
    accrualIndex ||
    downsideBeta ||
    downsideSemicov ||
    forecast ||
    patientHolders ||
    fundamental ||
    marketCapture ||
    pullbackRotation ||
    liquidityVolatility ||
    sleeves ||
    capitalDiscipline ||
    operatingEfficiency ||
    liquidityBreadth ||
    strategyId === "earnings_reaction_tracker" ||
    decisions.some(
      (d) =>
        d.factor_coverage?.factors?.periodic_net_income ||
        d.factor_coverage?.factors?.annual_net_income ||
        d.signals?.some(
          (s) => s.components.filing || s.components.annual_income,
        ),
    )
      ? decisions
      : [];
  const [chosen, setChosen] = useState("");
  const brief = available.find((d) => d.session === chosen) || available.at(-1);
  const details = useQuery({
    queryKey: ["decision", auditPath, brief?.session],
    queryFn: () => api<Decision>(`${auditPath}/decisions/${brief?.session}`),
    enabled: !!auditPath && !!brief,
  });
  const decision = auditPath ? (details.data ?? brief) : brief;
  if (!decision) return null;
  if (discipline) {
    const issuerCap = decision.signals?.some(
      (s) => s.components.issuer_target != null,
    );
    const coverage = decision.factor_coverage;
    const body = (
      <>
        <div className="card-body form">
          <label>
            Signal decision
            <select
              value={brief?.session}
              onChange={(e) => setChosen(e.target.value)}
            >
              {available.map((d) => (
                <option key={d.session}>{d.session}</option>
              ))}
            </select>
          </label>
          {coverage?.assessed != null && (
            <p>
              <strong>
                {coverage.selection_refresh
                  ? "Selection week"
                  : "Resizing week"}
              </strong>
              {" · "}Complete inputs for {coverage.assessed} of{" "}
              {coverage.members} members.
            </p>
          )}
          <p className="field-hint">
            The score weights liquidity rank at 55%, mean ROE rank at 22.5% and
            share reduction rank at 22.5%. A positive reduction means fewer
            shares. Missing inputs receive a rank of 0.35. Every other week,
            challengers in the top 48 need a score advantage above 0.08 to
            replace a retained stock. Holdings appear first. A blank pool rank
            marks a holding retained outside the top 80.
            {issuerCap &&
              " Issuer target combines all selected share classes under one 6% limit. It repeats for each class."}
          </p>
          {details.error && <Notice error>{details.error.message}</Notice>}
          {details.isFetching && <p>Loading saved decision inputs…</p>}
        </div>
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Stock</th>
                <th>Target weight</th>
                {issuerCap && <th>Issuer target</th>}
                <th>Pool rank</th>
                <th>Score</th>
                <th>Mean ROE</th>
                <th>Share reduction</th>
                <th>Liquidity rank</th>
                <th>ROE rank</th>
                <th>Reduction rank</th>
                <th>Fiscal year end</th>
                <th>Sector</th>
              </tr>
            </thead>
            <tbody>
              {decision.signals?.map(
                ({ symbol, sector, score, components: c }) => (
                  <tr key={symbol}>
                    <td>{symbol}</td>
                    <td>{percent(c.target_weight ?? 0)}</td>
                    {issuerCap && (
                      <td>
                        {c.issuer_target == null
                          ? ""
                          : percent(c.issuer_target)}
                      </td>
                    )}
                    <td>{c.pool_rank ?? ""}</td>
                    <td>{Number(score).toFixed(3)}</td>
                    <td>
                      {c.mean_roe == null ? "Missing" : percent(c.mean_roe)}
                    </td>
                    <td>
                      {c.share_reduction == null
                        ? "Missing"
                        : percent(c.share_reduction)}
                    </td>
                    <td>{c.liquidity_rank?.toFixed(3)}</td>
                    <td>{c.roe_rank?.toFixed(3)}</td>
                    <td>{c.discipline_rank?.toFixed(3)}</td>
                    <td>{c.period ?? "Missing"}</td>
                    <td>{sector}</td>
                  </tr>
                ),
              )}
            </tbody>
          </table>
        </div>
      </>
    );
    return collapsed ? (
      <DisclosureCard
        title="Why these stocks?"
        summary="Share counts, ROE and liquidity by decision"
      >
        {body}
      </DisclosureCard>
    ) : (
      <section className="card">
        <div className="card-header">
          <h2>Why these stocks?</h2>
        </div>
        {body}
      </section>
    );
  }
  if (
    downsideBeta ||
    downsideSemicov ||
    forecast ||
    patientHolders ||
    shortfall ||
    volatility ||
    accrualIndex
  ) {
    const showDownside = downsideBeta || downsideSemicov;
    const metric = forecast
      ? forecast.label
      : shortfall
        ? "Expected shortfall"
        : volatility
          ? "Daily volatility"
          : accrualIndex
            ? "Accrual score"
            : patientHolders
              ? "Holder churn"
              : "Downside beta";
    const coverage = decision.factor_coverage;
    const body = (
      <>
        <div className="card-body form">
          <label>
            Signal decision
            <select
              value={brief?.session}
              onChange={(e) => setChosen(e.target.value)}
            >
              {available.map((d) => (
                <option value={d.session} key={d.session}>
                  {d.session}
                </option>
              ))}
            </select>
          </label>
          <p className="field-hint">
            {forecast ? (
              <>
                {forecast.meaning} {forecast.modelNote} Scores are unitless. The
                lowest 30% in each sector with at least four issuers are
                excluded, rounded down. The optimizer assigns tracking weights
                separately.
                {coverage?.refit_schedule === "quarterly" &&
                  " The model retrains each quarter using completed months since March 2017."}
                {coverage?.trained_through &&
                  ` Model effective ${coverage.model_effective}, trained through ${coverage.trained_through} on ${coverage.training_months} months (${coverage.training_observations?.toLocaleString("en-US")} listing-months).`}
                {coverage?.training_omitted != null &&
                  ` Omitted ${coverage.training_omitted.toLocaleString("en-US")} incomplete training outcomes.`}
              </>
            ) : downsideSemicov ? (
              "Fits the zero-alpha Ledoit-Wolf (2004) enhanced-index tracker across all liquid CIK-deduplicated issuers using only negative-SPY sessions over the last 504 trading days. No sector exclusion screen is applied; downside beta is shown for context."
            ) : patientHolders ? (
              "Holder churn is the share-weighted trailing Gaspar-Massa-Matos (2005) portfolio churn rate (up to four quarters) among active Form 13F managers holding 20–500 securities, available 48 days after quarter end. The highest-churn issuers are excluded. Each sector with four or more issuers loses 30%, rounded down. The optimizer weights the remaining stocks to track SPY while limiting turnover."
            ) : (
              `${
                shortfall
                  ? "Expected shortfall is the average loss on each stock’s 13 worst days in the last 252 sessions. The highest losses are excluded."
                  : accrualIndex
                    ? "The score is operating cash flow minus net income, divided by average assets. The lowest scores are excluded."
                    : "The highest values over the last 252 sessions are excluded."
              } Each sector with four or more issuers loses 30%, rounded down. The optimizer weights the remaining stocks to track SPY while limiting turnover.`
            )}
            {coverage?.assessed != null &&
              (downsideSemicov
                ? ` Complete inputs for ${coverage.assessed} of ${coverage.members} members (${coverage.screened_pool} deduplicated issuers, ${coverage.dropped_count} excluded).`
                : ` Complete inputs for ${coverage.assessed} of ${coverage.members} members (${coverage.screened_pool} retained after sector screens, ${coverage.dropped_count} excluded).`)}
            {downsideBeta &&
              coverage?.pred_te != null &&
              ` Predicted tracking error ${(Number(coverage.pred_te) * 100).toFixed(2)}%, shrinkage ${(Number(coverage.lw_delta) * 100).toFixed(1)}%.`}
            {downsideSemicov &&
              coverage?.lw_delta != null &&
              ` Ledoit-Wolf shrinkage ${(Number(coverage.lw_delta) * 100).toFixed(1)}%.`}
          </p>
          {details.error && <Notice error>{details.error.message}</Notice>}
          {details.isFetching && <p>Loading saved decision inputs…</p>}
        </div>
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Stock</th>
                <th>Sector</th>
                <th>{metric}</th>
                <th>Sector rank</th>
                {showDownside && <th>SPY down days</th>}
                <th>Target weight</th>
                {patientHolders && (
                  <>
                    <th>13F period</th>
                    <th>Available</th>
                  </>
                )}
                {accrualIndex && (
                  <>
                    <th>Operating cash flow</th>
                    <th>Net income</th>
                    <th>Average assets</th>
                    <th>Fiscal year end</th>
                    <th>Available</th>
                    <th>SEC accession</th>
                  </>
                )}
              </tr>
            </thead>
            <tbody>
              {decision.signals?.map(
                ({ symbol, sector, score, components: c }) => (
                  <tr key={symbol}>
                    <td>{symbol}</td>
                    <td>{sector}</td>
                    <td>
                      {forecast
                        ? Number(score).toFixed(3)
                        : showDownside
                          ? Number(c.downside_beta).toFixed(3)
                          : percent(score)}
                    </td>
                    <td>
                      {c.sector_rank} / {c.sector_count}
                    </td>
                    {showDownside && <td>{c.downside_sessions}</td>}
                    <td>{percent(Number(c.target_weight ?? 0))}</td>
                    {patientHolders && (
                      <>
                        <td>{c.period}</td>
                        <td>{c.available}</td>
                      </>
                    )}
                    {accrualIndex && (
                      <>
                        <td>{money(Number(c.operating_cash_flow))}</td>
                        <td>{money(Number(c.net_income))}</td>
                        <td>
                          {money(
                            (Number(c.opening_assets) +
                              Number(c.closing_assets)) /
                              2,
                          )}
                        </td>
                        <td>{c.period}</td>
                        <td>{c.available}</td>
                        <td>{c.accession}</td>
                      </>
                    )}
                  </tr>
                ),
              )}
            </tbody>
          </table>
        </div>
      </>
    );
    return collapsed ? (
      <DisclosureCard
        title="Why these stocks?"
        summary={metric + " and tracking weights by decision"}
      >
        {body}
      </DisclosureCard>
    ) : (
      <section className="card">
        <div className="card-header">
          <h2>Why these stocks?</h2>
        </div>
        {body}
      </section>
    );
  }
  if (lowAccrual) {
    const coverage = decision.factor_coverage;
    const body = (
      <>
        <div className="card-body form">
          <label>
            Signal decision
            <select
              value={brief?.session}
              onChange={(e) => setChosen(e.target.value)}
            >
              {available.map((d) => (
                <option value={d.session} key={d.session}>
                  {d.session}
                </option>
              ))}
            </select>
          </label>
          <p className="field-hint">
            Higher scores favor cash flow over reported income relative to
            average assets. Sector weights, tracking error and existing holdings
            also affect selection.
            {coverage?.assessed != null &&
              ` Complete inputs for ${coverage.assessed} of ${coverage.members} members.`}
          </p>
          {details.error && <Notice error>{details.error.message}</Notice>}
          {details.isFetching && <p>Loading saved decision inputs…</p>}
        </div>
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Stock</th>
                <th>Score</th>
                <th>Operating cash flow</th>
                <th>Net income</th>
                <th>Average assets</th>
                <th>Fiscal year end</th>
                <th>Available</th>
                <th>SEC accession</th>
              </tr>
            </thead>
            <tbody>
              {decision.signals?.map(({ symbol, score, components: c }) => (
                <tr key={symbol}>
                  <td>{symbol}</td>
                  <td>{percent(score)}</td>
                  <td>{money(Number(c.operating_cash_flow))}</td>
                  <td>{money(Number(c.net_income))}</td>
                  <td>
                    {money(
                      (Number(c.opening_assets) + Number(c.closing_assets)) / 2,
                    )}
                  </td>
                  <td>{c.period}</td>
                  <td>{c.available}</td>
                  <td>{c.accession}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </>
    );
    return collapsed ? (
      <DisclosureCard
        title="Why these stocks?"
        summary="Cash flow and earnings by decision"
      >
        {body}
      </DisclosureCard>
    ) : (
      <section className="card">
        <div className="card-header">
          <h2>Why these stocks?</h2>
        </div>
        {body}
      </section>
    );
  }
  const trackerAudit =
    marketCapture ||
    pullbackRotation ||
    liquidityVolatility ||
    operatingEfficiency ||
    strategyId === "earnings_reaction_tracker" ||
    !!decision.factor_coverage?.factors?.periodic_net_income;
  const incomeAudit =
    !!decision.factor_coverage?.factors?.annual_net_income ||
    decision.signals?.some((s) => s.components.annual_income);
  const sessionStrength = strategyId === "session_strength_liquidity";
  const regime = decision.factor_coverage?.market_regime;
  const rotationMode = decision.factor_coverage?.sleeve;
  const marketLogReturn = decision.factor_coverage?.market_log_return_126;
  const marketTrendGap = decision.factor_coverage?.market_trend_gap_252;
  const volatilityBudget = decision.factor_coverage?.volatility_budget;
  const retainedWeights =
    decision.factor_coverage?.retained_weights ??
    volatilityBudget?.retained_weights;
  const rebound = rotationMode === "rebound";
  const rotationExplanation =
    marketTrendGap === undefined
      ? "The strategy screens for positive filed income and ranks liquid stocks."
      : `${rebound ? "Rebound" : "Liquidity and trend"} selection. SPY is ${percent(marketTrendGap, true)} versus its 252-session total-return average. The rebound rule applies below −6.5%.`;
  const incomeSignalLabel = sessionStrength
    ? "Session strength and follow-through"
    : regime?.state === "weak"
      ? "Earnings improvement / beginning assets"
      : regime
        ? "Stock strength"
        : "Above 200-session average";
  const audit = (
    <>
      <div className="card-body form">
        <label>
          Signal decision
          <select
            value={decision.session}
            onChange={(e) => setChosen(e.target.value)}
          >
            {available.map((d) => (
              <option value={d.session} key={d.session}>
                {d.session} · {d.eligible} eligible stocks
              </option>
            ))}
          </select>
        </label>
        <p className="field-hint">
          Decided {shortDate(decision.session)} after close · Intended execution{" "}
          {shortDate(decision.execute_session)}.{" "}
          {sleeves
            ? "Contributions show each sleeve’s proposed weight before position limits and small-weight retention."
            : capitalDiscipline
              ? "The ranking gives equal weight to cash reserves, capital discipline and sector strength. Capital discipline favors higher return on assets and slower asset growth."
              : liquidityBreadth
              ? "Sector breadth is the share of qualifying stocks above their 200-session averages. Lower market breadth favors smaller SPY betas when sizing positions."
              : operatingEfficiency
                ? "Asset turnover, cash intensity, revenue growth and recent price behavior contribute to the weekly ranks."
                : liquidityVolatility
                  ? rotationExplanation
                  : marketCapture
                    ? "The strategy combines filed earnings with average daily returns relative to SPY on its weakest and strongest days. It screens by income and liquidity and limits tracking risk when selecting stocks."
                    : pullbackRotation
                      ? rotationMode && marketLogReturn !== undefined
                        ? `${rotationMode === "pullback" ? "Pullback" : "Relative strength"} selection. SPY's 126-session total return was ${percent(Math.expm1(marketLogReturn), true)}. The strategy switches to pullback selection below −5%.`
                        : "The strategy ranks liquid stocks with positive filed income."
                      : trackerAudit
                        ? "The tracker selects from the largest profitable filers using earnings growth, the three-session log return relative to SPY around filing, and portfolio tracking risk."
                        : sessionStrength
                          ? "The ranking combines liquidity and both session signals for liquid stocks with positive filed income."
                          : regime
                            ? `Market state is ${regime.state}. SPY is ${percent(regime.average_gap, true)} versus its 100-session average, with a ${percent(regime.short_return, true)} 21-session return.`
                            : incomeAudit
                              ? "Positive annual net income and a positive trend qualify a stock for the liquidity ranking."
                              : "Positive factors are required. Blends use average percentile ranks within the jointly eligible stocks. Ties share a rank."}
        </p>
      </div>
      {decision.factor_coverage?.factors && (
        <div className="card-body">
          <p>
            <strong>
              Factor eligibility · {decision.eligible} ranked stocks
            </strong>
          </p>
          {Object.entries(decision.factor_coverage.factors).map(
            ([key, counts]) => (
              <p key={key}>
                {factorLabel(key)}: {counts.positive} positive ·{" "}
                {counts.nonpositive} nonpositive · {counts.unavailable}{" "}
                unavailable.
              </p>
            ),
          )}
          {decision.factor_coverage.joint_complete != null && (
            <>
              <strong>
                {decision.factor_coverage.joint_complete} of{" "}
                {decision.factor_coverage.roster} members with complete inputs
                across all sleeves
              </strong>
              {earningsWeightedSleeves.map(({ key, label }) => {
                const sleeve = decision.factor_coverage?.sleeves?.[key];
                if (!sleeve) return null;
                return (
                  <p key={key}>
                    {label} · {sleeve.complete} complete · {sleeve.target_count}{" "}
                    targets
                    {sleeve.target_count === 0 && " · Budget held in cash"}
                    {sleeve.dividend_pattern_eligible != null &&
                      sleeve.usable != null &&
                      ` · ${sleeve.usable - sleeve.dividend_pattern_eligible} did not meet the payout rule`}
                    {!!sleeve.pool_unavailable?.length &&
                      ` · Missing pool inputs for ${sleeve.pool_unavailable.join(", ")}`}
                  </p>
                );
              })}
            </>
          )}
          {volatilityBudget && (
            <p>
              Estimated annual volatility{" "}
              {percent(volatilityBudget.estimated_volatility)} · SPY budget{" "}
              {percent(volatilityBudget.spy_volatility)}.
            </p>
          )}
          {retainedWeights !== undefined && (
            <p>{retainedWeights} small weight changes avoided.</p>
          )}
          <p className="field-hint">
            Inputs assessed for {decision.factor_coverage.assessed} of{" "}
            {decision.factor_coverage.members} covered members after
            price-history and liquidity checks. Final rankings also apply the
            strategy’s other requirements. Price/action coverage and factor
            eligibility are separate.
          </p>
        </div>
      )}
      {details.error && <Notice error>{details.error.message}</Notice>}
      {details.isFetching && (
        <p className="card-body">Loading saved decision inputs…</p>
      )}
      {sleeves && (
        <div className="table-scroll">
          <BlendedDecisionTable decision={decision} sleeves={sleeves} />
        </div>
      )}
      {capitalDiscipline && (
        <div className="table-scroll">
          <CapitalDisciplineTable decision={decision} />
        </div>
      )}
      <div className="table-scroll" hidden={!!sleeves || capitalDiscipline}>
        <table className="fundamental-table">
          <thead>
            <tr>
              <th>
                {incomeAudit || trackerAudit ? "Stock" : "Stock / rank score"}
              </th>
              <th>
                {liquidityBreadth
                  ? "126-session median dollar volume"
                  : trackerAudit
                    ? "Filed net income"
                    : incomeAudit
                      ? "Annual net income"
                      : "Gross profit / assets"}
              </th>
              <th>
                {liquidityBreadth
                  ? "Intermediate return (log)"
                  : operatingEfficiency
                    ? "63-session median dollar volume"
                    : liquidityVolatility
                      ? "20-session median dollar volume"
                      : trackerAudit
                        ? "Scaled income change"
                        : incomeAudit
                          ? incomeSignalLabel
                          : "Annual earnings yield"}
              </th>
              <th>
                {liquidityBreadth
                  ? "Volatility ratio"
                  : marketCapture
                    ? "Average daily return vs SPY (log)"
                    : operatingEfficiency
                      ? "Operating & microstructure signals"
                      : pullbackRotation || liquidityVolatility
                        ? "Price signals"
                        : trackerAudit
                          ? "Filing return vs SPY (log)"
                          : incomeAudit
                            ? "Median daily dollar volume"
                            : "12–1 momentum"}
              </th>
              <th>
                {liquidityBreadth
                  ? "Sector breadth"
                  : "Statement & availability"}
              </th>
              {liquidityBreadth && <th>Beta to SPY</th>}
            </tr>
          </thead>
          <tbody>
            {(sleeves || capitalDiscipline ? undefined : decision.signals)?.map((stock) => {
              const f = stock.components.filing;
              const income = stock.components.annual_income;
              if (liquidityBreadth) {
                const c = stock.components;
                return (
                  <tr key={stock.symbol}>
                    <td>
                      <strong>{stock.symbol}</strong>
                      <br />
                      {stock.score.toFixed(4)}
                    </td>
                    <td>{money(Number(c.median_dollar_volume_126))}</td>
                    <td>{percent(c.intermediate_log_return, true)}</td>
                    <td>{c.relative_volatility_ratio?.toFixed(2) ?? "—"}</td>
                    <td>{percent(c.sector_breadth)}</td>
                    <td>{c.beta_to_spy?.toFixed(2) ?? "—"}</td>
                  </tr>
                );
              }
              if (trackerAudit) {
                const c = stock.components;
                return (
                  <tr key={stock.symbol}>
                    <td>
                      <strong>{stock.symbol}</strong>
                    </td>
                    <td>{money(Number(c.income))}</td>
                    <td>
                      {operatingEfficiency || liquidityVolatility
                        ? money(Number(c.median_dollar_volume))
                        : percent(c.earnings_growth, true)}
                    </td>
                    <td>
                      {marketCapture ? (
                        <>
                          {percent(c.weak_market_relative_return, true)} on weak
                          days
                          <br />
                          {percent(c.strong_market_relative_return, true)} on
                          strong days
                        </>
                      ) : operatingEfficiency ? (
                        <>
                          {c.asset_turnover === undefined
                            ? `NOAT ${c.net_operating_asset_turnover?.toFixed(2) ?? "—"}`
                            : `Asset turnover ${c.asset_turnover.toFixed(2)}`}{" "}
                          · Cash/Assets {percent(c.cash_to_assets)} · Rev{" "}
                          {percent(c.revenue_growth, true)}
                          <br />
                          KER63 {c.kaufman_efficiency_ratio?.toFixed(2) ??
                            "—"}{" "}
                          · VolComp{" "}
                          {c.volatility_compression?.toFixed(2) ?? "—"} ·{" "}
                          Intraday−Overnight{" "}
                          {percent(c.intraday_minus_overnight, true)}
                          {c.revenue_concept && (
                            <>
                              <br />
                              Revenue source {c.revenue_concept}
                            </>
                          )}
                        </>
                      ) : liquidityVolatility ? (
                        <>
                          {rebound ? (
                            <>
                              Five-session pullback score{" "}
                              {c.pullback_score?.toFixed(2) ?? "—"}
                            </>
                          ) : (
                            <>
                              Volatility-adjusted liquidity{" "}
                              {c.volatility_adjusted_liquidity?.toFixed(2) ??
                                "—"}
                              <br />
                              Risk-adjusted trend{" "}
                              {c.risk_adjusted_trend?.toFixed(2) ?? "—"}
                            </>
                          )}
                          <br />
                          Beta to SPY {c.beta_126?.toFixed(2) ?? "—"}
                        </>
                      ) : pullbackRotation ? (
                        <>
                          {rotationMode === "pullback" ? (
                            <>
                              Five-session pullback score{" "}
                              {c.pullback_score?.toFixed(2) ?? "—"}
                            </>
                          ) : (
                            <>
                              Beta-adjusted log return{" "}
                              {percent(c.residual_63, true)} (63 sessions) ·{" "}
                              {percent(c.residual_126, true)} (126 sessions)
                            </>
                          )}
                          <br />
                          Beta to SPY {c.beta_126?.toFixed(2) ?? "—"}
                        </>
                      ) : (
                        percent(c.filing_relative_return, true)
                      )}
                    </td>
                    <td>
                      <details>
                        <summary>
                          {c.form} filed {c.filed}
                        </summary>
                        <p>
                          Period ending {c.period_end}. Prior comparable income{" "}
                          {money(Number(c.prior_income))}.
                          {c.concept && <> Both amounts use {c.concept}.</>}
                        </p>
                        {c.accession && (
                          <a
                            href={
                              c.source_url ??
                              `https://www.sec.gov/Archives/edgar/data/${Number(c.cik)}/${c.accession.replaceAll("-", "")}/`
                            }
                            target="_blank"
                            rel="noreferrer"
                          >
                            SEC filing {c.accession}
                          </a>
                        )}
                      </details>
                    </td>
                  </tr>
                );
              }
              if (incomeAudit) {
                const url =
                  income &&
                  `https://www.sec.gov/Archives/edgar/data/${Number(income.cik)}/${income.accession.replaceAll("-", "")}/`;
                return (
                  <tr key={stock.symbol}>
                    <td>
                      <strong>{stock.symbol}</strong>
                    </td>
                    <td>{income ? money(Number(income.net_income)) : "—"}</td>
                    <td>
                      {sessionStrength ? (
                        <>
                          {percent(
                            stock.components.daytime_relative_log_return,
                          )}{" "}
                          regular session
                          <br />
                          {percent(
                            stock.components.overnight_followthrough_log_return,
                          )}{" "}
                          follow-through
                        </>
                      ) : (
                        percent(
                          regime?.state === "weak"
                            ? stock.components.income_growth
                            : regime
                              ? stock.components.stock_return
                              : stock.components.above_200_session_average,
                        )
                      )}
                    </td>
                    <td>
                      {money(Number(stock.components.median_dollar_volume))}
                    </td>
                    <td>
                      {income && (
                        <details>
                          <summary>
                            Fiscal end {income.end} · filed {income.filed}
                          </summary>
                          <p>
                            Usable{" "}
                            {new Date(income.available_at).toLocaleString()}.
                          </p>
                          <p>
                            {income.net_income_tag} · Prior year{" "}
                            {money(Number(income.previous_net_income))}
                          </p>
                          <a href={url} target="_blank" rel="noreferrer">
                            SEC filing {income.accession}
                          </a>
                        </details>
                      )}
                    </td>
                  </tr>
                );
              }
              return (
                <tr key={stock.symbol}>
                  <td>
                    <strong>{stock.symbol}</strong>
                    <br />
                    {stock.score.toFixed(4)}
                  </td>
                  <td>
                    {stock.components.profitability === undefined
                      ? "—"
                      : percent(Number(stock.components.profitability))}
                  </td>
                  <td>
                    {stock.components.earnings_yield === undefined
                      ? "—"
                      : percent(Number(stock.components.earnings_yield))}
                  </td>
                  <td>
                    {stock.components.momentum === undefined
                      ? "—"
                      : percent(stock.components.momentum)}
                  </td>
                  <td>
                    {f && (
                      <details>
                        <summary>
                          Fiscal end {f.end} · filed {f.filed}
                        </summary>
                        <p>
                          Annual period {f.start} – {f.end}. Usable{" "}
                          {new Date(f.available_at).toLocaleString()}.
                        </p>
                        <p>Tags: {Object.values(f.sources).join("; ")}</p>
                        <p>{f.issues.join(" ")}</p>
                        <a href={f.url} target="_blank" rel="noreferrer">
                          SEC filing {f.accession}
                        </a>
                      </details>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <div className="card-body">
        <details
          className="details"
          hidden={!!sleeves && decision.factor_coverage?.joint_complete == null}
        >
          <summary>
            Excluded stocks ({decision.exclusions?.length ?? 0})
          </summary>
          {decision.exclusions?.length ? (
            decision.exclusions.map((row) => (
              <p key={row.symbol}>
                <strong>{row.symbol}</strong> — {row.reason}
              </p>
            ))
          ) : (
            <p>All stocks met this decision’s input requirements.</p>
          )}
        </details>
        <p className="field-hint">
          Rank eligibility is separate from the portfolio caps. Full signal
          components and source fingerprints are saved in the result export.
        </p>
      </div>
    </>
  );
  return collapsed ? (
    <DisclosureCard
      title="Why these stocks?"
      summary={
        sleeves
          ? "Sleeve allocations by decision"
          : liquidityBreadth
            ? "Technical signals by decision"
            : "Signals & filings by decision"
      }
    >
      {audit}
    </DisclosureCard>
  ) : (
    <section className="card">
      <div className="card-header">
        <div>
          <h2>Why these stocks?</h2>
          <p>Inspect the inputs that were available at each decision.</p>
        </div>
        <Badge>{liquidityBreadth ? "Technical signals" : "Filing audit"}</Badge>
      </div>
      {audit}
    </section>
  );
}

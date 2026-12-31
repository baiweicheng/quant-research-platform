import { volumeForecast } from "./volumeForecasts";
import { useQuery } from "@tanstack/react-query";
import { api, percent, points, shortDate } from "./api";
import { DisclosureCard } from "./components";
import type { Plan, PaperSnapshot } from "./Paper";

type Audit = {
  anchors?: string[];
  satellites?: string[];
  size_ranks?: Record<string, number>;
  yield_ranks?: Record<string, number>;
  ka?: number;
  ks?: number;
  hold?: boolean;
  refit?: string;
  fit_weights?: Record<string, number>;
};

function audit(plan?: Plan): Audit {
  return (plan?.factor_coverage as Audit | undefined) ?? {};
}

function completed(
  plans: Plan[],
  account: string | undefined,
  hash: string | undefined,
  before?: string,
) {
  if (!account || !hash) return;
  return plans.find(
    (p) =>
      p.state === "complete" &&
      p.account_key === account &&
      p.config_hash === hash &&
      (!before || p.decision_session < before),
  );
}

function basket(a: Audit, s: string) {
  return a.anchors?.includes(s)
    ? "Anchor"
    : a.satellites?.includes(s)
      ? "Satellite"
      : undefined;
}

function evidence(
  p: Plan,
  prior: Plan | undefined,
  symbol: string,
  exit: boolean,
) {
  const a = audit(p),
    b = audit(prior);
  const exclusion = p.excluded?.find((x) => x.symbol === symbol);
  if (exclusion && exit) return exclusion.reason;
  if (exit && p.config?.exit_symbols?.includes(symbol))
    return "Left the eligible universe. This holding can only be reduced.";
  const old = basket(b, symbol),
    next = basket(a, symbol);
  if (a.anchors) {
    const role = next ?? old;
    const anchor = role === "Anchor";
    const ranks = anchor ? a.size_ranks : a.yield_ranks;
    const last = (anchor ? b.size_ranks : b.yield_ranks)?.[symbol];
    const rank = ranks?.[symbol],
      cutoff = anchor ? a.ka : a.ks;
    const parts: string[] = [];
    if (next) parts.push(old && old !== next ? old + " → " + next : next);
    if (rank && role) {
      parts.push(
        (anchor ? "Size" : "Yield") +
          " rank " +
          (last ? last + " → " : "") +
          rank,
      );
      if (
        cutoff &&
        old === role &&
        p.account.positions?.some((x) => x.symbol === symbol)
      ) {
        parts.push(
          rank > cutoff
            ? "Outside retention cutoff " + cutoff
            : "Within retention cutoff " + cutoff,
        );
      }
    } else if (exit && old === "Satellite" && a.size_ranks?.[symbol]) {
      parts.push("Outside the yield pool at size rank " + a.size_ranks[symbol]);
    } else if (!next && !exit)
      parts.push("Substitute selected from the size ranking");
    if (exit && !parts.length)
      return "No longer selected. No specific exclusion or current rank was saved.";
    if (exit && rank && cutoff && rank <= cutoff)
      parts.push("Outside the final selection");
    const target = p.targets.find((t) => t.symbol === symbol);
    if (target) {
      const policy = p.config?.policy;
      const sectorTotal = p.targets
        .filter((t) => t.sector === target.sector)
        .reduce((total, t) => total + Number(t.weight), 0);
      if (Math.abs(Number(target.weight) - Number(policy?.max_weight)) < 1e-8)
        parts.push("At the stock cap");
      if (Math.abs(sectorTotal - Number(policy?.sector_cap)) < 1e-8)
        parts.push(target.sector + " at the sector cap");
      else if (
        old &&
        old === next &&
        Math.abs(
          Number(prior?.targets.find((t) => t.symbol === symbol)?.weight) -
            Number(target.weight),
        ) > 1e-9
      )
        parts.push("Resized as the remaining allocation was distributed");
    }
    return parts.join(" · ");
  }
  if (a.refit) {
    const coefficient = a.fit_weights?.[symbol];
    return (
      "Tracker fit " +
      a.refit +
      " · " +
      (coefficient != null
        ? "Model weight " + percent(coefficient)
        : exit
          ? "Outside the selected portfolio"
          : "Eligible replacement")
    );
  }
  const sector =
    p.targets.find((x) => x.symbol === symbol)?.sector ??
    prior?.targets.find((x) => x.symbol === symbol)?.sector;
  if (p.strategy.id === "share_discipline_index") {
    const rank = p.signals?.find((x) => x.symbol === symbol)?.components
      .pool_rank;
    return (
      (sector ?? "Sector") +
      " · " +
      (exit
        ? "Outside the selected 20"
        : rank == null
          ? "Retained between reviews"
          : "Pool rank " + rank)
    );
  }
  const downsideSemicov = p.strategy.id === "downside_semicov_index";
  if (p.strategy.id === "downside_beta_filtered_index" || downsideSemicov) {
    const beta = p.signals?.find((x) => x.symbol === symbol)?.components
      ?.downside_beta;
    return (
      (sector ?? "Sector") +
      " · " +
      (exit || beta == null
        ? downsideSemicov
          ? "Outside the downside semi-covariance tracking portfolio"
          : "Outside the downside-beta filtered tracking portfolio"
        : "Trailing downside beta " + Number(beta).toFixed(2))
    );
  }
  if (p.strategy.id === "patient_holders_index") {
    const churn = p.signals?.find((x) => x.symbol === symbol)?.components
      ?.holder_churn;
    return (
      (sector ?? "Sector") +
      " · " +
      (exit || churn == null
        ? "Outside the new tracking sample"
        : "Institutional holder churn " + percent(churn))
    );
  }
  const forecast = volumeForecast(p.strategy.id);
  if (forecast) {
    const score = p.signals?.find((x) => x.symbol === symbol)?.score;
    return (
      (sector ?? "Sector") +
      " · " +
      (exit || score == null
        ? "Outside the new tracking sample"
        : forecast.label + " " + Number(score).toFixed(3))
    );
  }
  const shortfall = p.strategy.id === "expected_shortfall_filtered_index";
  if (shortfall || p.strategy.id === "volatility_filtered_index") {
    const components = p.signals?.find((x) => x.symbol === symbol)?.components;
    const risk = shortfall
      ? components?.expected_shortfall
      : components?.daily_volatility;
    return (
      (sector ?? "Sector") +
      " · " +
      (exit || risk == null
        ? "Outside the new tracking sample"
        : (shortfall ? "Expected shortfall " : "Daily volatility ") +
          percent(risk))
    );
  }
  if (
    p.strategy.id === "low_accrual_sector_sampler" ||
    p.strategy.id === "low_accrual_enhanced_index"
  ) {
    const score = p.signals?.find((x) => x.symbol === symbol)?.score;
    return (
      (sector ?? "Sector") +
      " · " +
      (exit || score == null
        ? "Outside the new tracking sample"
        : "(Cash flow less income) / average assets " + percent(score))
    );
  }
  if (p.strategy.id === "sector_balanced_index_sampling")
    return (
      (sector ?? "Sector") +
      " · " +
      (exit
        ? "Outside the new tracking sample"
        : "Sector budget split equally across selected stocks")
    );
  if (p.strategy.id === "recent_insider_investment") {
    const score = p.signals?.find((x) => x.symbol === symbol)?.score;
    return (
      (sector ?? "Sector") +
      " · " +
      (score == null
        ? "Outside the new selection"
        : "Selection score " +
          Number(score).toFixed(3) +
          " · Sector budget weighted by the square root of company size")
    );
  }
  return "No additional selection evidence saved.";
}

function rebalanceReason(target: number, change: Plan["changes"][number]) {
  const before = Number(change.before_weight);
  if (before === 0)
    return "The target is unchanged, but the account held no shares.";
  if (before <= target && change.side === "sell")
    return "The target is unchanged. The small sale reflects the sizing cushion.";
  return (
    "Target unchanged. The holding was " +
    (100 * Math.abs(before - target)).toFixed(2) +
    " percentage points " +
    (before > target ? "above" : "below") +
    " target."
  );
}

export function weeklyChanges(p: Plan, plans: Plan[]) {
  const prior = completed(
    plans,
    p.account_key,
    p.config_hash,
    p.decision_session,
  );
  const then = new Map(prior?.targets.map((t) => [t.symbol, Number(t.weight)]));
  const now = new Map(p.targets.map((t) => [t.symbol, Number(t.weight)]));
  const changes = new Map(p.changes.map((c) => [c.symbol, c]));
  const rows = [];
  for (const symbol of new Set([
    ...then.keys(),
    ...now.keys(),
    ...changes.keys(),
  ])) {
    const previous = then.get(symbol) ?? 0,
      target = now.get(symbol) ?? 0,
      change = changes.get(symbol);
    const delta = target - previous;
    const switched =
      prior &&
      previous &&
      target &&
      basket(audit(prior), symbol) !== basket(audit(p), symbol);
    const same = Math.abs(delta) < 1e-9;
    if (same && !change && !switched) continue;
    const kind = !target
      ? "Exit"
      : !prior
        ? "Initial target"
        : !previous
          ? "Entry"
          : switched
            ? "Basket change"
            : same
              ? "Rebalance"
              : delta > 0
                ? "Increase"
                : "Reduce";
    const mismatch =
      prior?.asset_ids?.[symbol] &&
      p.asset_ids?.[symbol] &&
      prior.asset_ids[symbol] !== p.asset_ids[symbol];
    const reason = mismatch
      ? "Listing identity changed. Check both reviews before comparing."
      : same && !switched && target && change
        ? rebalanceReason(target, change)
        : evidence(p, prior, symbol, !target);
    rows.push({
      symbol,
      kind,
      reason,
      previous: prior && !mismatch ? previous : null,
      target,
      change,
      delta,
    });
  }
  rows.sort(
    (a, b) =>
      Math.abs(b.delta) - Math.abs(a.delta) || a.symbol.localeCompare(b.symbol),
  );
  return { prior, rows };
}

export function WeeklyChanges({
  plan: p,
  plans,
}: {
  plan: Plan;
  plans: Plan[];
}) {
  if (p.recovery_of)
    return (
      <p className="weekly-caption">
        Remaining trades use the original weekly targets. Only unfinished
        instructions are resized.
      </p>
    );
  const { prior, rows } = weeklyChanges(p, plans);
  const hold = audit(p).hold;
  const count = (name: string) => rows.filter((r) => r.kind === name).length;
  const summary = hold
    ? "Monthly targets kept · No rebalance"
    : !prior
      ? "Starting allocation · " + p.targets.length + " targets"
      : !rows.length
        ? "No target changes or trades"
        : [
            count("Entry") + " in",
            count("Exit") + " out",
            count("Increase") +
              count("Reduce") +
              count("Basket change") +
              " revised",
            count("Rebalance") + " rebalanced",
          ].join(" · ");
  return (
    <DisclosureCard title="Why the portfolio changed" summary={summary}>
      <div className="card-body weekly-insights">
        <p>
          {prior
            ? "Compared with the completed review on " +
              shortDate(prior.decision_session) +
              " under the same settings."
            : "No earlier completed review matches this account and strategy settings. These are starting targets."}{" "}
          {hold
            ? "Holdings remain eligible. The strategy lets weights drift until the next selection."
            : "Weights are targets. Trade directions reflect the holdings at preparation."}
        </p>
        {rows.map(({ symbol, kind, reason, previous, target, change }) => (
          <div className="weekly-explanation" key={symbol}>
            <div>
              <strong>{symbol}</strong>
              <span>{kind}</span>
            </div>
            <div>
              <b>
                {previous != null && <>{percent(previous)} → </>}
                {percent(target)}
              </b>
              {change && (
                <span>
                  {" "}
                  · {change.side === "buy" ? "Buy" : "Sell"} from{" "}
                  {percent(Number(change.before_weight))}
                </span>
              )}
              <p>{reason}</p>
            </div>
          </div>
        ))}
      </div>
    </DisclosureCard>
  );
}

type WeightRow = {
  name: string;
  current: number;
  target: number;
  limit: number;
  type: "Cash" | "Sector" | "Stock";
};
const gap = (row: WeightRow) =>
  Math.abs(row.current - row.target) < 1e-10 ? 0 : row.current - row.target;
const outside = (row: WeightRow) =>
  row.type === "Cash"
    ? row.current < row.limit - 1e-10
    : row.current > row.limit + 1e-10;

export function exposure(
  snapshot: PaperSnapshot,
  plans: Plan[],
  hash?: string,
) {
  const p = completed(plans, snapshot.account_key, hash);
  const equity = Number(snapshot.equity),
    policy = p?.config?.policy;
  if (
    !p ||
    !policy ||
    !(equity > 0) ||
    !Number.isFinite(equity) ||
    !snapshot.cash?.trim() ||
    snapshot.positions.some((pos) => !pos.market_value?.trim()) ||
    new Set(snapshot.positions.map((pos) => pos.symbol)).size !==
      snapshot.positions.length
  )
    return;
  const targets = new Map(p.targets.map((t) => [t.symbol, t]));
  const positions = new Map(snapshot.positions.map((pos) => [pos.symbol, pos]));
  const sectors = new Map<string, WeightRow>();
  const stocks: WeightRow[] = [];
  const cash: WeightRow = {
    name: "Cash",
    type: "Cash",
    current: Number(snapshot.cash) / equity,
    target: Number(p.cash_weight),
    limit: Number(policy.cash_reserve),
  };
  for (const symbol of new Set([...targets.keys(), ...positions.keys()])) {
    const t = targets.get(symbol),
      position = positions.get(symbol);
    if (
      position &&
      p.asset_ids?.[symbol] &&
      position.asset_id !== p.asset_ids[symbol]
    )
      return;
    const name =
      t?.sector ||
      p.changes.find((c) => c.symbol === symbol)?.sector ||
      "Unknown";
    const stock: WeightRow = {
      name: symbol,
      type: "Stock",
      current: position ? Number(position.market_value) / equity : 0,
      target: Number(t?.weight ?? 0),
      limit: Number(policy.max_weight),
    };
    stocks.push(stock);
    const sector = sectors.get(name) ?? {
      type: "Sector",
      name,
      current: 0,
      target: 0,
      limit: Number(policy.sector_cap),
    };
    sector.current += stock.current;
    sector.target += stock.target;
    sectors.set(name, sector);
  }
  const rows = [cash, ...sectors.values(), ...stocks];
  if (rows.some((r) => ![r.current, r.target, r.limit].every(Number.isFinite)))
    return;
  const sorted = (items: WeightRow[]) =>
    items.sort((a, b) => Math.abs(gap(b)) - Math.abs(gap(a)));
  return {
    plan: p,
    cash,
    sectors: sorted([...sectors.values()]),
    stocks: sorted(stocks),
    flags: rows.filter(outside),
    unknown: sectors.has("Unknown"),
  };
}

function WeightList({ rows, title }: { rows: WeightRow[]; title: string }) {
  const scale = Math.max(0.0001, ...rows.flatMap((r) => [r.target, r.current]));
  return (
    <div className="exposure-list">
      <h4>{title}</h4>
      {rows.map((r) => (
        <div className="exposure-row" key={r.type + r.name}>
          <div>
            <strong>{r.name}</strong>
            <small>
              {percent(r.limit) + (r.type === "Cash" ? " floor" : " cap")}
            </small>
          </div>
          <div aria-hidden="true" className="exposure-bar">
            <span
              className={outside(r) ? "exposure-over" : ""}
              style={{ width: percent(Math.max(0, r.current) / scale) }}
            />
            <i style={{ left: percent(r.target / scale) }} />
          </div>
          <div>
            <b>{percent(r.current)}</b>
            <small>Target {percent(r.target)}</small>
          </div>
          <div className={outside(r) ? "policy-warning" : ""}>
            {points(gap(r))}
            <small>
              {outside(r)
                ? r.type === "Cash"
                  ? "Below floor"
                  : "Above cap"
                : "vs. target"}
            </small>
          </div>
        </div>
      ))}
    </div>
  );
}

export function PortfolioDrift({
  snapshot,
  plans,
  hash,
}: {
  snapshot: PaperSnapshot;
  plans: Plan[];
  hash?: string;
}) {
  const report = exposure(snapshot, plans, hash);
  if (!report)
    return (
      <p className="weekly-caption">
        Portfolio drift needs a completed review under the current settings and
        matching account data.
      </p>
    );
  const { plan, cash, sectors, stocks, flags, unknown } = report;
  const incomplete = plans.some(
    (p) =>
      p.account_key === snapshot.account_key &&
      p.decision_session >= plan.decision_session &&
      p.id !== plan.id &&
      (p.state === "waiting_reconciliation" ||
        p.state === "broker_staged" ||
        p.execution_report?.pending ||
        !!p.execution_report?.partial ||
        !!p.execution_report?.missed),
  );
  const summary = [
    flags.length
      ? flags.length + " outside allocation limits"
      : "Within known limits",
    "Cash " + percent(cash.current),
    stocks.length
      ? "Largest stock gap " + stocks[0].name + " " + points(gap(stocks[0]))
      : "",
    unknown ? "Sector coverage incomplete" : "",
    incomplete ? "Check execution" : "",
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <DisclosureCard title="Portfolio drift" summary={summary}>
      <div className="card-body weekly-insights">
        <p>
          Broker snapshot from {new Date(snapshot.checked_at).toLocaleString()}{" "}
          against completed targets from {shortDate(plan.decision_session)}.
          Bars show current weights and ticks mark targets on a shared scale
          within each group. Gaps are in percentage points. Limits apply at
          allocation.
        </p>
        {incomplete && (
          <p>
            More recent instructions may be incomplete. Check execution before
            attributing differences to price moves.
          </p>
        )}
        {!!snapshot.open_orders?.length && (
          <p>Open orders can change these weights.</p>
        )}
        {unknown && (
          <p>
            Unclassified positions share the Unknown sector cap. Other sector
            totals may be understated.
          </p>
        )}
        <WeightList title="Cash and sectors" rows={[cash, ...sectors]} />
        <WeightList title="Stocks" rows={stocks} />
      </div>
    </DisclosureCard>
  );
}

type Split = {
  symbol: string;
  date: string;
  status: "unavailable" | "match" | "difference";
  before: string;
  after: string;
  factor: string;
  expected: string;
  actual: string;
};
export function SplitAdvice({
  env,
  reference,
  account,
}: {
  env: string;
  reference: string;
  account?: string;
}) {
  const { data, isPending, refetch, isFetching } = useQuery({
    queryKey: ["split-advice", env, account, reference],
    queryFn: () =>
      api<Split[]>(
        "/" +
          env +
          "/adjustments/split-advice?reference=" +
          encodeURIComponent(reference),
        {},
      ),
    retry: false,
    staleTime: Infinity,
  });
  return (
    <section className="split-advice" aria-label="Split quantity check">
      <strong>Split quantity check · Advisory only</strong>
      {!isFetching &&
        (!data?.length || data.some((row) => row.status === "unavailable")) && (
          <button
            type="button"
            className="text-link"
            onClick={() => void refetch()}
          >
            Check again
          </button>
        )}
      {isPending || isFetching ? (
        <p>Checking market data… You can continue your review.</p>
      ) : !data?.length ? (
        <p>Comparison unavailable. Check the split with Alpaca.</p>
      ) : (
        data.map((row) => (
          <div key={row.symbol + row.date}>
            <b>
              {row.symbol || "Unidentified listing"} · {row.date}
            </b>
            {row.status === "unavailable" ? (
              <p>
                Comparison unavailable. A recent holding, dated fills and a
                verified split factor are required.
              </p>
            ) : (
              <>
                <p
                  className={
                    row.status === "difference" ? "policy-warning" : ""
                  }
                >
                  {row.status === "difference"
                    ? "Quantity differs"
                    : "Quantities match"}{" "}
                  · Expected {row.expected} shares · Alpaca {row.actual}
                </p>
                <p>
                  {row.before} shares × {row.factor}
                  {Number(row.after) !== 0
                    ? " with net trades of " + row.after + " shares"
                    : ""}
                  . Check fractional shares and cash in lieu separately.
                </p>
              </>
            )}
          </div>
        ))
      )}
      <small>
        This check does not change the confirmation below. Verify the activity
        at Alpaca.
      </small>
    </section>
  );
}

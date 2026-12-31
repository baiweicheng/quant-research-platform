"""Share-Count Discipline Enhanced Index. Weekly, Research only."""

import json
from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import date
from decimal import ROUND_DOWN, Decimal
from functools import lru_cache
from itertools import groupby
from math import isfinite
from statistics import median

from . import (
    calendar,
    dated_sectors,
    filed_shares,
    lifecycles,
    low_accrual,
    membership,
    research_data,
    sector_balanced_index_sampling,
)
from .domain import RankedStock, ResearchError
from .portfolio import target_weights

DIGEST = "ca10927fb5878465a5befa93a181cf3f1c8be27bdd20e0cf00efbfbc0e6dac3b"
INCOME = (
    "NetIncomeLoss",
    "NetIncomeLossAvailableToCommonStockholdersBasic",
    "ProfitLoss",
    "IncomeLossFromContinuingOperationsIncludingPortionAttributableToNoncontrollingInterest",
)
BOOK = (
    "StockholdersEquity",
    "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
)
BALANCE = ("LiabilitiesAndStockholdersEquity", "Liabilities")
SHARES = (
    "WeightedAverageNumberOfDilutedSharesOutstanding",
    "WeightedAverageNumberOfSharesOutstandingBasic",
    "CommonStockSharesOutstanding",
    "EntityCommonStockSharesOutstanding",
)
FLOWS = INCOME + SHARES[:2]
MISSING = "Refresh SEC financial data and choose the updated Research snapshot for Share-Count Discipline."


@lru_cache(maxsize=1)
def seed():
    return json.loads(
        filed_shares.seed_file("share_discipline_through_2023.json.gz", DIGEST)
    )


def require_inputs(dataset, end):
    sector_balanced_index_sampling.require_coverage(dataset.kind, dataset.metadata, end)
    dated_sectors.require_inputs(dataset, end)
    if end > dated_sectors.SEED_END and not dataset.discipline_history:
        raise ResearchError(MISSING)


def extension(company, end):
    """Read only annual observations from the selected snapshot's pinned captures."""
    rows = []
    for tag in INCOME + BOOK + BALANCE + SHARES:
        namespace = "dei" if tag == SHARES[-1] else "us-gaap"
        unit = "shares" if tag in SHARES else "USD"
        entry = company.get("facts", {}).get(namespace, {}).get(tag, {})
        for item in entry.get("units", {}).get(unit, ()):
            filed, period, acc = (item.get(k, "") for k in ("filed", "end", "accn"))
            start = item.get("start") or ""
            amount = item.get("val")
            if not (
                item.get("form") == "10-K"
                and str(dated_sectors.SEED_END) <= filed < str(end)
                and period
                and period <= filed
                and filed_shares.ACCESSION.fullmatch(acc)
                and isinstance(amount, (int, float))
                and isfinite(amount)
            ):
                continue
            if tag in FLOWS:
                if (
                    not start
                    or not 300
                    <= (date.fromisoformat(period) - date.fromisoformat(start)).days + 1
                    <= 430
                ):
                    continue
            elif start:
                continue
            rows.append([filed, period, acc, tag, amount, start])
    return sorted(rows)


def _value(facts, tags):
    for tag in tags:
        if tag in facts:
            # Only one unambiguous amount in the newest available version.
            versions = facts[tag]
            values = versions[max(versions)]
            if len(values) == 1:
                return next(iter(values))
    return None


def annual_records(rows):
    """Resolve tags after the filing cutoff, retaining comparative updates."""
    fiscal = {}
    for _, period, acc, tag, _, _ in rows:
        if tag in FLOWS:
            fiscal[acc] = max(period, fiscal.get(acc, ""))
    by_year = defaultdict(lambda: defaultdict(lambda: defaultdict(set)))
    for filed, period, acc, tag, amount, _ in rows:
        if tag == SHARES[-1] and acc in fiscal and fiscal[acc] <= period <= filed:
            period = fiscal[acc]
        by_year[period][tag][filed, acc].add(amount)
    years = []
    for period, facts in sorted(by_year.items(), reverse=True):
        if not any(tag in facts for tag in FLOWS):
            continue
        equity = _value(facts, BOOK)
        if equity is None:
            total, liabilities = (_value(facts, [tag]) for tag in BALANCE)
            if total is not None and liabilities is not None:
                equity = total - liabilities
        years.append(
            (
                date.fromisoformat(period),
                _value(facts, INCOME),
                equity,
                _value(facts, SHARES),
            )
        )
        if len(years) == 6:
            break
    return years


def metrics(years, day):
    if not years or (day - years[0][0]).days > 550:
        return None, None
    series = []
    for row in years:
        if series and not 300 <= (series[-1][0] - row[0]).days <= 430:
            break
        series.append(row)
    shrink = None
    if len(series) > 1 and (series[0][3] or 0) > 0 and (series[1][3] or 0) > 0:
        shrink = max(-1, min(1, 1 - series[0][3] / series[1][3]))
    roe = []
    for i, (_, income, equity, _) in enumerate(series[:5]):
        if income is None or equity is None:
            break
        if i + 1 < len(series) and series[i + 1][2] is not None:
            equity = (equity + series[i + 1][2]) / 2
        roe.append(-1 if equity <= 0 else max(-1, min(1, income / equity)))
    return (sum(roe) / len(roe) if len(roe) >= 3 else None), shrink


def percentiles(values):
    pairs = sorted((x, s) for s, x in values.items() if x is not None)
    out = {}
    index = 0
    for _, group in groupby(pairs, key=lambda pair: pair[0]):
        tied = list(group)
        rank = (
            (index + (len(tied) - 1) / 2) / (len(pairs) - 1) if len(pairs) > 1 else 0.5
        )
        out.update((s, rank) for _, s in tied)
        index += len(tied)
    return out


def select(order, scores, sectors, previous, refresh):
    zone = order[:48]
    selected = (
        [s for s in zone if s in previous]
        if refresh
        else [s for s in previous if s in scores]
    )
    counts = Counter(sectors[s] for s in selected)
    if refresh and selected:
        for s in zone:
            if s in selected:
                continue
            weakest = max(selected, key=lambda t: (-scores[t], t))
            if scores[s] - scores[weakest] <= 0.08 + 1e-14:
                break
            proposed = counts.copy()
            proposed[sectors[weakest]] -= 1
            proposed[sectors[s]] += 1
            if max(proposed.values()) <= 5:
                selected.remove(weakest)
                selected.append(s)
                counts = proposed
    for limit in (5, 20):
        for s in order:
            if len(selected) == 20:
                return selected
            if s not in selected and counts[sectors[s]] < limit:
                counts[sectors[s]] += 1
                selected.append(s)
    if len(selected) < 20:
        raise ResearchError("Share-Count Discipline needs 20 eligible stocks.")
    return selected


# Frozen successor pairs used only for exposure and issuer exclusions.
# Keep dated CIKs for filing lookups, including before each succession.
SUCCESSORS = {
    "6769": "1841666",
    "1649338": "1730168",
    "1144519": "1996862",
    "701221": "1739940",
    "1001039": "1744489",
    "108772": "1770450",
}


def issuer_key(cik):
    key = cik.lstrip("0")
    if not key.isdigit():
        raise ResearchError(
            "Share-Count Discipline needs a dated issuer for each target."
        )
    return SUCCESSORS.get(key, key)


def issuer_weights(selected, labels, scales, policy):
    """Size one budget per issuer and preserve each selected listing."""
    groups = defaultdict(list)
    for symbol in selected:
        _, cik = labels[symbol]
        groups[issuer_key(cik)].append(symbol)
    totals = {}
    issuers = []
    for key, symbols in groups.items():
        sectors = {labels[s][0] for s in symbols}
        if len(sectors) != 1:
            raise ResearchError(
                f"Conflicting sectors for share classes of issuer {key}."
            )
        issuers.append(RankedStock(key, 0, sectors.pop()))
        totals[key] = sum(scales[s] for s in symbols)
    budgets, notes = target_weights(issuers, policy, weight_scales=totals)
    weights = {}
    combined = {}
    for key, symbols in groups.items():
        for symbol in symbols:
            weights[symbol] = (budgets[key] * scales[symbol] / totals[key]).quantize(
                Decimal("0.000000001"), rounding=ROUND_DOWN
            )
        combined[key] = sum(weights[s] for s in symbols)
        if combined[key] > policy.max_weight:
            raise ResearchError(f"Issuer {key} exceeds the target weight limit.")
    return dict(sorted(weights.items())), combined, notes


class ShareDiscipline:
    def __init__(self, dataset):
        self.dataset = dataset
        self.timeline = dated_sectors.SectorTimeline(
            (
                *dated_sectors.development_archive(),
                *(dataset.dated_sector_history or ()),
            )
        )
        self.issues = research_data.indexed_issues(dataset)
        self.closed = {
            s: lifecycles.event_session(e)
            for s, e in lifecycles.terminal_events(dataset).items()
        }
        self.reports = seed().copy()
        for issuer, rows in (dataset.discipline_history or {}).items():
            self.reports[issuer] = sorted([*self.reports.get(issuer, ()), *rows])
        self.cache = {}
        self.sessions = [b.session for b in dataset.bars.get("SPY", ())]
        self.week = 0
        self.omit = ()

    def _records(self, cik, day):
        rows = self.reports.get(cik, [])
        n = bisect_left(rows, [str(day)])
        if (cik, n) not in self.cache:
            self.cache[cik, n] = annual_records(rows[:n])
        return self.cache[cik, n]

    def _liquidity(self, symbol, start, day, cutoff):
        bars = self.dataset.bars.get(symbol, ())
        i = bisect_left(bars, start, key=lambda b: b.session)
        dollars = []
        for j in range(i, len(bars)):
            bar = bars[j]
            if bar.session > day:
                break
            if bar.volume > 0 and (
                bar.available_at is None or bar.available_at <= cutoff
            ):
                dollars.append(float(bar.close) * float(bar.volume))
            if bar.session == day and len(dollars) >= 10:
                return median(dollars)
        return None

    def decision(self, day, policy, previous):
        i = bisect_left(self.sessions, day)
        if i < 62 or i == len(self.sessions) or self.sessions[i] != day:
            raise ResearchError(
                "Share-Count Discipline requires 63 trading sessions through the decision close."
            )
        start = self.sessions[i - 62]
        universe = membership.eligible(self.dataset, day)
        raw = self.timeline.at(calendar.close_time(day))
        labels = {s: x for s in universe if (x := low_accrual.resolve(s, raw, day))}
        blocked = research_data.blocked_inputs(
            self.dataset, universe | {"SPY"}, start, day, issue_index=self.issues
        )
        if "SPY" in blocked:
            raise ResearchError("Share-Count Discipline requires verified SPY history.")
        cutoff = calendar.available_time(day)
        volumes = {}
        legs = {}
        periods = {}
        excluded = []
        eligible_count = len(universe)
        for s in sorted(universe):
            if s in labels:
                cik = labels[s][1]
                if issuer_key(cik) in self.omit:
                    eligible_count -= 1
                    excluded.append({"symbol": s, "reason": "Excluded issuer"})
                    continue
                rows = self._records(cik, day)
                legs[s] = metrics(rows, day)
                periods[s] = str(rows[0][0]) if rows else None
            if s in blocked or (self.closed.get(s) and self.closed[s] <= day):
                excluded.append({"symbol": s, "reason": "Unavailable market history"})
                continue
            volume = self._liquidity(s, start, day, cutoff)
            if volume is None:
                excluded.append({"symbol": s, "reason": "Insufficient trading volume"})
                continue
            volumes[s] = volume
            if s not in labels:
                excluded.append(
                    {"symbol": s, "reason": "Missing dated sector or issuer"}
                )
        tradable = legs.keys() & volumes.keys()
        complete = sum(None not in legs[s] for s in tradable)
        if complete * 100 < 95 * eligible_count:
            raise ResearchError(
                f"Share-Count Discipline needs 95% complete inputs on {day}. Only {complete} of {eligible_count} members qualified. Check dated sectors and SEC financial data."
            )
        q = percentiles(volumes)
        roe, shares = [
            percentiles({s: pair[j] for s, pair in legs.items()}) for j in (0, 1)
        ]
        scores = {
            s: 0.55 * q[s]
            + (1 - 0.55) * (0.5 * roe.get(s, 0.35) + 0.5 * shares.get(s, 0.35))
            for s in tradable
        }
        pool = sorted(tradable, key=lambda s: (-q[s], s))[:80]
        order = sorted(pool, key=lambda s: (-scores[s], s))
        sectors = {s: labels[s][0] for s in tradable}
        refresh = self.week % 2 == 0
        selected = select(order, scores, sectors, previous, refresh)
        self.week += 1
        scales = {
            s: Decimal(".55") + Decimal(".90") * Decimal(str(q[s])) for s in selected
        }
        weights, combined, notes = issuer_weights(selected, labels, scales, policy)
        ranks = {s: i for i, s in enumerate(order, 1)}
        ranked = [
            RankedStock(
                s,
                scores[s],
                sectors[s],
                {
                    "cik": labels[s][1],
                    "period": periods[s],
                    "pool_rank": ranks.get(s),
                    "mean_roe": legs[s][0],
                    "share_reduction": legs[s][1],
                    "liquidity_rank": q[s],
                    "roe_rank": roe.get(s, 0.35),
                    "discipline_rank": shares.get(s, 0.35),
                    "target_weight": float(weights.get(s, 0)),
                    "issuer_target": float(combined.get(issuer_key(labels[s][1]), 0)),
                },
            )
            for s in sorted(
                set(order) | set(selected),
                key=lambda s: (s not in selected, -scores[s], s),
            )
        ]
        return (
            ranked,
            excluded,
            weights,
            notes,
            {
                "members": eligible_count,
                "assessed": complete,
                "selection_refresh": refresh,
                "screened_pool": len(pool),
            },
        )

    def weekly_review(self, latest, policy):
        require_inputs(self.dataset, latest)
        self.week = 0
        previous = {}
        reviewed = None
        for day in calendar.weekly_review_sessions(self.sessions, latest, 63):
            if day >= date(2019, 1, 2) and calendar.is_week_end(day):
                proposal = self.decision(day, policy, previous)
                previous = proposal[2]
                reviewed = day
        if reviewed is None:
            raise ResearchError(
                "Share-Count Discipline requires a completed week with 63 trading sessions."
            )
        return reviewed, proposal

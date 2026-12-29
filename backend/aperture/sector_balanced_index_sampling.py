"""Sector-Balanced Index Sampling v1.0.0."""

from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_DOWN, Decimal
from math import isfinite

import numpy as np

from . import calendar, dated_sectors, filed_shares, membership
from .domain import RankedStock, ResearchError
from .index_sampling import allocate_proportionally, sector_slots

STRATEGY_ID = "sector_balanced_index_sampling"
NAME = "Sector-Balanced Index Sampling"
RETURN_SESSIONS = 252
VOLUME_SESSIONS = 63
MIN_DOLLAR_VOLUME = 20_000_000
SHORTLIST = 18
FILING_AGE = 550
TRACKING_PENALTY = 8
SHRINKAGE = 0.20
RETENTION = 0.006
WEIGHT_PRECISION = Decimal(".00000001")
SECTOR_ERROR = "In Data, open More refresh options and add dated sectors to this Research snapshot."
SHARE_ERROR = (
    "In Data, refresh SEC financial data and select the resulting Research snapshot."
)


def require_coverage(kind, metadata, end):
    if kind != "imported" or not dated_sectors.historical_market(metadata):
        raise ResearchError(
            "Choose a historical S&P 500 Research snapshot for this strategy."
        )
    if end > dated_sectors.SEED_END:
        if metadata.get(dated_sectors.PROVIDER, {}).get("through", "") < str(end):
            raise ResearchError(SECTOR_ERROR)
        if not metadata.get("fundamentals", {}).get("observation_ids"):
            raise ResearchError(SHARE_ERROR)


def require_inputs(dataset, end):
    require_coverage(dataset.kind, dataset.metadata, end)
    if end > dated_sectors.SEED_END:
        if dataset.dated_sector_history is None:
            raise ResearchError(SECTOR_ERROR)
        if not dataset.filed_share_history:
            raise ResearchError(SHARE_ERROR)


def load_filings(store, dataset, end, *, collect=None, include_shares=True):
    require_coverage(dataset.kind, dataset.metadata, end)
    if end <= dated_sectors.SEED_END:
        return {}
    issuers = {
        row[1].lstrip("0")
        for archive in (
            dated_sectors.development_archive(),
            dataset.dated_sector_history or (),
        )
        for revision in archive
        if revision["timestamp"][:10] <= str(end)
        for row in revision["rows"].values()
        if row[1]
    }
    shares, captures = filed_shares.filed_extension(
        store,
        set(dataset.metadata["fundamentals"]["observation_ids"]),
        issuers,
        end,
        collect=collect,
        include_shares=include_shares,
    )
    if not captures:
        raise ResearchError(SHARE_ERROR)
    return shares


@dataclass(frozen=True)
class Candidate:
    symbol: str
    sector: str
    issuer: str
    capitalization: float
    volume: float
    returns: np.ndarray
    usable: bool
    filing: tuple


class MarketHistory:
    def __init__(self, dataset):
        first = min(rows[0].session for rows in dataset.bars.values() if rows)
        last = max(rows[-1].session for rows in dataset.bars.values() if rows)
        self.days = calendar.sessions(first, last)
        self.index = {day: i for i, day in enumerate(self.days)}
        self.cutoff = {day: calendar.available_time(day) for day in self.days}
        self.columns = {symbol: i for i, symbol in enumerate(sorted(dataset.bars))}
        shape = (len(self.days), len(self.columns))
        self.close = np.full(shape, np.nan)
        adjusted = np.full_like(self.close, np.nan)
        self.dollars = np.full_like(self.close, np.nan)
        self.volume = np.zeros_like(self.close)
        self.splits = {}
        cash_events = dataset.metadata.get("research_open_income", {})
        for symbol, bars in dataset.bars.items():
            column = self.columns[symbol]
            self.splits[symbol] = tuple(
                (bar.session, float(bar.split)) for bar in bars if bar.split != 1
            )
            for bar in bars:
                day = bar.session
                cutoff = self.cutoff.get(day)
                if cutoff is None or (bar.available_at and bar.available_at > cutoff):
                    continue
                i = self.index[day]
                income = (
                    (bar.research_dividend or bar.dividend)
                    + bar.research_distribution
                    + Decimal(cash_events.get(str(day), {}).get(symbol, "0"))
                )
                self.close[i, column] = float(bar.close)
                adjusted[i, column] = float(bar.close + income) * float(bar.split)
                self.dollars[i, column] = float(bar.close) * bar.volume
                self.volume[i, column] = bar.volume
        self.returns = adjusted[1:] / self.close[:-1] - 1


def tracking_swaps(groups, selected, weights, covariance, cross, retained):
    """Improve tracking with bounded same-sector swaps and an incumbent preference."""
    sizes = np.zeros(len(retained))
    sizes[selected] = weights
    for _ in range(3):
        changed = False
        offset = 0
        for count, candidates in groups:
            for position in range(offset, offset + count):
                old = selected[position]
                choices = candidates[sizes[candidates] == 0]
                if not choices.size:
                    continue
                weight = weights[position]
                gradient = covariance @ sizes - cross
                curvature = (
                    covariance.diagonal()[choices]
                    + covariance[old, old]
                    - 2 * covariance[choices, old]
                )
                delta = TRACKING_PENALTY * (
                    2 * weight * (gradient[choices] - gradient[old])
                    + weight**2 * curvature
                ) - weight * (retained[choices] - retained[old])
                best = int(np.argmin(delta))
                if delta[best] < -1e-13:
                    new = choices[best]
                    selected[position] = new
                    sizes[old], sizes[new] = 0.0, weight
                    changed = True
            offset += count
        if not changed:
            break
    return selected


class SectorBalancedIndexSampling:
    def __init__(self, dataset):
        self.dataset = dataset
        self.history = MarketHistory(dataset)
        self.timeline = dated_sectors.SectorTimeline(
            (
                *dated_sectors.development_archive(),
                *(dataset.dated_sector_history or ()),
            )
        )
        self.filings = defaultdict(list)
        for source in (filed_shares.seed_shares(), dataset.filed_share_history or {}):
            for issuer, records in source.items():
                for filed, period, accession, shares, assets in records:
                    filed_on = date.fromisoformat(filed)
                    self.filings[issuer].append(
                        (
                            filed_shares.available_after(filed_on),
                            filed_on,
                            period,
                            accession,
                            shares,
                            assets,
                        )
                    )
        for records in self.filings.values():
            records.sort()
        self.exclusions = set(dataset.metadata.get("research_exclusions", ()))
        self.month = None
        self.incumbents = {}

    def estimate_size(self, symbol, issuer, day, close):
        return self._estimate_from(self.filings.get(issuer, ()), symbol, day, close)

    def _estimate_from(self, records, symbol, day, close):
        end = bisect_right(records, day, key=lambda row: row[0])
        for ready, filed, period, accession, shares, assets in reversed(records[:end]):
            if (day - filed).days > FILING_AGE:
                break
            adjustment = 1.0
            for split, ratio in self.history.splits[symbol]:
                if filed < split <= day:
                    adjustment *= ratio
            size = close * shares * adjustment
            if size >= 100_000_000 and 0.02 <= size / assets <= 80:
                return size, (
                    str(ready),
                    str(filed),
                    period,
                    accession,
                    shares,
                    assets,
                    adjustment,
                )
        return None

    def listings(self, day, *, paper_labels=None):
        market = self.history
        i = market.index[day]
        labels = (
            paper_labels
            if paper_labels is not None
            else self.timeline.at(market.cutoff[day])
        )
        dated = sorted(
            (
                membership.eligible(self.dataset, day)
                & labels.keys()
                & market.columns.keys()
            )
            - self.exclusions
        )
        for symbol in dated:
            sector, issuer = labels[symbol]
            issuer = issuer.lstrip("0")
            column = market.columns[symbol]
            close = market.close[i, column]
            if not sector or not issuer or not isfinite(close):
                continue
            estimate = self.estimate_size(symbol, issuer, day, close)
            if estimate is None:
                continue
            if sector in ("Telecommunication Services", "Telecommunications Services"):
                sector = "Communication Services"
            size, filing = estimate
            volume = float(
                np.median(
                    market.dollars[max(0, i - VOLUME_SESSIONS + 1) : i + 1, column]
                )
            )
            returns = market.returns[max(0, i - RETURN_SESSIONS) : i, column]
            usable = (
                len(returns) == RETURN_SESSIONS
                and np.isfinite(returns).all()
                and market.volume[i, column] > 0
            )
            yield Candidate(
                symbol, sector, issuer, size, volume, returns, usable, filing
            )

    def candidates(self, day, *, paper_labels=None):
        issuers = {}
        for current in self.listings(day, paper_labels=paper_labels):
            issuer, volume = current.issuer, current.volume
            previous = issuers.get(issuer)
            if previous is None or (volume if isfinite(volume) else 0) > (
                previous.volume if isfinite(previous.volume) else 0
            ):
                issuers[issuer] = current
        return sorted(
            issuers.values(), key=lambda row: (-row.capitalization, row.symbol)
        )

    def preferences(self, pool):
        return None

    def decision(self, day, policy, _previous, *, market=None):
        if market is None:
            market = self.candidates(day)
        params = getattr(self, "variation", {})
        if getattr(self, "omit", ()):
            market = [r for r in market if r.issuer not in self.omit]
        sector_size = Counter()
        eligible = defaultdict(list)
        for row in market:
            sector_size[row.sector] += row.capitalization
            if row.usable and row.volume >= MIN_DOLLAR_VOLUME:
                eligible[row.sector].append(row)
        shortlist = params.get("shortlist", SHORTLIST)
        sectors = sorted(eligible)
        pool = [row for sector in sectors for row in eligible[sector][:shortlist]]
        identities = {row.symbol: (row.sector, row.issuer) for row in pool}
        month = day.year, day.month
        if month == self.month and all(
            identities.get(symbol) == prior for symbol, prior in self.incumbents.items()
        ):
            return None

        if len(sectors) < 9 or len(pool) < policy.positions:
            raise ResearchError(
                f"{NAME} needs {policy.positions} eligible stocks from at least nine sectors on {day}. "
                "Choose a snapshot with broader dated coverage or allow 252 earlier trading sessions."
            )
        i = self.history.index[day]
        spy_column = self.history.columns.get("SPY")
        if spy_column is None:
            raise ResearchError(f"{NAME} requires SPY prices.")
        spy = self.history.returns[max(0, i - RETURN_SESSIONS) : i, spy_column]
        if len(spy) != RETURN_SESSIONS or not np.isfinite(spy).all():
            raise ResearchError(
                f"{NAME} needs 252 complete prior SPY returns on {day}."
            )

        invested = 1 - float(policy.cash_reserve)
        stock_cap, sector_cap = float(policy.max_weight), float(policy.sector_cap)
        demand = allocate_proportionally(
            np.array([sector_size[s] for s in sectors]),
            np.full(len(sectors), sector_cap),
            invested,
        )
        slots = sector_slots(
            demand,
            np.array([min(len(eligible[s]), shortlist) for s in sectors]),
            policy.positions,
            stock_cap,
        )
        budgets = allocate_proportionally(
            demand, np.minimum(sector_cap, slots * stock_cap), invested
        )

        picked, weights, groups = [], [], []
        held = np.array([row.symbol in self.incumbents for row in pool])
        offset = 0
        for sector, count, budget in zip(sectors, slots, budgets, strict=True):
            end = offset + min(len(eligible[sector]), shortlist)
            candidates = np.arange(offset, end)
            offset = end
            if count:
                current = candidates[held[candidates]]
                others = candidates[~held[candidates]]
                picked.extend(np.concatenate((current, others))[:count])
                weights.extend([budget / count] * count)
                groups.append((count, candidates))

        centered = np.column_stack([row.returns for row in pool])
        centered -= centered.mean(axis=0)
        annualize = 252 / (len(spy) - 1)
        covariance = annualize * centered.T @ centered
        shrink = params.get("shrinkage", SHRINKAGE)
        covariance = (1 - shrink) * covariance + shrink * np.diag(covariance.diagonal())
        cross = annualize * centered.T @ (spy - spy.mean())
        incentives = params.get("retention", RETENTION) * held
        preferences = self.preferences(pool)
        if preferences is not None:
            incentives += preferences
        selected = tracking_swaps(
            groups,
            np.asarray(picked),
            np.asarray(weights),
            covariance,
            cross,
            incentives,
        )
        targets, ranked = {}, []
        for index, weight in zip(selected, weights, strict=True):
            row = pool[index]
            targets[row.symbol] = Decimal(str(weight)).quantize(
                WEIGHT_PRECISION, rounding=ROUND_DOWN
            )
            ranked.append(
                RankedStock(
                    row.symbol,
                    0.0,
                    row.sector,
                    {
                        "issuer": row.issuer,
                        "size_filing": row.filing,
                    },
                )
            )
        self.month = month
        self.incumbents = {symbol: identities[symbol] for symbol in targets}
        return (
            ranked,
            [],
            targets,
            [],
            {"shortlist": len(pool), "sector_count": len(sectors)},
        )

    def weekly_review(self, latest, policy):
        require_inputs(self.dataset, latest)
        reviews = calendar.weekly_review_sessions(
            self.history.days, latest, RETURN_SESSIONS + 1
        )
        current = None
        for day in reviews:
            proposal = self.decision(day, policy, {})
            if proposal is not None:
                current = proposal
        if current is None:
            raise ResearchError(
                f"{NAME} needs 252 earlier trading sessions for weekly review."
            )
        return reviews[-1], current

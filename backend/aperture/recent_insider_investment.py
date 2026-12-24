"""Frozen Recent Insider Investment v1.0.0 Research portfolio rules."""

from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_DOWN, Decimal
from math import isfinite, prod
from statistics import median

import numpy as np

from . import calendar, dated_sectors, insider_data, membership
from .domain import RankedStock, ResearchError
from .index_sampling import allocate_proportionally, sector_slots

STRATEGY_ID = "recent_insider_investment"
ANNUAL_SHARE_AGE = 550
PURCHASE_LOOKBACK = 45
MIN_OWNER_PURCHASE = 25_000
MIN_DOLLAR_VOLUME = 20_000_000
VOLUME_SESSIONS = 63
MIN_RETURN_SESSIONS = 252
SIZE_ANCHOR = 0.025
SECTOR_SHORTLIST = 15
RETENTION_RANKS = 2
WEIGHT_PRECISION = Decimal(".00000001")


def centered_ranks(values):
    _, inverse, counts = np.unique(values, return_counts=True, return_inverse=True)
    ranks = (np.cumsum(counts) - (counts + 1) / 2) / max(len(values) - 1, 1)
    return ranks[inverse] - 0.5


def aligned_inputs(seed, extension):
    """Keep archived inputs as filed, with the first next-session availability."""
    combined = {}
    for issuer in seed.keys() | extension.keys():
        rows = sorted([*seed.get(issuer, ()), *extension.get(issuer, ())])
        dated = []
        for filed_on, *values in rows:
            filed = date.fromisoformat(filed_on)
            dated.append((insider_data.available_after(filed), filed, *values))
        combined[issuer] = dated
    return combined


@dataclass(frozen=True)
class Candidate:
    symbol: str
    sector: str
    issuer: str
    capitalization: float
    dollar_volume: float
    usable_prices: bool
    share_filing: tuple


class PriceHistory:
    """As-traded quotes with observation time and listing history kept explicit."""

    def __init__(self, dataset):
        earliest = min(
            bar.session for rows in dataset.bars.values() for bar in rows[:1]
        )
        latest = max(bar.session for rows in dataset.bars.values() for bar in rows[-1:])
        self.days = calendar.sessions(earliest, latest)
        self.index = {day: index for index, day in enumerate(self.days)}
        self.cutoff = {day: calendar.available_time(day) for day in self.days}
        self.bars = {}
        self.sequence = {}
        self.splits = {}
        for symbol, rows in dataset.bars.items():
            timed = tuple(
                bar
                for bar in rows
                if bar.session in self.cutoff
                and (
                    bar.available_at is None
                    or bar.available_at <= self.cutoff[bar.session]
                )
            )
            self.bars[symbol] = timed
            self.sequence[symbol] = tuple(bar.session for bar in timed)
            self.splits[symbol] = tuple(
                (bar.session, float(bar.split)) for bar in rows if bar.split != 1
            )

    def information(self, symbol, day):
        sequence = self.sequence[symbol]
        end = bisect_right(sequence, day)
        if end == 0 or sequence[end - 1] != day:
            return None
        i = self.index[day]
        bars = self.bars[symbol]
        length = min(VOLUME_SESSIONS, i + 1)
        adv = (
            float(median(float(b.close) * b.volume for b in bars[end - length : end]))
            if end >= length and sequence[end - length] == self.days[i - length + 1]
            else float("nan")
        )
        usable = (
            i >= MIN_RETURN_SESSIONS
            and end > MIN_RETURN_SESSIONS
            and sequence[end - MIN_RETURN_SESSIONS - 1]
            == self.days[i - MIN_RETURN_SESSIONS]
            and bars[end - 1].volume > 0
        )
        return float(bars[end - 1].close), adv, usable


class RecentInsiderInvestment:
    """Rank eligible direct purchases inside a capitalization-sampled portfolio."""

    def __init__(self, dataset):
        self.dataset = dataset
        self.prices = PriceHistory(dataset)
        self.timeline = dated_sectors.SectorTimeline(
            (
                *dated_sectors.development_archive(),
                *(dataset.dated_sector_history or ()),
            )
        )
        shares, purchases = insider_data.seed()
        extension = dataset.insider_research or {}
        self.shares = aligned_inputs(shares, extension.get("shares", {}))
        self.purchases = aligned_inputs(purchases, extension.get("purchases", {}))
        self.prior_sectors = {}
        self.month = None

    def market_size(self, symbol, issuer, day, close):
        records = self.shares.get(issuer, ())
        end = bisect_right(records, day, key=lambda r: r[0])
        for ready, filed, period, accession, shares, assets in reversed(records[:end]):
            if (day - filed).days > ANNUAL_SHARE_AGE:
                break
            adjustment = prod(
                ratio
                for split, ratio in self.prices.splits[symbol]
                if filed < split <= day
            )
            estimate = close * shares * adjustment
            if estimate >= 100_000_000 and 0.02 <= estimate / assets <= 80:
                return float(estimate), (
                    str(ready),
                    str(filed),
                    period,
                    accession,
                    shares,
                    assets,
                    float(adjustment),
                )
        return None

    def candidates(self, day, *, paper_labels=None):
        labels = (
            paper_labels
            if paper_labels is not None
            else self.timeline.at(self.prices.cutoff[day])
        )
        dated = sorted(
            membership.eligible(self.dataset, day)
            & labels.keys()
            & self.prices.bars.keys()
        )
        measured = {}
        for symbol in dated:
            sector, issuer = labels[symbol]
            issuer = issuer.lstrip("0")
            point = self.prices.information(symbol, day)
            if not sector or not issuer or point is None:
                continue
            if sector in ("Telecommunication Services", "Telecommunications Services"):
                sector = "Communication Services"
            close, adv, usable = point
            size = self.market_size(symbol, issuer, day, close)
            if size is None:
                continue
            current = Candidate(symbol, sector, issuer, size[0], adv, usable, size[1])
            previous = measured.get(issuer)
            if previous is None or (adv if isfinite(adv) else 0) > (
                previous.dollar_volume if isfinite(previous.dollar_volume) else 0
            ):
                measured[issuer] = current
        return sorted(measured.values(), key=lambda r: (-r.capitalization, r.symbol))

    def purchase_score(self, candidate, day):
        filings = self.purchases.get(candidate.issuer, ())
        known = bisect_right(filings, day, key=lambda r: r[0])
        by_owner = defaultdict(float)
        for _, filed, owner, amount in reversed(filings[:known]):
            if (day - filed).days >= PURCHASE_LOOKBACK:
                break
            by_owner[owner] += amount
        return (
            sum(
                value
                for value in by_owner.values()
                if value
                >= getattr(self, "variation", {}).get(
                    "minimum_purchase", MIN_OWNER_PURCHASE
                )
            )
            / candidate.capitalization
        )

    def pick(self, day, rows, slots, market_size, previous):
        if not slots:
            return [], np.zeros(len(rows))
        size_rank = centered_ranks([r.capitalization for r in rows])
        active = {
            i: v
            for i, row in enumerate(rows)
            if (v := self.purchase_score(row, day)) > 0
        }
        purchase_rank = np.zeros(len(rows))
        if len(active) == 1:
            purchase_rank[next(iter(active))] = 0.5
        elif active:
            purchase_rank[list(active)] = 0.5 + 0.5 * centered_ranks(
                list(active.values())
            )
        size_weight = getattr(self, "variation", {}).get("size_weight", 0.4)
        merit = size_weight * size_rank + (1 - size_weight) * purchase_rank
        anchors = [
            i
            for i, row in enumerate(rows)
            if row.capitalization
            >= getattr(self, "variation", {}).get("size_anchor", SIZE_ANCHOR)
            * market_size
        ][:slots]
        choices = sorted(
            (i for i in range(len(rows)) if i not in anchors),
            key=lambda i: (-merit[i], rows[i].symbol),
        )
        vacancies = slots - len(anchors)
        retained = [
            i
            for i in choices[
                : vacancies
                + getattr(self, "variation", {}).get("retention_ranks", RETENTION_RANKS)
            ]
            if rows[i].symbol in previous
        ][:vacancies]
        chosen = [
            *anchors,
            *retained,
            *[i for i in choices if i not in retained][: vacancies - len(retained)],
        ]
        return chosen, merit

    def decision(self, day, policy, previous_targets, *, market=None):
        if market is None:
            market = self.candidates(day)
        if getattr(self, "omit", ()):
            market = [r for r in market if r.issuer not in self.omit]
        sector_size = Counter()
        groups = defaultdict(list)
        for stock in market:
            sector_size[stock.sector] += stock.capitalization
            if stock.usable_prices and stock.dollar_volume >= MIN_DOLLAR_VOLUME:
                groups[stock.sector].append(stock)
        if not groups:
            raise ResearchError(
                "Recent Insider Investment needs timely original issuer data and 252 prior trading sessions. Choose a later start or refresh the Research snapshot."
            )
        sectors = sorted(groups)
        market_size = sum(row.capitalization for row in market)
        invested = 1 - float(policy.cash_reserve)
        sector_cap = float(policy.sector_cap)
        stock_cap = float(policy.max_weight)
        demand = allocate_proportionally(
            np.array([sector_size[s] for s in sectors]),
            np.full(len(sectors), sector_cap),
            invested,
        )
        slots = sector_slots(
            demand,
            np.array([len(groups[s]) for s in sectors]),
            policy.positions,
            stock_cap,
        )
        budgets = allocate_proportionally(
            demand, np.minimum(sector_cap, slots * stock_cap), invested
        )
        shortlists = {
            s: groups[s][: max(SECTOR_SHORTLIST, count)]
            for s, count in zip(sectors, slots, strict=True)
        }
        identities = {
            r.symbol: (r.sector, r.issuer) for rows in shortlists.values() for r in rows
        }
        month = day.year, day.month
        if self.month == month and all(
            identities.get(s) == label for s, label in self.prior_sectors.items()
        ):
            return None

        targets = {}
        ranked = []
        for sector, count, budget in zip(sectors, slots, budgets, strict=True):
            rows = shortlists[sector]
            selected, merit = self.pick(day, rows, count, market_size, previous_targets)
            sizing = np.asarray([rows[i].capitalization ** 0.5 for i in selected])
            weights = allocate_proportionally(
                sizing, np.full(len(selected), stock_cap), budget
            )
            for i, weight in zip(selected, weights, strict=True):
                stock = rows[i]
                targets[stock.symbol] = Decimal(str(weight)).quantize(
                    WEIGHT_PRECISION, rounding=ROUND_DOWN
                )
                ranked.append(
                    RankedStock(
                        stock.symbol,
                        float(merit[i]),
                        sector,
                        {
                            "size": stock.capitalization,
                            "issuer": stock.issuer,
                            "share_filing": stock.share_filing,
                        },
                    )
                )
        self.month = month
        self.prior_sectors = {symbol: identities[symbol] for symbol in targets}
        return ranked, [], targets, [], {"size_measured": len(market)}

    def weekly_review(self, latest, policy):
        insider_data.require_inputs(self.dataset, latest)
        days = self.prices.days
        warm = days[MIN_RETURN_SESSIONS:]
        reviews = calendar.weekly_review_sessions(days, latest, MIN_RETURN_SESSIONS + 1)
        selected = {}
        current = None
        for day in reviews:
            if warm and day >= warm[0]:
                proposal = self.decision(day, policy, selected)
                if proposal is not None:
                    current = proposal
                    selected = proposal[2]
        if current is None or not reviews:
            raise ResearchError(
                "Choose a Research snapshot with 252 prior sessions for the weekly review."
            )
        ranked, excluded, targets, notes, audit = current
        return reviews[-1], (
            ranked,
            excluded,
            targets,
            [*notes, insider_data.NOTE],
            audit,
        )

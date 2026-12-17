"""Weekly payout-stability selection for research."""

from collections import Counter
from decimal import Decimal

import numpy as np

from .domain import RankedStock
from .earnings_tracker import WeeklyIncomeResearch, filing_components
from .portfolio import target_weights
from .sectors import sectors_on
from .signals import percentile_ranks

STRATEGY_ID = "payout_stability"
PRICE_STRATEGY_ID = "payout_stability_price"
LIQUID_POOL = 120
LIQUIDITY_SESSIONS = 63
DISTRIBUTION_SESSIONS = 252
MIN_DISTRIBUTIONS = 4
COMPLETED_EVENT_SESSIONS = 5
PAYOUT_WEIGHT = 0.5
INCUMBENT_CREDIT = 0.08
LIQUIDITY_POWER = Decimal("0.35")
MAX_PER_SECTOR = 6


class PayoutStability(WeeklyIncomeResearch):
    """Rank eligible profitable dividend payers by payout consistency."""

    def __init__(self, dataset, *, price_confirmation=False):
        super().__init__(dataset)
        self.price_confirmation = price_confirmation
        self.cash_dividends = np.zeros_like(self.returns)
        self.closes = np.full_like(self.returns, np.nan)
        self.dollar_volume = np.full_like(self.returns, np.nan)
        splits = np.ones_like(self.returns)
        for symbol, bars in self.dataset.bars.items():
            column = self.index[symbol]
            for bar in bars:
                row = self.dates[bar.session]
                self.cash_dividends[row, column] = float(
                    bar.research_dividend or bar.dividend
                )
                self.closes[row, column] = float(bar.close)
                splits[row, column] = float(bar.split)
                if bar.volume > 0:
                    self.dollar_volume[row, column] = float(bar.close) * bar.volume
        self.split_basis = np.cumprod(splits, axis=0)
        self.market = self.returns[:, self.index["SPY"]]

    def _signals(self, row, column):
        start = row + 1 - DISTRIBUTION_SESSIONS
        history = self.cash_dividends[start : row + 1, column]
        paid = start + np.flatnonzero(history > 0)
        if len(paid) < MIN_DISTRIBUTIONS:
            return True, None
        completed = paid[paid + COMPLETED_EVENT_SESSIONS <= row]
        if not len(completed):
            return True, None
        event_start = completed[-1] + 1
        response = slice(event_start, event_start + COMPLETED_EVENT_SESSIONS)
        price_strength = (self.returns[response, column] - self.market[response]).sum()
        dates = paid[-MIN_DISTRIBUTIONS:]
        amounts = self.cash_dividends[dates, column] * (
            self.split_basis[dates, column] / self.split_basis[row, column]
        )
        stability = -amounts.std(ddof=1) / amounts.mean()
        if not np.isfinite(stability) or not np.isfinite(price_strength):
            return False, None
        return True, (float(stability), float(price_strength))

    def decision(self, day, policy, incumbents=()):
        candidates, _, audit = self._candidates(day)
        names = sorted(candidates)
        row = self.dates[day]
        columns = [self.index[name] for name in names]
        window = self.dollar_volume[row + 1 - LIQUIDITY_SESSIONS : row + 1, columns]
        medians = np.nanmedian(window, axis=0)
        liquidity = dict(zip(names, medians, strict=True))
        pool, issuers = [], set()
        for index in np.argsort(-medians, kind="stable"):
            name = names[index]
            volume = liquidity[name]
            issuer, _ = candidates[name]
            if not np.isfinite(volume) or volume <= 0 or issuer in issuers:
                continue
            pool.append(name)
            issuers.add(issuer)
            if len(pool) == LIQUID_POOL:
                break

        unavailable = []
        scores = {}
        for name in sorted(pool):
            column = self.index[name]
            if not self.closes[row, column] > 0:
                unavailable.append(name)
                continue
            valid, signal = self._signals(row, column)
            if not valid:
                unavailable.append(name)
            if signal is not None:
                scores[name] = signal
        payout_ranks = percentile_ranks({name: v[0] for name, v in scores.items()})
        price_ranks = (
            percentile_ranks({name: v[1] for name, v in scores.items()})
            if self.price_confirmation
            else {}
        )
        scores_by_name = {
            name: PAYOUT_WEIGHT * payout
            + (1 - PAYOUT_WEIGHT) * price_ranks.get(name, 0)
            + INCUMBENT_CREDIT * (name in incumbents)
            for name, payout in payout_ranks.items()
        }
        sectors = sectors_on(self.dataset, day)
        ranked, sector_counts = [], Counter()
        for name in sorted(
            scores_by_name, key=lambda name: (-scores_by_name[name], name)
        ):
            sector = sectors.get(name, "Unknown")
            if sector_counts[sector] >= MAX_PER_SECTOR:
                continue
            sector_counts[sector] += 1
            issuer, filing = candidates[name]
            ranked.append(
                RankedStock(
                    name,
                    scores_by_name[name],
                    sector,
                    {
                        **filing_components(issuer, filing),
                        "median_dollar_volume": str(liquidity[name]),
                        "payout_stability": scores[name][0],
                        **(
                            {"post_distribution_price_strength": scores[name][1]}
                            if self.price_confirmation
                            else {}
                        ),
                    },
                )
            )
            if len(ranked) == policy.positions:
                break
        weights, notes = target_weights(
            ranked,
            policy,
            weight_by_liquidity=True,
            liquidity_power=LIQUIDITY_POWER,
        )
        return (
            ranked,
            [],
            weights,
            notes,
            {
                **audit,
                "pool": len(pool),
                "usable": len(pool) - len(unavailable),
                "pool_unavailable": unavailable,
                "dividend_pattern_eligible": len(scores),
            },
        )

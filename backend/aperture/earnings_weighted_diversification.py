"""Blend an earnings-size portfolio with the published liquidity and payout rules."""

from collections import Counter
from dataclasses import replace
from decimal import Decimal

import numpy as np

from .domain import RankedStock, ResearchError
from .earnings_tracker import filing_components
from .liquid_income import LiquidIncomeResearch, midrank_percentiles
from .liquidity_volatility import LiquidityVolatilityRotation
from .membership import eligible
from .payout_stability import PayoutStability
from .portfolio import blend_sleeve_targets, target_weights
from .sectors import sectors_on

STRATEGY_ID = "diversified_earnings_size"
SHARES = {
    "earnings_size": Decimal(".35"),
    "liquidity": Decimal(".325"),
    "payout": Decimal(".325"),
}
HOLD_BAND = Decimal(".0015")


def check_sleeves(results, roster):
    """Losses and genuine nonpayers are observed. Missing data never funds another sleeve."""
    empty = []
    # The three sleeves share the same base price and income screen.
    # Pool-specific missing data can affect different names in each sleeve.
    missing = set()
    base = roster
    for name, (_, _, targets, _, audit) in results.items():
        stats = audit["factors"]["periodic_net_income"]
        complete = stats["positive"] + stats["nonpositive"]
        base = min(base, complete)
        missing.update(audit.get("pool_unavailable", ()))
        pool = audit.get("pool", 0)
        usable = audit.get("usable", pool)
        complete -= pool - usable
        audit.update(roster=roster, complete=complete, target_count=len(targets))
        if (
            not roster
            or 100 * complete < 95 * roster
            or 100 * usable < 95 * pool
            or (not targets and complete < roster)
        ):
            raise ResearchError(
                f"Earnings-Weighted Diversification: {name} has {complete}/{roster} complete inputs "
                f"and {usable}/{pool} usable pool members. Require 95% coverage and no missing inputs for an empty sleeve."
            )
        if not targets:
            empty.append(name)
    joint = base - len(missing)
    if joint * 100 < 95 * roster:
        raise ResearchError(
            f"Earnings-Weighted Diversification: {joint}/{roster} members have complete inputs across all sleeves. Require 95% joint coverage."
        )
    return empty, joint


class EarningsWeightedDiversification(LiquidIncomeResearch):
    week_end_only = True

    def __init__(self, dataset):
        super().__init__(dataset)
        self.models = {
            "liquidity": LiquidityVolatilityRotation(dataset),
            "payout": PayoutStability(dataset),
        }
        self.previous = dict.fromkeys(SHARES, ())

    def _earnings_sleeve(self, day, policy):
        candidates, skipped, audit = self._candidates(day)
        end = self.dates[day] + 1
        pool = self._liquid_pool(candidates, slice(end - 63, end), 100)
        usable, earnings = [], []
        for symbol, volume in pool:
            cik, report = candidates[symbol]
            if report.start is None or report.start > report.end:
                continue
            size = report.scale
            if np.isfinite(size) and size > 0:
                usable.append((symbol, volume, cik, report))
                earnings.append(size)

        unavailable = sorted({s for s, _ in pool} - {row[0] for row in usable})
        scores = midrank_percentiles(earnings)
        incumbents = self.previous["earnings_size"]
        scores += 0.10 * np.isin([row[0] for row in usable], incumbents)
        sectors = sectors_on(self.dataset, day)
        sector_counts = Counter()
        ranked, scales = [], {}
        for index in np.argsort(-scores, kind="stable"):
            symbol, volume, cik, report = usable[index]
            sector = sectors.get(symbol) or "Unknown"
            if sector_counts[sector] >= 6:
                continue
            sector_counts[sector] += 1
            components = {
                **filing_components(cik, report),
                "median_dollar_volume": volume,
            }
            ranked.append(RankedStock(symbol, float(scores[index]), sector, components))
            scales[symbol] = Decimal(str(earnings[index])) ** Decimal(".5")
            if len(ranked) == policy.positions:
                break

        targets, notes = target_weights(ranked, policy, weight_scales=scales)
        return (
            ranked,
            skipped,
            targets,
            notes,
            {
                **audit,
                "pool": len(pool),
                "usable": len(usable),
                "pool_unavailable": unavailable,
            },
        )

    def decision(self, day, policy, incumbents=(), *, current_weights=None):
        earnings = self._earnings_sleeve(day, replace(policy, positions=30))
        results = {"earnings_size": earnings}
        base_policy = replace(policy, positions=25)
        for name, model in self.models.items():
            results[name] = model.decision(day, base_policy, self.previous[name])
        roster = self.dataset.metadata.get("trading_roster")
        if roster is None:
            roster = eligible(self.dataset, day) - {"SPY"}
        empty, joint = check_sleeves(results, len(roster))
        notes = [
            f"{name} sleeve: {note}"
            for name, result in results.items()
            for note in result[3]
        ]
        if empty:
            # Retain the unused share of the investment budget even when
            # truncation to 20 names would otherwise redistribute it.
            unused = sum(SHARES[name] for name in empty)
            policy = replace(
                policy,
                cash_reserve=policy.cash_reserve + (1 - policy.cash_reserve) * unused,
            )
            notes.append(
                f"No eligible targets for {', '.join(empty)} with complete data. Its budget stays in cash."
            )
        for name, result in results.items():
            self.previous[name] = tuple(result[2])

        ranked, targets, retained = blend_sleeve_targets(
            results, SHARES, policy, current_weights or {}, band=HOLD_BAND
        )
        return (
            ranked,
            earnings[1],
            targets,
            notes,
            {
                **earnings[4],
                "joint_complete": joint,
                "sleeves": {name: result[4] for name, result in results.items()},
                "retained_weights": retained,
            },
        )

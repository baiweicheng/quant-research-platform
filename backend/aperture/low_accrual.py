"""Low Accrual Sector Sampler v1.0.0. Research only."""

import json
from collections import defaultdict
from dataclasses import replace
from datetime import date
from functools import lru_cache
from itertools import groupby

import numpy as np

from . import calendar, dated_sectors, filed_shares, membership, research_data
from .annual_signal_data import issuer_at
from .domain import ResearchError
from .sector_balanced_index_sampling import (
    RETURN_SESSIONS,
    VOLUME_SESSIONS,
    SectorBalancedIndexSampling,
)
from .sector_balanced_index_sampling import (
    require_inputs as require_sampling,
)

SEED = "17d39ca43ed442c97f2c56487b0c0b16d09d8c62ec17e8d4e725e549dcaf3b5a"
MISSING = "Refresh SEC financial data and select the resulting Research snapshot for Low Accrual."


@lru_cache(maxsize=1)
def seed():
    return json.loads(filed_shares.seed_file("low_accrual_through_2023.json.gz", SEED))


def require_inputs(dataset, end):
    require_sampling(dataset, end)
    if end > dated_sectors.SEED_END and not dataset.accrual_history:
        raise ResearchError(MISSING)


def resolve(symbol, labels, day):
    if symbol in labels:
        sector, raw = labels[symbol]
        cik = issuer_at(symbol, raw, day)
        if cik.isdigit():
            return sector, cik
    for old, expected, until in seed()["aliases"].get(symbol, ()):
        if old in labels and (not until or str(day) <= until):
            sector, raw = labels[old]
            cik = issuer_at(old, raw, day)
            if cik.zfill(10) in expected:
                return sector, cik
    return None


def latest(records, day):
    for period, ready, accession, cash, net, opening, closing in reversed(records):
        if ready > str(day):
            continue
        # An incomplete newer annual filing supersedes the old signal.
        if (
            not 0 <= (day - date.fromisoformat(period)).days <= 550
            or None in (cash, net, opening, closing)
            or min(opening, closing) <= 0
        ):
            return None
        return {
            "period": period,
            "available": ready,
            "accession": accession,
            "operating_cash_flow": cash,
            "net_income": net,
            "opening_assets": opening,
            "closing_assets": closing,
            "score": (cash - net) / ((opening + closing) / 2),
        }
    return None


def reports_by_issuer(dataset):
    reports = defaultdict(list)
    for source in (seed()["reports"], dataset.accrual_history or {}):
        for issuer, records in source.items():
            reports[issuer].extend(records)
    for records in reports.values():
        records.sort(key=lambda r: r[:3])
    return reports


class LowAccrualSampler(SectorBalancedIndexSampling):
    def __init__(self, dataset):
        super().__init__(dataset)
        self.issues = research_data.indexed_issues(dataset)
        self.reports = reports_by_issuer(dataset)
        self.fallback = defaultdict(list)
        for issuer, records in seed()["shares"].items():
            for filed, period, acc, shares, assets in records:
                when = date.fromisoformat(filed)
                self.fallback[issuer].append(
                    (
                        filed_shares.available_after(when),
                        when,
                        period,
                        acc,
                        shares,
                        assets,
                    )
                )
            self.fallback[issuer].sort()

    def estimate_size(self, symbol, issuer, day, close):
        return super().estimate_size(symbol, issuer, day, close) or self._estimate_from(
            self.fallback[issuer], symbol, day, close
        )

    def preferences(self, pool):
        bonuses = np.zeros(len(pool))
        for _, group in groupby(range(len(pool)), key=lambda i: pool[i].sector):
            rank = sorted(
                group,
                key=lambda i: (-self.inputs[pool[i].issuer]["score"], pool[i].symbol),
            )
            if len(rank) > 1:
                bonuses[rank] = 0.02 * np.linspace(0.5, -0.5, len(rank))
        return bonuses

    def decision(self, day, policy, previous):
        h = self.history
        i = h.index[day]
        if i < RETURN_SESSIONS:
            raise ResearchError(
                "Low Accrual requires 252 earlier trading sessions for its first decision."
            )
        universe = membership.eligible(self.dataset, day)
        raw = self.timeline.at(h.cutoff[day])
        labels = {s: label for s in universe if (label := resolve(s, raw, day))}
        bad = research_data.blocked_inputs(
            self.dataset,
            universe | {"SPY"},
            h.days[i - RETURN_SESSIONS],
            day,
            issue_index=self.issues,
        )
        if "SPY" in bad:
            raise ResearchError("Low Accrual requires complete SPY history.")
        self.inputs = {}
        covered = 0
        issuers = {}
        for row in self.listings(day, paper_labels=labels):
            j = h.columns[row.symbol]
            if (
                row.symbol in bad
                or not (h.dollars[i - VOLUME_SESSIONS + 1 : i + 1, j] > 0).all()
            ):
                continue
            report = latest(self.reports[row.issuer], day)
            if report is None:
                continue
            self.inputs[row.issuer] = report
            covered += int(row.usable)
            prior = issuers.get(row.issuer)
            if prior is None or row.volume > prior.volume:
                issuers[row.issuer] = row
        if not universe or covered * 100 < 95 * len(universe):
            raise ResearchError(
                f"Low Accrual on {day} has complete inputs for {covered} of {len(universe)} members. At least 95% is required. Check price history, dated sectors and original annual SEC financials."
            )
        market = sorted(issuers.values(), key=lambda r: (-r.capitalization, r.symbol))
        proposal = super().decision(day, policy, previous, market=market)
        if proposal is None:
            return None
        ranked, excluded, targets, notes, audit = proposal
        scored = []
        for stock in ranked:
            report = self.inputs[stock.components["issuer"]]
            scored.append(
                replace(
                    stock,
                    score=report["score"],
                    components={**stock.components, **report},
                )
            )
        return (
            scored,
            excluded,
            targets,
            notes,
            dict(audit, members=len(universe), assessed=covered),
        )

    def weekly_review(self, latest_day, policy):
        require_inputs(self.dataset, latest_day)
        proposal = None
        for day in calendar.weekly_review_sessions(
            self.history.days, latest_day, RETURN_SESSIONS + 1
        ):
            if day >= date(2019, 1, 2) and calendar.is_week_end(day):
                proposal = self.decision(day, policy, {}) or proposal
                reviewed = day
        if proposal is None:
            raise ResearchError(
                "Low Accrual needs a completed week with 252 prior sessions."
            )
        return reviewed, proposal

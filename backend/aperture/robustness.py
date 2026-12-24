"""Frozen development scenarios and linked forward-window diagnostics."""

import itertools
from collections import defaultdict
from datetime import date
from decimal import Decimal
from statistics import mean, median, stdev

from .domain import (
    ANCHOR_FILING_IDS,
    DRAWDOWN_BUFFER_IDS,
    FASTER_ROTATION,
    OLS_TRACKER,
    ONE,
    ZERO,
    ResearchError,
    decimal,
)
from .lifecycles import recipients


def registration(identifier):
    if identifier in ANCHOR_FILING_IDS:
        params = {"anchors": 8, "pool": 150}
        if identifier == "anchor_satellite_buffer":
            params.update(anchors=10, anchor_rank=16, satellite_rank=40)
        if identifier in DRAWDOWN_BUFFER_IDS:
            fast = identifier == FASTER_ROTATION
            params.update(
                drawdown=0.10,
                anchor_rank=14,
                wide_anchor=20,
                satellite_rank=18 if fast else 36,
                wide_satellite=23 if fast else 54,
            )
    elif identifier == OLS_TRACKER:
        params = {"pool": 150}
    elif identifier == "open_close_range_efficiency":
        params = {"blend": 0.48, "incumbent": 0.22, "floor": 0.5, "ceiling": 2.0}
    elif identifier == "recent_insider_investment":
        params = {
            "size_weight": 0.4,
            "size_anchor": 0.025,
            "minimum_purchase": 25000,
            "retention_ranks": 2,
        }
    elif identifier == "sector_balanced_index_sampling":
        params = {"shrinkage": 0.2, "retention": 0.006, "shortlist": 18}
    else:
        raise ResearchError("This recipe does not have a registered stress suite.")
    variants = []
    for key, base in params.items():
        for direction in [-1, 1]:
            value = round(base * (1 + 0.15 * direction), 8)
            if isinstance(base, int):
                value = base + direction * max(1, int(base * 0.15 + 0.5))
            variants.append({key: value})
    return {
        "base": params,
        "variants": variants,
        "annual_lead": 0.02,
        "relative_limit": 0.08,
        "method": "forward-stress-v1",
    }


class Contributions:
    """Dollar gains by dated issuer, including held distributions and merger proceeds."""

    def __init__(self):
        self.labels = {}
        self.totals = defaultdict(lambda: ZERO)
        self.previous = {}
        self.names = defaultdict(set)

    def decision(self, ranked, targets):
        for stock in ranked:
            if stock.symbol in targets:
                key = str(
                    stock.components.get("cik") or stock.components.get("issuer") or ""
                ).lstrip("0")
                if not key.isdigit():
                    raise ResearchError(
                        "Cannot verify an issuer for the exclusion replay."
                    )
                self.labels[stock.symbol] = key

    def close(self, bars, portfolio, fills, events, prior):
        delta = defaultdict(lambda: ZERO)
        for s, value in self.previous.items():
            delta[s] -= value
        for event in events:
            s = event["source"]
            if s not in prior:
                continue
            delta[s] += prior[s] * decimal(event.get("cash", "0"))
            for name, ratio in recipients(event):
                self.labels.setdefault(name, self.labels[s])
                amount = prior[s] * ratio * bars[name].close
                delta[s] += amount
                delta[name] -= amount
        for fill in fills:
            delta[fill["symbol"]] += (1 if fill["side"] == "Sell" else -1) * decimal(
                fill["notional"]
            ) - decimal(fill["fee"])
        for s, amount in portfolio.research_income:
            delta[s] += amount
        for s, qty in portfolio.positions.items():
            delta[s] += qty * bars[s].close
        for s, amount in delta.items():
            issuer = self.labels[s]
            self.names[issuer].add(s)
            self.totals[issuer] += amount

    def mark(self, portfolio, bars):
        self.previous = {s: q * bars[s].close for s, q in portfolio.positions.items()}

    def leaders(self):
        ranked = sorted(self.totals, key=lambda key: (-self.totals[key], key))
        if len(ranked) < 2:
            raise ResearchError(
                "At least two identifiable contributing issuers are required."
            )
        return [
            {
                "issuer": key,
                "symbols": sorted(self.names[key]),
                "gain": float(self.totals[key]),
            }
            for key in ranked[:2]
        ]


def chain(curves, *, precise=False):
    equity = spy = high = peak = ONE
    decline = relative = ZERO
    days = wins = 0
    leads = []
    active = []
    for rows in curves:
        duration = (
            date.fromisoformat(rows[-1]["session"])
            - date.fromisoformat(rows[0]["session"])
        ).days
        days += duration
        a, b = equity, spy
        for first, last in itertools.pairwise(rows):
            x = decimal(last["equity"]) / decimal(first["equity"])
            y = decimal(last["benchmark"]) / decimal(first["benchmark"])
            active.append(float(x - y))
            equity *= x
            spy *= y
            high = max(high, equity)
            peak = max(peak, equity / spy)
            decline = max(decline, ONE - equity / high)
            relative = max(relative, ONE - equity / spy / peak)
        power = Decimal("365.25") / duration
        wins += equity / a > spy / b
        leads.append(float((equity / a) ** power - (spy / b) ** power))
    power = Decimal("365.25") / days
    spread = equity**power - spy**power
    sigma = stdev(active) if len(active) > 1 else 0
    return {
        "lead": spread if precise else float(spread),
        "relative": float(relative),
        "decline": float(decline),
        "wins": wins,
        "worst": min(leads),
        "ir": 252**0.5 * mean(active) / sigma if sigma else None,
        "positive": equity > spy,
        "return_pass": spread >= Decimal(".02"),
        "risk_pass": relative <= Decimal(".08"),
    }


def score(groups, leaders):
    results = {key: chain(curves, precise=True) for key, curves in groups.items()}
    base = results["Base"]
    neighbors = [v for k, v in results.items() if k.startswith("Sensitivity")]
    positive = sum(v["positive"] for v in neighbors)
    middle = median(v["lead"] for v in neighbors)
    checks = {
        "Annual lead ≥ 2 pp": base["return_pass"],
        "Relative drawdown ≤ 8%": base["risk_pass"],
        **{
            k + " ahead of SPY": results[k]["positive"]
            for k in ["Double costs", "One session later", "Exclude top two"]
        },
        "At least half positive": positive * 2 >= len(neighbors),
        "Median retains half the lead": middle >= base["lead"] / 2,
    }
    for result in results.values():
        result["lead"] = float(result["lead"])
    return {
        "checks": checks,
        "results": results,
        "leaders": leaders,
        "positive": positive,
        "count": len(neighbors),
        "median": float(middle),
    }


def confirmation(curve):
    result = chain([curve])
    return {
        "lead": result["lead"],
        "relative": result["relative"],
        "checks": {
            "Ahead of SPY": result["positive"],
            "Relative drawdown ≤ 8%": result["risk_pass"],
        },
    }

"""Weekly buffered size/yield portfolios and the quarterly OLS tracker."""

from bisect import bisect_right
from collections import Counter
from datetime import date
from decimal import Decimal

import numpy as np

from . import calendar, dated_sectors, membership
from .annual_signal_data import issuer_at
from .domain import (
    COMBINED_YIELD,
    DRAWDOWN_BUFFER_IDS,
    FASTER_ROTATION,
    OLS_TRACKER,
    RankedStock,
    ResearchError,
)
from .portfolio import target_weights
from .price_volume_strategies import midrank
from .reference_signals import WeeklyMarket, original_pair, require_inputs
from .sectors import normalize
from .share_reduction import reduction

# Price-history identifiers -> historical sector-table symbols, latest first.
ALIASES = {
    "AABA": ("YHOO",),
    "ANDV": ("TSO",),
    "APTV": ("DLPH",),
    "BALL": ("BLL",),
    "BBWI": ("LB",),
    "BF.B": ("BF-B",),
    "BHGE": ("BHI",),
    "BKNG": ("PCLN",),
    "BNY": ("BK",),
    "BRK.B": ("BRK-B",),
    "CBRE": ("CBG",),
    "COR": ("ABC",),
    "CPRI": ("KORS",),
    "CTRA": ("COG",),
    "DD.OLD": ("DD",),
    "DOC": ("PEAK", "HCP"),
    "DOW.OLD": ("DOW",),
    "EG": ("RE",),
    "ELV": ("ANTM",),
    "FBIN": ("FBHS",),
    "FOX.OLD": ("FOX",),
    "FOXA.OLD": ("FOXA",),
    "J": ("JEC",),
    "JEF": ("LUK",),
    "KDP": ("DPS",),
    "LUMN": ("CTL",),
    "META": ("FB",),
    "MRSH": ("MMC",),
    "RTX": ("UTX",),
    "RVTY": ("PKI",),
    "SW": ("WRK",),
    "TFC": ("BBT",),
    "TPR": ("COH",),
    "TT": ("IR",),
    "WELL": ("HCN",),
    "WTW": ("WLTW",),
    "WYND": ("WYN",),
    "GEN": ("NLOK", "SYMC"),
    "PARA": ("VIAC", "CBS"),
    "DAY": ("CDAY",),
}


# Additional aliases verified in the extension archive. Do not retroactively
# change the frozen development universe with observations from later dates.
EXTENSION_ALIASES = {
    "VMRK": ("EQR", "906107"),
    "SKYD": ("PSKY", "2041610"),
    "ECHO": ("SATS", "1415404"),
}


def dated_labels(market, t):
    labels = market.timeline.at(market.cutoffs[t])
    # Keep the dated sector and CIK. Never substitute a present-day classification.
    for name, old in ALIASES.items():
        for alias in old:
            if alias in labels:
                labels.setdefault(name, labels[alias])
                break
    if market.days[t] > dated_sectors.SEED_END:
        for name, (alias, cik) in EXTENSION_ALIASES.items():
            if alias in labels and str(labels[alias][1]).lstrip("0") == cik:
                labels.setdefault(name, labels[alias])
    return labels


def percentile(values):
    return np.where(np.isfinite(values), midrank(values), 0.35)


def shareholder_yield(dps, price, income, eps, net_reduction, adjusted):
    # A covered dividend cannot be negative. A zero dividend is still observed.
    dividend = np.minimum(dps, np.maximum(eps, 0)) if adjusted else dps
    return np.where(income > 0, dividend / price + net_reduction, np.nan)


def sleeve(ranking, incumbents, keep, count, sectors):
    chosen = []
    counts = Counter()
    retained = [s for s in ranking[:keep] if s in incumbents]
    for symbol in retained + ranking:
        sector = sectors[symbol]
        if symbol in chosen or counts[sector] >= 5:
            continue
        chosen.append(symbol)
        counts[sector] += 1
        if len(chosen) == count:
            break
    if len(chosen) != count:
        raise ResearchError(
            "Too few eligible stocks across dated sectors for this sleeve."
        )
    return chosen


def eliminate(x, y):
    """Refit the no-intercept ridge regression, rescaling ridge after each deletion."""
    gram = x.T @ x
    cross = x.T @ y
    std = x.std(axis=0)
    idx = np.arange(x.shape[1])
    while True:
        g = gram[np.ix_(idx, idx)]
        g.flat[:: len(idx) + 1] += 1e-4 * np.diag(g).mean()
        try:
            w = np.linalg.solve(g, cross[idx])
        except np.linalg.LinAlgError:
            raise ResearchError(
                "The tracker needs nonconstant historical returns."
            ) from None
        if len(idx) == 20:
            break
        idx = np.delete(idx, np.argmin(np.abs(w) * std[idx]))
    weights = np.clip(w, 0, 0.06)
    if not np.isfinite(weights).all() or weights.sum() <= 0:
        raise ResearchError(
            "The quarterly regression found no positive investable weights."
        )
    return idx, weights * 0.97 / weights.sum()


class Universe:
    def __init__(self, market, day, *, paper_labels=None):
        t = market.index[day]
        if t < 252:
            raise ResearchError(
                f"{day}: allow 252 prior trading sessions for this strategy."
            )
        self.t = t
        self.market = market
        labels = paper_labels if paper_labels is not None else dated_labels(market, t)
        roster = membership.eligible(market.dataset, day) - {"SPY"}
        if paper_labels is not None:
            # Held departures have prices for sales but are outside the index.
            roster = roster & {
                m["symbol"] for m in market.dataset.metadata["membership"]["members"]
            }
        allowed = roster - set(market.dataset.metadata.get("research_exclusions", ()))
        self.names = sorted(allowed & market.columns.keys() & labels.keys())
        self.cols = [market.columns[s] for s in self.names]
        self.sectors = {s: normalize(labels[s][0]) for s in self.names}
        self.ids = {s: issuer_at(s, labels[s][1], day) for s in self.names}
        self.liquidity = np.median(market.dollars[t - 62 : t + 1, self.cols], axis=0)
        self.prices = market.close[t, self.cols]
        self.eligible = [
            s
            for i, s in enumerate(self.names)
            if np.isfinite(self.liquidity[i])
            and np.isfinite(self.prices[i])
            and self.sectors[s] != "Unknown"
        ]
        unavailable = roster - set(self.eligible)
        self.exclusions = [
            {
                "symbol": s,
                "reason": "Missing market history, dated label or verified listing.",
            }
            for s in sorted(unavailable)
        ]
        self.input_gaps = {r["symbol"]: r["reason"] for r in self.exclusions}
        self.audit = {
            "roster": len(roster),
            "eligible": len(roster),
            "covered": len(self.eligible),
            "cutoff": market.cutoff_text[t],
            "labeled": len(self.names),
        }

    def one_class_per_issuer(self, incumbents):
        liquidity = dict(zip(self.names, self.liquidity, strict=True))
        selected = {}
        for symbol in sorted(
            self.eligible, key=lambda s: (s not in incumbents, -liquidity[s], s)
        ):
            issuer = self.ids[symbol]
            chosen = selected.setdefault(issuer, symbol)
            if chosen != symbol:
                self.exclusions.append(
                    {
                        "symbol": symbol,
                        "reason": f"Same issuer as selected class {chosen}.",
                    }
                )
        self.eligible = sorted(selected.values())
        self.audit["ranked_issuers"] = len(self.eligible)

    def scores(self, day, adjusted, incumbents=frozenset()):
        m, t = self.market, self.t
        basis = m.split_close[t, self.cols] / self.prices
        dps = m.payouts_at(t, self.cols).sum(axis=0) / basis
        income, eps, net_reduction = np.full((3, len(self.cols)), np.nan)
        reasons = Counter()
        unverified_basis = set()
        self.revisions = set()
        self.share_pairs = {}
        for i, s in enumerate(self.names):
            row, _, reason = original_pair(
                m.filings.get(self.ids[s], ()), day, m.cutoff_text[t]
            )
            if row.get("corrected_accession"):
                self.revisions.add(row["accession"])
            if reason:
                reasons[reason] += 1
                continue
            income[i] = float(row.get("net_income", np.nan))
            if pair := row.get("share_pair"):
                net_reduction[i] = reduction(pair)
            self.share_pairs[s] = row.get("share_pair")
            filed_eps = row.get("eps")
            if filed_eps is None:
                filing = row.get("listing_eps", {}).get(s)
                if filing:
                    filed_eps = filing["value"]
                    self.revisions.add(row["accession"])
            if filed_eps is not None:
                j = bisect_right(m.days, date.fromisoformat(row["filed"])) - 1
                if j >= 0:
                    col = self.cols[i]
                    if m.verified_basis(col, j, t):
                        eps[i] = float(filed_eps) * m.split_basis[j, col] / basis[i]
                    else:
                        unverified_basis.add(s)
                        reasons["unverified_split_basis"] += 1
        with np.errstate(divide="ignore", invalid="ignore"):
            cap = np.where((income > 0) & (eps > 0), self.prices * income / eps, np.nan)
            sy = shareholder_yield(
                dps, self.prices, income, eps, net_reduction, adjusted
            )
            # Count source availability separately from the economic screen:
            # a loss or a genuine zero dividend is a valid observation.
            complete = (
                np.isfinite(income)
                & np.isfinite(eps)
                & np.isfinite(net_reduction)
                & np.isfinite(dps)
            )
            set_eligible = set(self.eligible)
            self.audit["filings"] = int(
                (
                    np.isfinite(income) & np.isfinite(eps) & np.isfinite(net_reduction)
                ).sum()
            )
            self.audit["complete_filings"] = sum(
                bool(ok) and s in set_eligible for s, ok in zip(self.names, complete)
            )
            for i, symbol in enumerate(self.names):
                if symbol in set_eligible and not complete[i]:
                    reason = (
                        "Unverified share basis between the filing or payout and decision."
                        if symbol in unverified_basis
                        else "Unverified ordinary payouts or missing price history."
                        if not np.isfinite(dps[i])
                        else "Missing comparable common share counts."
                        if not np.isfinite(net_reduction[i])
                        else "Incomplete annual filing inputs."
                    )
                    self.exclusions.append({"symbol": symbol, "reason": reason})
                    self.input_gaps[symbol] = reason
            self.eligible = [
                s for s, ok in zip(self.names, complete) if ok and s in set_eligible
            ]
        # Count data coverage on the full index, then rank one listing per issuer.
        omitted = getattr(self.market, "omit", ())
        if omitted:
            self.eligible = [
                s for s in self.eligible if self.ids[s].lstrip("0") not in omitted
            ]
        self.one_class_per_issuer(incumbents)
        # An excluded listing must not move another listing's rank.
        members = set(self.eligible)
        valid = np.array([s in members for s in self.names], dtype=bool)
        size = (percentile(cap[valid]) + midrank(self.liquidity[valid])) / 2
        for field, values in {
            "income": income,
            "eps": eps,
            "share_pairs": net_reduction,
            "size": cap,
            "sy": sy,
        }.items():
            self.audit[field] = int(np.isfinite(values).sum())
        self.audit.update(reasons)
        return dict(zip(self.eligible, size, strict=True)), dict(
            zip(self.eligible, percentile(sy[valid]), strict=True)
        )

    def tracker_inputs(self):
        m, t = self.market, self.t
        volumes = dict(zip(self.names, self.liquidity))
        liquid = sorted(
            (
                s
                for s in self.eligible
                if self.ids[s].lstrip("0") not in getattr(m, "omit", ())
            ),
            key=lambda s: -volumes[s],
        )[: getattr(m, "variation", {}).get("pool", 150)]
        for horizon in (504, 252):
            if t < horizon:
                continue
            window = slice(t - horizon + 1, t + 1)
            x = m.returns[window, [m.columns[s] for s in liquid]]
            mask = np.isfinite(x).all(axis=0)
            if mask.sum() >= 40 or horizon == 252:
                break
        y = m.returns[window, m.columns["SPY"]]
        names = [s for s, ok in zip(liquid, mask) if ok]
        if len(names) < 20 or not np.isfinite(y).all():
            raise ResearchError(
                "The tracker needs complete daily returns for SPY and at least 20 liquid members."
            )
        return names, x[:, mask], y


class AnchorStrategy(WeeklyMarket):
    def __init__(self, dataset, identifier):
        super().__init__(dataset)
        self.identifier = identifier
        self.anchors = set()
        self.satellites = set()
        self.quarter = None

    def sleeves(self, universe, day):
        adjusted = self.identifier in (
            "coverage_capped_shareholder_yield",
            COMBINED_YIELD,
            FASTER_ROTATION,
        )
        buffered = (
            self.identifier in DRAWDOWN_BUFFER_IDS
            or self.identifier == "anchor_satellite_buffer"
        )
        size, sy = universe.scores(
            day, adjusted, self.anchors | self.satellites if buffered else set()
        )
        if not universe.audit["complete_filings"]:
            raise ResearchError(
                "No complete annual size and yield inputs. Refresh annual filing signals in Data."
            )
        audit = universe.audit
        if audit["complete_filings"] * 100 < audit["roster"] * 95:
            raise ResearchError(
                f"{day}: only {audit['complete_filings']}/{audit['roster']} members have joint market, filing and ordinary payout inputs. At least 95% required. Update the dataset before retrying."
            )
        ordered = sorted(universe.eligible, key=lambda s: -size[s])
        params = getattr(self, "variation", {})
        n, ka, ks = 8, 0, 0
        if self.identifier == "anchor_satellite_buffer":
            n, ka, ks = 10, 16, 40
        elif self.identifier in DRAWDOWN_BUFFER_IDS:
            t = universe.t
            spy = self.close[t - 251 : t + 1, self.columns["SPY"]]
            if not np.isfinite(spy).all():
                raise ResearchError(
                    "The drawdown buffer needs 252 consecutive SPY closing prices."
                )
            widen = 1 - spy[-1] / max(spy) > params.get("drawdown", 0.10)
            ka = 20 if widen else 14
            if self.identifier == FASTER_ROTATION:
                ks = 23 if widen else 18
            else:
                ks = 54 if widen else 36
        n = params.get("anchors", n)
        wide = self.identifier in DRAWDOWN_BUFFER_IDS and widen
        ka = params.get("wide_anchor" if wide else "anchor_rank", ka)
        ks = params.get("wide_satellite" if wide else "satellite_rank", ks)
        anchors = sleeve(ordered, self.anchors, ka, n, universe.sectors)
        pool = [s for s in ordered[n : params.get("pool", 150)] if s not in anchors]
        pool.sort(key=lambda s: -sy[s])
        satellites = sleeve(pool, self.satellites, ks, 20 - n, universe.sectors)
        universe.audit.update(
            anchors=anchors,
            satellites=satellites,
            ka=ka,
            ks=ks,
            size_ranks={s: i for i, s in enumerate(ordered, 1)},
            yield_ranks={s: i for i, s in enumerate(pool, 1)},
        )
        scales = dict.fromkeys(anchors, 1.24) | dict.fromkeys(satellites, 0.64)
        return anchors + satellites + [s for s in ordered if s not in scales], scales

    def restore_tracker(self, audit):
        fit = date.fromisoformat(audit["refit"])
        self.quarter = fit.year, (fit.month - 1) // 3
        self.weights = audit["fit_weights"]
        self.pool = audit["fit_symbols"]
        self.refit = audit["refit"]
        self.horizon = audit["horizon"]

    def tracker(self, universe, day):
        quarter = (day.year, (day.month - 1) // 3)
        if self.quarter != quarter:
            pool, x, y = universe.tracker_inputs()
            idx, w = eliminate(x, y)
            self.weights = {pool[i]: float(v) for i, v in zip(idx, w)}
            self.pool = pool
            self.quarter = quarter
            self.refit = str(day)
            self.horizon = len(y)
        universe.audit.update(
            refit=self.refit, horizon=self.horizon, fit_pool=len(self.pool)
        )
        eligible = set(universe.eligible)
        chosen = [
            s
            for s in sorted(self.weights, key=self.weights.get, reverse=True)
            if s in eligible
        ]
        order = chosen + [
            s for s in self.pool if s in eligible and s not in self.weights
        ]
        weights = np.array([self.weights[s] for s in chosen])
        if not len(weights) or weights.sum() <= 0:
            raise ResearchError("The cached tracker has no eligible positive weights.")
        return order, dict(zip(chosen, np.maximum(0.05, weights / weights.mean())))

    def decision(self, day, policy, previous_targets, *, paper_labels=None):
        universe = Universe(self, day, paper_labels=paper_labels)
        audit = universe.audit
        if not audit["eligible"] or audit["covered"] * 100 < 95 * audit["eligible"]:
            raise ResearchError(
                f"{day}: fewer than 95% of members have dated sectors and usable liquidity. Refresh the dataset."
            )
        if self.identifier == OLS_TRACKER:
            order, scales = self.tracker(universe, day)
            if paper_labels is not None:
                audit.update(fit_symbols=self.pool, fit_weights=self.weights)
        else:
            order, scales = self.sleeves(universe, day)
        if paper_labels is not None:
            audit["input_gaps"] = universe.input_gaps
        ranked = [
            RankedStock(
                s,
                float(-i),
                universe.sectors[s],
                {"cik": universe.ids[s], "scale": float(scales.get(s, 1))},
            )
            for i, s in enumerate(order)
        ]
        targets, notes = target_weights(
            ranked,
            policy,
            weight_scales={s: Decimal(str(scales.get(s, 1))) for s in order},
        )
        if self.identifier != OLS_TRACKER:
            # Keep ranks for departures in trading reviews only. Research
            # retains its compact target-only audit and identical allocation.
            reviewed = set(targets)
            if paper_labels is not None:
                reviewed.update(previous_targets)
            for field in ("size_ranks", "yield_ranks"):
                audit[field] = {
                    s: rank for s, rank in audit[field].items() if s in reviewed
                }
            audit["net_share_reduction"] = {
                s: {
                    "tag": universe.share_pairs[s]["tag"],
                    "value": reduction(universe.share_pairs[s]),
                }
                for s in targets
            }
            self.anchors = set(audit["anchors"]) & targets.keys()
            self.satellites = set(audit["satellites"]) & targets.keys()
        return (
            [r for r in ranked if r.symbol in targets],
            universe.exclusions,
            targets,
            notes,
            audit,
        )

    def weekly_review(self, latest, policy):
        require_inputs(self.dataset, latest, self.identifier)
        reviews = [
            d
            for d in calendar.weekly_review_sessions(self.days, latest, 253)
            if calendar.is_week_end(d)
        ]
        if not reviews:
            raise ResearchError(
                "Allow 252 prior sessions and a completed trading week."
            )
        prior = {}
        for day in reviews:
            result = self.decision(day, policy, prior)
            prior = result[2]
        return reviews[-1], result

"""Five weekly technical strategies with a shared S&P 500 sampler."""

import warnings
from collections import defaultdict
from decimal import ROUND_DOWN, Decimal

import numpy as np

from . import calendar, dated_sectors, membership
from .domain import RankedStock, ResearchError
from .lifecycles import prepared
from .sectors import normalize

WARMUP = 253
OHLC_FIELDS = ("open", "high", "low", "close")
WEIGHT_PRECISION = Decimal(".000000001")


def require_coverage(kind, metadata, end):
    if kind != "imported" or not dated_sectors.historical_market(metadata):
        raise ResearchError(
            "Choose a historical S&P 500 Research snapshot with SPY and dated sectors."
        )
    dated_sectors.require_coverage(kind, metadata, end)


def require_inputs(dataset, end):
    require_coverage(dataset.kind, dataset.metadata, end)
    dated_sectors.require_inputs(dataset, end)
    if not dataset.bars.get("SPY"):
        raise ResearchError(
            "This strategy requires SPY history in the Research snapshot."
        )


def midrank(values):
    scores = np.full(len(values), 0.5)
    order = sorted(np.flatnonzero(np.isfinite(values)), key=values.__getitem__)
    size = len(order)
    i = 0
    while size > 1 and i < size:
        j = i + 1
        while j < size and values[order[j]] == values[order[i]]:
            j += 1
        scores[order[i:j]] = (i + (j - i - 1) / 2) / (size - 1)
        i = j
    return scores


def box_projection(values, lower, upper, total):
    """L2 projection onto a fixed sum with individual lower and upper bounds."""
    values, lower, upper = np.broadcast_arrays(values, lower, upper)
    if (
        lower.sum() > total + 1e-13
        or upper.sum() < total - 1e-13
        or np.any(upper < lower)
    ):
        raise ResearchError("Infeasible handoff allocation under frozen bounds.")
    left, right = min(values - upper), max(values - lower)
    for _ in range(48):
        shift = (left + right) / 2
        if np.clip(values - shift, lower, upper).sum() > total:
            left = shift
        else:
            right = shift
    return np.clip(values - right, lower, upper)


def slot_counts(sectors, budgets, available):
    if (
        len(sectors) > 20
        or sum(min(5, size) for size in available) < 20
        or min(available) < 1
    ):
        raise ResearchError(
            "Cannot fill the required 20 slots under sector eligibility."
        )
    slots = np.ones(len(sectors), dtype=int)
    while slots.sum() < 20:
        best = min(
            (i for i in range(len(sectors)) if slots[i] < min(5, available[i])),
            key=lambda i: (
                -max(budgets[i] - 0.06 * slots[i], 0),
                -budgets[i] / (slots[i] + 1),
                sectors[i],
            ),
        )
        slots[best] += 1
    return slots


def clipped_log(returns):
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.clip(np.log1p(returns), -0.12, 0.12)


def valid_ohlc(o, h, low, c):
    return (h > low) & (o >= low) & (o <= h) & (c >= low) & (c <= h) & (low > 0)


def on_usable(values, usable, minimum, reducer):
    count = np.sum(usable, axis=0)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        value = reducer(np.where(usable, values, np.nan), axis=0)
    return np.where(count >= minimum, value, np.nan), count


def gap_exhaustion(o, h, low, c, previous_close, prior_usable, action):
    valid = valid_ohlc(o, h, low, c) & prior_usable & ~action
    with np.errstate(divide="ignore", invalid="ignore"):
        gap = np.clip(np.log(o / previous_close), -0.12, 0.12)
        location = (2 * c - h - low) / (h - low)
    values = np.where(gap < 0, location * abs(gap), 0.0)
    return on_usable(values, valid & np.isfinite(gap), 51, np.nanmean)


def candle_efficiency(o, h, low, c, *, floor=0.5, ceiling=2):
    valid = valid_ohlc(o, h, low, c)
    with np.errstate(divide="ignore", invalid="ignore"), warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        ranges = (h - low) / c
        med = np.nanmedian(np.where(valid, ranges, np.nan), axis=0)
        value = (c - o) / (h - low) * np.clip(ranges / med, floor, ceiling)
    return on_usable(value, valid, 51, np.nanmean)


def downside_liquidity(logged, dollars):
    with np.errstate(divide="ignore", invalid="ignore"):
        values = np.where(logged < 0, -logged / (dollars / 1e6), 0.0)
    mean, count = on_usable(values, np.isfinite(logged) & (dollars > 0), 60, np.nanmean)
    return -mean, count


def stress_branch(available_spy):
    recent = available_spy[np.isfinite(available_spy)][-21:]
    if len(recent) != 21:
        raise ResearchError("Stress branch needs 21 available SPY returns.")
    return bool(recent.sum() < 0)


def quiet_liquidity(logged, spy, dollars):
    if not np.isfinite(spy).all():
        raise ResearchError("Quiet date selection needs 126 SPY returns.")
    quiet = np.argsort(abs(spy), kind="stable")[:42]
    numerator = abs(logged[quiet] - spy[quiet, None])
    dv = dollars[quiet]
    with np.errstate(divide="ignore", invalid="ignore"):
        med, count = on_usable(
            numerator / (dv / 1e6), np.isfinite(numerator) & (dv > 0), 35, np.nanmedian
        )
    return -med, count, quiet


def narrow_leadership(logged, spy, symbols, adv, groups):
    raw = np.full(len(symbols), np.nan)
    leaders = {}
    centered = spy - spy.mean()
    variance = centered @ centered
    if variance <= 0 or not np.isfinite(variance):
        return raw, leaders
    beta = centered @ logged / variance
    residual_mean = (logged[-21:] - spy[-21:, None] * beta).mean(axis=0)
    for indices in groups.values():
        if len(indices) < 4:
            continue
        order = sorted(indices, key=lambda i: (-adv[i], symbols[i]))[:4]
        for index in indices:
            top = [i for i in order if i != index][:3]
            raw[index] = residual_mean[top].mean() - residual_mean[index]
            leaders[symbols[index]] = [symbols[i] for i in top]
    return raw, leaders


def issuer_cik(symbol, raw_cik):
    cik = str(raw_cik or "").strip().lstrip("0")
    # D-177 documents a transposed CIK in seven 2022 revisions. Both
    # listings already had the verified Alphabet CIK in the 2016 archive.
    if symbol in {"GOOG", "GOOGL"} and cik == "1652004":
        return "1652044"
    return cik


def eligible_listing_indices(symbols, labels, closes, adv, returns):
    listings = {}
    for i, symbol in enumerate(symbols):
        sector, raw_cik = labels.get(symbol, ("", ""))
        cik = issuer_cik(symbol, raw_cik)
        if (
            normalize(sector) == "Unknown"
            or not cik.isdigit()
            or not closes[i] >= 5
            or not adv[i] >= 20_000_000
            or not np.isfinite(returns[:, i]).all()
        ):
            continue
        current = listings.get(cik)
        if current is None or (-adv[i], symbol) < (-adv[current], symbols[current]):
            listings[cik] = i
    return sorted(listings.values())


class PriceVolumeStrategy:
    """Select the weekly 20-stock portfolio using a single frozen signal."""

    def __init__(self, dataset, identifier):
        self.dataset = prepared(dataset)
        self.identifier = identifier
        first = min(rows[0].session for rows in dataset.bars.values() if rows)
        last = max(rows[-1].session for rows in dataset.bars.values() if rows)
        self.days = calendar.sessions(first, last)
        self.index = {day: i for i, day in enumerate(self.days)}
        self.columns = {symbol: i for i, symbol in enumerate(sorted(dataset.bars))}
        self.timeline = dated_sectors.SectorTimeline(
            (
                *dated_sectors.development_archive(),
                *(dataset.dated_sector_history or ()),
            )
        )
        self.cutoffs = [calendar.available_time(day) for day in self.days]
        shape = len(self.days), len(self.columns)
        self.ohlc = np.full((4, *shape), np.nan)
        self.dollars = np.full(shape, np.nan)
        self.gross_numerator = np.full(shape, np.nan)
        self.ex_date_action = np.zeros(shape, dtype=bool)
        self.late = defaultdict(list)
        for symbol, bars in dataset.bars.items():
            col = self.columns[symbol]
            for bar in bars:
                i = self.index.get(bar.session)
                if i is None or bar.available_at is None:
                    continue
                if bar.available_at > self.cutoffs[i]:
                    self.late[i].append((col, bar.available_at))
                self.ohlc[:, i, col] = tuple(
                    float(getattr(bar, field)) for field in OHLC_FIELDS
                )
                self.dollars[i, col] = float(bar.close) * bar.volume
                self.ex_date_action[i, col] = bar.split != 1 or bool(
                    bar.dividend or bar.research_dividend or bar.research_distribution
                )
                self.gross_numerator[i, col] = float(
                    bar.split
                    * (
                        bar.close
                        + (bar.research_dividend or bar.dividend)
                        + bar.research_distribution
                    )
                )

    def trailing_inputs(self, end, columns):
        # Arrays include one preceding close for 252 consecutive daily returns.
        first = end - WARMUP
        interval = slice(first, end)
        prices = self.ohlc[:, interval, :][:, :, columns]
        dollars = self.dollars[interval, columns]
        numerator = self.gross_numerator[interval, columns]
        action = self.ex_date_action[interval, columns]
        known_by_own_close = np.ones(dollars.shape, dtype=bool)
        cutoff = self.cutoffs[end - 1]
        if self.late:
            local_col = {col: i for i, col in enumerate(columns)}
            for i in range(first, end):
                for col, ready in self.late.get(i, ()):
                    if col not in local_col:
                        continue
                    at = i - first, local_col[col]
                    known_by_own_close[at] = False
                    if ready > cutoff:
                        prices[:, at[0], at[1]] = np.nan
                        dollars[at] = numerator[at] = np.nan
        with np.errstate(invalid="ignore", divide="ignore"):
            returns = numerator[1:] / prices[-1, :-1] - 1
        return prices, dollars, returns, action, known_by_own_close

    def signal(
        self, end, symbols, adv, groups, prices, dollars, returns, action, ready
    ):
        key = self.identifier
        log = clipped_log(returns[-126:])
        log, spy_log = log[:, :-1], log[:, -1]
        o, h, low, c = prices[:, -63:, :]
        audit = {}
        leaders = {}
        if key == "stress_specific_liquidity":
            stress = stress_branch(spy_log)
            audit["branch"] = "stress" if stress else "normal"
            if stress:
                raw, count = downside_liquidity(log[-63:], dollars[-63:])
            else:
                raw, count = adv, np.full(len(symbols), 20)
        elif key == "failed_gap_exhaustion":
            po, ph, plow, pc = prices[:, -64:-1, :]
            raw, count = gap_exhaustion(
                o,
                h,
                low,
                c,
                pc,
                valid_ohlc(po, ph, plow, pc) & ready[-64:-1] & ready[-63:],
                action[-63:],
            )
        elif key == "narrow_leadership_catchup":
            raw, leaders = narrow_leadership(log, spy_log, symbols, adv, groups)
            count = np.where(np.isfinite(raw), 126, 0)
        elif key == "illiquidity_quiet_tape":
            raw, count, quiet = quiet_liquidity(log, spy_log, dollars[-126:])
            audit["quiet_dates"] = [str(self.days[end - 126 + i]) for i in quiet]
        else:
            params = getattr(self, "variation", {})
            raw, count = candle_efficiency(
                o,
                h,
                low,
                c,
                floor=params.get("floor", 0.5),
                ceiling=params.get("ceiling", 2),
            )
        return raw, count, leaders, audit

    def decision(self, day, policy, previous_targets):
        end = self.index[day] + 1
        if end < WARMUP:
            raise ResearchError(
                f"{day}: allow 252 prior trading sessions for the strategy."
            )
        members = membership.eligible(self.dataset, day)
        cutoff = self.cutoffs[end - 1]
        labels = self.timeline.at(cutoff)
        symbols = sorted(members & self.columns.keys())
        columns = [self.columns[s] for s in symbols]
        prices, dollars, returns, action, ready = self.trailing_inputs(
            end, [*columns, self.columns["SPY"]]
        )
        adv = np.median(dollars[-20:, :-1], axis=0)
        screen = eligible_listing_indices(
            symbols, labels, prices[-1, -1, :-1], adv, returns[:, :-1]
        )
        if getattr(self, "omit", ()):
            screen = [
                i
                for i in screen
                if issuer_cik(symbols[i], labels[symbols[i]][1]) not in self.omit
            ]
        symbols = [symbols[i] for i in screen]
        adv = adv[screen]
        ciks = [issuer_cik(s, labels[s][1]) for s in symbols]
        sectors = [normalize(labels[s][0]) for s in symbols]
        groups = defaultdict(list)
        for i, sector in enumerate(sectors):
            groups[sector].append(i)
        groups = dict(sorted(groups.items()))
        ret = returns[-126:, screen]
        spy = returns[-126:, -1]
        if not np.isfinite(spy).all() or not groups:
            raise ResearchError(
                f"{day}: the eligible universe or 126-session SPY inputs are unavailable."
            )

        anchor, initial = sector_reference(adv, ret, spy, groups)
        raw, count, leaders, signal_audit = self.signal(
            end,
            symbols,
            adv,
            groups,
            prices[:, :, screen],
            dollars[:, screen],
            returns[:, [*screen, -1]],
            action[:, screen],
            ready[:, screen],
        )
        ranks = np.full(len(symbols), 0.5)
        for indices in groups.values():
            ranks[indices] = midrank(raw[indices])
        incumbent = np.array([s in previous_targets for s in symbols])
        params = getattr(self, "variation", {})
        blend = params.get("blend", 0.48)
        scores = (
            blend * anchor
            + (1 - blend) * ranks
            + params.get("incumbent", 0.22) * incumbent
        )

        targets = sampler_targets(symbols, adv, groups, initial, scores)

        ranked = [
            RankedStock(
                symbol,
                float(scores[i]),
                sectors[i],
                {
                    "cik": ciks[i],
                    "raw": float(raw[i]) if np.isfinite(raw[i]) else None,
                    "signal_rank": float(ranks[i]),
                    "anchor": float(anchor[i]),
                    "incumbent": bool(incumbent[i]),
                    "adv": float(adv[i]),
                    "observations": int(count[i]),
                    **(
                        {"leaders": leaders.get(symbol, [])}
                        if self.identifier == "narrow_leadership_catchup"
                        else {}
                    ),
                },
            )
            for i, symbol in enumerate(symbols)
        ]
        audit = {
            "cutoff": cutoff.isoformat(),
            "covered": int(np.isfinite(raw).sum()),
            "eligible": len(symbols),
            "roster": len(members),
            **signal_audit,
        }
        notes = []
        if audit["covered"] * 100 < audit["eligible"] * 95:
            notes.append(
                "One or more weekly decisions had less than 95% signal coverage. "
                "Unavailable signals received neutral ranks and did not count as covered."
            )
        return ranked, [], targets, notes, audit

    def weekly_review(self, latest, policy):
        require_inputs(self.dataset, latest)
        reviews = calendar.weekly_review_sessions(self.days, latest, WARMUP)
        if not reviews:
            raise ResearchError(
                "The strategy needs 252 earlier trading sessions for a weekly review."
            )
        prior = {}
        for day in reviews:
            result = self.decision(day, policy, prior)
            prior = result[2]
        return reviews[-1], result


def sector_reference(adv, returns, spy, groups):
    """Fit SPY on the point-in-time cohort's sector proxies with a liquidity prior."""
    anchor = np.zeros(len(adv))
    proxies, priors = [], []
    for indices in groups.values():
        scale = adv[indices] ** 0.75
        sector_returns = returns[:, indices]
        proxy = np.average(sector_returns, axis=1, weights=scale)
        proxies.append(proxy)
        priors.append(scale.sum())
        tightness = -np.sqrt(np.mean((sector_returns - proxy[:, None]) ** 2, axis=0))
        anchor[indices] = 0.72 * midrank(adv[indices]) + 0.28 * midrank(tightness)
    x = np.array(proxies).T
    x -= x.mean(axis=0)
    prior = np.array(priors) / sum(priors)
    gram = x.T @ x / 126
    ridge = 0.20 * gram.diagonal().mean()
    covariance = gram + ridge * np.eye(len(groups))
    cross = x.T @ (spy - spy.mean()) / 126 + ridge * prior
    try:
        u = np.linalg.solve(covariance, cross)
    except np.linalg.LinAlgError as exc:
        raise ResearchError(
            "The sector return fit is singular for this decision."
        ) from exc
    return anchor, box_projection(0.97 * u, 0.025, 0.25, 0.97)


def sampler_targets(symbols, adv, allowed, initial, scores):
    """Size the frozen 20-issuer sector sampler from an already-ranked cohort."""
    slots = slot_counts(
        tuple(allowed), initial, [len(rows) for rows in allowed.values()]
    )
    budgets = box_projection(initial, 0.025, np.minimum(0.25, 0.06 * slots), 0.97)
    targets = {}
    for sector, slots_i, budget in zip(allowed, slots, budgets, strict=True):
        chosen = sorted(allowed[sector], key=lambda i: (-scores[i], symbols[i]))[
            :slots_i
        ]
        scale = adv[chosen] ** 0.35
        weights = box_projection(
            budget * (0.5 / len(chosen) + 0.5 * scale / scale.sum()),
            0,
            0.06,
            budget,
        )
        targets.update(
            {
                symbols[i]: Decimal(str(w)).quantize(
                    WEIGHT_PRECISION, rounding=ROUND_DOWN
                )
                for i, w in zip(chosen, weights, strict=True)
            }
        )

    return targets

"""Six frozen weekly technical and original-filing research signals."""

from bisect import bisect_left
from collections import defaultdict
from datetime import date, datetime, timedelta
from functools import cache, lru_cache
from zoneinfo import ZoneInfo

import numpy as np

from . import annual_signal_data, calendar, dated_sectors, membership
from .annual_signal_data import issuer_at
from .domain import (
    ANCHOR_FILING_IDS,
    REFERENCE_FILING_SIGNAL_IDS,
    REFERENCE_SIGNAL_KEYS,
    RankedStock,
    ResearchError,
)
from .lifecycles import prepared
from .price_volume_strategies import (
    eligible_listing_indices,
    midrank,
    sampler_targets,
    sector_reference,
)
from .price_volume_strategies import (
    require_coverage as require_market_coverage,
)
from .sectors import normalize


def require_coverage(kind, metadata, end, identifier):
    require_market_coverage(kind, metadata, end)
    if identifier in ANCHOR_FILING_IDS:
        from .research_data import VERSION

        contract = metadata.get("normalizer_version", "")
        if contract.startswith("dated-research-inputs-") and contract != VERSION:
            raise ResearchError(
                "Update the dataset and select the new snapshot to verify split history and ordinary dividend classifications."
            )
    if identifier in REFERENCE_FILING_SIGNAL_IDS | ANCHOR_FILING_IDS:
        annual_signal_data.require_coverage(
            metadata, end, shares=identifier in ANCHOR_FILING_IDS
        )


def require_inputs(dataset, end, identifier):
    require_coverage(dataset.kind, dataset.metadata, end, identifier)
    dated_sectors.require_inputs(dataset, end)
    if (
        identifier in REFERENCE_FILING_SIGNAL_IDS | ANCHOR_FILING_IDS
        and not dataset.annual_signal_history
    ):
        raise ResearchError(annual_signal_data.MISSING)
    if not dataset.bars.get("SPY"):
        raise ResearchError(
            "The strategy requires SPY history in the Research snapshot."
        )


def duration(start, end):
    return (date.fromisoformat(end) - date.fromisoformat(start)).days + 1


def valid_period(row):
    return bool(row.get("start") and 340 <= duration(row["start"], row["end"]) <= 390)


def records_by_period(rows, cutoff):
    versions = {}
    cutoff_instant = datetime.fromisoformat(cutoff)
    for row in sorted(
        rows,
        key=lambda r: (
            r["end"],
            datetime.fromisoformat(r["available_at"]),
            r["accession"],
        ),
    ):
        if (
            datetime.fromisoformat(row["available_at"]) > cutoff_instant
            or row.get("fact_reason") == "invalid_current_duration"
        ):
            continue
        # A dated original report with missing period facts stays visible and
        # blocks older substitution. A proven nonannual period is filtered.
        if row.get("start") and not valid_period(row):
            continue
        key = row["end"]
        first = versions.setdefault(key, row)
        same = ("available_at", "accession")
        relevant = (
            "start",
            "net_income_tag",
            "net_income",
            "beginning_assets",
            "assets",
            "eps",
            "listing_eps",
            "share_pair",
            "previous_start",
            "previous_end",
            "previous_net_income",
        )
        if first is not row and all(first[k] == row[k] for k in same):
            differences = {k for k in relevant if first.get(k) != row.get(k)}
            if differences:
                result = {k: v for k, v in first.items() if k not in differences}
                if "start" in differences:
                    result.pop("share_pair", None)
                if differences & {"start", "eps"}:
                    # Conflicting original issuer/period facts cannot be bypassed
                    # by retaining an otherwise matching class-level fallback.
                    result.pop("listing_eps", None)
                if differences & {"start", "net_income_tag", "net_income"}:
                    result["income_conflict"] = True
                if "beginning_assets" in differences:
                    result["asset_conflict"] = True
                if differences & {
                    "previous_start",
                    "previous_end",
                    "previous_net_income",
                }:
                    result["comparative_conflict"] = True
                versions[key] = result
    return versions


def original_pair(rows, decision, cutoff):
    available = records_by_period(rows, cutoff)
    if not available:
        reason = "not_yet_available" if rows else "absent_filing"
        return {}, {}, reason
    dates = sorted(available, reverse=True)
    latest = available[dates[0]]
    prior = available[dates[1]] if len(dates) > 1 else {}
    if (decision - date.fromisoformat(latest["end"])).days > 550:
        return latest, prior, "stale_filing"
    return latest, prior, ""


def profit(row):
    if row.get("income_conflict") or row.get("asset_conflict"):
        return np.nan, "conflicting_facts"
    if not valid_period(row):
        return np.nan, row.get("fact_reason", "unverified_current_duration")
    if not np.isfinite(float(row.get("net_income", "nan"))):
        return np.nan, "missing_income"
    assets = float(row.get("beginning_assets", "nan"))
    if not np.isfinite(assets):
        return np.nan, "missing_beginning_assets"
    if assets <= 0:
        return np.nan, "nonpositive_beginning_assets"
    return float(row["net_income"]) / assets, ""


def quality_pair(latest, prior, reason):
    if reason:
        return np.nan, reason
    q, check = profit(latest)
    if check:
        return np.nan, "current_" + check
    if not prior:
        return np.nan, "absent_prior_original"
    if not 340 <= duration(prior["end"], latest["end"]) - 1 <= 390:
        return np.nan, "nonconsecutive_prior_original"
    earlier, check = profit(prior)
    return (np.nan, "prior_" + check) if check else (min(q, earlier), "")


def earnings_change(latest, score, reason):
    if reason:
        return np.nan, np.nan, reason
    if not np.isfinite(score):
        return np.nan, np.nan, "unusable_current_profit"
    a, z = latest.get("previous_start"), latest.get("previous_end")
    prior = float(latest.get("previous_net_income", "nan"))
    if latest.get("comparative_conflict"):
        return np.nan, np.nan, "comparative_conflict"
    if not (
        a
        and z
        and np.isfinite(prior)
        and 340 <= duration(a, z) <= 390
        and 340 <= duration(z, latest["end"]) - 1 <= 390
    ):
        return np.nan, np.nan, "missing_same_filing_comparative"
    current, assets = map(float, (latest["net_income"], latest["beginning_assets"]))
    return (current - prior) / assets, float(prior <= 0 and current > 0), ""


def filing_session(available):
    instant = datetime.fromisoformat(available)
    start = instant.astimezone(ZoneInfo("America/New_York")).date()
    return next(
        day
        for day in calendar.sessions(start, start + timedelta(days=10))
        if calendar.available_time(day) >= instant
    )


def response(stock, spy, current, event, width):
    end = current + 1
    if event < current:
        end = min(event + 1 + width, end)
        first = event + 1
    else:
        first = end - width
    if first < 0:
        return np.nan
    return np.mean(stock[first:end] - spy[first:end])


def quiet_event(dollars, current, event, width, cap):
    if event < width:
        return np.nan
    baseline = dollars[event - width : event]
    if not (np.isfinite(baseline).all() and (baseline > 0).all()):
        return np.nan
    after = dollars[event + 1 : min(event + 1 + cap, current + 1)]
    if not len(after):
        return 0.0
    if not (np.isfinite(after).all() and (after > 0).all()):
        return np.nan
    return np.log(baseline).mean() - np.log(after).mean()


def after_gap(days, prior_day, minimum=4):
    before = [prior_day, *days[:-1]]
    return np.array(
        [(day - p).days >= minimum for p, day in zip(before, days, strict=True)]
    )


def downside(returns, dollars, minimum):
    usable = np.isfinite(returns) & np.isfinite(dollars) & (dollars > 0)
    with np.errstate(invalid="ignore", divide="ignore"):
        penalty = np.where(
            usable & (returns < 0), np.abs(returns) / (dollars / 1e6), 0.0
        )
        n = usable.sum(axis=0)
        return np.where(n >= minimum, -penalty.sum(axis=0) / n, np.nan)


def flow_balance(volume, count):
    biggest = np.partition(volume, -count, axis=0)[-count:]
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(
            volume.sum(axis=0) > 0, -biggest.sum(axis=0) / volume.sum(axis=0), np.nan
        )


def payout_stability(cash, close, block):
    segments = cash.reshape(4, block, -1).sum(axis=1)
    return (segments > 0).mean(axis=0) / (
        1 + segments.std(axis=0) / np.maximum(segments.mean(axis=0), 0.001 * close)
    )


def loss_recovery(relative, percentile):
    cutoff = np.quantile(relative[:-1], percentile, axis=0, method="linear")
    picks = relative[:-1] <= cutoff
    count = picks.sum(axis=0)
    with np.errstate(invalid="ignore", divide="ignore"):
        mean = np.where(picks, relative[1:], 0).sum(axis=0) / count
    return np.where((count >= 8) & np.isfinite(relative).all(axis=0), mean, np.nan)


def ordinary_cash(bar, basis):
    # Native input represents an observed zero explicitly. The separate
    # spin-off field is part of total return but excluded from this measure.
    if not (bar.research_dividend or bar.dividend):
        return 0.0
    payout = bar.ordinary_dividend
    return float(payout) * basis if payout is not None else np.nan


def ranks(values, sectors):
    result = np.full(len(values), np.nan)
    for indices in sectors.values():
        raw = values[indices]
        result[indices] = np.where(np.isfinite(raw), midrank(raw), np.nan)
    return result


class WeeklyMarket:
    """Dated, split-aware market arrays shared by weekly research models."""

    def __init__(self, dataset):
        self.dataset = prepared(dataset)
        self.filings = dataset.annual_signal_history or {}
        first = min(rows[0].session for rows in dataset.bars.values() if rows)
        self.first = first
        self.days = calendar.sessions(
            first, max(s[-1].session for s in dataset.bars.values() if s)
        )
        self.index = {day: i for i, day in enumerate(self.days)}
        self.columns = {symbol: i for i, symbol in enumerate(sorted(dataset.bars))}
        self.cutoffs = [calendar.available_time(day) for day in self.days]
        self.cutoff_text = [value.isoformat() for value in self.cutoffs]
        self.timeline = dated_sectors.SectorTimeline(
            (
                *dated_sectors.development_archive(),
                *(dataset.dated_sector_history or ()),
            )
        )
        previous = calendar.sessions(first - timedelta(days=14), first)[-2]
        self.long_gap = after_gap(self.days, previous)
        shape = (len(self.days), len(self.columns))
        self.close = np.full(shape, np.nan)
        self.dollars = np.full(shape, np.nan)
        self.cash = np.full(shape, np.nan)
        self.split_basis = np.full(shape, np.nan)
        self.split_close = np.full(shape, np.nan)
        self.late_cash = defaultdict(list)
        self.prior_payouts = defaultdict(list)
        for row in dataset.metadata.get("prior_payouts", []):
            if row["symbol"] in self.columns:
                i = self.index[date.fromisoformat(row["date"])]
                until = bisect_left(self.cutoffs, datetime.fromisoformat(row["until"]))
                amount = (
                    float(row["ordinary"]) if row["ordinary"] is not None else np.nan
                )
                self.prior_payouts[self.columns[row["symbol"]]].append(
                    (i, until, amount)
                )
        self.basis_checks = defaultdict(list)
        missing = defaultdict(list)
        for action in dataset.metadata.get("share_actions", []):
            symbol = action["symbol"]
            if symbol not in self.columns:
                continue
            col = self.columns[symbol]
            session = bisect_left(self.days, date.fromisoformat(action["date"]))
            publication = action["available_at"]
            if action["missing_bar"]:
                if action.get("verified_at") and action["ratio"]:
                    missing[symbol].append((session, float(action["ratio"])))
                    if publication:
                        publication = max(
                            publication,
                            action["verified_at"],
                            key=datetime.fromisoformat,
                        )
                else:
                    publication = None
            known = (
                bisect_left(self.cutoffs, datetime.fromisoformat(publication))
                if publication and action["ratio"]
                else len(self.days)
            )
            if session < known:
                self.basis_checks[col].append((session, known))
        for issue in dataset.metadata.get("input_issues", []):
            if issue["symbol"] in self.columns and issue.get("share_basis"):
                self.basis_checks[self.columns[issue["symbol"]]].append(
                    (
                        bisect_left(self.days, date.fromisoformat(issue["start"])),
                        len(self.days),
                    )
                )
        numerator = np.full(shape, np.nan)
        for symbol, bars in dataset.bars.items():
            col = self.columns[symbol]
            basis = 1.0
            verified_from = 0
            pending = sorted(missing[symbol], reverse=True)
            for bar in bars:
                i = self.index[bar.session]
                # Only missing-session factors are absent from the bars.
                # Never invent a price, return or dividend for a missing day.
                while pending and pending[-1][0] <= i:
                    basis *= pending.pop()[1]
                price, split = float(bar.close), float(bar.split)
                timely = (
                    bar.available_at is not None and bar.available_at <= self.cutoffs[i]
                )
                # Effective share units and price eligibility are independent.
                # A late split blocks use of the cumulative basis until published.
                if not timely:
                    known = (
                        bisect_left(self.cutoffs, bar.available_at)
                        if bar.available_at
                        else len(self.days)
                    )
                    # Until the action is known even a "no split" value
                    # cannot be assumed. Do not peek at a late row's factor.
                    verified_from = max(verified_from, known)
                    self.late_cash[col].append(
                        (i, known, ordinary_cash(bar, basis * split))
                    )
                basis *= split
                self.split_basis[i, col] = basis
                if not timely:
                    continue
                self.close[i, col] = price
                self.dollars[i, col] = price * bar.volume
                if i >= verified_from:
                    self.split_close[i, col] = price * basis
                self.cash[i, col] = ordinary_cash(bar, basis)
                numerator[i, col] = split * (
                    price
                    + float(
                        (bar.research_dividend or bar.dividend)
                        + bar.research_distribution
                    )
                )
        with np.errstate(invalid="ignore", divide="ignore"):
            self.returns = np.vstack(
                (np.full(shape[1], np.nan), numerator[1:] / self.close[:-1] - 1)
            )
            self.log = np.where(self.returns > -1, np.log1p(self.returns), np.nan)

    def verified_basis(self, col, filed, decision):
        # The selected filing can be older than the payout lookback.
        return not any(
            min(filed, decision - 251) < effective <= decision < known
            for effective, known in self.basis_checks.get(col, ())
        )

    def payouts_at(self, t, cols):
        start = t - 251
        values = self.cash[start : t + 1, cols].copy()
        for k, col in enumerate(cols):
            for i, known, amount in self.late_cash.get(col, ()):
                if start <= i <= t and known <= t:
                    values[i - start, k] = amount
            # Descending cutoffs leave the earliest applicable version last.
            for i, until, amount in self.prior_payouts.get(col, ()):
                if start <= i <= t < until and np.isfinite(self.close[i, col]):
                    values[i - start, k] = amount * self.split_basis[i, col]
        return values


class FilingSignalStrategy(WeeklyMarket):
    def __init__(self, dataset, identifier):
        super().__init__(dataset)
        self.key = REFERENCE_SIGNAL_KEYS[identifier]
        self.identifier = identifier
        self.filing_session = cache(filing_session)
        self.cohort = lru_cache(maxsize=2)(self.cohort)
        self.accounting = lru_cache(maxsize=2)(self.accounting)

    def cohort(self, day):
        t = self.index[day]
        if t < 252:
            raise ResearchError(
                f"{day}: allow 252 prior trading sessions for this strategy."
            )
        in_index = membership.eligible(self.dataset, day)
        source_labels = self.timeline.at(self.cutoffs[t])
        labels = {
            symbol: (sector, issuer_at(symbol, cik, day))
            for symbol, (sector, cik) in source_labels.items()
        }
        symbols = sorted(in_index & self.columns.keys())
        cols = [self.columns[s] for s in symbols]
        adv = np.median(self.dollars[t - 19 : t + 1, cols], axis=0)
        screen = eligible_listing_indices(
            symbols,
            labels,
            self.close[t, cols],
            adv,
            self.returns[t - 251 : t + 1, cols],
        )
        symbols, cols = [symbols[i] for i in screen], [cols[i] for i in screen]
        ciks = [labels[s][1] for s in symbols]
        sectors = [normalize(labels[s][0]) for s in symbols]
        groups = defaultdict(list)
        for i, sector in enumerate(sectors):
            groups[sector].append(i)
        groups = dict(sorted(groups.items()))
        return symbols, cols, ciks, sectors, groups, adv[screen], len(in_index)

    def geometry(self, day):
        _, cols, _, _, groups, adv, _ = self.cohort(day)
        t = self.index[day]
        window = slice(t - 125, t + 1)
        spy = self.returns[window, self.columns["SPY"]]
        if not np.isfinite(spy).all() or not groups:
            raise ResearchError(
                f"{day}: unavailable eligible universe or SPY reference."
            )
        return sector_reference(adv, self.returns[window, cols], spy, groups)

    def accounting(self, day):
        ciks = self.cohort(day)[2]
        cutoff = self.cutoff_text[self.index[day]]
        rows = [original_pair(self.filings.get(cik, ()), day, cutoff) for cik in ciks]
        quality, quality_reason, pair, pair_reason, change, recovery, change_reason = (
            [] for _ in range(7)
        )
        event = []
        for latest, prior, reason in rows:
            q, q_reason = (np.nan, reason) if reason else profit(latest)
            q2, q2_reason = quality_pair(latest, prior, reason)
            j, flag, j_reason = earnings_change(latest, q, q_reason)
            quality.append(q)
            quality_reason.append(q_reason)
            pair.append(q2)
            pair_reason.append(q2_reason)
            change.append(j)
            recovery.append(flag)
            change_reason.append(j_reason)
            available = latest.get("available_at") if not reason else None
            if available is None:
                event.append((None, None))
            else:
                event_day = self.filing_session(available)
                if event_day < self.first:
                    event_i = 1 - len(calendar.sessions(event_day, self.first))
                else:
                    event_i = self.index[event_day]
                event.append((event_i, event_day))
        return (
            rows,
            np.array(quality),
            quality_reason,
            np.array(pair),
            pair_reason,
            np.array(change),
            np.array(recovery),
            change_reason,
            event,
        )

    def feature(self, day):
        t = self.index[day]
        _, cols, _, _, groups, _, _ = self.cohort(day)
        spy_col = self.columns["SPY"]
        key = self.key
        if key != "r12_45":
            _, q, q_reason, q2, q2_reason, j, flag, j_reason, event = self.accounting(
                day
            )
        reasons = [""] * len(cols)
        fresh = None

        def clipped(window, chosen):
            return np.clip(self.log[window, chosen], -0.12, 0.12)

        def relative(window):
            return clipped(window, cols) - clipped(window, spy_col)[:, None]

        if key == "r9_06":
            first, reasons = j, j_reason
            spy = clipped(slice(None, t + 1), spy_col)
            second = np.array(
                [
                    response(
                        clipped(slice(None, t + 1), col),
                        spy,
                        t,
                        event_i,
                        5,
                    )
                    if event_i is not None
                    else np.nan
                    for col, (event_i, _) in zip(cols, event, strict=True)
                ]
            )
        elif key == "r9_25":
            first, reasons = q2, q2_reason
            window = slice(t + 1 - 63, t + 1)
            second = downside(
                clipped(window, cols),
                self.dollars[window, cols],
                60,
            )
        elif key == "r10_71":
            first, reasons = q, q_reason
            window = slice(t + 1 - 126, t + 1)
            long_gap = self.long_gap[window]
            second = (
                relative(window)[long_gap].mean(axis=0)
                if long_gap.any()
                else np.full(len(cols), np.nan)
            )
        elif key == "r11_41":
            first, reasons = j, j_reason
            fresh = np.array(
                [
                    np.exp(-(day - event_day).days / 120) if event_day else np.nan
                    for _, event_day in event
                ]
            )
            second = np.array(
                [
                    quiet_event(self.dollars[:, col], t, i, 20, 15)
                    if i is not None
                    else np.nan
                    for col, (i, _) in zip(cols, event, strict=True)
                ]
            )
        elif key == "r11_39":
            first, reasons = flag, j_reason
            second = flow_balance(self.dollars[t + 1 - 126 : t + 1, cols], 5)
        elif key == "r12_45":
            block = 63
            first = payout_stability(
                self.payouts_at(t, cols), self.split_close[t, cols], block
            )
            second = loss_recovery(relative(slice(t + 1 - 126, t + 1)), 0.10)
        else:
            raise ValueError(key)
        rank_a = first if key == "r11_39" else ranks(first, groups)
        rank_b = ranks(second, groups)
        multiplier = 1 - rank_b if key == "r9_06" else rank_b
        raw = rank_a * multiplier
        if fresh is not None:
            raw *= fresh
        return first, second, rank_a, rank_b, raw, fresh, reasons

    def decision(self, day, policy, previous_targets):
        symbols, _, ciks, sectors, groups, adv, roster = self.cohort(day)
        anchor, budgets = self.geometry(day)
        first, second, rank_a, rank_b, raw, fresh, reasons = self.feature(day)
        rank = np.nan_to_num(ranks(raw, groups), nan=0.5)
        incumbent = np.array([s in previous_targets for s in symbols])
        scores = 0.48 * anchor + 0.52 * rank + 0.22 * incumbent
        targets = sampler_targets(symbols, adv, groups, budgets, scores)
        if self.key != "r12_45":
            filings, *_, events = self.accounting(day)
        ranked = []
        for i, symbol in enumerate(symbols):
            info = {
                "cik": ciks[i],
                "raw": _finite(raw[i]),
                "signal_rank": float(rank[i]),
                "anchor": float(anchor[i]),
                "incumbent": bool(incumbent[i]),
                "adv": float(adv[i]),
                "observations": int(np.isfinite(raw[i])),
                "primitive_a": _finite(first[i]),
                "primitive_b": _finite(second[i]),
                "rank_a": _finite(rank_a[i]),
                "rank_b": _finite(rank_b[i]),
            }
            if fresh is not None:
                info["fresh"] = _finite(fresh[i])
            if self.key != "r12_45":
                latest, prior, _ = filings[i]
                info["source_accession"] = latest.get("accession")
                info["source_available_at"] = latest.get("available_at")
                if events[i][1] is not None:
                    info["event_session"] = str(events[i][1])
                if self.key == "r9_25":
                    info["prior_accession"] = prior.get("accession")
            if reasons[i]:
                info["missing_reason"] = reasons[i]
            ranked.append(RankedStock(symbol, float(scores[i]), sectors[i], info))
        audit = {
            "cutoff": self.cutoff_text[self.index[day]],
            "covered": int(np.isfinite(raw).sum()),
            "eligible": len(symbols),
            "roster": roster,
        }
        notes = []
        if audit["covered"] * 100 < audit["eligible"] * 95:
            notes.append(
                "Some decisions had less than 95% signal coverage. "
                "Unavailable signals received neutral ranks and did not count as covered."
            )
        return ranked, [], targets, notes, audit

    def weekly_review(self, latest, policy):
        require_inputs(self.dataset, latest, self.identifier)
        reviews = calendar.weekly_review_sessions(self.days, latest, 253)
        if not reviews:
            raise ResearchError(
                "The strategy needs 252 earlier trading sessions for a weekly review."
            )
        prior = {}
        for day in reviews:
            result = self.decision(day, policy, prior)
            prior = result[2]
        return reviews[-1], result


def _finite(value):
    return float(value) if np.isfinite(value) else None


def filing_coverage(dataset):
    """Census usable signals across the saved history without constructing targets or scoring returns."""
    from .anchor_strategies import Universe
    from .domain import REFERENCE_SIGNAL_RECIPES

    model = FilingSignalStrategy(dataset, REFERENCE_SIGNAL_RECIPES[0][0])
    days = model.days[252:]
    if not days:
        return {}
    reviews = calendar.decision_sessions(days, "weekly") | {days[-1]}
    coverage = {
        identifier: {"decisions": 0, "below_95": 0, "worst": None}
        for identifier in [
            *(row[0] for row in REFERENCE_SIGNAL_RECIPES),
            *sorted(ANCHOR_FILING_IDS),
        ]
    }
    for day in sorted(reviews):
        if calendar.is_week_end(day):
            inputs = Universe(model, day)
            inputs.scores(day, False)
            for identifier in ANCHOR_FILING_IDS:
                record(
                    coverage[identifier],
                    day,
                    inputs.audit["complete_filings"],
                    inputs.audit["roster"],
                    sorted(inputs.revisions),
                )
        eligible = len(model.cohort(day)[0])
        for identifier, key, *_ in REFERENCE_SIGNAL_RECIPES:
            model.key = key
            covered = int(np.isfinite(model.feature(day)[4]).sum()) if eligible else 0
            revised = set()
            if eligible and identifier in REFERENCE_FILING_SIGNAL_IDS:
                for current, previous, _ in model.accounting(day)[0]:
                    for row in (current, previous) if key == "r9_25" else (current,):
                        if row.get("corrected_accession"):
                            revised.add(row["accession"])
            record(coverage[identifier], day, covered, eligible, sorted(revised))
    return coverage


def record(entry, day, covered, eligible, revised):
    entry.setdefault("sessions", {})[str(day)] = (covered, eligible, revised)
    current = covered / eligible if eligible else 0.0
    entry["decisions"] += 1
    entry["below_95"] += int(current < 0.95)
    if entry["worst"] is None or current < entry["worst"]["fraction"]:
        entry["worst"] = {
            "date": str(day),
            "covered": covered,
            "eligible": eligible,
            "fraction": current,
        }

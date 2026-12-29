"""Read-only analysis of completed, account-scoped broker histories."""

import itertools
from collections import defaultdict
from datetime import date, timedelta
from math import sqrt
from statistics import stdev

from . import calendar, paper
from .domain import ZERO, ResearchError, decimal
from .metrics import summarize, windows


def history(store):
    snapshot = store.preference("paper_snapshot") or {}
    key = snapshot.get("account_key")
    report = store.preference("paper_performance") or {}
    if (
        not key
        or report.get("account_key") != key
        or not report.get("available")
        or store.is_live
        and (store.preference("live_connection") or {}).get("account_key") != key
    ):
        raise ResearchError(
            f"Refresh {store.environment} after two funded closes to see this analysis."
        )
    return key, report


def sessions(rows):
    return [
        str(d)
        for d in calendar.sessions(
            date.fromisoformat(rows[0]["session"]),
            date.fromisoformat(rows[-1]["session"]),
        )
    ]


def matched(rows):
    return [r["session"] for r in rows] == sessions(rows)


def selected(rows, period):
    options = windows(rows)
    if period not in options:
        raise ResearchError("Choose a supported performance period.")
    return rows[options[period]["start_index"] :]


def money_change(rows):
    start = decimal(rows[0]["account_equity"])
    end = decimal(rows[-1]["account_equity"])
    flows = sum((decimal(r["net_external_flow"]) for r in rows[1:]), ZERO)
    return {
        "opening": float(start),
        "closing": float(end),
        "funding": float(flows),
        "gain": float(end - start - flows),
    }


def segment(rows):
    valid = len(rows) > 1 and matched(rows)
    metrics = summarize(rows) if valid else {}
    return {
        "start": rows[0]["session"],
        "end": rows[-1]["session"],
        "value": metrics.get("return"),
        "lead": metrics.get("difference"),
    }


def buckets(rows, key):
    # The close before the first trading session belongs to the return interval.
    groups = {}
    for prev, row in itertools.pairwise(rows):
        groups.setdefault(key(date.fromisoformat(row["session"])), [prev]).append(row)
    return groups


def months(rows):
    result = []
    for month, group in buckets(rows, lambda d: d.isoformat()[:7]).items():
        start = date.fromisoformat(month + "-01")
        end = (start.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(
            days=1
        )
        before = calendar.sessions(
            start - timedelta(days=12), start - timedelta(days=1)
        )[-1]
        final = calendar.sessions(start, end)[-1]
        result.append(
            {
                **segment(group),
                "month": month,
                "complete": group[0]["session"] == str(before)
                and group[-1]["session"] == str(final)
                and matched(group),
                "weeks": [
                    segment(g)
                    for g in buckets(group, lambda d: d.isocalendar()[:2]).values()
                ],
            }
        )
    return result


def declines(days, values):
    peak = worst = prior = 0
    path = []
    for i, x in enumerate(values):
        if x >= values[peak]:
            peak = i
        path.append(x / values[peak] - 1)
        if path[i] < path[worst]:
            worst, prior = i, peak
    recovered = (
        next(
            (i for i in range(worst + 1, len(days)) if values[i] >= values[prior]), None
        )
        if worst
        else None
    )
    return {
        "path": path,
        "peak": days[prior] if worst else None,
        "trough": days[worst] if worst else None,
        "recovered": days[recovered] if recovered is not None else None,
        "recovery_sessions": recovered - worst if recovered is not None else None,
        "below": len(days) - 1 - peak,
        "current": path[-1],
        "worst": path[worst],
    }


def risk(rows, calendar_months):
    if len(rows) < 2 or not matched(rows):
        return None
    days = [r["session"] for r in rows]
    values = [float(r["equity"]) for r in rows]
    results = [
        m["lead"] for m in calendar_months if m["complete"] and m["lead"] is not None
    ]
    output = {
        "days": days,
        "account": declines(days, values),
        "volatility": summarize(rows)["volatility"],
        "wins": sum(x > 0 for x in results),
        "months": len(results),
        "relative": None,
        "tracking_error": None,
        "rolling": [],
    }
    if not all(r.get("benchmark") and float(r["benchmark"]) > 0 for r in rows):
        return output
    spy = [float(r["benchmark"]) for r in rows]
    output["relative"] = declines(
        days, [a / b for a, b in zip(values, spy, strict=True)]
    )
    active = [
        values[i] / values[i - 1] - spy[i] / spy[i - 1] for i in range(1, len(rows))
    ]
    if len(active) >= 20:
        output["tracking_error"] = stdev(active) * sqrt(252)
    j = 0
    for i, day in enumerate(days):
        boundary = str(date.fromisoformat(day) - timedelta(weeks=13))
        if days[0] > boundary:
            continue
        while j + 1 < i and days[j + 1] <= boundary:
            j += 1
        output["rolling"].append(
            {"day": day, "value": values[i] / values[j] - spy[i] / spy[j]}
        )
    return output


def account_plans(store, key):
    return [
        p
        for p in paper.public_state(store)["plans"]
        if p.get("account_key") == key
        and (p.get("config") or {}).get("environment", "paper") == store.environment
    ]


def strategy_span(plans, rows):
    # Require evidence of trading. A saved but unsubmitted switch cannot relabel history.
    active = []
    for p in sorted(plans, key=lambda p: p["execute_session"], reverse=True):
        if p["execute_session"] > rows[-1]["session"]:
            continue
        r = p.get("execution_report")
        if r is None or r["unknown"]:
            batch = p.get("batch_status") or {}
            if "execution_report" in p or any(
                batch.get(k) for k in ("accepted", "filled", "unresolved", "ended")
            ):
                break
            continue
        if not r["filled"] and not r["partial"]:
            continue
        strategy = p["strategy"]
        identity = (strategy["id"], strategy["version"])
        if active and identity != active[-1][0]:
            break
        active.append((identity, p))
    if not active:
        return None
    identity, first = active[-1]
    start = next(
        (
            r["session"]
            for r in reversed(rows)
            if r["session"] < first["execute_session"]
        ),
        None,
    )
    return {
        "id": identity[0],
        "version": identity[1],
        "name": "Hidden strategy"
        if first.get("hidden_strategy")
        else first["strategy"]["name"],
        "first_fill": first["execute_session"],
        "start": start or rows[0]["session"],
        "limited": start is None,
    }


def valid_plan_equity(plan):
    try:
        return decimal(plan["account"]["equity"]) > ZERO
    except (ResearchError, KeyError, TypeError):
        return False


def execution(plans, rows):
    start, end = rows[0]["session"], rows[-1]["session"]
    by_week = defaultdict(list)
    for p in plans:
        if (
            start < p["execute_session"] <= end
            and p.get("staged_orders") is not None
            and (p["state"] != "superseded" or "execution_report" in p)
        ):
            by_week[p["decision_session"]].append(p)
    for day in calendar.sessions(date.fromisoformat(start), date.fromisoformat(end)):
        if str(day) < end and calendar.is_week_end(day):
            by_week.setdefault(str(day), [])
    weeks = []
    total = traded = reference = turnover = ZERO
    filled = partial = missed = unknown = 0
    incomplete_basis = False
    for decision, batches in sorted(by_week.items()):
        # Same-decision drafts with no orders are superseded. All original and
        # remaining-trade plans with receipts count once, in execution order.
        used = [
            p
            for p in batches
            if p.get("execution_report") is not None
            and any(r["state"] != "not_sent" for r in p["execution_report"]["rows"])
        ]
        included = used or batches[:1]
        unresolved = any(
            p.get("execution_report") is None
            or p["execution_report"]["unknown"]
            or p["execution_report"]["pending"]
            or not valid_plan_equity(p)
            for p in batches
            if not (
                used
                and p.get("recovery_of")
                and p["state"] == "prepared"
                and "execution_report" not in p
                and not any(
                    (p.get("batch_status") or {}).get(k)
                    for k in ("accepted", "filled", "unresolved", "ended")
                )
            )
        )
        skipped = (
            len(batches) == 1
            and "execution_report" not in batches[0]
            and batches[0]["state"] == "prepared"
            and not any(
                (batches[0].get("batch_status") or {}).get(k)
                for k in ("accepted", "filled", "unresolved", "ended")
            )
        )
        if skipped:
            unresolved = False
            status = "Skipped" if batches[0]["staged_orders"] else "Hold"
            included = []
        elif not batches:
            status = "Missing review"
        elif unresolved:
            status = "Unverified"
        elif not included[0]["execution_report"]["rows"]:
            status = "Hold"
        else:
            status = "Complete"
        changes = volume = base = turn = ZERO
        counts = [0, 0, len(batches[0]["staged_orders"]) if skipped else 0]
        drift = None
        pending_basis = any(
            (p.get("execution_report") or {}).get("basis_pending") for p in included
        )
        incomplete_basis |= pending_basis
        if unresolved:
            unknown += 1
        else:
            for p in sorted(included, key=lambda item: item.get("created_at", "")):
                r = p["execution_report"]
                counts[0] += r["filled"]
                counts[1] += r["partial"]
                counts[2] += r["missed"]
                gross = ZERO
                for fill in r["rows"]:
                    if not fill.get("price"):
                        continue
                    qty, price = decimal(fill["qty"]), decimal(fill["price"])
                    gross += qty * price
                    if pending_basis:
                        continue
                    mark = decimal(fill["reference"])
                    changes += (
                        qty * (price - mark) * (1 if fill["side"] == "buy" else -1)
                    )
                    base += qty * mark
                volume += gross
                if gross:
                    turn += gross / decimal(p["account"]["equity"])
                if pending_basis:
                    continue
                allocation = r["allocation"]
                drift = float(
                    (
                        sum(
                            abs(decimal(h["target"]) - decimal(h["weight"]))
                            for h in allocation["holdings"]
                        )
                        + abs(decimal(p["cash_weight"]) - decimal(allocation["weight"]))
                    )
                    / 2
                )
            if counts[1] or counts[2]:
                status = "Partial" if counts[0] or counts[1] else "Skipped"
            filled += counts[0]
            partial += counts[1]
            missed += counts[2]
            total += changes
            traded += volume
            reference += base
            turnover += turn
        weeks.append(
            {
                "decision": decision,
                "session": min(
                    (p["execute_session"] for p in included),
                    default=str(calendar.next_session(date.fromisoformat(decision))),
                ),
                "plans": [p["id"] for p in included if "execution_report" in p],
                "status": status,
                "difference": float(changes) if volume and not pending_basis else None,
                "bps": float(changes / base * 10000) if base else None,
                "cumulative": float(total)
                if not unresolved and not incomplete_basis
                else None,
                "turnover": float(turn) if volume else None,
                "drift": drift,
                "filled": counts[0],
                "partial": counts[1],
                "missed": counts[2],
            }
        )
    return {
        "weeks": weeks,
        "filled": filled,
        "partial": partial,
        "missed": missed,
        "unknown": unknown,
        "difference": float(total) if traded and not incomplete_basis else None,
        "bps": float(total / reference * 10000)
        if reference and not incomplete_basis
        else None,
        "turnover": float(turnover) if traded else None,
        "traded": float(traded),
    }


def analyze(store, period):
    key, report = history(store)
    plans = account_plans(store, key)
    all_rows = report["curve"]
    rows = selected(all_rows, period)
    months_in_range = months(rows)
    span = strategy_span(plans, all_rows)
    if span:
        tracked = [r for r in all_rows if r["session"] >= span["start"]]
        span.update(segment(tracked))
        if span["value"] is not None:
            stats = summarize(tracked)
            span.update(
                drawdown=stats["drawdown"], relative_drawdown=stats["relative_drawdown"]
            )
    if history(store) != (key, report):
        raise ResearchError("Account history changed. Refresh performance.")
    return {
        "account_key": key,
        "checked_at": report.get("checked_at"),
        "start": rows[0]["session"],
        "end": rows[-1]["session"],
        "calendar": months_in_range,
        "risk": risk(rows, months_in_range),
        "execution": execution(plans, rows),
        "account": segment(all_rows),
        "strategy": span,
        "balance": money_change(rows),
        "missing": sorted(set(sessions(rows)) - {r["session"] for r in rows}),
        "missing_spy": [r["session"] for r in rows if r.get("benchmark") is None],
        "observed": len(rows),
        "expected": len(sessions(rows)),
        "spy": sum(r.get("benchmark") is not None for r in rows),
    }


def common_allocation(inputs, start, end):
    # Compare post-fill weights only at a common execution, never current
    # positions against an earlier account close.
    by_date = []
    for _, _, _, plans, span in inputs:
        outcomes = {}
        for p in plans:
            day = p["execute_session"]
            strategy = p["strategy"]
            if not start < day <= end or (strategy["id"], strategy["version"]) != (
                span["id"],
                span["version"],
            ):
                continue
            report = p.get("execution_report") or {}
            if (
                report.get("allocation")
                and not report.get("basis_pending")
                and not report["pending"]
                and (report["filled"] or report["partial"])
            ):
                outcomes.setdefault(day, p)
        by_date.append(outcomes)
    day = max(by_date[0].keys() & by_date[1].keys(), default=None)
    if not day:
        return None
    values = []
    for outcomes in by_date:
        plan = outcomes[day]
        a = plan["execution_report"]["allocation"]
        weights = {
            h["symbol"]: (float(h["weight"]), float(h["target"])) for h in a["holdings"]
        }
        weights["Cash"] = (float(a["weight"]), float(plan["cash_weight"]))
        values.append(weights)
    rows = []
    for symbol in sorted(values[0].keys() | values[1].keys()):
        (live, lt), (sim, pt) = [w.get(symbol, (0, 0)) for w in values]
        rows.append(
            {
                "symbol": symbol,
                "live": live,
                "paper": sim,
                "gap": live - sim,
                "target_gap": lt - pt,
            }
        )
    return {"day": day, "rows": sorted(rows, key=lambda r: -abs(r["gap"]))}


def compare_accounts(store, period):
    inputs = []
    for source in (store.live(), store):
        key, report = history(source)
        plans = account_plans(source, key)
        span = strategy_span(plans, report["curve"])
        if not span:
            raise ResearchError(
                f"No confirmed strategy fills in {source.environment} yet."
            )
        inputs.append((source, key, report, plans, span))
    a, b = (item[-1] for item in inputs)
    if (a["id"], a["version"]) != (b["id"], b["version"]):
        raise ResearchError(
            "Live and Paper have different strategy versions. Comparison needs matching versions."
        )
    start = max(a["start"], b["start"])
    end = min(item[2]["end"] for item in inputs)
    results = {}
    for source, key, report, plans, span in inputs:
        rows = [r for r in report["curve"] if start <= r["session"] <= end]
        if len(rows) < 2 or rows[0]["session"] != start or rows[-1]["session"] != end:
            raise ResearchError("Two or more overlapping strategy closes are required.")
        rows = selected(rows, period)
        if not matched(rows):
            raise ResearchError(
                "Both accounts need complete daily valuations for this comparison."
            )
        summary = summarize(rows)
        results[source.environment] = {
            "start": rows[0]["session"],
            "end": end,
            "opening": float(rows[0]["account_equity"]),
            "account_key": key,
            "checked_at": report.get("checked_at"),
            "last_close": report["end"],
            "limited": span["limited"] or start > span["start"],
            "starting_symbols": next(
                (
                    sorted(r["symbol"] for r in p["account"]["positions"])
                    for p in plans
                    if p.get("decision_session") == rows[0]["session"]
                    and not p.get("recovery_of")
                ),
                None,
            ),
            "value": summary["return"],
            "drawdown": summary["drawdown"],
            "execution": execution(
                [
                    p
                    for p in plans
                    if (p["strategy"]["id"], p["strategy"]["version"])
                    == (a["id"], a["version"])
                ],
                rows,
            ),
            "path": [float(r["equity"]) / float(rows[0]["equity"]) - 1 for r in rows],
            "dates": [r["session"] for r in rows],
            "issue": report.get("refresh_issue"),
        }
    left, right = results.values()
    if left["dates"] != right["dates"] or any(
        history(s) != (key, report) for s, key, report, _, _ in inputs
    ):
        raise ResearchError("Account dates or records changed. Refresh both histories.")
    return {
        "name": a["name"],
        "version": a["version"],
        "allocation": common_allocation(inputs, left["start"], end),
        **results,
    }

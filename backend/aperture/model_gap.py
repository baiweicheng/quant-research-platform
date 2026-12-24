"""Daily open/close attribution linked to the exact account minus model return."""

import itertools
from bisect import bisect_left
from collections import defaultdict

from . import account_performance as account
from . import paper
from .domain import ZERO, ResearchError, decimal
from .performance_attribution import income, stock_detail
from .trading_reports import execution_report


def exposure(diff, actual, model, prior, base, prices, day, previous, incomplete):
    """Separate incomplete names first, then total exposure and mix on the rest."""
    actual_value = model_value = model_gain = spread = ZERO
    for s in actual.keys() | model.keys():
        if not actual.get(s) and not model.get(s):
            continue
        bar = prices[s][day]
        if previous:
            start = prices[s][previous].close
            change = bar.open * bar.split - start
        else:
            start = bar.open
            change = bar.close - start
        a = actual.get(s, ZERO) / prior
        m = model.get(s, ZERO) / base
        if s in incomplete:
            diff["incomplete"] += (a - m) * change
        else:
            actual_value += a * start
            model_value += m * start
            model_gain += m * change
            spread += (a - m) * change
    effect = (
        (actual_value - model_value) * model_gain / model_value if model_value else ZERO
    )
    diff["cash"] += effect
    diff["mix"] += spread - effect


def daily(rows, initial, trades, prices, trace, postings, changes):
    held = defaultdict(lambda: ZERO, initial)
    result = []
    incomplete = set()
    for first, last in itertools.pairwise(rows):
        day = last["session"]
        prior = decimal(first["account_equity"])
        target = trace[day]
        base = target["prior"]
        diff = {
            k: ZERO
            for k in (
                "fills",
                "incomplete",
                "cash",
                "mix",
                "dividends",
                "fees",
                "other",
            )
        }
        exposure(
            diff,
            held,
            target["before"],
            prior,
            base,
            prices,
            day,
            first["session"],
            incomplete,
        )
        for s, q in held.items():
            if q:
                held[s] *= prices[s][day].split
        for s, q in target["before"].items():
            bar = prices[s][day]
            diff["dividends"] -= q * bar.split * bar.dividend / base
        if day in changes:
            incomplete = changes[day]
        for trade in trades.get(day, []):
            s = trade["symbol"]
            signed = decimal(trade["qty"]) * (1 if trade["side"] == "buy" else -1)
            held[s] += signed
            diff["fills"] += (
                signed * (prices[s][day].open - decimal(trade["price"])) / prior
            )
        exposure(
            diff, held, target["after"], prior, base, prices, day, None, incomplete
        )
        for name, value in income(postings.get(day, [])).items():
            if value is None:
                raise ResearchError(
                    "A posted cash amount is missing. Refresh the account."
                )
            diff["other" if name == "interest" else name] += decimal(value) / prior
        result.append(diff)
    return result


def link(rows, components, start):
    # A(t-1) * (daily account return - daily model return) * M(end)/M(t)
    totals = defaultdict(lambda: ZERO)
    opening = decimal(rows[start]["equity"])
    end = decimal(rows[-1]["model"])
    for i in range(start, len(components)):
        factor = (
            decimal(rows[i]["equity"]) / opening * end / decimal(rows[i + 1]["model"])
        )
        for name, amount in components[i].items():
            totals[name] += amount * factor
    gap = decimal(rows[-1]["equity"]) / opening - end / decimal(rows[start]["model"])
    totals["residual"] = gap - sum(totals.values(), ZERO)
    return {k: float(v) for k, v in totals.items()}


def explain(store, key, series, rows, periods, prices, ids, trace):
    archive_key = "paper_equity_archive_" + key
    archive = store.preference(archive_key)
    if not archive or "activities" not in archive:
        return "Refresh the account to capture activity for this comparison."
    try:
        events = [
            (str(account.activity_day(e)), e) for e in archive["activities"].values()
        ]
        batches = [p for p in paper.plans(store) if p.get("account_key") == key]
        orders = paper.account_orders(store, key, batches=batches)
        initial, trades = stock_detail(
            store, rows, rows[0]["session"], batches, events, comparison=(prices, ids)
        )
        sessions = [r["session"] for r in rows]
        postings = defaultdict(list)
        for day, e in events:
            if sessions[0] < day <= sessions[-1]:
                postings[sessions[bisect_left(sessions, day)]].append(e)
        changes = {}
        for p in series:
            if (p.get("factor_coverage") or {}).get("hold"):
                continue
            report = execution_report(p, orders)
            if report["unknown"] or any(
                r["outcome"] == "open"
                or (r["outcome"] == "partial" and r["state"] not in paper.TERMINAL)
                for r in report["rows"]
            ):
                return "Reconcile outstanding orders before explaining the gap."
            changes[p["execute_session"]] = {
                r["symbol"] for r in report["rows"] if r["outcome"] != "filled"
            } | {r["symbol"] for r in p.get("deferred_buys", [])}
        parts = daily(rows, initial, trades, prices, trace, postings, changes)
        if archive != store.preference(archive_key) or orders != paper.account_orders(
            store, key, batches=batches
        ):
            return "Activity changed. Refresh the comparison."
        linked = [
            (w, link(rows, parts, w["start_index"]))
            for w in periods.values()
            if "model_return" in w
        ]
        for w, detail in linked:
            w["gap"] = detail
    except ResearchError as error:
        return str(error)
    except (ArithmeticError, ValueError, TypeError, KeyError, IndexError):
        return "Incomplete plan or price history. Refresh the account for a breakdown."
    return None

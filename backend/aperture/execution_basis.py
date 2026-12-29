"""Listing-verified price and share units for execution diagnostics only."""

import json
import logging
from datetime import date

from . import calendar, executions
from .domain import ONE, ResearchError
from .store import now


def reference_day(plan):
    return (
        plan.get("reference_session")
        or (plan.get("catch_up") or {}).get("reference_session")
        or plan["decision_session"]
    )


def factor(prices, symbol, start, end):
    days = calendar.sessions(date.fromisoformat(start), date.fromisoformat(end))
    if not days or str(days[0]) != start or str(days[-1]) != end:
        raise ResearchError("Unverified execution interval.")
    result = ONE
    for day in days[1:]:
        bar = prices.get(symbol, {}).get(str(day))
        if not bar or bar.split <= 0:
            raise ResearchError(f"Missing split evidence for {symbol} on {day}.")
        result *= bar.split
    return result


def saved(store, key):
    with store.connect() as db:
        return {
            r["plan_id"]: json.loads(r["body"])
            for r in db.execute(
                f"SELECT plan_id,body FROM {store.environment}_execution_basis WHERE account_key=? ORDER BY id",
                (key,),
            )
        }


def compatible(plan, record, activities):
    if not record:
        return False
    from .account_performance import activity_day

    start, end = reference_day(plan), plan["execute_session"]
    if (record["start"], record["end"]) != (start, end) or any(
        record["asset_ids"].get(c["symbol"]) != plan["asset_ids"].get(c["symbol"])
        for c in plan["changes"]
    ):
        return False
    for activity in activities:
        if activity.get("activity_type", activity.get("type")) not in {"SSP", "SPLIT"}:
            continue
        symbol = activity.get("symbol")
        try:
            day = str(activity_day(activity))
        except ResearchError:
            return False
        if not start < day <= end:
            continue
        if not symbol or (
            symbol in record["factors"] and day not in record["actions"].get(symbol, {})
        ):
            return False
    return True


def capture(store, key, plan, prices, identities, activities):
    start, end = reference_day(plan), plan["execute_session"]
    factors, actions, opens = {}, {}, {}
    for c in plan["changes"]:
        s = c["symbol"]
        if not identities.get(s) or identities[s] != plan["asset_ids"].get(s):
            raise ResearchError("Unverified execution listing.")
        factors[s] = str(factor(prices, s, start, end))
        opens[s] = str(prices[s][end].open)
        actions[s] = {
            d: str(b.split)
            for d, b in prices[s].items()
            if start < d <= end and b.split != ONE
        }
    record = {
        "source": "Alpaca daily listing-verified bars",
        "start": start,
        "end": end,
        "asset_ids": {s: identities[s] for s in factors},
        "factors": factors,
        "actions": actions,
        "opens": opens,
    }
    if not compatible(plan, record, activities):
        raise ResearchError("Broker and market split evidence disagree.")
    body = json.dumps(record, sort_keys=True)
    table = store.environment + "_execution_basis"
    with store.connect() as db:
        db.execute(
            f"""INSERT INTO {table} SELECT NULL,?,?,?,? WHERE ? IS NOT
             (SELECT body FROM {table} WHERE account_key=? AND plan_id=? ORDER BY id DESC LIMIT 1)""",
            (plan["id"], key, now(), body, body, key, plan["id"]),
        )
    return record


def refresh(store, key, latest):
    """Fill missing evidence from the same verified daily bars as the model.
    Only the reporting path requests market data, never staging or reconciliation.
    """
    from . import paper
    from .model_portfolio import verified_prices

    if (store.preference("paper_snapshot") or {}).get("account_key") != key or (
        store.is_live
        and (store.preference("live_connection") or {}).get("account_key") != key
    ):
        return
    records = saved(store, key)
    archive = store.preference("paper_equity_archive_" + key) or {}
    activities = archive.get("activities", {}).values()
    plans = [p for p in paper.plans(store) if p.get("account_key") == key]
    traded = {
        o["plan_id"]
        for o in paper.account_orders(store, key, batches=plans)
        if executions.has_execution(o)
    }
    # Try previously unattempted reviews first. A gap on a few old listings
    # must not prevent older batches from being verified on later refreshes.
    retry_key = "paper_basis_attempts_" + key
    attempts = store.preference(retry_key) or {}
    attempted = 0
    for p in sorted(plans, key=lambda p: attempts.get(p["id"], "")):
        if (
            p["id"] not in traded
            or not p.get("staged_orders")
            or p["execute_session"] > str(latest)
        ):
            continue
        if compatible(p, records.get(p["id"]), activities):
            continue
        try:
            ids = {c["symbol"]: p["asset_ids"][c["symbol"]] for c in p["changes"]}
            rows = [{"session": reference_day(p)}, {"session": p["execute_session"]}]
            prices = verified_prices(store, rows, ids)
            capture(store, key, p, prices, ids, activities)
            attempts.pop(p["id"], None)
        except (ValueError, KeyError, TypeError, ArithmeticError):
            attempts[p["id"]] = now()
            logging.getLogger(__name__).info(
                "Execution reference remains unverified for %s", p["id"]
            )
        attempted += 1
        if attempted >= 4:
            break
    if attempted:
        store.set_preference(retry_key, attempts)

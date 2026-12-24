"""Advisory Overview information from scoped local evidence, without provider reads."""

from datetime import datetime, timedelta

from . import calendar
from .broker import TERMINAL


def weekly_status(at, cfg, snapshot, batches, orders, fill, cancellation, problem=None):
    latest = calendar.latest_complete(at)
    decision = latest
    while (
        not calendar.is_week_end(decision)
        or calendar.open_time(calendar.next_session(decision)) <= at
    ):
        decision = calendar.next_session(decision)
    opens = calendar.available_time(decision)
    closes = calendar.open_time(calendar.next_session(decision))
    snap = snapshot or {}
    key = snap.get("account_key")
    owned = {p["id"] for p in batches if key and p.get("account_key") == key}
    matching = [
        p
        for p in batches
        if p["id"] in owned
        and cfg
        and p.get("config_hash") == cfg["hash"]
        and not p.get("recovery_of")
    ]
    last = next(iter(matching), {})
    staged = next(
        (
            p
            for p in matching
            if p["decision_session"] == str(decision) and p["state"] == "prepared"
        ),
        {},
    )
    exact = False
    deadline = closes
    if staged.get("stage_before"):
        try:
            saved = datetime.fromisoformat(staged["stage_before"])
            if saved.tzinfo:
                exact = True
                deadline = saved
        except (TypeError, ValueError):
            pass
    unresolved = sum(
        1
        for o in orders
        if o["plan_id"] in owned and o["state"] not in TERMINAL | {"planned"}
    )
    broker = len(snap.get("open_orders") or [])
    checked = snap.get("checked_at")
    try:
        stale = (
            not timedelta(0)
            <= at - datetime.fromisoformat(checked)
            <= timedelta(minutes=5)
        )
    except (TypeError, ValueError):
        checked, stale = None, True
    attention = (fill or {}).get("status") == "attention" or (cancellation or {}).get(
        "status"
    ) in {"attention", "pending", "requested"}
    if problem:
        action = "Review the latest error in the portfolio."
    elif not cfg or not key:
        action = "Check settings and refresh the account."
    elif attention or snap.get("issues") or unresolved or broker:
        action = "Inspect orders and reconcile the account."
    elif cfg.get("paused"):
        action = "Trading is paused. Review settings."
    elif at < opens:
        action = "Wait for the weekly close and data release."
    elif at >= deadline:
        action = "The saved staging cutoff passed. Review the plan."
    elif stale:
        action = "Refresh the account before reviewing orders."
    elif staged:
        action = "Inspect the saved plan before its cutoff."
    elif last.get("decision_session") == str(decision):
        action = "Review this week’s saved status in the portfolio."
    else:
        action = "Prepare a review to verify current inputs."
    return {
        "opens": opens.isoformat(),
        "deadline": deadline.isoformat(),
        "exact": exact,
        "checked": checked,
        "stale": stale,
        "broker": broker if key else None,
        "unresolved": unresolved if key else None,
        "action": action,
        "inputs": last.get("input_checks"),
        "latest": str(latest),
    }

"""Paper preparation only. Never retry an order, approval or completed decision."""

import json
from datetime import datetime, timedelta

from . import calendar, paper
from .domain import ResearchError

BACKOFF = (60, 300)


def check_permission(store, cfg, payload):
    allowed = paper.approval(store, cfg)
    if (
        store.is_live
        or cfg["paused"]
        or cfg["mode"] != "automatic"
        or not allowed
        or allowed["id"] != payload["approval_id"]
        or not allowed["allow_automatic"]
        or cfg["hash"] != payload["config_hash"]
        or store.pending_cancellation()
        or paper.orders(store, outstanding=True)
        or any(
            p["decision_session"] == payload["decision_session"]
            and p["account_key"] == allowed["account_key"]
            for p in paper.plans(store)
        )
    ):
        raise ResearchError(
            "Automatic preparation no longer applies. Review the account and settings."
        )


def marker(payload):
    return "paper_auto_" + payload["config_hash"] + "_" + payload["decision_session"]


def record_failure(db, identifier, payload):
    if not payload.get("automatic") or not payload.get("approval_id"):
        return
    key = marker(payload)
    row = db.execute("SELECT value FROM preferences WHERE key=?", (key,)).fetchone()
    saved = json.loads(row[0]) if row else None
    if not isinstance(saved, dict) or saved.get("job") != identifier:
        return
    index = saved["attempt"] - 1
    status = (
        "Automatic preparation retries exhausted. Review Activity and prepare manually."
    )
    if index < len(BACKOFF):
        saved["retry_at"] = (
            paper.datetime.now(paper.UTC) + timedelta(seconds=BACKOFF[index])
        ).isoformat()
        status = f"Temporary data error. Will retry preparation in {BACKOFF[index] // 60} min if still eligible in this window."
        db.execute(
            "UPDATE preferences SET value=? WHERE key=?", (json.dumps(saved), key)
        )
    db.execute(
        "INSERT OR REPLACE INTO preferences VALUES ('paper_auto_status',?)",
        (json.dumps(status),),
    )


def enqueue_due(store, cfg, allowed, latest, at):
    payload = {
        "automatic": True,
        "decision_session": str(latest),
        "config_hash": cfg["hash"],
        "approval_id": allowed["id"],
    }
    key = marker(payload)
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        saved = store.preference(key)
        attempt = 1
        if saved:
            if (
                not isinstance(saved, dict)
                or not saved.get("retry_at")
                or saved["approval"] != allowed["id"]
                or at < datetime.fromisoformat(saved["retry_at"])
            ):
                return False
            attempt = saved["attempt"] + 1
        if db.execute(
            "SELECT 1 FROM jobs WHERE kind='paper_prepare' AND state IN ('queued','running')"
        ).fetchone():
            return False
        if cfg != paper.configuration(store):
            return False
        try:
            check_permission(store, cfg, payload)
        except ResearchError:
            return False
        job = store._enqueue(db, "paper_prepare", payload)
        db.execute(
            "INSERT OR REPLACE INTO preferences VALUES (?,?)",
            (
                key,
                json.dumps(
                    {"job": job["id"], "approval": allowed["id"], "attempt": attempt}
                ),
            ),
        )
    return True


def defer_poll(store, plan, at):
    """Throttle only a fully staged, pre-open batch. Explicit refresh bypasses tick."""
    opening = calendar.open_time(datetime.fromisoformat(plan["execute_session"]).date())
    if at >= opening - timedelta(minutes=1) or store.pending_cancellation():
        return False
    prior = store.preference("paper_staged_poll") or {}
    if prior.get("plan") == plan["id"] and timedelta(0) <= at - datetime.fromisoformat(
        prior["at"]
    ) < timedelta(minutes=5):
        return True
    store.set_preference(
        "paper_staged_poll", {"plan": plan["id"], "at": at.isoformat()}
    )
    return False

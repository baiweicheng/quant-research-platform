"""Account-scoped observations. No approval, dispatch or cancellation operations."""

import json
import logging
import time
from datetime import UTC, datetime

from . import calendar
from .broker import NY, Broker
from .domain import ZERO, ResearchError, decimal
from .store import decode, encode, now

LOG = logging.getLogger(__name__)


def initialize(db, env):
    # Triggers make the receipt and its history atomic across the staging,
    # cancellation, recovery and reconciliation writers, including old clients.
    db.executescript(f"""
        INSERT OR IGNORE INTO schema_version VALUES (11);
        CREATE TABLE IF NOT EXISTS {env}_order_history (
            id INTEGER PRIMARY KEY, plan_id TEXT NOT NULL, client_id TEXT NOT NULL,
            observed_at TEXT NOT NULL, state TEXT NOT NULL, body TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS {env}_history_by_plan ON {env}_order_history(plan_id,client_id);
        CREATE TABLE IF NOT EXISTS {env}_balances (
            id INTEGER PRIMARY KEY, account_key TEXT NOT NULL, session TEXT,
            observed_at TEXT NOT NULL, timing TEXT NOT NULL, body BLOB NOT NULL,
            UNIQUE(account_key,observed_at,body));
        CREATE INDEX IF NOT EXISTS {env}_balances_by_session ON {env}_balances(account_key,session,timing);
        CREATE TABLE IF NOT EXISTS {env}_activity_history (
            id INTEGER PRIMARY KEY, account_key TEXT NOT NULL, activity_id TEXT NOT NULL,
            observed_at TEXT NOT NULL, observation_id TEXT, body TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS {env}_activities_by_account ON {env}_activity_history(account_key,activity_id,id);
        CREATE TABLE IF NOT EXISTS {env}_execution_basis (
            id INTEGER PRIMARY KEY, plan_id TEXT NOT NULL, account_key TEXT NOT NULL,
            observed_at TEXT NOT NULL, body TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS {env}_basis_by_plan ON {env}_execution_basis(account_key,plan_id,id);
        INSERT INTO {env}_order_history(plan_id,client_id,observed_at,state,body)
        SELECT plan_id,client_id,updated_at,state,body FROM {env}_orders o
        WHERE NOT EXISTS (SELECT 1 FROM {env}_order_history h WHERE h.plan_id=o.plan_id AND h.client_id=o.client_id);
        CREATE TRIGGER IF NOT EXISTS {env}_record_insert AFTER INSERT ON {env}_orders
        BEGIN
            INSERT INTO {env}_order_history VALUES (NULL,NEW.plan_id,NEW.client_id,NEW.updated_at,NEW.state,NEW.body);
        END;
        CREATE TRIGGER IF NOT EXISTS {env}_record_change AFTER UPDATE ON {env}_orders
        WHEN NEW.state!=OLD.state OR NEW.body!=OLD.body
        BEGIN
            INSERT INTO {env}_order_history VALUES (NULL,NEW.plan_id,NEW.client_id,
                CASE WHEN NEW.updated_at=OLD.updated_at THEN strftime('%Y-%m-%dT%H:%M:%fZ','now') ELSE NEW.updated_at END,
                NEW.state,NEW.body);
        END;
        CREATE TRIGGER IF NOT EXISTS {env}_record_unsent AFTER DELETE ON {env}_orders
        BEGIN
            INSERT INTO {env}_order_history VALUES (NULL,OLD.plan_id,OLD.client_id,strftime('%Y-%m-%dT%H:%M:%fZ','now'),'not_sent',OLD.body);
        END;
    """)


def record_activities(store, key, rows, observation_id=None):
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        _append_activities(db, store.environment, key, rows, observation_id)


def _append_activities(db, env, key, rows, observation_id=None):
    table = env + "_activity_history"
    stamp = now()
    for event in rows:
        if not event.get("id"):
            continue
        body = json.dumps(event, sort_keys=True)
        db.execute(
            f"""INSERT INTO {table}
            SELECT NULL,?,?,?,?,? WHERE ? IS NOT
            (SELECT body FROM {table} WHERE account_key=? AND activity_id=? ORDER BY id DESC LIMIT 1)""",
            (key, event["id"], stamp, observation_id, body, body, key, event["id"]),
        )


def timing(stamp):
    day = stamp.astimezone(NY).date()
    if not calendar.sessions(day, day) or stamp < calendar.open_time(day):
        return None, "outside_session"
    if stamp < calendar.close_time(day):
        return None, "intraday"
    return str(day), "after_close" if stamp <= calendar.available_time(
        day
    ) else "delayed"


def record_snapshot(store, snap):
    stamp = datetime.fromisoformat(snap["checked_at"])
    if not stamp.tzinfo:
        raise ResearchError("An account observation needs a timezone.")
    day, kind = timing(stamp)
    row = {
        k: snap.get(k)
        for k in (
            "cash",
            "equity",
            "spendable_cash",
            "buying_power",
            "margin_debit",
            "recent_funding_reserve",
            "unsettled_sales",
            "positions",
            "source",
            "issues",
        )
    }
    row.update(
        currency="USD",
        receivable=None,
        unexplained=None,
        mark_source="broker snapshot",
        cash_basis="observed",
        spendable_basis="policy estimate",
    )
    try:
        market = sum((decimal(p.get("market_value")) for p in row["positions"]), ZERO)
        row["unexplained"] = str(decimal(row["equity"]) - decimal(row["cash"]) - market)
    except ResearchError:
        pass
    with store.connect() as db:
        db.execute(
            f"INSERT OR IGNORE INTO {store.environment}_balances VALUES(NULL,?,?,?,?,?)",
            (
                snap["account_key"],
                day,
                stamp.astimezone(UTC).isoformat(),
                kind,
                encode(row),
            ),
        )
        _append_activities(
            db,
            store.environment,
            snap["account_key"],
            (a for a in snap.get("broker_activities", ()) if a.get("activity_type")),
        )


def with_balances(store, report):
    if not report or not report.get("curve"):
        return report
    with store.connect() as db:
        saved = db.execute(
            f"""SELECT * FROM {store.environment}_balances
            WHERE account_key=? AND session IS NOT NULL ORDER BY observed_at,id""",
            (report.get("account_key"),),
        ).fetchall()
    first = {}
    for r in saved:
        if r["session"] not in first:
            first[r["session"]] = r
    curve = []
    for point in report["curve"]:
        item = dict(
            point,
            cash=None,
            receivable=None,
            balance_status="unavailable",
            balance_observed_at=None,
        )
        if r := first.get(point["session"]):
            row = decode(r["body"])
            item.update(
                balance_observed_at=r["observed_at"],
                balance_id=r["id"],
                balance_status=r["timing"],
            )
            if r["timing"] == "after_close" and not row["issues"]:
                item["cash"] = row["cash"]
            elif row["issues"]:
                item["balance_status"] = "needs_review"
        curve.append(item)
    return dict(report, curve=curve)


def export(store):
    from .paper import plans

    key = (store.preference("paper_snapshot") or {}).get("account_key")
    if (
        not key
        or store.is_live
        and key != (store.preference("live_connection") or {}).get("account_key")
    ):
        raise ResearchError("Refresh the connected account before exporting.")
    env = store.environment
    batches = {p["id"]: p for p in plans(store) if p.get("account_key") == key}
    with store.connect() as db:
        db.execute("BEGIN")
        snapshots = [
            {**dict(r), "body": decode(r["body"])}
            for r in db.execute(
                f"SELECT * FROM {env}_balances WHERE account_key=? ORDER BY id", (key,)
            )
        ]
        events = [
            {**dict(r), "body": json.loads(r["body"])}
            for r in db.execute(f"SELECT * FROM {env}_order_history ORDER BY id")
            if r["plan_id"] in batches
        ]

        def records(name):
            return [
                {**dict(r), "body": json.loads(r["body"])}
                for r in db.execute(
                    f"SELECT * FROM {env}_{name} WHERE account_key=? ORDER BY id",
                    (key,),
                )
            ]

        activities = records("activity_history")
        basis = records("execution_basis")
    links = {}
    for event in events:
        body = event["body"]
        for receipt in [body.get("broker") or {}, *body.get("replacements", [])]:
            if ref := receipt.get("id"):
                links[ref] = {
                    "plan_id": event["plan_id"],
                    "client_id": event["client_id"],
                }
    for row in activities:
        row["instruction"] = links.get(row["body"].get("order_id"))
    return {
        "schema_version": 1,
        "environment": env,
        "account_key": key,
        "as_of": now(),
        "observations": snapshots,
        "order_history": events,
        "activities": activities,
        "execution_basis": basis,
        "reviews": [
            {
                k: p.get(k)
                for k in (
                    "id",
                    "created_at",
                    "stage_before",
                    "config_hash",
                    "source_digest",
                    "catch_up",
                    "input_checks",
                    "factor_coverage",
                    "state",
                    "updated_at",
                    "cash_weight",
                    "excluded",
                    "signals",
                    "account",
                    "recovery_of",
                    "decision_session",
                    "reference_session",
                    "execute_session",
                    "asset_ids",
                    "targets",
                    "changes",
                    "staged_orders",
                    "deferred_buys",
                    "strategy",
                    "dataset_id",
                    "engine_version",
                )
            }
            for p in batches.values()
        ],
    }


def capture_close(store, at, attempts=None):
    day, _ = timing(at)
    if not day:
        return
    key = (store.preference("paper_snapshot") or {}).get("account_key")
    if not key or (
        store.is_live
        and key != (store.preference("live_connection") or {}).get("account_key")
    ):
        return
    with store.connect() as db:
        if db.execute(
            f"SELECT 1 FROM {store.environment}_balances WHERE account_key=? AND session=? LIMIT 1",
            (key, day),
        ).fetchone():
            return
    if attempts is not None:
        scope = (store.environment, key, day)
        if attempts.get(scope, 0) >= 3:
            return
        attempts[scope] = attempts.get(scope, 0) + 1
    if store.is_live:
        from .live import broker_for

        broker = broker_for(store)
    else:
        broker = Broker()
    try:
        snap = broker.snapshot()
        if snap["account_key"] == key:
            record_snapshot(store, snap)
    finally:
        broker.close()


def collect_closes(store):
    # Separate from the order and cancellation loops. Read-only broker access.
    attempts = {}
    while True:
        for scoped in (store, store.live()):
            try:
                capture_close(scoped, datetime.now(UTC), attempts)
            except Exception:  # noqa: BLE001 - isolate failures from order processing
                LOG.warning("%s close observation unavailable", scoped.environment)
        time.sleep(60)

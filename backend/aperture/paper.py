"""Account-scoped trading, with legacy and automated execution restricted to Paper."""

import fcntl
import hashlib
import json
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_DOWN
from uuid import uuid4

from . import __version__, calendar, execution_basis, executions, trading_history
from .backtest import weekly_model
from .broker import (
    NY,
    TERMINAL,
    AssetIneligible,
    Broker,
    ReconciliationPending,
    SubmissionNotSent,
)
from .domain import (
    ANCHOR_FILING_IDS,
    ARCHIVED_STRATEGIES,
    CENT,
    DRAWDOWN_BUFFER_IDS,
    HIDDEN_STRATEGIES,
    MAX_PORTFOLIO_POSITIONS,
    OLS_TRACKER,
    ONE,
    SHARE,
    ZERO,
    Policy,
    ResearchError,
    allocation_limits,
    decimal,
    paper_strategy,
    strategy,
    trading_issue,
    validate_targets,
)
from .earnings_weighted_diversification import (
    STRATEGY_ID as EARNINGS_WEIGHTED_DIVERSIFICATION,
)
from .operating_efficiency import STRATEGY_ID as OPERATING_EFFICIENCY
from .periodic_income import load_reports
from .portfolio import target_weights, uses_liquidity_weights
from .signals import rank
from .store import decode, encode, now
from .trading_models import current_labels, sampling_decision, sampling_inputs

FINAL = {"complete", "blocked", "stopped", "expired", "superseded"}
UNCERTAIN = {"unknown", "submitting"}
CATCH_UP_DAYS = 7
FILL_CHECK_MARGIN_PREFIX = "Simulated margin debit "
LIVE_MARGIN_PREFIX = "Live margin debit "


@dataclass(frozen=True)
class ReviewWindow:
    decision: date
    reference: date
    execution: date
    original_execution: date | None = None


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def initialize(store):
    with store.connect() as db:
        db.executescript(f"""
        CREATE TABLE IF NOT EXISTS {store.environment}_approvals (
            id TEXT PRIMARY KEY, created_at TEXT NOT NULL, config_hash TEXT NOT NULL,
            account_key TEXT NOT NULL, body TEXT NOT NULL, revoked_at TEXT);
        CREATE TABLE IF NOT EXISTS {store.environment}_plans (
            id TEXT PRIMARY KEY, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            state TEXT NOT NULL, message TEXT NOT NULL, body BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS {store.environment}_orders (
            client_id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, symbol TEXT NOT NULL,
            side TEXT NOT NULL, state TEXT NOT NULL, body TEXT NOT NULL, updated_at TEXT NOT NULL);
        INSERT OR IGNORE INTO schema_version VALUES (3);
        CREATE TABLE IF NOT EXISTS {store.environment}_events (
            id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, message TEXT NOT NULL);
        """)
        trading_history.initialize(db, store.environment)
        # Old receipts stored "replaced" as final without following the link.
        # Repair locally even if the broker is unreachable at startup.
        db.execute("BEGIN IMMEDIATE")
        key = store.scoped_key("paper_cancellation")
        row = db.execute("SELECT value FROM preferences WHERE key=?", (key,)).fetchone()
        status = (json.loads(row[0]) if row else None) or {}
        unresolved = []
        for order in db.execute(f"""
            SELECT o.client_id,o.body,o.state,o.symbol,o.side,p.body AS plan
            FROM {store.environment}_orders o
            JOIN {store.environment}_plans p ON p.id=o.plan_id
            WHERE o.state IN ('replaced','replacement_pending')
            OR json_extract(o.body,'$.broker.replaced_by') IS NOT NULL
        """).fetchall():
            body = json.loads(order["body"])
            receipt = body.get("broker") or {}
            plan = decode(order["plan"])
            asset = plan.get("asset_ids", {}).get(order["symbol"])
            if order["state"] != "replacement_pending":
                chain = body.get("replacements") or []
                if (
                    receipt.get("id")
                    and receipt.get("client_order_id") == order["client_id"]
                    and receipt.get("symbol") == order["symbol"]
                    and receipt.get("side") == order["side"]
                    and (not asset or receipt.get("asset_id") in (None, asset))
                    and isinstance(chain, list)
                    and chain
                    and all(isinstance(child, dict) for child in chain)
                    and (body.get("replacement_links") or {}).items()
                    <= forward_links(receipt, chain).items()
                    and replacement_outcome(None, receipt, chain, asset)
                    == (chain, True)
                ):
                    continue
                db.execute(
                    f"UPDATE {store.environment}_orders SET state='replacement_pending' WHERE client_id=?",
                    (order["client_id"],),
                )
            if status and plan["account_key"] == status.get("account_key"):
                unresolved.append(
                    (
                        order["client_id"],
                        receipt.get("replaced_by") or order["client_id"],
                    )
                )
        if unresolved:
            status.update(
                status="attention",
                client_ids=sorted(
                    set(status.get("client_ids", [])) | {cid for cid, _ in unresolved}
                ),
                message=replacement_warning([ref for _, ref in unresolved]),
            )
            db.execute(
                "UPDATE preferences SET value=? WHERE key=?", (json.dumps(status), key)
            )


def event(store, message):
    with store.connect() as db:
        db.execute(
            f"INSERT INTO {store.environment}_events(created_at,message) VALUES (?,?)",
            (now(), message),
        )


def policy_from(data):
    return Policy(
        positions=int(data["positions"]),
        max_weight=decimal(data["max_weight"]),
        sector_cap=decimal(data["sector_cap"]),
        cash_reserve=decimal(data["cash_reserve"]),
    )


def configuration(store):
    return store.preference("paper_config")


def configuration_issue(store, cfg, recipe):
    if recipe["id"] not in ARCHIVED_STRATEGIES and trading_issue(
        recipe, live=store.is_live
    ):
        label = store.environment.title()
        reason = (
            "available for Research only"
            if recipe.get("research_only")
            else f"unavailable for {label} trading"
        )
        return f"{recipe['name']} is {reason}. Choose an available {label} strategy in settings."
    if recipe.get("paper_sp500_only") and (
        cfg.get("universe") != "sp500" or cfg.get("supplements")
    ):
        return "This strategy requires the S&P 500 only. Save new Paper settings and obtain matching approval."
    if int(cfg["policy"]["positions"]) > MAX_PORTFOLIO_POSITIONS:
        return (
            f"Edit Paper settings to use at most {MAX_PORTFOLIO_POSITIONS} positions, "
            "then obtain fresh approval."
        )
    if allocation_limits(policy_from(cfg["policy"])) != allocation_limits():
        return (
            "Save Paper settings to use the shared Research allocation policy, "
            "then obtain fresh approval."
        )
    if cfg["strategy_version"] != recipe["version"]:
        return "The strategy version changed. Save new Paper settings and obtain fresh approval."
    return None


def configured_strategy(store, cfg):
    recipe = paper_strategy(cfg["strategy_id"], live=store.is_live)
    if issue := configuration_issue(store, cfg, recipe):
        raise ResearchError(issue)
    return recipe


def preparation_session(recipe, expected=None):
    at = datetime.now(UTC)
    latest = calendar.latest_complete(at)
    frequency = recipe.get("frequency")
    if frequency:
        following = calendar.next_session(latest)
        if calendar.rebalance_period(latest, frequency) == calendar.rebalance_period(
            following, frequency
        ) or at >= calendar.open_time(following):
            period_end = "month-end" if frequency == "monthly" else "week-end"
            raise ResearchError(
                f"This strategy rebalances at {period_end}. Prepare after the final trading "
                "session's data is available and before the next regular open."
            )
    if expected is not None and str(latest) != expected:
        raise ResearchError("The decision session changed. Queue a fresh paper review.")
    return latest


def month_end_catch_up(at):
    latest = calendar.latest_complete(at)
    execution = calendar.next_session(latest)
    if latest.month != execution.month:
        return None  # The ordinary month-end decision is now due.
    month_start = latest.replace(day=1)
    decision = calendar.sessions(
        month_start - timedelta(days=10), month_start - timedelta(days=1)
    )[-1]
    original = calendar.next_session(decision)
    if execution <= original + timedelta(days=CATCH_UP_DAYS) and calendar.open_time(
        original
    ) <= at < calendar.open_time(execution):
        return ReviewWindow(decision, latest, execution, original)
    return None


def preparation_window(recipe, payload):
    if payload.get("catch_up"):
        if recipe.get("frequency") != "monthly" or payload.get("automatic"):
            raise ResearchError(
                "Month-end catch-up is available only for manual monthly reviews."
            )
        window = month_end_catch_up(datetime.now(UTC))
        if not window:
            raise ResearchError(
                "Prepare a catch-up after session data is available and before an open within seven calendar days of the original month-end execution."
            )
        if payload.get("decision_session", str(window.decision)) != str(
            window.decision
        ) or payload.get("reference_session", str(window.reference)) != str(
            window.reference
        ):
            raise ResearchError(
                "The catch-up session changed. Prepare a fresh catch-up review."
            )
        return window
    latest = preparation_session(recipe, payload.get("decision_session"))
    return ReviewWindow(latest, latest, calendar.next_session(latest))


def execution_deadline(cfg, session):
    from .staged import is_market_batch

    if is_market_batch(cfg) or strategy(cfg["strategy_id"]).get("frequency"):
        return calendar.open_time(session)
    return calendar.close_time(session)


def roster_account(snapshot):
    return digest(
        {
            "account": snapshot.get("account_key"),
            "holdings": sorted(
                (r["symbol"], str(decimal(r["qty"]).normalize()), r.get("asset_id"))
                for r in snapshot.get("positions", [])
                if decimal(r["qty"]) > ZERO
            ),
        }
    )


def save_configuration(store, data, *, reviewed=None):
    from .staged import market_version

    if not store.is_live and data.get("funding_policy") == "live_staging":
        raise ResearchError("Use a Paper funding policy for Paper trading.")
    if store.is_live and (
        data.get("mode") != "manual"
        or data.get("execution") != "broker_market"
        or data.get("funding_policy") != "live_staging"
    ):
        raise ResearchError(
            "Live requires manual Market DAY staging with cash-sized targets."
        )

    cfg_before = configuration(store)
    snapshot = store.preference("paper_snapshot") or {}
    recipe = paper_strategy(data["strategy_id"], live=store.is_live)
    policy = policy_from(data)
    if policy.positions > MAX_PORTFOLIO_POSITIONS:
        raise ResearchError(
            f"Choose at most {MAX_PORTFOLIO_POSITIONS} paper positions."
        )
    if allocation_limits(policy) != allocation_limits():
        raise ResearchError(
            "Paper uses the shared Research allocation policy. Reload Paper settings and save again."
        )
    if not decimal(".001") <= decimal(data["max_drift"]) <= decimal(".05"):
        raise ResearchError("Choose a maximum price change between 0.1% and 5%.")
    from .providers import validate_symbols

    universe = data.get("universe", "custom")
    if recipe.get("paper_sp500_only") and (universe != "sp500" or data["symbols"]):
        raise ResearchError("Choose S&P 500 only for this Paper strategy.")
    extras = []
    exit_symbols = []
    captured = None
    exit_sectors = {}
    if universe == "sp500":
        from . import membership

        captured = membership.fresh(store, "current", include_paper=True)
        if (
            data.get("expected_membership_id")
            and captured["id"] != data["expected_membership_id"]
        ):
            raise ResearchError(
                "Membership changed since the displayed review. Prepare a fresh membership review before changing settings."
            )
        extras = membership.symbols(data["symbols"], allow_empty=True)
        symbols = sorted(
            {m["symbol"] for m in captured["members"]} | set(extras) | {"SPY"}
        )
        previous = cfg_before or {}
        held = {
            p["symbol"]
            for p in snapshot.get("positions", [])
            if decimal(p["qty"]) > ZERO
        }
        known = set(previous.get("symbols", []))
        exit_symbols = sorted(
            (known & held) - set(symbols)
            | (set(previous.get("exit_symbols", [])) - set(symbols))
        )
        prior_roster = (
            store.membership("current", previous["membership_id"])
            if previous.get("membership_id")
            else None
        )
        prior_sectors = (
            {m["symbol"]: m["sector"] for m in prior_roster["members"]}
            if prior_roster
            else {}
        )
        exit_sectors = {
            s: previous.get("exit_sectors", {}).get(s, prior_sectors.get(s, "Unknown"))
            for s in exit_symbols
        }
        symbols = sorted(set(symbols) | set(exit_symbols))
    else:
        symbols = validate_symbols(data["symbols"])
    symbols = validate_symbols(symbols)
    if not any(s != "SPY" for s in symbols):
        raise ResearchError("Choose at least one US stock for the paper universe.")
    symbols = sorted(set(symbols) | {"SPY"})
    start = date.fromisoformat(data["data_start"])
    if start < date(2016, 1, 4) or start >= calendar.latest_complete():
        raise ResearchError(
            "Choose a data start from 2016 before the latest completed session."
        )
    if any(p["state"] not in FINAL for p in plans(store)):
        raise ResearchError(
            "Stop the current plan and reconcile outstanding orders before changing its settings."
        )
    if any(o["state"] not in TERMINAL | {"planned"} for o in orders(store)):
        raise ResearchError(
            "Reconcile or cancel pending orders before changing paper settings."
        )
    body = {
        "strategy_id": recipe["id"],
        "strategy_version": recipe["version"],
        "policy": {
            **{k: str(v) for k, v in vars(policy).items()},
            **allocation_limits(policy),
        },
        "max_drift": str(decimal(data["max_drift"])),
        "symbols": symbols,
        "data_start": str(start),
        "execution_version": market_version(store.environment)
        if data.get("execution") == "broker_market"
        else "paper-limits-v1",
        "universe": universe,
        "supplements": extras,
        "membership_id": captured["id"] if captured else None,
        "exit_symbols": exit_symbols,
        "exit_sectors": exit_sectors,
        "environment": store.environment,
        "funding_policy": data.get("funding_policy", "cash_only")
        if data.get("execution") == "broker_market"
        else "cash_only",
    }
    if universe == "sp500" and recipe.get("frequency") == "weekly":
        # The index mandate includes user-defined supplements. Subsequent
        # captured constituent lists belong to the plan, not a new permission.
        body["hash"] = digest(
            {
                k: v
                for k, v in body.items()
                if k not in {"membership_id", "symbols", "exit_symbols", "exit_sectors"}
            }
        )
    else:
        body["hash"] = digest(body)
    paused = False
    if reviewed:
        cfg, pending = reviewed
        if (
            cfg_before != cfg
            or pending.get("account_fingerprint") != roster_account(snapshot)
            or symbols != pending["expected_symbols"]
            or exit_symbols != pending["exit_symbols"]
        ):
            raise ResearchError(
                "Roster changed during settings update. Prepare a fresh review before approval."
            )
        paused = cfg["paused"]
    body.update(mode=data["mode"], paused=paused, updated_at=now())
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        # All other connections now see the same committed state until this
        # transaction finishes. Check the inputs again before any writes.
        if (
            configuration(store) != cfg_before
            or (store.preference("paper_snapshot") or {}) != snapshot
            or (reviewed and store.preference("paper_membership_update") != pending)
            or (
                reviewed
                and (store.membership("current", include_paper=True) or {}).get("id")
                != captured["id"]
            )
            or any(p["state"] not in FINAL for p in plans(store))
            or any(o["state"] not in TERMINAL | {"planned"} for o in orders(store))
        ):
            raise ResearchError("Account or settings changed. Prepare a fresh review.")
        db.executemany(
            "INSERT INTO preferences VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            [
                (store.scoped_key("paper_config"), json.dumps(body)),
                (store.scoped_key("paper_membership_update"), "null"),
                (store.scoped_key("paper_roster_notice"), "null"),
            ],
        )
        db.execute(
            f"INSERT INTO {store.environment}_events(created_at,message) VALUES (?,?)",
            (
                now(),
                f"{store.environment.title()} settings saved. Matching strategy, account and policy approval is required before submission.",
            ),
        )
    return body


def approval(store, cfg=None, snapshot=None):
    cfg = cfg or configuration(store)
    snapshot = snapshot or store.preference("paper_snapshot", {})
    if (
        not cfg
        or not snapshot
        or configuration_issue(store, cfg, strategy(cfg["strategy_id"]))
    ):
        return None
    with store.connect() as db:
        row = db.execute(
            f"SELECT * FROM {store.environment}_approvals WHERE config_hash=? AND account_key=? AND revoked_at IS NULL ORDER BY created_at DESC LIMIT 1",
            (cfg["hash"], snapshot.get("account_key")),
        ).fetchone()
    return (
        {**json.loads(row["body"]), "id": row["id"], "created_at": row["created_at"]}
        if row
        else None
    )


def apply_membership_update(store, reference=None):
    from .staged import is_market_batch

    cfg = configuration(store)
    if cfg:
        configured_strategy(store, cfg)
    pending = store.preference("paper_membership_update")
    current = store.membership("current", include_paper=True)
    if (
        not cfg
        or not pending
        or (reference is not None and reference != digest(pending))
        or pending["config_hash"] != cfg["hash"]
        or not current
        or current["id"] != pending["membership_id"]
    ):
        raise ResearchError(
            "Membership/settings changed. Prepare a fresh weekly membership review first."
        )
    if strategy(cfg["strategy_id"]).get("frequency") == "weekly":
        raise ResearchError(
            "Weekly membership updates are automatic. Prepare a new weekly review."
        )
    if pending["added"] and not pending["backfill_dataset_id"]:
        raise ResearchError(
            "The new-member backfill needs attention. Retry weekly preparation before adopting this roster."
        )
    return save_configuration(
        store,
        {
            "strategy_id": cfg["strategy_id"],
            "mode": cfg["mode"],
            "universe": "sp500",
            "execution": "broker_market" if is_market_batch(cfg) else "local_limit",
            "symbols": cfg.get("supplements", []),
            "expected_membership_id": pending["membership_id"],
            "data_start": cfg["data_start"],
            "max_drift": cfg["max_drift"],
            "funding_policy": cfg.get("funding_policy", "cash_only"),
            **cfg["policy"],
        },
        reviewed=(cfg, pending),
    )


def approve_strategy(store, data):
    if store.is_live and data.get("allow_automatic"):
        raise ResearchError("Live approvals are manual only.")
    cfg = configuration(store)
    if cfg:
        configured_strategy(store, cfg)
    snap = store.preference("paper_snapshot", {})
    if not cfg or not snap:
        raise ResearchError(
            "Save paper settings and refresh the paper account before approval."
        )
    if store.is_live and snap["account_key"] != (
        store.preference("live_connection") or {}
    ).get("account_key"):
        raise ResearchError("Refresh the connected Live account before approval.")
    expected = f"APPROVE {store.environment.upper()} {cfg['strategy_id']} {cfg['strategy_version']}"
    if data.get("confirmation") != expected or not data.get("acknowledge_limits"):
        raise ResearchError(
            "Type the displayed approval phrase and acknowledge the data, risk and dedicated-account limits."
        )
    if data.get("config_hash") != cfg["hash"]:
        raise ResearchError(
            "Paper settings changed. Review the new settings before approval."
        )
    if snap["issues"]:
        raise ResearchError(
            "Resolve the account issues before approval: " + " ".join(snap["issues"])
        )
    if (
        datetime.now(UTC) - datetime.fromisoformat(snap["checked_at"])
    ).total_seconds() > 300:
        raise ResearchError(
            "Refresh the paper account before approval; the saved account check is over five minutes old."
        )
    if len(data.get("rationale", "").strip()) < 10:
        raise ResearchError(
            "Record why you approve this paper experiment and what you reviewed."
        )
    body = {
        "config_hash": cfg["hash"],
        "account_key": snap["account_key"],
        "environment": store.environment,
        "strategy_id": cfg["strategy_id"],
        "strategy_version": cfg["strategy_version"],
        "policy": cfg["policy"],
        "symbols": cfg["symbols"],
        "universe": cfg["universe"],
        "supplements": cfg.get("supplements", []),
        "rationale": data["rationale"].strip(),
        "allow_automatic": bool(data.get("allow_automatic")),
        "execution_version": cfg["execution_version"],
    }
    with store.connect() as db:
        db.execute(
            f"INSERT INTO {store.environment}_approvals VALUES (?,?,?,?,?,NULL)",
            (str(uuid4()), now(), cfg["hash"], snap["account_key"], json.dumps(body)),
        )
    event(
        store,
        f"{store.environment.title()} strategy, version and policy approval recorded for this account only.",
    )
    return approval(store)


def revoke(store):
    with store.connect() as db:
        db.execute(
            f"UPDATE {store.environment}_approvals SET revoked_at=? WHERE revoked_at IS NULL",
            (now(),),
        )
    stop(store)
    event(
        store,
        "Paper strategy approval revoked. Existing broker orders must still be reconciled or canceled.",
    )


def plans(store):
    with store.connect() as db:
        rows = db.execute(
            f"SELECT * FROM {store.environment}_plans ORDER BY created_at DESC"
        ).fetchall()
    return [
        {
            **decode(r["body"]),
            **{k: r[k] for k in ("id", "created_at", "updated_at", "state", "message")},
        }
        for r in rows
    ]


def plan(store, identifier):
    p = next((p for p in plans(store) if p["id"] == identifier), None)
    if not p:
        raise ResearchError("That paper plan was not found.")
    return p


def require_runnable_plan(store, p):
    identifier = p.get("strategy", {}).get("id") or p.get("config", {}).get(
        "strategy_id"
    )
    if not identifier:
        raise ResearchError("This plan has no strategy. Prepare a fresh review.")
    # Earlier drafts may already have lost a deferred buy or a held
    # issuer. Never grandfather them through approval or continued staging.
    if p.get("recovery_of") and store.is_live:
        parent = p
        seen = set()
        while origin := parent.get("recovery_of"):
            if origin in seen:
                raise ResearchError("Invalid review ancestry. Prepare a fresh review.")
            seen.add(origin)
            parent = plan(store, origin)
            if parent["account_key"] != p["account_key"] or parent.get("deferred_buys"):
                raise ResearchError(
                    "Live recovery cannot omit deferred buys. Prepare a fresh full review."
                )
    recipe = paper_strategy(identifier, live=store.is_live)
    if identifier in ANCHOR_FILING_IDS and "input_gaps" not in p.get(
        "factor_coverage", {}
    ):
        held = {r["symbol"] for r in p.get("account", {}).get("positions", [])}
        if any(
            r["symbol"] in held
            and not r.get("reason", "").startswith("Same issuer as selected class")
            for r in p.get("excluded", [])
        ):
            raise ResearchError("Recheck held filing inputs in a fresh review.")
    if p.get("strategy", {}).get("version", recipe["version"]) != recipe["version"]:
        raise ResearchError("The strategy version changed. Prepare a fresh review.")


def set_state(store, identifier, state, message, *, expected_state=None):
    with store.connect() as db:
        current = db.execute(
            f"SELECT state,message FROM {store.environment}_plans WHERE id=?",
            (identifier,),
        ).fetchone()
        if current and current["state"] == state and current["message"] == message:
            return False
        changed = db.execute(
            f"UPDATE {store.environment}_plans SET state=?,message=?,updated_at=? WHERE id=? "
            "AND (? IS NULL OR state=?)",
            (state, message, now(), identifier, expected_state, expected_state),
        )
    if changed.rowcount:
        event(store, message)
    return bool(changed.rowcount)


def orders(store, identifier=None, *, outstanding=False):
    with store.connect() as db:
        rows = db.execute(
            f"""SELECT * FROM {store.environment}_orders
               WHERE (? IS NULL OR plan_id=?)
                 AND (NOT ? OR state NOT IN (SELECT value FROM json_each(?)))
               ORDER BY updated_at,client_id""",
            (
                identifier,
                identifier,
                outstanding,
                json.dumps(sorted(TERMINAL | {"planned"})),
            ),
        ).fetchall()
    return [
        {
            **json.loads(r["body"]),
            **{
                k: r[k]
                for k in (
                    "client_id",
                    "plan_id",
                    "symbol",
                    "side",
                    "state",
                    "updated_at",
                )
            },
        }
        for r in rows
    ]


def account_orders(store, account_key, *, outstanding=False, batches=None):
    batches = plans(store) if batches is None else batches
    identifiers = {p["id"] for p in batches if p.get("account_key") == account_key}
    return [
        o for o in orders(store, outstanding=outstanding) if o["plan_id"] in identifiers
    ]


def remaining_instructions(p, saved_orders):
    own = [o for o in saved_orders if o["plan_id"] == p["id"]]
    if any(o["state"] not in TERMINAL for o in own):
        return []
    filled = {o["client_id"] for o in own if executions.fully_filled(o)}
    return [r for r in p.get("staged_orders", ()) if r["client_order_id"] not in filled]


def weekly_recovery(store, cfg, snap, saved_plans, saved_orders, at):
    from .paper_adjustments import differences
    from .staged import is_market_batch

    if (
        not cfg
        or not snap
        or cfg["mode"] != "manual"
        or cfg["paused"]
        or not approval(store, cfg, snap)
        or snap["issues"]
        or snap["open_orders"]
    ):
        return None
    account_plans = [p for p in saved_plans if p["account_key"] == snap["account_key"]]
    if not account_plans or any(p["state"] not in FINAL for p in account_plans):
        return None
    p = account_plans[0]
    if (
        p["config_hash"] != cfg["hash"]
        or not is_market_batch(p["config"])
        or p["strategy"].get("frequency") != "weekly"
        or p["state"] not in ("blocked", "stopped", "expired")
        or account_orders(
            store, snap["account_key"], outstanding=True, batches=account_plans
        )
        or (store.is_live and p.get("deferred_buys"))
        or not remaining_instructions(p, saved_orders)
    ):
        return None
    own = [o for o in saved_orders if o["plan_id"] == p["id"]]
    try:
        cash, positions = differences(store, p, own, snap)
    except ResearchError:
        return None
    if positions or abs(cash) > ONE:
        return None
    decision = date.fromisoformat(p["decision_session"])
    reference = calendar.latest_complete(at)
    execution = calendar.next_session(reference)
    original = calendar.next_session(decision)
    if (
        execution < date.fromisoformat(p["execute_session"])
        or calendar.rebalance_period(execution, "weekly")
        != calendar.rebalance_period(original, "weekly")
        or at >= calendar.open_time(execution)
    ):
        return None
    return p, ReviewWindow(decision, reference, execution)


def month_end_used(saved_plans, saved_orders, account_key, decision):
    batch = {
        p["id"]
        for p in saved_plans
        if p.get("account_key") == account_key
        and p.get("strategy", {}).get("frequency") == "monthly"
        and p.get("decision_session") == str(decision)
    }
    return any(
        p["id"] in batch and p["state"] == "complete" for p in saved_plans
    ) or any(
        o["plan_id"] in batch and executions.has_execution(o) for o in saved_orders
    )


def pending_plans(store, saved_plans, at):
    pending = []
    for saved in saved_plans:
        if saved["state"] in FINAL:
            continue
        frequency = saved.get("strategy", {}).get("frequency")
        if (
            saved["state"] == "prepared"
            and frequency
            and at >= calendar.open_time(date.fromisoformat(saved["execute_session"]))
        ):
            period_end = "month-end" if frequency == "monthly" else "week-end"
            if set_state(
                store,
                saved["id"],
                "expired",
                f"The {period_end} review expired at the next regular open.",
                expected_state="prepared",
            ):
                continue
            saved = plan(store, saved["id"])
        if saved["state"] not in FINAL:
            pending.append(saved)
    return pending


def public_state(store):
    cfg = configuration(store)
    snap = store.preference("paper_snapshot")
    performance = store.preference("paper_performance")
    fill_status = store.preference("paper_fill_check")
    if fill_status and fill_status.get("account_key") not in (
        None,
        (snap or {}).get("account_key"),
    ):
        fill_status = None
    if fill_status:
        # Retain cash observations in the recorded audit. The portfolio shows
        # the current cash warning independently of that reconciliation.
        issues = [
            issue
            for issue in fill_status["issues"]
            if not issue.startswith((FILL_CHECK_MARGIN_PREFIX, LIVE_MARGIN_PREFIX))
        ]
        if len(issues) != len(fill_status["issues"]):
            needs_attention = issues or (TERMINAL - {"filled"}).intersection(
                fill_status["counts"]
            )
            fill_status = {
                **fill_status,
                "issues": issues,
                "status": "attention" if needs_attention else "checked",
            }
    if performance and performance.get("account_key") not in (
        None,
        (snap or {}).get("account_key"),
    ):
        performance = None
    recipe = strategy(cfg["strategy_id"]) if cfg else None
    hidden = bool(recipe and recipe["id"] in HIDDEN_STRATEGIES)
    archived_strategy = (
        "The previously selected strategy"
        if hidden
        else recipe["name"]
        if recipe and recipe["id"] in ARCHIVED_STRATEGIES
        else None
    )
    settings_issue = (
        configuration_issue(store, cfg, recipe)
        if cfg and not archived_strategy
        else None
    )
    frequency = recipe.get("frequency", "weekly") if recipe else "weekly"
    saved_plans, saved_orders = plans(store), orders(store)
    recovery = (
        weekly_recovery(store, cfg, snap, saved_plans, saved_orders, datetime.now(UTC))
        if frequency == "weekly" and not archived_strategy and not settings_issue
        else None
    )
    catch_up = month_end_catch_up(datetime.now(UTC)) if frequency == "monthly" else None
    if (
        catch_up
        and snap
        and month_end_used(
            saved_plans, saved_orders, snap["account_key"], catch_up.decision
        )
    ):
        catch_up = None
    with store.connect() as db:
        events = [
            dict(r)
            for r in db.execute(
                f"SELECT * FROM {store.environment}_events ORDER BY id DESC LIMIT 100"
            )
        ]
    from .staged import batch_status
    from .trading_reports import review_reports

    key = (snap or {}).get("account_key")
    bases = execution_basis.saved(store, key)
    actions = [
        *(performance or {}).get("actions", ()),
        *(snap or {}).get("broker_activities", ()),
    ]
    by_plan = {}
    for order in saved_orders:
        by_plan.setdefault(order["plan_id"], []).append(order)
    for batch in saved_plans:
        if batch.get("stage_before") and batch["state"] == "prepared":
            batch["deadline_passed"] = datetime.now(UTC) >= datetime.fromisoformat(
                batch["stage_before"]
            )
        if "staged_orders" in batch:
            own = by_plan.get(batch["id"], [])
            if batch["staged_orders"]:
                batch["batch_status"] = batch_status(batch, own)
            if snap and batch.get("account_key") == snap["account_key"]:
                basis = bases.get(batch["id"])
                if any(executions.has_execution(o) for o in own):
                    batch["execution_basis"] = (
                        basis
                        if execution_basis.compatible(batch, basis, actions)
                        else None
                    )
                batch.update(review_reports(batch, own))
    from .readiness import weekly_status

    cancellation = (
        {"status": "pending"}
        if store.pending_cancellation()
        else store.preference("paper_cancellation")
    )
    return {
        "readiness": weekly_status(
            datetime.now(UTC),
            cfg,
            snap,
            saved_plans,
            saved_orders,
            fill_status,
            cancellation,
            settings_issue or archived_strategy or store.preference("paper_error"),
        )
        if frequency == "weekly"
        else None,
        "config": cfg,
        "frequency": frequency,
        "weekly_recovery": {
            "plan_id": recovery[0]["id"],
            "execute_session": str(recovery[1].execution),
        }
        if recovery
        else None,
        "catch_up": {
            "decision_session": str(catch_up.decision),
            "execute_session": str(catch_up.execution),
        }
        if catch_up
        else None,
        "archived_strategy": archived_strategy,
        "settings_issue": settings_issue,
        "hidden_strategy": hidden,
        "snapshot": snap,
        "approval": approval(store),
        "plans": [
            {**p, "hidden_strategy": True}
            if p.get("strategy", {}).get("id") in HIDDEN_STRATEGIES
            else p
            for p in saved_plans
        ],
        "orders": saved_orders,
        "events": events,
        "quote_waits": store.preference("paper_quote_waits"),
        "performance": trading_history.with_balances(store, performance),
        "last_error": store.preference("paper_error"),
        **store.worker_health(),
        "automatic_status": (
            "Choose an available paper strategy in settings to prepare a new review."
            if archived_strategy or settings_issue
            else f"Manual mode. Prepare a {frequency} review when ready."
            if cfg and cfg["mode"] == "manual"
            else store.preference(
                "paper_auto_status", "Waiting for the next rebalance window."
            )
        ),
        "fill_check": fill_status,
        "cancellation": {
            "status": "pending",
            "message": "Cancellation queued. Check open orders and fills directly at Alpaca until confirmed.",
        }
        if store.pending_cancellation()
        else store.preference("paper_cancellation"),
        "uncertain_order_ids": [
            o["client_id"]
            for o in account_orders(
                store, snap["account_key"], outstanding=True, batches=saved_plans
            )
            if o["state"] in UNCERTAIN
        ]
        if snap
        else [],
        "roster_notice": store.preference("paper_roster_notice")
        if cfg and cfg.get("universe") == "sp500"
        else None,
        "membership_update": {**change, "reference": digest(change)}
        if frequency != "weekly"
        and (change := store.preference("paper_membership_update"))
        else None,
    }


def signature(snap):
    return digest(
        {
            "account": snap["account_key"],
            "cash": snap["cash"],
            "positions": sorted(
                (p["symbol"], str(decimal(p["qty"]))) for p in snap["positions"]
            ),
        }
    )


def replacement_warning(links):
    return f"Replacement unresolved ({', '.join(links)}). Check linked orders and fills at Alpaca, then refresh. Cancellation is not confirmed."


def replacement_outcome(broker, receipt, open_orders, expected_asset=None):
    """Follow broker links read-only. A linked order never grants permission to cancel it."""
    chain = []
    current = receipt
    seen = {receipt["id"]}
    while current.get("status") == "replaced" or current.get("replaced_by"):
        successor = current.get("replaced_by")
        if not successor or successor in seen or len(chain) >= 12:
            return chain, False
        seen.add(successor)
        child = next((o for o in open_orders if o.get("id") == successor), None)
        if child is None and broker is not None:
            child = broker.order_by_id(successor)
        if (
            not child
            or child.get("id") != successor
            or child.get("replaces") != current["id"]
            or child.get("side") != receipt.get("side")
            or child.get("symbol") != receipt.get("symbol")
            or (expected_asset and child.get("asset_id") not in (None, expected_asset))
            or (
                receipt.get("asset_id") and child.get("asset_id") != receipt["asset_id"]
            )
        ):
            return chain, False
        chain.append(child)
        current = child
    return chain, current.get("status") in {"filled", "canceled", "expired", "rejected"}


def forward_links(receipt, chain):
    return {
        r["id"]: r["replaced_by"]
        for r in (receipt, *chain)
        if r.get("id") and r.get("replaced_by")
    }


def replacement_observation(order, receipt, chain, terminal, open_orders):
    """Keep a verified prefix and require fresh proof of every known edge."""
    prior = order.get("broker") or {}
    saved = order.get("replacements") or []
    links = {**forward_links(prior, saved), **order.get("replacement_links", {})}
    fresh = forward_links(receipt, chain)
    # A shortened or redirected branch is not evidence of closure.
    consistent = links.items() <= fresh.items() and len(chain) >= len(saved)
    if consistent:
        links.update(fresh)
    else:
        receipt, chain = prior or receipt, saved

    # A reverse link can contradict a terminal receipt, even on first
    # observation. Persist it until both directions agree. It cannot grant
    # cancellation rights or substitute for a verified forward receipt.
    children = {}
    for child in open_orders:
        if parent := child.get("replaces"):
            children.setdefault(parent, []).append(child.get("id"))
    pending = [receipt["id"], *links.values()]
    seen = set()
    while pending:
        parent = pending.pop()
        if parent in seen:
            continue
        seen.add(parent)
        for successor in children.get(parent, ()):
            if not successor or links.setdefault(parent, successor) != successor:
                consistent = False
            else:
                pending.append(successor)
    resolved = consistent and terminal and bool(chain) and links == fresh
    return receipt, chain, links, resolved


def record_order_observation(
    store,
    order,
    receipt,
    *,
    absent_at=None,
    replacements=None,
    open_orders=(),
    execution_rows=(),
):
    body = {"request": order["request"], "broker": receipt or order.get("broker")}
    if execution_rows:
        body["executions"] = execution_rows
    elif order.get("executions") and (not receipt or order.get("broker") == receipt):
        body["executions"] = order["executions"]
    prior = order.get("broker") or {}
    if order["state"] in {"replacement_pending", "replaced"} or (
        prior.get("id") and any(r.get("replaces") == prior["id"] for r in open_orders)
    ):
        if not receipt:
            # A missing lookup cannot confirm a previously saved chain.
            if not prior.get("id"):
                return
            receipt = prior
        body["original_receipt"] = order.get("original_receipt") or prior
    if receipt is not None:
        if (
            receipt.get("client_order_id", order["client_id"]) != order["client_id"]
            or receipt.get("symbol") != order["symbol"]
            or receipt.get("side") != order["side"]
            or not receipt.get("id")
        ):
            raise ResearchError(
                "Broker order identity does not match the saved plan. Submission stopped."
            )
        if (order.get("broker") or {}).get("id") not in (None, receipt["id"]):
            raise ResearchError("Broker order ID changed. Reconcile at Alpaca.")
        state = receipt.get("status", "unknown")
        if (
            state == "replaced"
            or receipt.get("replaced_by")
            or order["state"] in {"replacement_pending", "replaced"}
            or any(r.get("replaces") == receipt["id"] for r in open_orders)
        ):
            chain, terminal = replacements or ([], False)
            (
                body["broker"],
                body["replacements"],
                body["replacement_links"],
                resolved,
            ) = replacement_observation(order, receipt, chain, terminal, open_orders)
            state = "replaced" if resolved else "replacement_pending"
    else:
        state = "unknown" if order["state"] != "submitting" else "submitting"
        if absent_at:
            body["missing_since"] = order.get("missing_since", absent_at.isoformat())
    if state == order["state"] and all(order.get(k) == v for k, v in body.items()):
        return
    with store.connect() as db:
        db.execute(
            f"""UPDATE {store.environment}_orders SET state=?,body=?,updated_at=?
               WHERE client_id=? AND state=? AND updated_at=?""",
            (
                state,
                json.dumps(body),
                now(),
                order["client_id"],
                order["state"],
                order["updated_at"],
            ),
        )


def reconcile_orders(
    store, broker, account_key, open_orders, *, observed_at=None, activities=()
):
    parents = {r["replaces"] for r in open_orders if r.get("replaces")}
    outstanding = []
    repair = set()
    fills = {}
    identities = {}
    for a in activities:
        if (
            a.get("activity_type") == "FILL"
            and a.get("order_id")
            and "qty" in a
            and "price" in a
        ):
            if a.get("id") and identities.setdefault(a["id"], a) != a:
                raise ResearchError("Conflicting broker execution records.")
            fills.setdefault(a["order_id"], []).append(a)
    # The broker snapshot covers only recent activity. A replacement chain
    # first reconciled after a long shutdown may need the archived executions.
    archived = None
    for order in account_orders(store, account_key):
        if order["state"] == "planned":
            continue
        chain = [order.get("broker") or {}, *order.get("replacements", [])]
        if order["state"] not in TERMINAL or any(r.get("id") in parents for r in chain):
            outstanding.append(order)
            continue
        # Terminal is a lifecycle state, not proof of complete execution data.
        # Revisit only incomplete receipts or orders contradicted by fresh fills.
        relevant = [a for r in chain for a in fills.get(r.get("id"), ())]
        if (
            order["state"] == "replaced"
            and not relevant
            and not order.get("executions")
            and not executions.incomplete(order)
            and sum(decimal(r.get("filled_qty") or "0") > ZERO for r in chain) > 1
        ):
            if archived is None:
                archive = store.preference("paper_equity_archive_" + account_key) or {}
                archived = {}
                for event in archive.get("activities", {}).values():
                    if event.get("activity_type") == "FILL" and event.get("order_id"):
                        archived.setdefault(event["order_id"], []).append(event)
            relevant = [a for r in chain for a in archived.get(r.get("id"), ())]
            if relevant:
                executions.totals(order, relevant)
                record_order_observation(
                    store,
                    order,
                    chain[0],
                    replacements=(chain[1:], True),
                    execution_rows=relevant,
                )
                continue
        needs_read = executions.incomplete(order)
        if relevant and not needs_read:
            try:
                executions.totals(order, relevant)
            except ResearchError:
                needs_read = True
            if order["state"] == "replaced" and relevant != order.get("executions"):
                needs_read = True
        if needs_read:
            outstanding.append(order)
            repair.add(order["client_id"])
    receipts = {b.get("client_order_id"): b for b in open_orders}
    missing = [
        o
        for o in outstanding
        if o["client_id"] not in receipts and o["client_id"] not in repair
    ]
    # Known orders leaving the open list are commonly fills or cancellations.
    # Read them together, reserving individual lookups for IDs missing from both
    # lists and IDs whose submission receipt was lost.
    known = [o for o in missing if (o.get("broker") or {}).get("id")]
    if known:
        earliest = min(
            (o.get("broker") or {}).get("submitted_at") or o["updated_at"]
            for o in known
        )
        after = datetime.fromisoformat(earliest) - timedelta(days=1)
        for receipt in broker.order_list("all", after=after.isoformat()):
            receipts.setdefault(receipt.get("client_order_id"), receipt)
    frozen = (
        {p["id"]: p.get("asset_ids", {}) for p in plans(store)} if outstanding else {}
    )
    for order in outstanding:
        receipt = receipts.get(order["client_id"])
        repairing = order["client_id"] in repair
        if repairing and (key := (order.get("broker") or {}).get("id")):
            receipt = broker.order_by_id(key)
        if receipt is None:
            receipt = broker.find_order(order["client_id"])
        if repairing and not receipt:
            raise ReconciliationPending(
                "An incomplete or disputed receipt could not be verified. Refresh broker orders."
            )
        if (
            repairing
            and order["state"] == "filled"
            and receipt.get("status") != "filled"
        ):
            raise ReconciliationPending(
                "A confirmed fill changed status. Verify the correction with the broker."
            )
        expected_asset = frozen[order["plan_id"]].get(order["symbol"])
        if (
            receipt
            and expected_asset
            and receipt.get("asset_id") not in (None, expected_asset)
        ):
            raise ResearchError(
                "Broker receipt listing identity differs from the reviewed asset."
            )
        replacements = None
        if receipt and (
            receipt.get("status") == "replaced" or receipt.get("replaced_by")
        ):
            replacements = replacement_outcome(
                broker, receipt, open_orders, expected_asset
            )
        evidence = [
            a
            for r in [receipt or {}, *(replacements[0] if replacements else [])]
            for a in fills.get(r.get("id"), ())
        ]
        if (
            evidence
            and receipt
            and receipt.get("status") in TERMINAL
            and (not replacements or replacements[1])
        ):
            candidate = {
                **order,
                "broker": receipt,
                "state": "replaced" if replacements else receipt["status"],
                "replacements": replacements[0] if replacements else [],
            }
            if not executions.incomplete(candidate):
                executions.totals(candidate, evidence)
        record_order_observation(
            store,
            order,
            receipt,
            execution_rows=evidence,
            absent_at=observed_at,
            replacements=replacements,
            open_orders=open_orders,
        )


def reconcile(store, broker, performance=False, dataset=None, *, staging=False):
    from .paper_adjustments import guard

    if getattr(broker, "environment", store.environment) != store.environment:
        raise ResearchError("Broker and workspace environments do not match.")
    snap = broker.staging_snapshot() if staging else broker.snapshot()
    if not staging:
        snap = guard(store, snap)
    if (
        decimal(snap["cash"]) < ZERO
        and (configuration(store) or {}).get("funding_policy") != "paper_margin"
    ):
        snap["issues"].append(
            "This cash-funded policy does not permit a margin debit. Resolve negative cash at the broker first."
        )
    reconcile_orders(
        store,
        broker,
        snap["account_key"],
        snap["open_orders"],
        observed_at=None if staging else datetime.now(UTC),
        activities=snap.get("broker_activities", ()),
    )
    unresolved = [
        (o.get("broker") or {}).get("replaced_by") or o["client_id"]
        for o in account_orders(store, snap["account_key"], outstanding=True)
        if o["state"] == "replacement_pending"
    ]
    if unresolved:
        snap["issues"] = [*snap["issues"], replacement_warning(unresolved)]
    # Every active snapshot must still refer to the frozen listing, even
    # after the last order has left the broker's open list.
    latest = next(
        (p for p in plans(store) if p["account_key"] == snap["account_key"]), None
    )
    if (
        latest
        and latest.get("asset_ids")
        and latest["state"] not in {"complete", "superseded"}
    ):
        ids = latest["asset_ids"]
        if any(
            r["symbol"] in ids and r.get("asset_id") != ids[r["symbol"]]
            for r in snap["positions"]
        ):
            snap["issues"].append(
                "Held listing identity differs from the reviewed asset. Resolve at Alpaca."
            )
    if not staging:
        trading_history.record_snapshot(store, snap)
        prior_snapshot = store.preference("paper_snapshot") or {}
        if prior_snapshot.get("account_key") != snap["account_key"]:
            store.set_preference("paper_performance", None)
        store.set_preference("paper_snapshot", snap)
        store.set_preference("paper_error", None)
        update_cancellation(store, snap["account_key"])
    if performance:
        from .account_performance import refresh_report

        refresh_report(store, broker, snap["account_key"], dataset=dataset)
    return snap


def ensure_account(snap, cfg):
    if snap["issues"]:
        raise ResearchError(" ".join(snap["issues"]))
    outside = [
        p["symbol"]
        for p in snap["positions"]
        if p["symbol"] not in cfg["symbols"] or p["symbol"] == "SPY"
    ]
    if outside:
        raise ResearchError(
            "Use a dedicated paper stock account. Holdings outside the approved universe must be resolved first: "
            + ", ".join(outside)
        )
    if snap["open_orders"]:
        raise ResearchError(
            "Open broker orders exist. Reconcile/cancel them before preparing a new plan."
        )


def anchor_inputs(store, dataset, decision, progress, *, capture_time=None):
    """Use the current Paper roster only for this completed session."""
    from . import annual_signal_data as annual

    labels = current_labels(dataset, decision)
    issuers = sorted({cik for _, cik in labels.values()})
    # Older reports are stale under the same original_pair rule used by Research.
    resource = "trading:" + digest(
        [annual.VERSION, dataset.digest, str(decision), issuers, capture_time]
    )
    cached = store.cached(annual.PROVIDER, resource, 86400) if capture_time else None
    if cached:
        history, observation_id = cached
        progress(77, "Reusing matching SEC filings for both trading accounts")
    else:
        history = annual.capture_annual(
            store,
            issuers,
            decision,
            lambda _: decision - timedelta(days=550),
            lambda n, text: progress(62 + n * 15 // 100, text),
        )
    raw = json.dumps(history, sort_keys=True, separators=(",", ":")).encode()
    if not cached:
        observation_id = store.observe(annual.PROVIDER, resource, raw)
    evidence = {
        "version": annual.VERSION,
        "through": str(decision),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "observation_id": observation_id,
    }
    return replace(dataset, annual_signal_history=history), labels, evidence


def prepare(store, job, progress, broker):
    cfg = configuration(store)
    if not cfg:
        raise ResearchError(
            "Choose the paper strategy, universe and risk policy first."
        )
    recipe = configured_strategy(store, cfg)
    earnings_weighted = recipe["id"] == EARNINGS_WEIGHTED_DIVERSIFICATION
    anchor = recipe["id"] in ANCHOR_FILING_IDS
    tracker = recipe["id"] == OLS_TRACKER
    insider = recipe.get("requires_insider_research", False)
    sampling = insider or recipe.get("requires_filed_shares", False)
    buffered = recipe["id"] in DRAWDOWN_BUFFER_IDS
    uses_close_weights = earnings_weighted or recipe["id"] == OPERATING_EFFICIENCY
    payload = job["payload"]
    if cfg["hash"] != payload.get("config_hash"):
        raise ResearchError("Paper settings changed after this preparation was queued.")
    recover_from = payload.get("recover_from")
    window = None if recover_from else preparation_window(recipe, payload)
    saved_plans = plans(store)
    if pending_plans(store, saved_plans, datetime.now(UTC)):
        raise ResearchError(
            "Review or stop the current paper plan before preparing another."
        )
    from .paper_adjustments import require_reconciled

    snap = reconcile(store, broker)
    saved_orders = require_reconciled(store, snap)
    ensure_account(snap, cfg)
    incumbents = {p["symbol"] for p in snap["positions"]}
    original_signature = signature(snap) if uses_close_weights else None
    previous = None
    recovery_orders = None
    if recover_from:
        recovery = weekly_recovery(
            store, cfg, snap, saved_plans, saved_orders, datetime.now(UTC)
        )
        if (
            not recovery
            or recovery[0]["id"] != recover_from
            or str(recovery[1].reference) != payload.get("reference_session")
        ):
            raise ResearchError(
                "The weekly recovery review is no longer available for this account and open. Refresh broker orders and check the next preparation window."
            )
        previous, window = recovery
        require_runnable_plan(store, previous)
        recovery_orders = {
            r["symbol"]: r["side"]
            for r in remaining_instructions(previous, saved_orders)
        }
    decision, latest = window.decision, window.reference
    catch_up = window.original_execution is not None
    if catch_up:
        if month_end_used(saved_plans, saved_orders, snap["account_key"], decision):
            raise ResearchError(
                "This account has already rebalanced for that month-end."
            )
        previous = next(
            (
                p
                for p in saved_plans
                if p.get("decision_session") == str(decision)
                and p.get("account_key") == snap["account_key"]
                and p.get("config_hash") == cfg["hash"]
                and not p.get("catch_up")
            ),
            None,
        )
    progress(10, "Paper account reconciled; updating completed-session market data")
    from .staged import is_market_batch
    from .trading_data import shared_download

    # Current signals need a bounded rolling window, not a repeated ten-year
    # research download. New-member backfills still use the full saved start.
    current_start = (
        max(date.fromisoformat(cfg["data_start"]), decision - timedelta(days=740))
        if is_market_batch(cfg)
        else date.fromisoformat(cfg["data_start"])
    )
    if (
        catch_up
        and not previous
        and len(calendar.sessions(current_start, decision)) < 253
    ):
        raise ResearchError(
            "The saved backfill start must allow 253 trading sessions through month-end for a catch-up."
        )
    original_cfg = cfg
    roster_change = None
    index = cfg.get("universe") == "sp500"
    follows_index = index and recipe.get("frequency") == "weekly"
    if index:
        from . import membership

        progress(12, "Refreshing S&P membership and checking additions/removals")
        current = (
            membership.weekly_current(store, latest, cfg.get("membership_id"))
            if follows_index
            else membership.fresh(store, "current")
        )
        eligible_names = (
            {m["symbol"] for m in current["members"]}
            | set(cfg.get("supplements", []))
            | {"SPY"}
        )
        old_exits = set(cfg.get("exit_symbols", []))
        old_eligible = set(cfg["symbols"]) - old_exits
        added, removed = (
            sorted(eligible_names - old_eligible),
            sorted(old_eligible - eligible_names),
        )
        held_symbols = {
            p["symbol"] for p in snap["positions"] if decimal(p["qty"]) > ZERO
        }
        expected_exits = (old_exits | (set(removed) & held_symbols)) - eligible_names
        expected = eligible_names | expected_exits
        if follows_index:
            # Freeze a concrete list for this review. Only roster-derived fields
            # may change under the existing mandate and no approval is created.
            expected_exits &= held_symbols
            expected = eligible_names | expected_exits
            prior = (
                store.membership("current", cfg["membership_id"])
                if cfg.get("membership_id")
                else None
            )
            sectors = {
                m["symbol"]: m["sector"] for m in (prior or {}).get("members", [])
            }
            cfg = {
                **cfg,
                "symbols": sorted(expected),
                "exit_symbols": sorted(expected_exits),
                "exit_sectors": {
                    s: cfg.get("exit_sectors", {}).get(s, sectors.get(s, "Unknown"))
                    for s in expected_exits
                },
                "membership_id": current.get("weekly_previous_id", current["id"]),
            }
            if added or removed or current.get("upcoming"):
                roster_change = {
                    "added": added,
                    "removed": removed,
                    "session": str(latest),
                    "upcoming": current.get("upcoming", []),
                    "exit_symbols": sorted(expected_exits),
                }
        elif added or removed:
            pending = {
                "config_hash": cfg["hash"],
                "membership_id": current["id"],
                "added": added,
                "removed": removed,
                "expected_symbols": sorted(expected),
                "account_fingerprint": roster_account(snap),
                "checked_at": now(),
                "backfill_dataset_id": None,
                "exit_symbols": sorted(expected_exits),
            }
            store.set_preference("paper_membership_update", pending)
            if added:
                progress(
                    15,
                    "Backfilling available history for new members; trading list stays frozen",
                )
                backfill = shared_download(
                    store,
                    {
                        "name": "New S&P members — approval pending",
                        "universe": "custom",
                        "capture_available": True,
                        "symbols": added,
                        "start": cfg["data_start"],
                        "end": str(latest),
                    },
                    lambda n, t: progress(15 + round(n * 0.7), t),
                )
                pending["backfill_dataset_id"] = backfill["id"]
                if cfg != configuration(store):
                    raise ResearchError(
                        "Paper settings changed during backfill. Captured data is retained; prepare a fresh review under the current settings."
                    )
                store.set_preference("paper_membership_update", pending)
            return {
                "completion_message": "Membership changed. New-member history was captured where available. Review additions/removals in Portfolio, update settings and obtain matching paper approval before a new plan. No orders submitted.",
                "membership_update": pending,
            }
        if not follows_index:
            store.set_preference("paper_membership_update", None)
        if catch_up and not previous:
            membership.historical_names(membership.fresh(store, "historical"), decision)
    saved = shared_download(
        store,
        {
            "name": "Trading universe",
            **(
                {"weekly_previous_id": original_cfg.get("membership_id")}
                if follows_index
                else {}
            ),
            "symbols": cfg["symbols"],
            "start": str(current_start),
            "end": str(latest),
            "capture_available": recipe.get("frequency") == "weekly",
            **(
                {
                    "universe": "sp500"
                    if catch_up and not previous
                    else "sp500_current",
                    "symbols": cfg.get("supplements", [])
                    + [
                        s
                        for s in cfg.get("exit_symbols", [])
                        if s in {h["symbol"] for h in snap["positions"]}
                    ],
                }
                if index
                else {}
            ),
        },
        lambda n, t: progress(10 + round(n * 0.5), t),
    )
    ds = store.dataset(saved["id"])
    if cfg.get("exit_sectors"):
        ds = replace(ds, sectors={**ds.sectors, **cfg["exit_sectors"]})
    if ds.kind == "synthetic" or ds.metadata.get("provider") != "alpaca":
        raise ResearchError("Paper preparation requires captured actual Alpaca prices.")
    if max(b.session for rows in ds.bars.values() for b in rows) != latest:
        raise ResearchError("Data is not current through the latest completed session.")
    prices = {
        s: rows[-1].close if rows and rows[-1].session == latest else None
        for s, rows in ds.bars.items()
    }
    if index and (catch_up or recipe.get("frequency") == "weekly"):
        audit = ds.metadata.get("membership") or {}
        captured_current = audit.get("current", audit)
        current_symbols = (
            {m["symbol"] for m in captured_current.get("members", [])}
            | set(cfg["supplements"])
            | {"SPY"}
        )
        if current_symbols != (eligible_names if follows_index else old_eligible) or (
            follows_index
            and (
                captured_current.get("id") != current["id"]
                or captured_current.get("weekly_history_id")
                != current.get("weekly_history_id")
            )
        ):
            raise ResearchError(
                "S&P membership changed during paper preparation. Prepare a new membership review before placing paper orders."
            )
    factor_audit = {}
    model = None
    sleeve_targets = None
    retention_equity = None
    weekly = recipe.get("frequency") == "weekly"
    coverage_exclusions = {}
    if weekly:
        from .research_data import blocked_inputs

        sessions = 505 if tracker else 253
        lookback = calendar.sessions(latest - timedelta(days=740), latest)[-sessions:]
        candidates = set(cfg["symbols"]) - set(cfg.get("exit_symbols", []))
        missing = (candidates | incumbents | {"SPY"}) - {
            s for s, bars in ds.bars.items() if bars
        }
        affected = missing | blocked_inputs(
            ds, candidates | incumbents | {"SPY"}, lookback[0], latest, "signals"
        )
        if required := affected & (incumbents | {"SPY"}):
            raise ResearchError(
                "Refresh or resolve unverified market data for the benchmark or held stocks before preparing: "
                + ", ".join(sorted(required))
                + "."
            )
        coverage_exclusions = {
            s: ds.metadata.get("unavailable_symbols", {}).get(s)
            or "Unverified price or corporate-action inputs during the signal window."
            for s in affected
        }
    if previous:
        targets = {t["symbol"]: decimal(t["weight"]) for t in previous["targets"]}
        signals = previous["signals"]
        excluded = list(previous["excluded"])
        factor_audit = previous.get("factor_coverage", {})
        sleeve_targets = previous.get("sleeve_targets")
        notes = (
            [
                f"Weekly recovery uses targets from {decision} and {latest} closing prices. Only unfinished instructions are considered."
            ]
            if recover_from
            else []
        )
    else:
        signal_data = ds
        if catch_up and index:
            # A freshly captured current roster cannot stand in for month-end.
            membership.historical_names(audit.get("historical"), decision)
            signal_data = replace(
                ds,
                metadata={
                    **ds.metadata,
                    "membership": {**audit, "additional_symbols": cfg["supplements"]},
                },
            )
        exit_only = set(cfg.get("exit_symbols", []))
        if recipe.get("requires_periodic_income"):
            progress(62, "Loading comparable income from the saved SEC filings")
            signal_data = replace(
                signal_data, periodic_income=load_reports(store, signal_data)
            )
        if weekly:
            # Include prices for reductions, but keep exit-only and unapproved
            # names out of the model's ranks and universe-level signals.
            excluded_names = (
                set(signal_data.metadata.get("research_exclusions", ()))
                | exit_only
                | (set(signal_data.bars) - set(cfg["symbols"]))
                | coverage_exclusions.keys()
            )
            signal_data = replace(
                signal_data,
                metadata={
                    **signal_data.metadata,
                    "research_exclusions": sorted(excluded_names),
                    "trading_roster": sorted(set(cfg["symbols"]) - exit_only - {"SPY"}),
                },
            )
        policy = policy_from(cfg["policy"])
        if anchor:
            signal_data, labels, filing_evidence = anchor_inputs(
                store,
                signal_data,
                decision,
                progress,
                capture_time=saved["capture_time"],
            )
        if tracker or sampling:
            labels = current_labels(signal_data, decision)
        if tracker or sampling or earnings_weighted or buffered:
            prior_review = next(
                (
                    p
                    for p in saved_plans
                    if p["state"] == "complete"
                    and p["decision_session"] < str(decision)
                    and p["config_hash"] == cfg["hash"]
                    and p["account_key"] == snap["account_key"]
                    and (tracker or sampling or "sleeve_targets" in p)
                ),
                None,
            )
        if sampling:
            signal_data, evidence = sampling_inputs(
                store, signal_data, decision, labels, insider, progress
            )
        model = weekly_model(signal_data, recipe)
        if model is not None:
            options = {}
            if anchor or tracker:
                options["paper_labels"] = labels
            if tracker and prior_review:
                model.restore_tracker(prior_review["factor_coverage"])
            if uses_close_weights:
                if any(not prices.get(s) for s in incumbents):
                    raise ResearchError(
                        "Current closing prices for all holdings are required to prepare this review."
                    )
                close_values = {
                    p["symbol"]: decimal(p["qty"]) * prices[p["symbol"]]
                    for p in snap["positions"]
                }
                reference_equity = (
                    decimal(snap["cash"]) + sum(close_values.values(), ZERO)
                    if earnings_weighted
                    else decimal(snap["equity"])
                )
                if reference_equity <= ZERO:
                    raise ResearchError(
                        "Positive paper equity is required to prepare this review."
                    )
                if earnings_weighted:
                    retention_equity = reference_equity
                options["current_weights"] = {
                    symbol: value / reference_equity
                    for symbol, value in close_values.items()
                }
            if buffered and prior_review:
                sleeves = prior_review["sleeve_targets"]
                model.anchors = incumbents.intersection(sleeves["anchors"])
                model.satellites = incumbents.intersection(sleeves["satellites"])
            elif earnings_weighted and prior_review:
                model.previous = prior_review["sleeve_targets"]
            if sampling:
                allocation = sampling_decision(
                    model, decision, policy, incumbents, prior_review, labels, evidence
                )
            else:
                allocation = model.decision(decision, policy, incumbents, **options)
            ranked, excluded, targets, notes, factor_audit = allocation
            gaps = factor_audit.get("input_gaps", {})
            if unresolved := sorted(incumbents.intersection(candidates, gaps)):
                reasons = ", ".join(f"{s} ({gaps[s]})" for s in unresolved)
                raise ResearchError(
                    f"Resolve unverified held stock inputs before preparing a review. {reasons}"
                )
            if tracker:
                notes.append(
                    f"Quarterly fit from {model.refit} using {model.horizon} daily returns. Weights rebalance weekly."
                )
            elif anchor:
                factor_audit["annual_filings"] = filing_evidence
                if factor_audit["complete_filings"] * 100 < factor_audit["roster"] * 95:
                    raise ResearchError(
                        "Fewer than 95% of all roster members have complete joint inputs. Check SEC and market data before preparing again."
                    )
                if buffered:
                    sleeve_targets = {
                        "anchors": sorted(model.anchors),
                        "satellites": sorted(model.satellites),
                    }
                    notes.append(
                        "Retention uses holdings from the latest completed review for this account and configuration that are still held."
                    )
                else:
                    notes.append("Both sleeves are selected afresh each week.")
                notes.append(
                    "Each issuer has one eligible share class in the ranking and a 6% target limit. Issuing shares lowers shareholder yield."
                )
            elif earnings_weighted:
                sleeve_targets = model.previous
                notes.append(
                    "The blend uses reconciled closing weights and carries forward sleeve targets from the latest completed review under these settings."
                )
            elif not sampling:
                notes.append(
                    "The weekly model uses reconciled paper holdings as incumbents."
                )
        else:
            arguments = (signal_data, cfg["strategy_id"], decision)
            if exit_only and not (catch_up and index):
                arguments += (exit_only,)
            ranked, excluded = (
                rank(*arguments, factor_audit=factor_audit)
                if cfg["strategy_id"] in {"quality", "quality_value", "value_momentum"}
                or recipe.get("requires_annual_income")
                else rank(*arguments)
            )
            targets, notes = target_weights(
                ranked,
                policy,
                weight_by_liquidity=uses_liquidity_weights(recipe, ranked),
            )
        signals = [
            {"symbol": s.symbol, "score": s.score, "components": s.components}
            for s in ranked
        ]
    if cfg["strategy_id"] in {"quality_value", "value_momentum"} and ds.metadata.get(
        "fundamentals", {}
    ).get("eps_policy"):
        notes.append(ds.metadata["fundamentals"]["share_basis"])
    snap = reconcile(store, broker, performance=True, dataset=ds)
    require_reconciled(store, snap)
    ensure_account(snap, cfg)
    if model is not None and incumbents != {p["symbol"] for p in snap["positions"]}:
        raise ResearchError(
            "Paper holdings changed during signal preparation. Prepare a fresh review."
        )
    if uses_close_weights and signature(snap) != original_signature:
        raise ResearchError(
            "Paper positions or cash changed during signal preparation. Prepare a fresh review."
        )
    if catch_up and month_end_used(
        saved_plans, orders(store), snap["account_key"], decision
    ):
        raise ResearchError("This account has already rebalanced for that month-end.")
    if previous and previous["account_key"] != snap["account_key"]:
        raise ResearchError(
            "The paper account changed. Prepare a fresh catch-up review."
        )
    if recover_from:
        recovery = weekly_recovery(
            store, cfg, snap, plans(store), orders(store), datetime.now(UTC)
        )
        if not recovery or recovery[0]["id"] != recover_from or recovery[1] != window:
            raise ResearchError(
                "The recovery plan or next opening changed during preparation. Refresh before requesting another review."
            )
    equity = decimal(snap["equity"])
    held = {p["symbol"]: decimal(p["qty"]) for p in snap["positions"]}
    if catch_up:
        from .lifecycles import closed_names
        from .research_data import blocked_inputs

        approved = (
            set(cfg["symbols"])
            - set(cfg.get("exit_symbols", []))
            - closed_names(ds, latest)
        )
        for symbol in sorted(targets.keys() - approved):
            del targets[symbol]
            excluded.append(
                {
                    "symbol": symbol,
                    "reason": "Month-end target is no longer eligible for paper buys. Its weight stays in cash.",
                }
            )
        blocked = blocked_inputs(
            ds, targets.keys() | held.keys(), decision, latest, "signals"
        )
        if blocked:
            raise ResearchError(
                "Catch-up prices or actions need verification for: "
                + ", ".join(sorted(blocked))
            )
        notes.append(
            f"Manual catch-up uses {decision} signals and {latest} reference prices. Prefer to prepare at month-end for the originally scheduled open."
        )
    preparation_exclusions = []
    if coverage_exclusions:
        if (
            recovery_orders is not None
            and recovery_orders.keys() & coverage_exclusions.keys()
        ):
            raise ResearchError(
                "Resolve market data for unfinished weekly instructions before preparing recovery: "
                + ", ".join(sorted(recovery_orders.keys() & coverage_exclusions.keys()))
                + "."
            )
        preparation_exclusions.extend(
            {
                "symbol": s,
                "reason": f"{store.environment.title()} preparation skipped this unheld stock. {reason}",
            }
            for s, reason in sorted(coverage_exclusions.items())
        )
        for symbol in coverage_exclusions:
            targets.pop(symbol, None)
    asset_ids = {}
    identities = ds.metadata.get("identity_resolution", {})
    for symbol in sorted(targets.keys() | held.keys()):
        try:
            asset = broker.asset(symbol)
            identifier = asset.get("id")
            listing = identities.get(symbol, {}).get("listing_id")
            if (
                not identifier
                or asset.get("symbol") != symbol
                or listing != identifier
                or (
                    previous and previous.get("asset_ids", {}).get(symbol) != identifier
                )
                or any(
                    r.get("asset_id") != identifier
                    for r in snap["positions"]
                    if r["symbol"] == symbol
                )
            ):
                raise ResearchError(
                    f"{symbol}: missing or changed listing identity. Check the dataset and broker before preparing."
                )
            asset_ids[symbol] = identifier
        except AssetIneligible as error:
            if not weekly or symbol in held or recovery_orders is not None:
                raise ResearchError(
                    f"{error} Verify the broker listing and resolve any held position before preparing again."
                ) from error
            del targets[symbol]
            preparation_exclusions.append(
                {
                    "symbol": symbol,
                    "reason": f"{error} Its target allocation remains in cash.",
                }
            )
    if weekly and not previous and not targets and (coverage_exclusions or ranked):
        raise ResearchError(
            "The remaining verified, tradable targets are empty. Resolve the excluded symbols before preparing a rebalance."
        )
    if uses_close_weights and not previous and not targets:
        factors = factor_audit.get("factors", {})
        if factor_audit.get("members", 0) > factor_audit.get("assessed", 0) or any(
            counts["unavailable"] for counts in factors.values()
        ):
            raise ResearchError(
                f"{recipe['name']} found no verified targets and required inputs are unavailable. Refresh market and SEC data and review coverage before preparing a rebalance."
            )
    validate_targets(targets, ds.sectors, policy_from(cfg["policy"]))
    if set(targets) - (set(cfg["symbols"]) - set(cfg.get("exit_symbols", []))):
        raise ResearchError("A target is outside the eligible trading roster.")
    if buffered and sleeve_targets:
        sleeve_targets = {
            name: [s for s in symbols if s in targets]
            for name, symbols in sleeve_targets.items()
        }
    if sampling:
        factor_audit["selected_identities"] = {
            s: label
            for s, label in factor_audit["selected_identities"].items()
            if s in targets
        }
    excluded.extend(preparation_exclusions)
    changes = []
    for symbol in sorted(set(held) | set(targets)):
        if sampling and factor_audit.get("hold"):
            continue
        if recovery_orders is not None and symbol not in recovery_orders:
            continue
        price = prices.get(symbol)
        if price is None:
            raise ResearchError(f"{symbol}: the latest closing price is unavailable.")
        weight = targets.get(symbol, ZERO)
        current = held.get(symbol, ZERO)
        if (
            uses_close_weights
            and weight > ZERO
            and abs(weight - current * price / (retention_equity or equity))
            < decimal("0.000000001")
        ):
            continue
        # A small sizing cushion protects target caps and cash against fees.
        target_qty = (equity * weight * decimal(".999") / price).quantize(
            SHARE, rounding=ROUND_DOWN
        )
        delta = target_qty - current
        if abs(delta) * price < ONE:
            continue
        side = "buy" if delta > ZERO else "sell"
        if recovery_orders is not None and recovery_orders[symbol] != side:
            continue
        changes.append(
            {
                "symbol": symbol,
                "side": side,
                "quantity": str(abs(delta)),
                "reference_price": str(price),
                "max_notional": str((abs(delta) * price).quantize(CENT)),
                "before_weight": str(current * price / equity),
                "target_weight": str(weight),
                "sector": ds.sectors.get(symbol, "Unknown"),
                "reason": "Move toward the approved target; excluded names reduce toward zero.",
            }
        )
    identifier = str(uuid4())
    body = {
        "id": identifier,
        "config_hash": cfg["hash"],
        "config": cfg,
        "engine_version": __version__,
        "account_key": snap["account_key"],
        "account_signature": signature(snap),
        "asset_ids": asset_ids,
        "account": snap,
        "dataset_id": ds.id,
        "dataset_name": ds.name,
        "input_checks": {
            "market": str(latest),
            "roster": str(decision) if follows_index else None,
            "filings": str(decision) if (anchor or sampling) and not previous else None,
            "needs_filings": bool(anchor or sampling),
            "captured": saved.get("capture_time"),
        },
        "source_digest": ds.digest,
        "strategy": recipe,
        "decision_session": str(decision),
        **(
            {"recovery_of": recover_from, "reference_session": str(latest)}
            if recover_from
            else {}
        ),
        "execute_session": str(window.execution),
        "last_execution_session": str(
            window.execution if catch_up else calendar.next_session(window.execution)
        ),
        **(
            {
                "catch_up": {
                    "original_execution_session": str(window.original_execution),
                    "reference_session": str(latest),
                    "signal_dataset_id": previous["dataset_id"] if previous else ds.id,
                }
            }
            if catch_up
            else {}
        ),
        "targets": [
            {"symbol": s, "weight": str(w), "sector": ds.sectors.get(s, "Unknown")}
            for s, w in targets.items()
        ],
        "changes": changes,
        "cash_weight": str(ONE - sum(targets.values(), ZERO)),
        **({"factor_coverage": factor_audit} if factor_audit else {}),
        **({"sleeve_targets": sleeve_targets} if sleeve_targets is not None else {}),
        "signals": signals,
        "excluded": excluded,
        **(
            {"preparation_exclusions": preparation_exclusions}
            if preparation_exclusions
            else {}
        ),
        "notes": notes
        + [
            "Regular-hours DAY limit orders only; IEX quotes are one venue, not a consolidated NBBO.",
            "Sells are processed first. Their proceeds cannot fund buys until the following exchange session.",
            "Prices, positions, cash, approval and caps are rechecked before every submission; a changed plan requires a fresh review.",
        ],
    }
    from .staged import empty_batch_state, instructions, lead_time

    state = "prepared"
    message = "Read-only review prepared. Approval does not follow from research."
    completion = f"{store.environment.title()} review prepared. Inspect targets, cash and exclusions in {store.environment.title()}. No orders submitted."
    if is_market_batch(cfg):
        body["last_execution_session"] = body["execute_session"]
        body["staged_orders"], body["deferred_buys"] = instructions(
            identifier, cfg, snap, changes, body["targets"]
        )
        body["stage_before"] = (
            calendar.open_time(date.fromisoformat(body["execute_session"]))
            - lead_time(len(body["staged_orders"]))
        ).isoformat()
        if not body["staged_orders"]:
            state, message = empty_batch_state(body["deferred_buys"])
            completion = message
        buy_budget = sum(
            (
                decimal(o["notional"])
                for o in body["staged_orders"]
                if o["side"] == "buy"
            ),
            ZERO,
        )
        sale_reference = sum(
            (decimal(c["max_notional"]) for c in changes if c["side"] == "sell"), ZERO
        )
        body["funding"] = {
            "policy": cfg.get("funding_policy", "cash_only"),
            "buy_budget": str(buy_budget),
            "reference_sale_proceeds": str(sale_reference),
            "reference_cash_after": str(
                decimal(snap["cash"]) + sale_reference - buy_budget
            ),
            "debit_if_buys_fill_first": str(
                max(ZERO, buy_budget - decimal(snap["cash"]))
            ),
        }
        body["notes"] = notes + [
            "Regular-session Market DAY orders are sent to Alpaca before the next open, with extended hours disabled. Actual fills can differ without a price cap; reference share counts and weights are estimates.",
            "Paper margin funding stages buys and sells together within broker buying power. The reference portfolio retains the approved cash reserve, but buys can fill first and sales can fail or fall short. A simulated debit or allocation drift may remain overnight; the app does not need to run during execution or automatically liquidate positions."
            if cfg.get("funding_policy") in {"paper_margin", "live_staging"}
            else "Buys use frozen dollar budgets funded from available cash, with cash/fee reserves. They do not depend on staged sells filling. Sale-dependent buys are deferred to a fresh review on a later launch.",
            "Keep Aperture open until all instructions are confirmed accepted at Alpaca. Then the Mac may be off; closing the app does not cancel accepted orders. Actual fills and positions are checked on the next launch.",
        ]
    if store.is_live:
        from .live import wording

        if body.get("deferred_buys"):
            state = "blocked"
            message = completion = (
                "Insufficient capacity for the complete Live batch. Check the deferred amounts and prepare a fresh review. No orders submitted."
            )

        body["notes"] = [wording(note) for note in body["notes"]]
        message = wording(message)
        completion = wording(completion)
    if original_cfg != configuration(store):
        raise ResearchError(
            "Paper settings changed during preparation. No plan was published."
        )
    if not recover_from and (recipe.get("frequency") or payload.get("automatic")):
        preparation_window(
            recipe,
            {
                **payload,
                "decision_session": str(decision),
                "reference_session": str(latest),
            },
        )
    stamp = now()
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        if configuration(store) != original_cfg or (
            follows_index
            and (
                roster_account(store.preference("paper_snapshot") or {})
                != roster_account(snap)
                or any(p["state"] not in FINAL for p in plans(store))
                or any(o["state"] not in TERMINAL | {"planned"} for o in orders(store))
            )
        ):
            raise ResearchError(
                "Settings, holdings or pending orders changed during preparation. Retry the review."
            )
        if follows_index:
            body["roster_change"] = roster_change
            db.executemany(
                "INSERT OR REPLACE INTO preferences VALUES (?,?)",
                [
                    (store.scoped_key("paper_config"), json.dumps(cfg)),
                    (store.scoped_key("paper_membership_update"), "null"),
                    (
                        store.scoped_key("paper_roster_notice"),
                        json.dumps(roster_change),
                    ),
                ],
            )
            if roster_change and (added or removed):
                db.execute(
                    f"INSERT INTO {store.environment}_events(created_at,message) VALUES (?,?)",
                    (
                        stamp,
                        f"S&P 500 updated automatically for {latest}. Added {', '.join(added) or 'none'}. Removed {', '.join(removed) or 'none'}.",
                    ),
                )
        db.execute(
            f"INSERT INTO {store.environment}_plans VALUES (?,?,?,?,?,?)",
            (
                identifier,
                stamp,
                stamp,
                state,
                message,
                encode(body),
            ),
        )
    progress(98, "Immutable paper review saved; no orders submitted")
    return {
        "plan_id": identifier,
        "completion_message": completion,
    }


def schedule(store, identifier):
    p = plan(store, identifier)
    require_runnable_plan(store, p)
    cfg = configuration(store)
    if cfg:
        configured_strategy(store, cfg)
    a = approval(store)
    if p["state"] != "prepared":
        raise ResearchError(
            "Only a freshly prepared plan can be approved. Reopen its current status."
        )
    if not cfg or cfg["paused"] or p["config_hash"] != cfg["hash"] or not a:
        raise ResearchError(
            "Approve the matching paper strategy/version/policy and resume it before approving a plan."
        )
    if a["account_key"] != p["account_key"]:
        raise ResearchError("The paper account changed. Prepare a new review.")
    if p.get("catch_up") and month_end_used(
        plans(store), orders(store), p["account_key"], p["decision_session"]
    ):
        raise ResearchError("This account has already rebalanced for that month-end.")
    from .staged import empty_batch_state, is_market_batch, validate_orders

    if is_market_batch(cfg):
        validate_orders(p, cfg)
    if store.is_live:
        from .live import validate_batch

        validate_batch(store, p, p["account"])
    if is_market_batch(cfg) and p.get("staged_orders") == []:
        state, message = empty_batch_state(p.get("deferred_buys"))
        set_state(store, identifier, state, message, expected_state="prepared")
        return plan(store, identifier)

    deadline = execution_deadline(cfg, date.fromisoformat(p["execute_session"]))
    if (
        is_market_batch(cfg)
        and p.get("stage_before")
        and datetime.fromisoformat(p["stage_before"]) <= datetime.now(UTC) < deadline
    ):
        message = "Too little time to stage the entire batch before the open. No orders sent. Prepare a fresh review."
        set_state(store, identifier, "expired", message, expected_state="prepared")
        raise ResearchError(message)
    if datetime.now(UTC) >= deadline:
        if frequency := p["strategy"].get("frequency"):
            period_end = "month-end" if frequency == "monthly" else "week-end"
            raise ResearchError(
                f"This {period_end} review expired at the next regular open."
            )
        raise ResearchError(
            "The staging deadline has passed. Prepare a current review for the next regular session."
            if is_market_batch(cfg)
            else "The intended execution session has closed. Prepare a new review with current data."
        )
    scheduled = set_state(
        store,
        identifier,
        "scheduled",
        "Rebalance approved. Keep Aperture open until all orders are confirmed accepted at Alpaca."
        if is_market_batch(cfg)
        else "Rebalance approved for the following regular session; worker must remain running.",
        expected_state="prepared",
    )
    if not scheduled:
        raise ResearchError("The paper review changed. Reopen its current status.")
    return plan(store, identifier)


def retry_quote(store, identifier):
    p = plan(store, identifier)
    require_runnable_plan(store, p)
    cfg = configuration(store)
    if cfg:
        paper_strategy(cfg["strategy_id"], live=store.is_live)
    if p["state"] != "blocked" or "quote" not in p["message"].lower():
        raise ResearchError(
            "Only a quote-validation stop can retry this frozen plan. Other changes need a new review."
        )
    if (
        not cfg
        or cfg["paused"]
        or cfg["hash"] != p["config_hash"]
        or not approval(store)
    ):
        raise ResearchError(
            "The matching paper approval and policy must still be active."
        )
    if datetime.now(UTC) >= calendar.close_time(
        date.fromisoformat(p["execute_session"])
    ):
        raise ResearchError(
            "The intended execution session has closed. Prepare a current review instead."
        )
    if any(o["state"] != "filled" for o in orders(store, identifier)):
        raise ResearchError(
            "Resolve the existing orders first. Uncertain/rejected orders are never retried this way."
        )
    set_state(
        store,
        identifier,
        "waiting_reconciliation",
        "Rechecking quotes for this same approved plan; confirmed fills will not be submitted again.",
    )
    return plan(store, identifier)


def stop(store):
    # Resume may restore the account permission, never an interrupted plan.
    # Commit both changes together without waiting on a broker request.
    message = "Stopped future submissions. Existing broker orders may still fill; reconcile or cancel them."
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        key = store.scoped_key("paper_config")
        row = db.execute("SELECT value FROM preferences WHERE key=?", (key,)).fetchone()
        if row and (cfg := json.loads(row[0])):
            db.execute(
                "UPDATE preferences SET value=? WHERE key=?",
                (json.dumps({**cfg, "paused": True}), key),
            )
        stamp = now()
        changed = db.execute(
            f"""UPDATE {store.environment}_plans SET state='stopped',message=?,updated_at=?
                WHERE state NOT IN (SELECT value FROM json_each(?))""",
            (message, stamp, json.dumps(sorted(FINAL))),
        )
        if changed.rowcount:
            db.execute(
                f"INSERT INTO {store.environment}_events(created_at,message) VALUES (?,?)",
                (stamp, message),
            )


def still_active(store, batch):
    """Check the durable plan at dispatch, even after a quick pause/resume."""
    with store.connect() as db:
        row = db.execute(
            f"SELECT state FROM {store.environment}_plans WHERE id=?", (batch["id"],)
        ).fetchone()
    return bool(row and row[0] == batch["state"] and row[0] not in FINAL)


def resume(store):
    cfg = configuration(store)
    if not cfg:
        raise ResearchError("Save paper settings first.")
    if store.pending_cancellation():
        raise ResearchError(
            "Wait for the pending broker cancellation check before resuming."
        )
    configured_strategy(store, cfg)
    store.set_preference("paper_config", {**cfg, "paused": False})
    return configuration(store)


@contextmanager
def order_write_lock(store):
    with store.trading_lock("order-write").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def update_cancellation(store, account_key):
    status = store.preference("paper_cancellation") or {}
    if (
        status.get("unverified_request")
        or status.get("account_key") != account_key
        or status.get("status")
        not in {
            "requested",
            "attention",
            "confirmed",
        }
    ):
        return
    active = account_orders(store, account_key, outstanding=True)
    outstanding = {o["client_id"] for o in active}
    pending = [o for o in active if o["state"] == "replacement_pending"]
    if pending:
        links = [
            str((o.get("broker") or {}).get("replaced_by") or o["client_id"])
            for o in pending
        ]
        store.set_preference(
            "paper_cancellation",
            {
                **status,
                "status": "attention",
                "client_ids": sorted(
                    set(status["client_ids"]) | {o["client_id"] for o in pending}
                ),
                "message": replacement_warning(links),
            },
        )
    elif status["status"] != "confirmed" and not outstanding.intersection(
        status["client_ids"]
    ):
        message = "The broker order check is complete. Inspect terminal outcomes and any fills below."
        if any(
            o["state"] == "replaced" and o["client_id"] in status["client_ids"]
            for o in account_orders(store, account_key)
        ):
            message += " Linked replacements are terminal. Verify all replacement fills at Alpaca before another review."
        store.set_preference(
            "paper_cancellation", {**status, "status": "confirmed", "message": message}
        )
        event(store, message)


def cancel_pending(store, broker, *, expected_account=None):
    if getattr(broker, "environment", store.environment) != store.environment or (
        store.is_live and not expected_account
    ):
        raise ResearchError("Refresh the matching account before cancellation.")
    account_key, client_ids, attempted = expected_account, set(), set()
    errors = []

    def cancel_visible(*, check_unlisted=False):
        nonlocal account_key, open_orders
        connected, open_orders = broker.cancellation_view()
        if account_key and connected != account_key:
            raise ResearchError(
                "The connected paper account changed. Reconnect the account with the affected orders."
            )
        account_key = connected
        batches = plans(store)
        listings = {p["id"]: p.get("asset_ids", {}) for p in batches}
        own = {
            o["client_id"]: o
            for o in account_orders(
                store, account_key, outstanding=True, batches=batches
            )
        }
        client_ids.update(own)
        visible = {receipt.get("client_order_id"): receipt for receipt in open_orders}
        for client_id, order in own.items():
            if client_id in attempted or order["state"] == "replacement_pending":
                continue
            try:
                receipt = visible.get(client_id)
                if receipt is None and check_unlisted:
                    receipt = broker.find_order(client_id)
                    known_id = (order.get("broker") or {}).get("id")
                    if receipt is None and known_id:
                        receipt = broker.order_by_id(known_id)
                if receipt is None:
                    continue
                asset = listings[order["plan_id"]].get(order["symbol"])
                if receipt.get("client_order_id") != client_id or (
                    asset and receipt.get("asset_id") not in (None, asset)
                ):
                    raise ResearchError(
                        "Cancellation lookup returned a different order."
                    )
                record_order_observation(store, order, receipt, open_orders=open_orders)
                if (
                    receipt.get("status") in TERMINAL
                    or receipt.get("replaced_by")
                    or any(r.get("replaces") == receipt["id"] for r in open_orders)
                ):
                    continue
                attempted.add(client_id)
                broker.cancel(receipt["id"])
            except ResearchError as error:
                errors.append(str(error))

    open_orders = []
    message = "Cancellation requested for Aperture-owned paper orders. Fills may still occur while the broker processes the requests."
    event(store, message)
    try:
        # Act on visible orders immediately. Then wait for any concurrent POST
        # and check again for orders accepted after the first list was read.
        cancel_visible()
        with order_write_lock(store):
            cancel_visible(check_unlisted=True)
        store.set_preference(
            "paper_cancellation",
            {
                "status": "requested",
                "account_key": account_key,
                "client_ids": sorted(client_ids),
                "message": message,
            },
        )
        # Refresh again after the last DELETE, preserving a fill that won the race.
        connected, open_orders = broker.cancellation_view()
        if connected != account_key:
            raise ResearchError(
                "The connected paper account changed during cancellation."
            )
        reconcile_orders(store, broker, account_key, open_orders)
        update_cancellation(store, account_key)
        if any(
            o["client_id"] not in attempted and o["state"] != "replacement_pending"
            for o in account_orders(store, account_key, outstanding=True)
        ):
            errors.append(
                "An outstanding order could not be verified for cancellation."
            )
        if errors and store.preference("paper_cancellation")["status"] != "confirmed":
            raise ResearchError(errors[0])
    except ResearchError as error:
        if account_key:
            client_ids.update(
                o["client_id"]
                for o in account_orders(store, account_key, outstanding=True)
            )
        store.set_preference(
            "paper_cancellation",
            {
                "status": "attention",
                "account_key": account_key,
                "client_ids": sorted(client_ids),
                "message": f"Cancellation needs attention. {error} Check open orders at Alpaca or try cancellation again.",
            },
        )
        raise
    return store.preference("paper_cancellation")["message"]


def close_uncertain_order(store, broker, client_id):
    """Retire a never-observed DAY instruction after broker and user review."""
    from .staged import fill_check

    with order_write_lock(store):
        prior = next(
            (o for o in orders(store, outstanding=True) if o["client_id"] == client_id),
            None,
        )
        if not prior or prior["state"] not in UNCERTAIN:
            raise ResearchError(
                "This client reference no longer needs uncertain-order review."
            )
        p = plan(store, prior["plan_id"])
        snap = fill_check(store, broker, performance=False)
        if snap["account_key"] != p["account_key"]:
            raise ResearchError(
                "Reconnect the same paper account to review this client reference."
            )
        own = orders(store, p["id"])
        order = next(o for o in own if o["client_id"] == client_id)
        if order["state"] not in UNCERTAIN:
            return order  # A broker receipt resolved the uncertainty during refresh.
        cutoff = calendar.close_time(
            date.fromisoformat(p.get("last_execution_session") or p["execute_session"])
        ) + timedelta(minutes=5)
        at = datetime.now(UTC)
        try:
            broker_at = datetime.fromisoformat(snap["clock"]["timestamp"])
        except (TypeError, ValueError, KeyError):
            raise ResearchError(
                "A valid broker clock is required to review this order."
            ) from None
        if not broker_at.tzinfo or min(at, broker_at) < cutoff:
            raise ResearchError(
                "Wait until five minutes after the planned DAY execution window closes, then refresh and review this reference."
            )
        missing_since = prior.get("missing_since")
        if (
            order.get("broker")
            or snap["open_orders"]
            or snap["issues"]
            or not missing_since
            or at - datetime.fromisoformat(missing_since) < timedelta(seconds=30)
        ):
            raise ResearchError(
                "Absence is still ambiguous. Refresh again after 30 seconds. If an order or account issue persists, verify the client reference with Alpaca."
            )
        other = [o for o in own if o["client_id"] != client_id]
        if any(o["state"] not in TERMINAL for o in other):
            raise ResearchError(
                "Resolve other broker orders in this plan before closing the uncertain reference."
            )
        actual = {
            r["symbol"]: decimal(r["qty"])
            for r in snap["positions"]
            if decimal(r["qty"])
        }
        cash = expected_cash(p, other)
        if (
            actual != expected_positions(p, other)
            or abs(decimal(snap["cash"]) - cash) > ONE
        ):
            raise ResearchError(
                "Broker cash or positions differ from confirmed fills. Verify the uncertain order with Alpaca before proceeding."
            )
        resolution = {
            "reviewed_at": at.isoformat(),
            "first_absent_at": missing_since,
            "broker_clock": broker_at.isoformat(),
            "reason": "No matching broker order after the DAY window and repeated client-ID checks. Cash and positions match confirmed fills. User reviewed the broker account.",
        }
        with store.connect() as db:
            updated = db.execute(
                f"""UPDATE {store.environment}_orders SET state='closed_unconfirmed',body=?,updated_at=?
                   WHERE client_id=? AND state=? AND updated_at=?""",
                (
                    json.dumps(
                        {
                            "request": order["request"],
                            "broker": None,
                            "resolution": resolution,
                        }
                    ),
                    now(),
                    client_id,
                    order["state"],
                    order["updated_at"],
                ),
            )
            if not updated.rowcount:
                raise ReconciliationPending(
                    "The broker order check changed. Refresh and review the latest status."
                )
        event(
            store,
            f"Closed uncertain paper client reference {client_id}. {resolution['reason']}",
        )
        set_state(
            store,
            p["id"],
            "blocked",
            "The uncertain order was closed after review. Prepare a new plan for any remaining trades.",
            expected_state=p["state"],
        )
        update_cancellation(store, snap["account_key"])
        return next(o for o in orders(store, p["id"]) if o["client_id"] == client_id)


def verify_asset(p, broker, symbol):
    asset = broker.asset(symbol)
    expected = p.get("asset_ids", {}).get(symbol)
    if not expected or asset.get("id") != expected or asset.get("symbol") != symbol:
        raise ResearchError(
            f"{symbol}: broker listing identity changed or is missing. Prepare a fresh review."
        )


def expected_positions(p, local_orders):
    executions.check_unique(local_orders)
    qty = {r["symbol"]: decimal(r["qty"]) for r in p["account"]["positions"]}
    for o in local_orders:
        filled, _ = executions.totals(o)
        qty[o["symbol"]] = qty.get(o["symbol"], ZERO) + filled * (
            ONE if o["side"] == "buy" else -ONE
        )
    return {s: q for s, q in qty.items() if q != ZERO}


def expected_cash(p, local_orders):
    executions.check_unique(local_orders)
    cash = decimal(p["account"]["cash"])
    for order in local_orders:
        _, gross = executions.totals(order)
        cash += gross * (ONE if order["side"] == "sell" else -ONE)
    return cash


def execute_plan(store, p, broker, at=None):
    at = at or datetime.now(UTC)
    require_runnable_plan(store, p)
    from .staged import execute as stage_orders
    from .staged import is_market_batch

    if is_market_batch(p.get("config", {})):
        return stage_orders(store, p, broker, at)
    cfg = configuration(store)
    a = approval(store)
    if not cfg or cfg.get("paused") or cfg["hash"] != p["config_hash"] or not a:
        raise ResearchError(
            "Paper approval/settings changed or execution is paused. Stop and prepare a new review."
        )
    if (
        paper_strategy(cfg["strategy_id"], live=store.is_live)["version"]
        != cfg["strategy_version"]
    ):
        raise ResearchError(
            "The approved strategy version changed. New paper approval is required."
        )
    if cfg["mode"] == "automatic" and not a["allow_automatic"]:
        raise ResearchError(
            "Automatic paper execution has not been explicitly approved."
        )
    snap = reconcile(store, broker)
    if snap["account_key"] != p["account_key"] or a["account_key"] != p["account_key"]:
        raise ResearchError("Paper account identity changed. Prepare a new review.")
    if snap["issues"]:
        raise ResearchError(" ".join(snap["issues"]))
    own = orders(store, p["id"])
    known = {o["client_id"] for o in own}
    if any(b.get("client_order_id") not in known for b in snap["open_orders"]):
        raise ResearchError(
            "An external open order changed the account. Cancel/reconcile it and prepare a new review."
        )
    if any(o["state"] == "unknown" or o["state"] == "submitting" for o in own):
        raise ResearchError(
            "An order submission has an uncertain outcome. Reconcile by client ID; it will never be blindly resubmitted."
        )
    if any(o["state"] in TERMINAL - {"filled"} for o in own):
        raise ResearchError(
            "A broker order was rejected, canceled, expired or replaced. Reconcile actual partial fills and prepare a fresh review; no remainder is resubmitted."
        )
    if any(o["state"] not in TERMINAL for o in own):
        if p["state"] != "waiting_fills":
            set_state(
                store,
                p["id"],
                "waiting_fills",
                "Waiting for actual broker fills; acceptance and partial fills are not completion.",
            )
        return
    expected = expected_positions(p, own)
    actual = {
        r["symbol"]: decimal(r["qty"])
        for r in snap["positions"]
        if decimal(r["qty"]) != ZERO
    }
    if expected != actual:
        raise ResearchError(
            "Positions differ from this plan and its confirmed fills. Reconcile manual trades/corporate actions and prepare a new review."
        )
    expected_cash = decimal(p["account"]["cash"])
    for o in own:
        b = o.get("broker", {})
        if decimal(b.get("filled_qty", "0")):
            if b.get("filled_avg_price") is None:
                raise ResearchError(
                    "Filled order is missing its broker average price. Reconcile before continuing."
                )
            expected_cash += (
                decimal(b["filled_qty"])
                * decimal(b["filled_avg_price"])
                * (ONE if o["side"] == "sell" else -ONE)
            )
    if abs(decimal(snap["cash"]) - expected_cash) > ONE:
        raise ResearchError(
            "Cash changed beyond the confirmed fills and $1 fee tolerance. Review transfers/dividends/fees and prepare a fresh plan."
        )
    day = at.astimezone(NY).date()
    first = date.fromisoformat(p["execute_session"])
    last = date.fromisoformat(p["last_execution_session"])
    if at >= calendar.close_time(last):
        set_state(
            store,
            p["id"],
            "expired",
            "Execution window expired. Reconcile any existing orders, then prepare a current review.",
        )
        return
    if day < first or not snap["clock"].get("is_open"):
        if p["state"] != "waiting_session":
            set_state(
                store,
                p["id"],
                "waiting_session",
                "Waiting for the following regular market session. Keep the worker running.",
            )
        return
    sells = [c for c in p["changes"] if c["side"] == "sell"]
    sell_orders = [o for o in own if o["side"] == "sell"]
    remaining = [
        c
        for c in p["changes"]
        if (c["symbol"], c["side"]) not in {(o["symbol"], o["side"]) for o in own}
    ]
    if sells and len(sell_orders) < len(sells):
        remaining = [c for c in remaining if c["side"] == "sell"]
    if not remaining:
        set_state(
            store,
            p["id"],
            "complete",
            "All planned paper orders filled and positions reconciled. Targets may drift with prices; inspect actual holdings.",
        )
        return
    if sell_orders and len(sell_orders) == len(sells):
        settle = max(
            calendar.settlement_session(
                datetime.fromisoformat(o["broker"]["filled_at"]).astimezone(NY).date()
            )
            for o in sell_orders
        )
        if day < settle:
            if p["state"] != "waiting_settlement":
                set_state(
                    store,
                    p["id"],
                    "waiting_settlement",
                    f"Sell proceeds are reserved until {settle}; no anticipated sale cash funds buys.",
                )
            return
    if day > first and not sell_orders:
        raise ResearchError(
            "The original execution session was missed. Prepare a fresh review rather than trading stale signals."
        )
    quote_waits = []
    c = None
    for candidate in remaining:
        verify_asset(p, broker, candidate["symbol"])
        try:
            price = broker.price(candidate["symbol"], candidate["side"], at)
        except ReconciliationPending as error:
            quote_waits.append(str(error))
            continue
        c = candidate
        break
    store.set_preference(
        "paper_quote_waits", {"plan_id": p["id"], "reasons": quote_waits}
    )
    if c is None:
        raise ReconciliationPending(
            "Waiting for valid quotes: " + "; ".join(quote_waits)
        )
    symbol = c["symbol"]
    side = c["side"]
    ref = decimal(c["reference_price"])
    if abs(price / ref - ONE) > decimal(cfg["max_drift"]):
        raise ResearchError(
            f"{symbol}: price moved beyond the approved {decimal(cfg['max_drift']):.1%} band. Prepare a new review."
        )
    limit = (price * (decimal("1.001") if side == "buy" else decimal(".999"))).quantize(
        CENT if price >= ONE else decimal("0.0001"), rounding=ROUND_DOWN
    )
    if limit <= ZERO:
        raise ResearchError(
            f"{symbol}: the quote is below the supported price increment."
        )
    qty = decimal(c["quantity"])
    policy = policy_from(
        {**cfg["policy"], "positions": int(cfg["policy"]["positions"])}
    )
    if side == "buy":
        held = actual.get(symbol, ZERO)
        equity = decimal(snap["equity"])
        weight = decimal(c["target_weight"])
        capacity = max(ZERO, equity * min(weight, policy.max_weight) - held * limit)
        sector = c["sector"]
        sector_value = ZERO
        sectors = {t["symbol"]: t["sector"] for t in p["targets"]}
        sectors.update({t["symbol"]: t["sector"] for t in p["changes"]})
        for r in snap["positions"]:
            if sectors.get(r["symbol"], "Unknown") == sector:
                sector_value += decimal(r["market_value"])
        capacity = min(capacity, max(ZERO, equity * policy.sector_cap - sector_value))
        reserve = equity * policy.cash_reserve
        cash = max(ZERO, decimal(snap["spendable_cash"]) - reserve - ONE)
        qty = min(
            qty, decimal(c["max_notional"]) / limit, capacity / limit, cash / limit
        ).quantize(SHARE, rounding=ROUND_DOWN)
    else:
        qty = min(qty, actual.get(symbol, ZERO))
    if qty <= ZERO or qty * limit < ONE:
        raise ResearchError(
            f"{symbol}: less than $1 remains after cash/target/sector checks. Prepare a new review; limits were not relaxed."
        )
    # Recheck immediate stop/revocation immediately before committing one side effect.
    if not broker.market_open():
        raise ReconciliationPending(
            "The regular session closed while the order was priced. No order was submitted; the worker will recheck or expire the plan."
        )
    client_id = "ap-" + digest([p["id"], symbol, side])[:40]
    payload = {
        "symbol": symbol,
        "side": side,
        "qty": str(qty),
        "type": "limit",
        "time_in_force": "day",
        "limit_price": str(limit),
        "extended_hours": False,
        "client_order_id": client_id,
    }
    with order_write_lock(store):
        current = configuration(store)
        if (
            not current
            or current["paused"]
            or current["hash"] != cfg["hash"]
            or approval(store) != a
            or not still_active(store, p)
        ):
            raise ResearchError(
                "Submission stopped because paper approval or settings changed."
            )
        with store.connect() as db:
            db.execute(
                f"INSERT INTO {store.environment}_orders VALUES (?,?,?,?,?,?,?)",
                (
                    client_id,
                    p["id"],
                    symbol,
                    side,
                    "submitting",
                    json.dumps({"request": payload, "broker": None}),
                    now(),
                ),
            )
        try:
            response, status = broker.submit(payload)
        except SubmissionNotSent as error:
            response, status = {"status": "not_sent", "reason": str(error)}, "not_sent"
        with store.connect() as db:
            db.execute(
                f"""UPDATE {store.environment}_orders SET state=?,body=?,updated_at=?
                   WHERE client_id=? AND state='submitting'""",
                (
                    "replacement_pending"
                    if (response or {}).get("status") == "replaced"
                    or (response or {}).get("replaced_by")
                    else (response or {}).get("status", "unknown"),
                    json.dumps({"request": payload, "broker": response}),
                    now(),
                    client_id,
                ),
            )
    if status in {"not_sent", "rejected"}:
        raise ResearchError(response["reason"])
    if status == "unknown":
        raise ResearchError(
            "Broker submission outcome is uncertain. Reconcile the saved client ID; no automatic retry will place a duplicate."
        )
    set_state(
        store,
        p["id"],
        "waiting_fills",
        f"{symbol} {side} submitted to PAPER. Awaiting broker fill and reconciliation.",
        expected_state=p["state"],
    )


def tick(store, at=None, broker=None):
    if store.is_live:
        raise ResearchError("Live trading requires explicit manual confirmation.")
    at = at or datetime.now(UTC)
    cfg = configuration(store)
    if not cfg:
        return
    pending = pending_plans(store, plans(store), at)
    active = next((p for p in pending if p["state"] != "prepared"), None)
    if active:
        from .paper_automation import defer_poll

        if (
            active["state"] == "broker_staged"
            and broker is None
            and defer_poll(store, active, at)
        ):
            return
        b = broker
        try:
            require_runnable_plan(store, active)
            paper_strategy(cfg["strategy_id"], live=store.is_live)
            b = b or Broker()
            execute_plan(store, active, b, at)
        except ReconciliationPending as e:
            set_state(
                store,
                active["id"],
                "waiting_reconciliation",
                str(e),
                expected_state=active["state"],
            )
        except ResearchError as e:
            store.set_preference("paper_error", str(e))
            current = plan(store, active["id"])
            if current["state"] not in FINAL:
                set_state(
                    store,
                    active["id"],
                    "blocked",
                    str(e),
                    expected_state=current["state"],
                )
        finally:
            if broker is None and b is not None:
                b.close()
        return
    if orders(store, outstanding=True):
        if (
            broker is None
            and (checked := store.preference("paper_last_order_poll"))
            and datetime.now(UTC) - datetime.fromisoformat(checked)
            < timedelta(seconds=30)
        ):
            return
        from .staged import fill_check

        store.set_preference("paper_last_order_poll", datetime.now(UTC).isoformat())
        b = broker or Broker()
        try:
            fill_check(store, b, performance=False)
        except ResearchError as e:
            store.set_preference("paper_error", str(e))
        finally:
            if broker is None:
                b.close()
        return
    recipe = strategy(cfg["strategy_id"])
    if (
        cfg["strategy_id"] in ARCHIVED_STRATEGIES
        or trading_issue(recipe, live=False)
        or cfg["mode"] != "automatic"
        or cfg["paused"]
    ):
        return
    a = approval(store)
    if not a or not a["allow_automatic"]:
        store.set_preference(
            "paper_auto_status",
            "Automatic mode needs matching explicit paper approval, including automatic execution.",
        )
        return
    latest = calendar.latest_complete(at)
    following = calendar.next_session(latest)
    frequency = recipe.get("frequency", "weekly")
    if calendar.rebalance_period(latest, frequency) == calendar.rebalance_period(
        following, frequency
    ):
        if frequency == "monthly":
            store.set_preference(
                "paper_auto_status",
                "Waiting for the final trading session of the month.",
            )
        return
    if at >= execution_deadline(cfg, following):
        store.set_preference(
            "paper_auto_status",
            "The month-end staging window was missed. Prepare a catch-up manually if one is available."
            if frequency == "monthly"
            else "The week-end staging window was missed. Waiting for the next week-end."
            if recipe.get("frequency")
            else "The weekly execution session was missed. Prepare a manual current review; no stale catch-up order will be submitted.",
        )
        return
    from .paper_automation import enqueue_due

    if pending or not enqueue_due(store, cfg, a, latest, at):
        return
    store.set_preference(
        "paper_auto_status",
        f"{frequency.capitalize()} preparation queued after {latest}. Keep Aperture running until all orders are confirmed accepted at Alpaca."
        if cfg["execution_version"] == "paper-broker-market-day-v1"
        else f"{frequency.capitalize()} preparation queued after {latest}. Worker must remain running for next-session execution.",
    )

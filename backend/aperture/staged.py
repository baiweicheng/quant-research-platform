"""Broker-held MARKET DAY orders with explicit funding and durable receipts."""

import fcntl
import json
import time
from datetime import date, datetime, timedelta

from . import calendar, executions
from .broker import TERMINAL, ReconciliationPending, SubmissionNotSent
from .domain import CENT, ONE, ZERO, ResearchError, decimal, paper_strategy
from .store import now

VERSION = "paper-broker-market-day-v1"


def market_version(environment):
    return "live-broker-market-day-v1" if environment == "live" else VERSION


def is_market_batch(cfg):
    return cfg.get("execution_version") == market_version(
        cfg.get("environment", "paper")
    )


DELIVERY_MARGIN = timedelta(seconds=10)


def lead_time(count):
    # Shared 0.36s request pacer, six calls per additional order plus a
    # full account check, network headroom and the final delivery margin.
    return DELIVERY_MARGIN + timedelta(seconds=30 + 6 * count)


def batch_status(p, saved):
    own = {o["client_id"]: o for o in saved if o["plan_id"] == p["id"]}
    counts = {"accepted": 0, "filled": 0, "unresolved": 0, "unsent": 0, "ended": 0}
    for instruction in p["staged_orders"]:
        order = own.get(instruction["client_order_id"])
        state = order["state"] if order else None
        key = (
            "unsent"
            if state in (None, "not_sent")
            else "filled"
            if order and executions.fully_filled(order)
            else "accepted"
            if state in ACCEPTED
            else "ended"
            if state in TERMINAL
            else "unresolved"
        )
        counts[key] += 1
    return counts


ACCEPTED = {
    "accepted",
    "new",
    "pending_new",
    "accepted_for_bidding",
    "partially_filled",
    "filled",
}


def instructions(identifier, cfg, snapshot, changes, targets):
    from .paper import digest

    equity = decimal(snapshot["equity"])
    reserve = equity * decimal(cfg["policy"]["cash_reserve"])
    buys = [c for c in changes if c["side"] == "buy"]
    margin = cfg.get("funding_policy") in {"paper_margin", "live_staging"}
    sale_reference = sum(
        (decimal(c["max_notional"]) for c in changes if c["side"] == "sell"), ZERO
    )
    available = max(
        ZERO,
        (
            min(
                decimal(snapshot.get("buying_power", "0")),
                decimal(snapshot["cash"])
                - decimal(snapshot.get("recent_funding_reserve", "0"))
                + sale_reference
                - reserve,
            )
            if margin
            else min(decimal(snapshot["cash"]), decimal(snapshot["spendable_cash"]))
        )
        - (ZERO if margin else reserve)
        - len(buys) * ONE,
    )
    sectors = {t["symbol"]: t["sector"] for t in targets}
    sectors.update({c["symbol"]: c["sector"] for c in changes})
    values = {p["symbol"]: decimal(p["market_value"]) for p in snapshot["positions"]}
    if margin:
        for c in changes:
            if c["side"] == "sell":
                values[c["symbol"]] = max(
                    ZERO, values.get(c["symbol"], ZERO) - decimal(c["max_notional"])
                )
    by_sector = {}
    for symbol, value in values.items():
        sector = sectors.get(symbol, "Unknown")
        by_sector[sector] = by_sector.get(sector, ZERO) + value
    wants = {}
    for c in buys:
        capacity = max(
            ZERO,
            equity
            * min(decimal(c["target_weight"]), decimal(cfg["policy"]["max_weight"]))
            - values.get(c["symbol"], ZERO),
        )
        wants[c["symbol"]] = min(decimal(c["max_notional"]), capacity)
    for sector in {c["sector"] for c in buys}:
        members = [c["symbol"] for c in buys if c["sector"] == sector]
        total = sum((wants[s] for s in members), ZERO)
        room = max(
            ZERO,
            equity * decimal(cfg["policy"]["sector_cap"]) - by_sector.get(sector, ZERO),
        )
        scale = min(ONE, room / total) if total else ZERO
        for s in members:
            wants[s] *= scale
    total = sum(wants.values(), ZERO)
    scale = min(ONE, available / total) if total else ZERO
    orders, deferred = [], []
    for c in sorted(changes, key=lambda c: (c["side"] != "sell", c["symbol"])):
        request = {
            "symbol": c["symbol"],
            "side": c["side"],
            "type": "market",
            "time_in_force": "day",
            "extended_hours": False,
            "client_order_id": ("al-" if cfg.get("environment") == "live" else "ap-")
            + digest(
                [
                    identifier,
                    c["symbol"],
                    c["side"],
                    market_version(cfg.get("environment")),
                ]
            )[:40],
        }
        if c["side"] == "sell":
            request["qty"] = c["quantity"]
        else:
            amount = (wants[c["symbol"]] * scale).quantize(CENT, rounding="ROUND_DOWN")
            if amount < ONE:
                amount = ZERO
            if decimal(c["max_notional"]) - amount >= ONE:
                deferred.append(
                    {
                        "symbol": c["symbol"],
                        "amount": str(decimal(c["max_notional"]) - amount),
                        "reason": "Exceeds available broker buying power, reference cash reserve or capacity. Review on a later launch."
                        if margin
                        else "Needs available cash or capacity; no sale proceeds or assumed sale fills fund this batch. Prepare a fresh review on a later launch.",
                    }
                )
            if amount < ONE:
                continue
            request["notional"] = str(amount)
        orders.append(request)
    return orders, deferred


def require_service(store):
    if store.is_live and not store.worker_health()["worker_ready"]:
        raise ResearchError(
            "Live cancellation worker unavailable. Restart Aperture and check orders directly at Alpaca."
        )


def validate_orders(plan, cfg, snapshot=None, sent=(), receipts=()):
    """Reconcile frozen instructions with the approved policy, targets and holdings."""
    from .domain import SHARE, allocation_limits, validate_targets
    from .paper import policy_from

    policy = policy_from(cfg["policy"])
    error = "Order batch disagrees with the approved portfolio. Prepare a fresh review."
    if allocation_limits(policy) != allocation_limits() or any(
        cfg.get(key) != plan["config"].get(key)
        for key in (
            "environment",
            "policy",
            "symbols",
            "exit_symbols",
            "funding_policy",
            "execution_version",
            "strategy_id",
            "strategy_version",
        )
    ):
        raise ResearchError(error)

    def keyed(rows):
        result = {r["symbol"]: r for r in rows}
        if len(result) != len(rows):
            raise ResearchError("Duplicate symbol in the order review.")
        return result

    targets = keyed(plan["targets"])
    weights = {s: decimal(t["weight"]) for s, t in targets.items()}
    validate_targets(weights, {s: t["sector"] for s, t in targets.items()}, policy)
    if weights.keys() - (set(cfg["symbols"]) - set(cfg.get("exit_symbols", []))):
        raise ResearchError(error)
    account = plan["account"]
    equity = decimal(account["equity"])
    positions = keyed(account["positions"])
    changes = keyed(plan["changes"])
    orders = keyed(plan["staged_orders"])
    if (
        equity <= ZERO
        or orders.keys() - changes.keys()
        or positions.keys() - set(cfg["symbols"])
        or changes.keys() - (positions.keys() | targets.keys())
    ):
        raise ResearchError(error)
    fresh = keyed(snapshot["positions"]) if snapshot else positions
    if snapshot:
        # Check the whole remaining buy side before any sales. Apply only
        # planned reductions, never assuming that unrelated holdings will exit.
        sectors = {s: t["sector"] or "Unknown" for s, t in targets.items()}
        sectors.update({s: c["sector"] or "Unknown" for s, c in changes.items()})
        # Today's positions already include completed fills. Only the
        # outstanding part of a committed instruction changes exposure again.
        observed = {o["client_id"]: o.get("broker") or {} for o in receipts}
        exposure = {}
        buying = set()
        for symbol in fresh.keys() | orders.keys():
            sector = sectors.get(symbol, "Unknown")
            value = decimal(fresh.get(symbol, {}).get("market_value", 0))
            order = orders.get(symbol)
            if order:
                cid = order["client_order_id"]
                receipt = observed.get(cid, {})
                filled = decimal(receipt.get("filled_qty") or "0")
                if order["side"] == "sell":
                    # Reference portfolio includes the planned reductions.
                    # A sent sale with no supporting receipt gets no credit.
                    remaining_qty = max(ZERO, decimal(order["qty"]) - filled)
                    held_qty = decimal(fresh.get(symbol, {}).get("qty", 0))
                    if held_qty > ZERO and (cid not in sent or receipt):
                        value *= max(ZERO, held_qty - remaining_qty) / held_qty
                else:
                    paid = filled * decimal(receipt.get("filled_avg_price") or "0")
                    if receipt.get("status") != "filled":
                        value += max(ZERO, decimal(order["notional"]) - paid)
                    if cid not in sent:
                        buying.add(sector)
            exposure[sector] = exposure.get(sector, ZERO) + value
        if any(
            exposure[k] > decimal(snapshot["equity"]) * policy.sector_cap
            for k in buying
        ):
            raise ResearchError(
                "Purchases would exceed the sector limit at current account values."
            )
    for s, c in changes.items():
        price = decimal(c["reference_price"])
        qty = decimal(c["quantity"])
        weight = weights.get(s, ZERO)
        held = decimal(positions.get(s, {}).get("qty", 0))
        if (
            price <= ZERO
            or qty <= ZERO
            or held < ZERO
            or decimal(c["target_weight"]) != weight
            or (s in targets and c["sector"] != targets[s]["sector"])
        ):
            raise ResearchError(error)
        delta = (equity * weight * decimal(".999") / price).quantize(
            SHARE, rounding="ROUND_DOWN"
        ) - held
        if (
            abs(delta) != qty
            or (qty * price).quantize(CENT) != decimal(c["max_notional"])
            or c["side"] != ("sell" if delta < ZERO else "buy")
        ):
            raise ResearchError(error)
        order = orders.get(s)
        if c["side"] == "sell" and (
            not order or qty > held or decimal(order.get("qty")) != qty
        ):
            raise ResearchError(error)
        if not order:
            continue
        if order["side"] != c["side"] or not plan["asset_ids"].get(s):
            raise ResearchError(error)
        remaining = order["client_order_id"] not in sent
        if c["side"] == "sell":
            if remaining and qty > decimal(fresh.get(s, {}).get("qty", 0)):
                raise ResearchError(
                    "Sale exceeds current holdings. Reconcile before staging."
                )
        else:
            amount = decimal(order.get("notional"))
            if (
                amount < ONE
                or amount > decimal(c["max_notional"])
                or amount > equity * weight
            ):
                raise ResearchError(error)
            if remaining and snapshot:
                current = decimal(fresh.get(s, {}).get("market_value", 0))
                if amount + current > decimal(snapshot["equity"]) * weight:
                    raise ResearchError(
                        "Purchase would exceed the target at current account values. Prepare a fresh review."
                    )
    # Rebuild the exact sequence, funding haircuts, client IDs and order shapes.
    expected, deferred = instructions(
        plan["id"], cfg, account, plan["changes"], plan["targets"]
    )
    if expected != plan["staged_orders"] or deferred != plan.get("deferred_buys", []):
        raise ResearchError(error)


def empty_batch_state(deferred):
    if deferred:
        return (
            "blocked",
            "No orders to stage under the approved funding and allocation limits. Review the deferred buys.",
        )
    return "complete", "No trades needed. No orders were sent to Alpaca."


def fill_check(store, broker, *, performance=True, recover_interrupted=False):
    from .paper import account_orders, plans, reconcile

    snapshot = reconcile(store, broker, performance=performance)
    batches = plans(store)
    saved = account_orders(store, snapshot["account_key"], batches=batches)
    if recover_interrupted and store.is_live:
        # Caller holds the Live session lock. No active submitter can still
        # own a scheduled/staging plan. Never continue an interrupted POST.
        from .paper import UTC, pending_plans, set_state
        from .paper import datetime as wall_clock

        pending_plans(store, batches, wall_clock.now(UTC))
        for p in batches:
            if (
                p["account_key"] == snapshot["account_key"]
                and is_market_batch(p["config"])
                and p["state"] in {"scheduled", "staging", "waiting_reconciliation"}
            ):
                counts = batch_status(p, saved)
                if counts["accepted"] and not (
                    counts["unsent"] or counts["unresolved"] or counts["ended"]
                ):
                    set_state(
                        store,
                        p["id"],
                        "broker_staged",
                        "All instructions reconciled at the broker. Check outstanding fills.",
                        expected_state=p["state"],
                    )
                if counts["unsent"] or counts["unresolved"]:
                    set_state(
                        store,
                        p["id"],
                        "blocked",
                        "Staging interrupted. Reconcile all orders and review remaining trades separately. No automatic retry.",
                        expected_state=p["state"],
                    )
        batches = plans(store)
    update_fill_check(store, snapshot, saved, batches)
    return snapshot


def update_fill_check(store, snapshot, saved, batches):
    from .paper import (
        FILL_CHECK_MARGIN_PREFIX,
        LIVE_MARGIN_PREFIX,
        UNCERTAIN,
        set_state,
    )
    from .paper_adjustments import fill_issue, last_filled_batch, proposed_review

    latest_batch = next(
        (p["id"] for p in batches if any(o["plan_id"] == p["id"] for o in saved)), None
    )
    latest_orders = [o for o in saved if o["plan_id"] == latest_batch]
    issues = list(snapshot["issues"])
    if decimal(snapshot["cash"]) < ZERO:
        issues.append(
            f"{LIVE_MARGIN_PREFIX if store.is_live else FILL_CHECK_MARGIN_PREFIX}{abs(decimal(snapshot['cash'])):,.2f} USD remains. Review broker cash and any unfinished sells. No automatic liquidation or cash transfer is performed."
        )
    counts = {}
    for o in latest_orders:
        outcome = "filled" if executions.fully_filled(o) else o["state"]
        counts[outcome] = counts.get(outcome, 0) + 1
    baseline = last_filled_batch(batches, saved)
    for p in batches:
        if not is_market_batch(p.get("config", {})):
            continue
        own = [o for o in saved if o["plan_id"] == p["id"]]
        if p["state"] in ("complete", "prepared") or not own:
            continue
        ended = any(
            o["state"] in TERMINAL and not executions.fully_filled(o) for o in own
        )
        if ended and p["state"] not in ("stopped", "expired", "superseded"):
            set_state(
                store,
                p["id"],
                "blocked",
                "A staged instruction ended without a full fill. Actual fills are retained. Reconcile before preparing a fresh review.",
                expected_state=p["state"],
            )
        # Compare only the latest executed batch against current holdings.
        # Earlier reconciled partial fills are already in the next starting account.
        if p is not baseline or any(o["state"] not in TERMINAL for o in own):
            continue
        complete = not ended and len(own) == len(p.get("staged_orders", []))
        if issue := fill_issue(store, p, own, snapshot):
            issues.append(issue)
            if complete and p["state"] not in (
                "blocked",
                "stopped",
                "expired",
                "superseded",
            ):
                set_state(
                    store,
                    p["id"],
                    "waiting_reconciliation",
                    issue,
                    expected_state=p["state"],
                )
            continue
        if complete:
            set_state(
                store,
                p["id"],
                "complete",
                "All staged orders filled and broker records reconciled. Actual prices and weights may differ from references."
                + (
                    (
                        " A Live margin debit was present at reconciliation."
                        if store.is_live
                        else " A simulated margin debit was present at reconciliation."
                    )
                    if decimal(snapshot["cash"]) < ZERO
                    else ""
                )
                + (
                    " Deferred amounts need a fresh review."
                    if p.get("deferred_buys")
                    else ""
                ),
                expected_state=p["state"],
            )
    if any(o["state"] in UNCERTAIN for o in saved):
        issues.append(
            "A submission is still uncertain. Refresh and review its client reference in the paper order lifecycle."
        )
    result = {
        "account_key": snapshot["account_key"],
        "checked_at": now(),
        "counts": counts,
        "issues": issues,
        "status": "attention"
        if issues or (TERMINAL - {"filled"}).intersection(counts)
        else "checked",
    }
    if review := proposed_review(store, snapshot, saved, batches):
        result["adjustment_review"] = review
    store.set_preference("paper_fill_check", result)


def execute(store, p, broker, at):
    # API approval and an automatic worker can overlap. Serialize the complete
    # read/check/one-attempt write across processes, then reload current state.
    from .paper import FINAL, plan, set_state

    with store.trading_lock("orders").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        p = plan(store, p["id"])
        if p["state"] in FINAL or p["state"] == "prepared":
            return
        try:
            _execute(store, p, broker, at)
        except ReconciliationPending as error:
            current = plan(store, p["id"])
            if current["state"] not in FINAL:
                set_state(
                    store,
                    p["id"],
                    "waiting_reconciliation",
                    str(error),
                    expected_state=current["state"],
                )


def approve_and_stage(store, identifier, broker=None):
    """Stage the approved batch or report that broker reconciliation is pending."""
    from .paper import UTC, Broker, datetime, plan, schedule, set_state

    require_service(store)
    p = schedule(store, identifier)
    if not is_market_batch(p["config"]) or p["state"] in (
        "complete",
        "blocked",
    ):
        return p
    owned = broker is None
    try:
        if store.is_live and broker is None:
            raise ResearchError("Live execution needs a separately verified broker.")
        broker = broker or Broker()
        for _ in range(len(p["staged_orders"]) + 2):
            execute(store, p, broker, datetime.now(UTC))
            p = plan(store, identifier)
            if store.is_live and p["state"] == "waiting_reconciliation":
                raise ResearchError(
                    "Live acceptance is uncertain. Refresh and reconcile all outstanding orders before a fresh review. No automatic retry."
                )
            if p["state"] in ("broker_staged", "complete", "waiting_reconciliation"):
                return p
            if p["state"] in ("blocked", "expired", "stopped"):
                raise ResearchError(p["message"])
        raise ResearchError(
            "Staging is incomplete. Reconcile the saved client references before continuing."
        )
    except ResearchError as error:
        current = plan(store, identifier)
        if current["state"] not in ("blocked", "expired", "stopped"):
            set_state(
                store,
                identifier,
                "blocked",
                str(error),
                expected_state=current["state"],
            )
        raise
    except Exception:  # noqa: BLE001 - any failure after scheduling must block further orders
        message = "Broker acceptance could not be confirmed. Reconcile saved client references; no assumed remainder or duplicate will be sent."
        set_state(store, identifier, "blocked", message)
        raise ResearchError(message) from None
    finally:
        if owned and broker is not None:
            broker.close()


def _execute(store, p, broker, at):
    from .paper import (
        approval,
        configuration,
        expected_cash,
        expected_positions,
        order_write_lock,
        orders,
        reconcile,
        require_runnable_plan,
        set_state,
        still_active,
        verify_asset,
    )

    require_runnable_plan(store, p)
    intended = p["staged_orders"]
    if not intended:
        state, message = empty_batch_state(p.get("deferred_buys"))
        set_state(store, p["id"], state, message, expected_state=p["state"])
        return
    count = len(orders(store, p["id"]))
    deadline = calendar.open_time(date.fromisoformat(p["execute_session"]))
    from .paper import UTC
    from .paper import datetime as wall_clock

    time_required = lead_time(len(intended)) if not count else DELIVERY_MARGIN
    expired = (
        "The staging deadline has passed. Existing accepted orders remain at Alpaca. "
        "Reconcile and prepare a fresh review for remaining instructions."
    )
    if not count:
        expired = "Too little time to stage the entire batch before the open. No orders sent. Prepare a fresh review."
    if (
        count < len(intended)
        and max(at, wall_clock.now(UTC)) + time_required >= deadline
    ):
        set_state(store, p["id"], "expired", expired, expected_state=p["state"])
        return
    snap = (
        reconcile(store, broker, staging=True)
        if 0 < count < len(intended)
        else fill_check(store, broker, performance=False)
    )
    if not count:
        from .paper_adjustments import require_reconciled

        require_reconciled(store, snap)
    cfg = configuration(store)
    allowed = approval(store, cfg, snap)
    if not cfg or cfg["hash"] != p["config_hash"] or cfg["paused"] or not allowed:
        raise ResearchError(
            "Matching paper approval is absent or paused. Already accepted broker orders remain active until filled or canceled."
        )
    if (
        paper_strategy(cfg["strategy_id"], live=store.is_live)["version"]
        != cfg["strategy_version"]
    ):
        raise ResearchError(
            "The strategy version changed. Obtain fresh paper approval before staging."
        )
    if cfg["mode"] == "automatic" and not allowed["allow_automatic"]:
        raise ResearchError("Automatic paper submission is not approved.")
    if (
        snap["account_key"] != p["account_key"]
        or allowed["account_key"] != p["account_key"]
        or snap["issues"]
    ):
        raise ResearchError(
            "Resolve paper account identity/issues before staging orders."
        )
    own = orders(store, p["id"])
    known = {o["client_id"] for o in own}
    validate_orders(p, cfg, snap, known, own)
    if store.is_live and not count:
        from .live import validate_batch

        validate_batch(store, p, snap)
        # A renamed buy must not strand the sell side. Recheck each asset
        # again at its turn in case it changes while the batch is in flight.
        for instruction in intended[1:]:
            verify_asset(p, broker, instruction["symbol"])
    if any(o.get("client_order_id") not in known for o in snap["open_orders"]):
        raise ResearchError(
            "An external open order changed the account. Reconcile before staging."
        )
    if any(o["state"] in {"unknown", "submitting", "replacement_pending"} for o in own):
        raise ResearchError(
            "A submission outcome is uncertain. Reconcile by client ID; no blind retry or duplicate order is allowed."
        )
    if any(o["state"] in TERMINAL - {"filled"} for o in own):
        raise ResearchError(
            "A broker order failed or expired. Actual partial fills remain; prepare a fresh review after reconciliation."
        )
    if any(o["state"] not in ACCEPTED for o in own):
        raise ReconciliationPending(
            "A prior order no longer has confirmed acceptance. Check cancellation or replacement status before continuing."
        )
    actual = {
        r["symbol"]: decimal(r["qty"])
        for r in snap["positions"]
        if decimal(r["qty"]) != ZERO
    }
    if actual != expected_positions(p, own):
        raise ReconciliationPending(
            "Positions differ from confirmed fills; waiting for a consistent broker snapshot before any further submission."
        )
    if abs(decimal(snap["cash"]) - expected_cash(p, own)) > ONE:
        raise ResearchError(
            "Account cash changed beyond confirmed fills. Reconcile and prepare a fresh review."
        )
    remaining = [r for r in intended if r["client_order_id"] not in known]
    if not remaining:
        if all(o["state"] == "filled" for o in own):
            # fill_check alone marks completion after cash/position comparison.
            return
        elif all(o["state"] in ACCEPTED for o in own):
            set_state(
                store,
                p["id"],
                "broker_staged",
                f"All {len(own)} orders accepted by Alpaca for {p['execute_session']}. You may close Aperture; accepted orders remain active. Fills will be checked next launch."
                + (
                    " Any deferred amounts were not submitted."
                    if p.get("deferred_buys")
                    else ""
                ),
                expected_state=p["state"],
            )
        else:
            raise ReconciliationPending(
                "Waiting for explicit broker acceptance before reporting the batch staged."
            )
        return
    if max(at, wall_clock.now(UTC)) + time_required >= deadline:
        set_state(
            store,
            p["id"],
            "expired",
            expired,
            expected_state=p["state"],
        )
        return
    request = remaining[0]
    verify_asset(p, broker, request["symbol"])
    for position in snap["positions"]:
        if not position.get("asset_id") or position["asset_id"] != p.get(
            "asset_ids", {}
        ).get(position["symbol"]):
            raise ResearchError(
                "Held listing identity changed. Refresh and prepare again."
            )
    if request["side"] == "buy":
        # Freeze spending independently of sells. Reserve every unfilled order.
        paid = {
            o["client_id"]: decimal((o.get("broker") or {}).get("filled_qty", "0"))
            * decimal((o.get("broker") or {}).get("filled_avg_price") or "0")
            for o in own
            if o["side"] == "buy"
        }

        def outstanding(r):
            return max(
                ZERO,
                decimal(r.get("notional", "0")) - paid.get(r["client_order_id"], ZERO),
            )

        reserved = sum(
            (
                outstanding(r)
                for r in intended
                if r["side"] == "buy"
                and r["client_order_id"] != request["client_order_id"]
            ),
            ZERO,
        )
        broker_reserved = sum(
            (
                outstanding(r)
                for r in intended
                if any(
                    o["client_id"] == r["client_order_id"]
                    and o["state"] not in TERMINAL
                    for o in own
                )
            ),
            ZERO,
        )
        floor = decimal(p["account"]["equity"]) * decimal(cfg["policy"]["cash_reserve"])
        margin = cfg.get("funding_policy") in {"paper_margin", "live_staging"}
        available = (
            min(
                decimal(p["account"].get("buying_power", "0"))
                - sum(paid.values(), ZERO)
                if margin
                else decimal(p["account"]["spendable_cash"]) - sum(paid.values(), ZERO),
                decimal(snap.get("buying_power", "0")) + broker_reserved
                if margin
                else min(
                    decimal(snap["spendable_cash"]) + broker_reserved,
                    decimal(snap["cash"]),
                ),
            )
            - (ZERO if margin else floor)
            - reserved
            - len([r for r in intended if r["side"] == "buy"])
        )
        if decimal(request["notional"]) > available:
            raise ResearchError(
                "Broker buying power no longer covers the frozen batch and reserves. Reconcile before a fresh review."
                if margin
                else "Available cash no longer covers the frozen batch and reserves; no borrowing or anticipated sells fund these buys."
            )

    def check_permission():
        try:
            require_service(store)
        except ResearchError as error:
            raise SubmissionNotSent(str(error)) from error
        if (
            configuration(store) != cfg
            or approval(store, cfg, snap) != allowed
            or not still_active(store, p)
        ):
            raise SubmissionNotSent(
                "Paper settings, approval or plan changed before submission."
            )

    def save_receipt(state, response):
        with store.connect() as db:
            db.execute(
                f"""UPDATE {store.environment}_orders SET state=?,body=?,updated_at=?
                   WHERE client_id=? AND state='submitting'""",
                (
                    state,
                    json.dumps({"request": request, "broker": response}),
                    now(),
                    request["client_order_id"],
                ),
            )

    with order_write_lock(store):
        check_permission()
        # Request is frozen into the plan. Persist before exactly one network attempt.
        with store.connect() as db:
            db.execute(
                f"INSERT INTO {store.environment}_orders VALUES (?,?,?,?,?,?,?)",
                (
                    request["client_order_id"],
                    p["id"],
                    request["symbol"],
                    request["side"],
                    "submitting",
                    json.dumps({"request": request, "broker": None}),
                    now(),
                ),
            )
        try:
            clock_start = time.monotonic()
            try:
                clock = broker.clock()
                stamp = datetime.fromisoformat(clock["timestamp"])
                opening = datetime.fromisoformat(clock["next_open"])
                if (
                    stamp.tzinfo is None
                    or opening.tzinfo is None
                    or type(clock["is_open"]) is not bool
                ):
                    raise ValueError
            except ReconciliationPending as error:
                raise SubmissionNotSent(str(error)) from error
            except (ResearchError, KeyError, ValueError, TypeError) as error:
                raise SubmissionNotSent(
                    "The broker session clock could not be verified. This order was not sent."
                ) from error

            def before_send():
                check_permission()
                broker_now = stamp + timedelta(seconds=time.monotonic() - clock_start)
                if max(wall_clock.now(UTC), broker_now) + time_required >= deadline:
                    raise SubmissionNotSent(expired)
                if clock["is_open"] or opening != deadline or stamp >= opening:
                    raise SubmissionNotSent(
                        "Alpaca does not confirm the intended upcoming regular open. This order was not sent."
                    )

            response, status = broker.submit(request, before_send=before_send)
        except SubmissionNotSent as error:
            if not isinstance(error.__cause__, ReconciliationPending):
                save_receipt("not_sent", {"reason": str(error)})
                if str(error) == expired:
                    set_state(
                        store, p["id"], "expired", expired, expected_state=p["state"]
                    )
                    return
                raise
            # The adapter raised before the POST. Release only this unsent intent.
            with store.connect() as db:
                db.execute(
                    f"DELETE FROM {store.environment}_orders WHERE client_id=? AND state='submitting'",
                    (request["client_order_id"],),
                )
            raise error.__cause__
        # HTTP rejections are adapter outcomes, not order receipts. They
        # carry no broker ID and cannot satisfy a receipt identity check.
        if status == "rejected":
            save_receipt("rejected", response)
            raise ResearchError(response["reason"])
        if response and (
            response.get("asset_id") not in (None, p["asset_ids"][request["symbol"]])
            or response.get("symbol") != request["symbol"]
            or response.get("client_order_id") != request["client_order_id"]
            or response.get("side") != request["side"]
        ):
            save_receipt("unknown", None)
            raise ResearchError(
                "Order identity mismatch. Reconcile directly with the broker."
            )
        state = (response or {}).get("status", "unknown")
        save_receipt(
            "replacement_pending"
            if state == "replaced" or (response or {}).get("replaced_by")
            else state,
            response,
        )
    if status == "unknown":
        raise ResearchError(
            "Submission outcome is uncertain. Reconcile the saved client ID before doing anything else; no duplicate retry will be sent."
        )
    if (response or {}).get("status") not in ACCEPTED:
        raise ResearchError(
            "Broker did not confirm acceptance. Inspect any already accepted orders at Alpaca; no automatic resubmission."
        )
    set_state(
        store,
        p["id"],
        "staging",
        f"Broker accepted {len(own) + 1} of {len(intended)} instructions. Keep Aperture open until all orders are confirmed staged.",
        expected_state=p["state"],
    )

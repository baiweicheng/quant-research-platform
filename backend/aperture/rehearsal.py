"""Read-only checks for a prepared Live review. No order or plan transitions."""

from datetime import date, datetime

from . import calendar, live, paper, staged
from .domain import ONE, ZERO, ResearchError, decimal
from .paper_adjustments import guard, require_reconciled


def rehearse(store, identifier):
    if not store.is_live:
        raise ResearchError("Choose a Live review.")
    with live.exclusive(store):
        plan = paper.plan(store, identifier)
        paper.require_runnable_plan(store, plan)
        if (
            plan["state"] != "prepared"
            or not plan.get("staged_orders")
            or paper.orders(store, identifier)
            or plan["account_key"]
            != (store.preference("live_connection") or {}).get("account_key")
        ):
            raise ResearchError(
                "Select an unsubmitted, prepared review for the connected Live account."
            )
        broker = live.broker_for(store)
        try:
            return _inspect(store, plan, broker)
        finally:
            broker.close()


def _inspect(store, plan, broker):
    snapshot = guard(store, broker.snapshot())
    key = snapshot["account_key"]
    if key != plan["account_key"]:
        raise ResearchError("Account changed. Refresh and prepare again.")
    checks = []
    instructions = plan["staged_orders"]

    def check(label, action):
        try:
            detail = action()
        except ResearchError as error:
            checks.append(
                {"label": label, "passed": False, "detail": live.wording(str(error))}
            )
        else:
            checks.append({"label": label, "passed": True, "detail": detail})

    def account():
        if snapshot["issues"]:
            raise ResearchError(" ".join(snapshot["issues"]))
        if decimal(snapshot["cash"]) < ZERO:
            raise ResearchError("Resolve the cash debit and refresh the account.")
        if snapshot["open_orders"] or paper.account_orders(
            store, key, outstanding=True
        ):
            raise ResearchError("Refresh and reconcile outstanding orders first.")
        require_reconciled(store, snapshot)
        actual = {r["symbol"]: decimal(r["qty"]) for r in snapshot["positions"]}
        if (
            actual != paper.expected_positions(plan, [])
            or abs(decimal(snapshot["cash"]) - paper.expected_cash(plan, [])) > ONE
        ):
            raise ResearchError(
                "Cash or holdings changed. Reconcile and prepare again."
            )
        for row in snapshot["positions"]:
            if not row.get("asset_id") or row["asset_id"] != plan["asset_ids"].get(
                row["symbol"]
            ):
                raise ResearchError("Held listing changed. Refresh and prepare again.")
        return "Cash and holdings match within staging tolerances. No open orders."

    def assets():
        for order in instructions:
            paper.verify_asset(plan, broker, order["symbol"])
        return f"Verified all {len(instructions)} order listings."

    def orders():
        cfg = paper.configuration(store)
        if not cfg or cfg["hash"] != plan["config_hash"]:
            raise ResearchError("Settings changed. Prepare a new review.")
        staged.validate_orders(plan, cfg, snapshot)
        return "Instructions match targets and portfolio limits."

    def funding():
        live.validate_batch(store, plan, plan["account"])
        live.validate_batch(store, plan, snapshot)
        return "Buys fit buying power and projected cash after the reserve."

    def timing():
        opening = calendar.open_time(date.fromisoformat(plan["execute_session"]))
        try:
            clock = broker.clock()
            stamp = datetime.fromisoformat(clock["timestamp"])
            upcoming = datetime.fromisoformat(clock["next_open"])
            if (
                stamp.tzinfo is None
                or upcoming != opening
                or clock["is_open"] is not False
            ):
                raise ValueError
        except (ValueError, TypeError, KeyError):
            raise ResearchError(
                "Broker clock does not confirm the intended next open. Refresh the review."
            ) from None
        if (
            max(stamp, paper.datetime.now(paper.UTC))
            + staged.lead_time(len(instructions))
            >= opening
        ):
            raise ResearchError(
                "Too little time before the open. Check the next review window."
            )
        return "The batch is within the staging window."

    def permission():
        cfg = paper.configuration(store)
        if not cfg or cfg["hash"] != plan["config_hash"] or cfg["paused"]:
            raise ResearchError(
                "Settings changed or Live is paused. Review Live settings."
            )
        if not paper.approval(store, cfg, snapshot):
            raise ResearchError(
                "No matching strategy approval. You can rehearse without granting it."
            )
        return (
            "Matching strategy approval on file. Batch confirmation remains separate."
        )

    check("Account", account)
    check("Order limits", orders)
    check("Funding", funding)
    check("Listing eligibility", assets)
    check("Market timing", timing)
    check(
        "Cancellation worker",
        lambda: staged.require_service(store) or "Worker responding.",
    )
    check("Strategy approval", permission)
    if (
        paper.plan(store, plan["id"])["state"] != "prepared"
        or store.pending_cancellation()
    ):
        raise ResearchError(
            "Review status changed or cancellation pending. Refresh before checking again."
        )
    return {
        "checked_at": paper.datetime.now(paper.UTC).isoformat(),
        "checks": checks,
        "buying_power": snapshot["buying_power"],
    }

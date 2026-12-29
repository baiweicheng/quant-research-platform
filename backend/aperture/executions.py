"""One economic fill per intent. Never add overlapping replacement totals."""

from .domain import CENT, ZERO, ResearchError, decimal


def receipts(order):
    root = order.get("broker") or {}
    if order["state"] != "replaced":
        return [root]
    from .paper import replacement_outcome

    chain = order.get("replacements") or []
    if (
        not chain
        or not root.get("id")
        or replacement_outcome(None, root, chain) != (chain, True)
    ):
        raise ResearchError(
            "Replacement evidence is incomplete. Refresh broker orders."
        )
    return [root, *chain]


def has_execution(order):
    # Include incomplete fills so the latest baseline cannot silently skip them.
    try:
        return order["state"] == "filled" or any(
            r.get("status") == "filled" or decimal(r.get("filled_qty") or "0") != ZERO
            for r in [order.get("broker") or {}, *order.get("replacements", ())]
        )
    except ResearchError:
        return True  # An unreadable quantity cannot establish a no-fill outcome.


def incomplete(order):
    try:
        for i, r in enumerate(receipts(order)):
            qty = decimal(r.get("filled_qty") or "0")
            if (
                qty < ZERO
                or (
                    not qty
                    and (
                        r.get("status") == "filled"
                        or (not i and order["state"] == "filled")
                    )
                )
                or (qty and decimal(r.get("filled_avg_price") or "0") <= ZERO)
            ):
                return True
    except ResearchError:
        return True
    return False


def totals(order, activities=None):
    """Return quantity and gross. A single receipt suffices without overlapping fills."""
    chain = receipts(order)
    if incomplete(order):
        raise ResearchError(
            "A filled order lacks a positive confirmed quantity/price. Refresh broker details."
        )
    if activities is None:
        activities = order.get("executions", ())
    ids = {r["id"] for r in chain if r.get("id")}
    by_id = {}
    for a in activities:
        if a.get("activity_type") != "FILL" or a.get("order_id") not in ids:
            continue
        if (
            not a.get("id")
            or a.get("symbol") != order["symbol"]
            or a.get("side") != order["side"]
            or by_id.setdefault(a["id"], a) != a
        ):
            raise ResearchError("Conflicting execution identity. Refresh the account.")
    quantity = gross = ZERO
    positive = 0
    for r in chain:
        qty = decimal(r.get("filled_qty") or "0")
        value = qty * decimal(r.get("filled_avg_price") or "0")
        if qty:
            positive += 1
        if by_id:
            units = proceeds = ZERO
            for a in by_id.values():
                if a["order_id"] != r.get("id"):
                    continue
                n, price = decimal(a.get("qty")), decimal(a.get("price"))
                if min(n, price) <= ZERO:
                    raise ResearchError("Missing execution price or quantity.")
                units += n
                proceeds += n * price
            if r.get("status") == "filled" and not units:
                raise ResearchError("Missing successor execution evidence.")
            # A successor can repeat earlier fills as a cumulative quantity.
            # Accept only a match to the individual or cumulative executions.
            if not any(
                qty == n and abs(value - cash) <= CENT
                for n, cash in [(units, proceeds), (units + quantity, proceeds + gross)]
            ):
                raise ResearchError(
                    "Broker fills disagree with the saved receipts. Refresh the account."
                )
            qty, value = units, proceeds
        quantity += qty
        gross += value
    if positive > 1 and not by_id:
        raise ResearchError(
            "Multiple replacement fills need individual execution evidence. Refresh the account."
        )
    return quantity, gross


def fully_filled(order):
    """A replacement may have changed size. Check against the original intent."""
    if order["state"] != "replaced":
        return order["state"] == "filled"
    try:
        quantity, gross = totals(order)
        if receipts(order)[-1]["status"] != "filled":
            return False
        request = order.get("request") or {}
        if request.get("notional"):
            return abs(decimal(request["notional"]) - gross) <= CENT
        return quantity == decimal(request.get("qty"))
    except ResearchError:
        return False


def check_unique(orders):
    seen = set()
    owners = {}
    for order in orders:
        for a in order.get("executions", ()):
            if owners.setdefault(a["id"], a["order_id"]) != a["order_id"]:
                raise ResearchError("An execution is linked to multiple orders.")
        for receipt in receipts(order):
            if identifier := receipt.get("id"):
                if identifier in seen:
                    raise ResearchError(
                        "A broker order is linked to multiple instructions. Reconcile broker orders."
                    )
                seen.add(identifier)

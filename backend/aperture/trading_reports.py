"""Read-only diagnostics for one frozen Market DAY review and its saved receipts."""

from decimal import DecimalException

from . import executions
from .broker import TERMINAL
from .domain import CENT, ONE, ZERO, decimal


def dollars(value):
    amount = value.quantize(CENT)
    return str(amount if amount else abs(amount))


def cash_stress(plan):
    """Only staged buys consume cash. A sell is sized in shares, a buy in dollars."""
    account = plan["account"]
    reserve = decimal(account["equity"]) * decimal(
        plan["config"]["policy"]["cash_reserve"]
    )
    reserved = decimal(account.get("recent_funding_reserve", "0"))
    prices = {c["symbol"]: decimal(c["reference_price"]) for c in plan["changes"]}
    sales = {}
    buys = ZERO
    for request in plan["staged_orders"]:
        symbol = request["symbol"]
        if request["side"] == "sell":
            sales[symbol] = (decimal(request["qty"]) * prices[symbol]).quantize(CENT)
        elif request["side"] == "buy":
            buys += decimal(request["notional"])
        else:
            raise ValueError("Invalid instruction")
    proceeds = sum(sales.values(), ZERO)
    before_sales = decimal(account["cash"]) - buys
    after = before_sales + proceeds
    floor = reserve + reserved
    scenarios = [("reference", after)]
    if buys:
        scenarios.append(("buy_gap", after))
    largest = max(sales, key=sales.get) if sales else None
    if largest:
        scenarios.extend(
            [
                ("gap", after - proceeds * decimal(".05")),
                ("partial", before_sales + proceeds / 2),
                ("failed", after - sales[largest]),
                ("no_sales", before_sales),
            ]
        )
    return {
        "buy_budget": dollars(buys),
        "sales": dollars(proceeds),
        "buy_gap_cost": dollars(buys - buys / decimal("1.05")),
        "largest": largest,
        "floor": dollars(floor),
        "reserved": dollars(reserved),
        "cushion": dollars(after - floor),
        "scenarios": [
            {
                "kind": kind,
                "cash": dollars(cash),
                "status": "debit"
                if cash < ZERO
                else "below"
                if cash < floor
                else "covered",
            }
            for kind, cash in scenarios
        ],
    }


def fill_row(request, order, reference):
    """A verified terminal chain contributes one economic outcome."""
    state = order["state"] if order else "not_sent"
    receipt = (order or {}).get("broker") or {}
    if state == "replaced" and order.get("replacements"):
        qty, gross = executions.totals(order)
        state = order["replacements"][-1]["status"]
        if state == "filled" and not executions.fully_filled(order):
            state = "replaced_partial"
        receipt = {
            "filled_qty": str(qty),
            "filled_avg_price": str(gross / qty) if qty else None,
        }
    row = {
        "symbol": request["symbol"],
        "side": request["side"],
        "state": state,
        "planned": request.get("notional") or request["qty"],
        "reference": str(reference),
    }
    if state in {
        "replaced",
        "replacement_pending",
        "closed_unconfirmed",
        "unknown",
        "submitting",
    }:
        return {**row, "outcome": "unknown"}, ZERO
    if order and (order["symbol"], order["side"]) != (
        request["symbol"],
        request["side"],
    ):
        raise ValueError("Mismatched order")
    qty = decimal(
        receipt.get("filled_qty", "0" if state in {"not_sent", "rejected"} else None)
    )
    if qty < ZERO or (not qty and state in {"filled", "partially_filled"}):
        raise ValueError("Invalid fill")
    price = decimal(receipt["filled_avg_price"]) if qty else None
    if price is not None and (price <= ZERO or reference <= ZERO):
        raise ValueError("Invalid price")
    # Positive is adverse on either side. Keep full precision through aggregation.
    cost = (
        (price - reference) * qty * (ONE if request["side"] == "buy" else -ONE)
        if qty
        else ZERO
    )
    if state == "filled":
        outcome = "filled"
    elif qty:
        outcome = "partial"
    elif state == "not_sent":
        outcome = "unsent"
    elif state in TERMINAL:
        outcome = "missed"
    else:
        outcome = "open"
    return {
        **row,
        "outcome": outcome,
        "qty": str(qty),
        "price": str(price) if price else None,
        "cost": dollars(cost),
    }, cost


def allocation(plan, rows):
    # Reconstruct the selected batch, never value old plans from today's account.
    account = plan["account"]
    cash = decimal(account["cash"])
    factors = (plan.get("execution_basis") or {}).get("factors", {})
    quantities = {
        p["symbol"]: decimal(p["qty"]) * decimal(factors.get(p["symbol"], 1))
        for p in account["positions"]
    }
    values = {p["symbol"]: decimal(p["market_value"]) for p in account["positions"]}
    targets = {t["symbol"]: decimal(t["weight"]) for t in plan["targets"]}
    for row in rows:
        symbol = row["symbol"]
        delta = decimal(row["qty"]) * (ONE if row["side"] == "buy" else -ONE)
        if delta:
            cash -= delta * decimal(row["price"])
        quantities[symbol] = quantities.get(symbol, ZERO) + delta
        values[symbol] = quantities[symbol] * decimal(row["reference"])
    equity = sum(values.values(), cash)
    if equity <= ZERO or any(q < ZERO for q in quantities.values()):
        raise ValueError("Cannot reconstruct positions")
    holdings = [
        {
            "symbol": symbol,
            "qty": str(quantities.get(symbol, ZERO)),
            "weight": str(values.get(symbol, ZERO) / equity),
            "target": str(targets.get(symbol, ZERO)),
        }
        for symbol in sorted(values.keys() | targets.keys())
    ]
    holdings.sort(
        key=lambda h: abs(decimal(h["weight"]) - decimal(h["target"])), reverse=True
    )
    return {"cash": dollars(cash), "weight": str(cash / equity), "holdings": holdings}


def execution_report(plan, orders):
    references = {
        (c["symbol"], c["side"]): decimal(c["reference_price"]) for c in plan["changes"]
    }
    by_id = {o["client_id"]: o for o in orders if o["plan_id"] == plan["id"]}
    executions.check_unique(
        o for o in by_id.values() if o["state"] != "replaced" or o.get("replacements")
    )
    basis = plan.get(
        "execution_basis",
        None
        if plan.get("execute_session")
        and any(executions.has_execution(o) for o in by_id.values())
        else {},
    )
    requests = plan["staged_orders"]
    ids = {r["client_order_id"] for r in requests}
    if len(ids) != len(requests) or by_id.keys() - ids:
        raise ValueError("Unmatched receipt")
    if plan["state"] in {"complete", "broker_staged"} and ids != by_id.keys():
        raise ValueError("Missing receipt for staged instruction")
    rows = []
    totals = {"buy": ZERO, "sell": ZERO}
    for request in requests:
        key = (request["symbol"], request["side"])
        ratio = decimal(basis["factors"][key[0]]) if basis else ONE
        row, cost = fill_row(
            request, by_id.get(request["client_order_id"]), references[key] / ratio
        )
        row.update(
            raw_reference=str(references[key]),
            split_factor=str(ratio) if basis is not None else None,
        )
        if basis is None:
            row.update(reference=None, cost=None)
        totals[request["side"]] += cost
        rows.append(row)
    report = {
        "rows": rows,
        "pending": plan["state"] in {"staging", "scheduled", "waiting_reconciliation"}
        or any(r["state"] not in TERMINAL | {"replaced_partial"} for r in rows),
        "unknown": any(r["outcome"] == "unknown" for r in rows),
        "filled": sum(r["outcome"] == "filled" for r in rows),
        "partial": sum(r["outcome"] == "partial" for r in rows),
        "missed": sum(r["outcome"] in {"unsent", "missed"} for r in rows),
    }
    if basis is None:
        report["basis_pending"] = True
        if not report["unknown"]:
            cash = decimal(plan["account"]["cash"])
            for row in rows:
                if row.get("price"):
                    cash += (
                        decimal(row["qty"])
                        * decimal(row["price"])
                        * (ONE if row["side"] == "sell" else -ONE)
                    )
            report["allocation"] = {"cash": dollars(cash)}
    elif not report["unknown"]:
        report.update(
            buy=dollars(totals["buy"]),
            sell=dollars(totals["sell"]),
            net=dollars(totals["buy"] + totals["sell"]),
            allocation=allocation(plan, rows),
        )
    return report


def review_reports(plan, orders):
    """Missing historical fields must never prevent access to trading controls."""
    result = {}
    if plan.get("staged_orders") is None:
        return result
    if plan["staged_orders"]:
        try:
            result["cash_stress"] = cash_stress(plan)
        except (KeyError, ValueError, TypeError, DecimalException):
            result["cash_stress"] = None
    if orders or plan["state"] in {"blocked", "stopped", "expired", "complete"}:
        try:
            result["execution_report"] = execution_report(plan, orders)
        except (KeyError, ValueError, TypeError, DecimalException):
            result["execution_report"] = None
    return result

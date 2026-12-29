"""Reconcile account P&L to posted cash activity and reconstructed stock gains."""

from collections import defaultdict
from datetime import datetime

from . import account_performance as account
from . import execution_basis, executions
from .domain import ZERO, ResearchError, decimal
from .model_portfolio import verified_prices
from .performance_monitor import account_plans, history, matched, money_change


def income(events):
    buckets = {"dividends": ZERO, "fees": ZERO, "interest": ZERO, "other": ZERO}
    missing = set()
    for e in events:
        kind = e["activity_type"]
        if (
            kind in account.FLOW_TYPES
            or kind == "FILL"
            or kind in account.INTERNAL_ACTIONS - {"CIL"}
        ):
            continue
        name = (
            "fees"
            if kind in {"FEE", "CFEE", "DIVFEE"}
            else "dividends"
            if kind.startswith("DIV")
            else "interest"
            if kind.startswith("INT")
            else "other"
        )
        if e.get("net_amount") is None:
            missing.add(name)
        else:
            buckets[name] += decimal(e["net_amount"])
    return {k: None if k in missing else float(v) for k, v in buckets.items()}


def positions(plan):
    return {p["symbol"]: decimal(p["qty"]) for p in plan["account"]["positions"]}


def replay(rows, start, initial, trades, prices, sectors, checkpoints):
    """Average cost, rebased at the starting close. Stock results exclude income."""
    holdings = defaultdict(lambda: ZERO, initial)
    basis = defaultdict(lambda: ZERO)
    realized = defaultdict(lambda: ZERO)
    touched = set()
    cash_weights = []
    previous = {}
    linked = defaultdict(lambda: ZERO)
    growth = 1
    overnight = fill_cost = ZERO
    covered = count = 0
    impact = ZERO
    matched_spy = True

    def bar(symbol, day):
        result = prices.get(symbol, {}).get(day)
        if not result or result.close <= ZERO or result.split <= ZERO:
            raise ResearchError(f"Missing or invalid {symbol} price on {day}.")
        return result

    for i, row in enumerate(rows):
        day = row["session"]
        purchases = defaultdict(lambda: ZERO)
        if i:
            for symbol, qty in list(holdings.items()):
                if qty:
                    holdings[symbol] *= bar(symbol, day).split
            for trade in trades.get(day, []):
                symbol = trade["symbol"]
                qty = decimal(trade["qty"])
                price = decimal(trade["price"])
                if qty <= 0 or price <= 0 or trade["side"] not in {"buy", "sell"}:
                    raise ResearchError("Unverified trade size, side or price.")
                if day > start:
                    touched.add(symbol)
                    signed = qty if trade["side"] == "buy" else -qty
                    purchases[symbol] += price * signed
                    count += 1
                    if trade.get("reference") is not None:
                        opening = bar(symbol, day).open
                        if opening > ZERO:
                            ratio = execution_basis.factor(
                                prices,
                                symbol,
                                trade.get("reference_session", rows[i - 1]["session"]),
                                day,
                            )
                            overnight += (opening - trade["reference"] / ratio) * signed
                            fill_cost += (price - opening) * signed
                            covered += 1
                if trade["side"] == "buy":
                    basis[symbol] += price * qty
                    holdings[symbol] += qty
                else:
                    if qty > holdings[symbol]:
                        raise ResearchError(
                            f"{symbol} sales exceed reconstructed holdings on {day}."
                        )
                    cost = basis[symbol] * qty / holdings[symbol]
                    realized[symbol] += price * qty - cost
                    basis[symbol] -= cost
                    holdings[symbol] -= qty
        if (
            day in checkpoints
            and {s: q for s, q in holdings.items() if q} != checkpoints[day]
        ):
            raise ResearchError(
                f"Recorded fills do not match the next saved positions on {day}."
            )
        if day < start:
            continue
        if day == start:
            realized.clear()
            for s, q in holdings.items():
                if q:
                    touched.add(s)
                    basis[s] = q * bar(s, day).close
        marks = {s: q * bar(s, day).close for s, q in holdings.items() if q}
        if day > start:
            # Link daily price contributions through prior account growth, with
            # funding treated at the close just as in the account unit series.
            prior = decimal(rows[i - 1]["account_equity"])
            for s in previous.keys() | marks.keys() | purchases.keys():
                pnl = marks.get(s, ZERO) - previous.get(s, ZERO) - purchases[s]
                linked[s] += growth * pnl / prior
            growth *= (
                decimal(row["account_equity"])
                - decimal(row.get("net_external_flow", "0"))
            ) / prior
        previous = marks
        if i < len(rows) - 1:
            value = sum(marks.values(), ZERO)
            weight = 1 - value / decimal(row["account_equity"])
            cash_weights.append(weight)
            current = row.get("benchmark")
            following = rows[i + 1].get("benchmark")
            if current and following and decimal(current) > 0:
                impact -= weight * (decimal(following) / decimal(current) - 1)
            else:
                matched_spy = False
    stocks = []
    for s in sorted(touched):
        qty = holdings[s]
        unrealized = (qty * bar(s, rows[-1]["session"]).close if qty else ZERO) - basis[
            s
        ]
        stocks.append(
            {
                "symbol": s,
                "sector": sectors.get(s, "Unknown"),
                "closed": qty == 0,
                "realized": float(realized[s]),
                "unrealized": float(unrealized),
                "gain": float(realized[s] + unrealized),
                "contribution": float(linked[s]),
            }
        )
    return {
        "stocks": sorted(stocks, key=lambda x: -x["gain"]),
        "linked_other": float(growth - 1 - sum(linked.values(), ZERO)),
        "execution": {
            "total": count,
            "covered": covered,
            "to_open": float(overnight) if covered else None,
            "from_open": float(fill_cost) if covered else None,
        },
        "cash_weight": float(sum(cash_weights, ZERO) / len(cash_weights)),
        "cash_effect": float(impact) if matched_spy else None,
    }


def stock_detail(store, rows, start, plans, events, *, comparison=None):
    end = rows[-1]["session"]
    originals = [
        p
        for p in plans
        if not p.get("recovery_of")
        and rows[0]["session"] <= p["decision_session"] <= end
        and not p.get("catch_up")
    ]
    origin = max(
        (p for p in originals if p["decision_session"] <= start),
        key=lambda p: p["decision_session"],
        default=None,
    )
    if origin is None:
        # A later flat snapshot can establish a cash start only with no intervening trading.
        origin = min(originals, key=lambda p: p["decision_session"], default=None)
        if (
            not origin
            or positions(origin)
            or any(
                start < d <= origin["decision_session"]
                and e["activity_type"] in account.INTERNAL_ACTIONS | {"FILL"}
                for d, e in events
            )
        ):
            raise ResearchError(
                "A saved opening portfolio is required. Select a period after the first weekly review."
            )
    anchor = min(start, origin["decision_session"])
    path = [r for r in rows if r["session"] >= anchor]
    if path[0]["session"] != anchor or not matched(path):
        raise ResearchError("Missing closes prevent position reconstruction.")
    initial = positions(origin)
    trades = defaultdict(list)
    splits = set()
    filled_by_order = defaultdict(lambda: ZERO)
    symbols = set(initial)
    for d, e in events:
        if not anchor < d <= end:
            continue
        kind = e["activity_type"]
        if kind in {"SSP", "SPLIT"}:
            if not e.get("symbol"):
                raise ResearchError(f"Missing stock split symbol on {d}.")
            splits.add((e["symbol"], d))
        elif kind in account.INTERNAL_ACTIONS - {"CIL"}:
            raise ResearchError(
                f"Verify the {kind} event on {d} before attributing stock gains."
            )
        if kind == "FILL":
            if not all(
                e.get(k)
                for k in (
                    "symbol",
                    "qty",
                    "price",
                    "side",
                    "transaction_time",
                    "order_id",
                )
            ):
                raise ResearchError(
                    "Fill details are incomplete. Refresh account history or choose a shorter period."
                )
            if (
                not isinstance(e["symbol"], str)
                or not isinstance(e["order_id"], str)
                or str(
                    account.activity_day({"transaction_time": e["transaction_time"]})
                )
                != d
            ):
                raise ResearchError("Unverified fill identity or session.")
            symbols.add(e["symbol"])
            filled_by_order[e["order_id"]] += decimal(e["qty"])
            trades[d].append(dict(e))
    for entries in trades.values():
        entries.sort(key=lambda e: datetime.fromisoformat(e["transaction_time"]))
    if not set(trades).issubset({row["session"] for row in path}):
        raise ResearchError("Trade activity falls outside the covered sessions.")
    ids = {}
    sectors = {}
    checkpoints = {}
    for p in sorted(plans, key=lambda p: p["decision_session"]):
        if not anchor <= p["decision_session"] <= end:
            continue
        if p in originals:
            checkpoints[p["decision_session"]] = positions(p)
        for item in [*p["targets"], *p["changes"]]:
            if item.get("sector"):
                sectors[item["symbol"]] = item["sector"]
        for symbol, asset in p.get("asset_ids", {}).items():
            if symbol in symbols and ids.setdefault(symbol, asset) != asset:
                raise ResearchError(f"Conflicting listing identities for {symbol}.")
    if any(not ids.get(s) for s in symbols):
        raise ResearchError(
            "Some holdings lack verified listing identifiers in the saved reviews."
        )
    from .paper import account_orders

    batches = {p["id"]: p for p in plans}
    references = {}
    for order in account_orders(store, origin["account_key"], batches=plans):
        receipt = order.get("broker") or {}
        when = receipt.get("filled_at")
        batch = batches[order["plan_id"]]
        day = (
            str(account.activity_day({"transaction_time": when}))
            if when
            else batch["execute_session"]
        )
        if not anchor < day <= end:
            continue
        chain = executions.receipts(order)
        quantity, _ = executions.totals(order, [a for _, a in events])
        if quantity != sum(
            (filled_by_order.get(r.get("id"), ZERO) for r in chain), ZERO
        ):
            raise ResearchError(
                "Broker fills disagree with the saved receipts. Refresh the account."
            )
        for item in batch["changes"]:
            if (item["symbol"], item["side"]) != (
                order["symbol"],
                order["side"],
            ) or not item.get("reference_price"):
                continue
            for r in chain:
                if r.get("id"):
                    references[r["id"], item["symbol"], item["side"]] = (
                        decimal(item["reference_price"]),
                        execution_basis.reference_day(batch),
                    )
    for day, entries in trades.items():
        for e in entries:
            ref = references.get((e["order_id"], e["symbol"], e["side"]))
            if ref:
                e["reference"], e["reference_session"] = ref
    if comparison is None:
        prices = verified_prices(store, path, ids)
    else:
        prices, model_ids = comparison
        if any(model_ids.get(s) != asset for s, asset in ids.items()):
            raise ResearchError(
                "The model and reconstructed holdings need matching listing evidence."
            )
    # Broker events corroborate the bar. Only replay applies the share factor.
    for symbol, day in splits:
        bar = prices.get(symbol, {}).get(day)
        if not bar or bar.split <= ZERO or bar.split == 1:
            raise ResearchError(f"Cannot verify the {symbol} stock split on {day}.")
    result = replay(path, start, initial, trades, prices, sectors, checkpoints)
    if comparison is not None:
        return initial, trades
    return result


def attribute(store, start, end):
    key, report = history(store)
    rows = [r for r in report["curve"] if r["session"] <= end]
    interval = [r for r in rows if r["session"] >= start]
    if (
        len(interval) < 2
        or interval[0]["session"] != start
        or interval[-1]["session"] != end
    ):
        raise ResearchError("Select at least two tracked account closes.")
    result = {
        "account_key": key,
        "checked_at": report.get("checked_at"),
        "start": start,
        "end": end,
        **money_change(interval),
    }
    archive = store.preference("paper_equity_archive_" + key)
    if not archive:
        return {
            **result,
            "issue": "Refresh the account to capture dated activities.",
            "income": {},
        }
    events = [(str(account.activity_day(e)), e) for e in archive["activities"].values()]
    result["income"] = income([e for day, e in events if start < day <= end])
    try:
        result.update(
            stock_detail(store, rows, start, account_plans(store, key), events)
        )
    except ResearchError as exc:
        result["issue"] = str(exc)
    except (KeyError, TypeError, ArithmeticError, ValueError):
        result["issue"] = (
            "Saved reviews or fill details are incomplete. Refresh account history."
        )
    if history(store) != (key, report) or archive != store.preference(
        "paper_equity_archive_" + key
    ):
        raise ResearchError(
            "History changed while loading prices. Run attribution again."
        )
    return result

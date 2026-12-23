"""Read-only estimates for pending broker adjustments. Never used by the order path."""

from datetime import date, datetime, timedelta

import httpx

from . import calendar, paper
from .broker import CORPORATE_ACTIVITY, NY
from .domain import ONE, ZERO, decimal
from .model_portfolio import verified_prices

SPLITS = {"SSP", "SPLIT"}


def _stamp(value):
    stamp = datetime.fromisoformat(value)
    if not stamp.tzinfo:
        raise ValueError("Ambiguous timestamp")
    return stamp.astimezone(NY)


def _quantities(symbol, day, snapshot, batches, orders):
    observed = _stamp(snapshot["checked_at"])
    # Full broker snapshots contain the last ten days of activity. Leave a
    # day for the UTC boundary. Never guess earlier fills or a listing change.
    before, plan = max(
        (
            (stamp, p)
            for p in batches
            if (stamp := _stamp(p["account"]["checked_at"])).date() < day
            and observed - stamp <= timedelta(days=9)
        ),
        key=lambda item: item[0],
    )
    asset = plan["asset_ids"][symbol]
    if not asset or day > calendar.latest_complete(observed):
        raise ValueError("Missing completed session or listing")

    def holding(account):
        rows = [p for p in account["positions"] if p["symbol"] == symbol]
        if not rows:
            return ZERO
        if len(rows) != 1 or rows[0]["asset_id"] != asset:
            raise ValueError("Changed listing")
        return decimal(rows[0]["qty"])

    initial = holding(plan["account"])
    actual = holding(snapshot)
    # Match the activity log to cumulative order receipts, counting partial
    # fills once. An unrelated or undated trade makes this estimate unsafe.
    activity_days = {}
    confirmed = False
    for row in snapshot["broker_activities"]:
        kind = row["activity_type"]
        if row.get("symbol") not in (symbol, None, ""):
            continue
        if kind == "FILL":
            when = _stamp(row["transaction_time"])
            if before < when <= observed:
                if not row.get("symbol") or not row.get("order_id"):
                    raise ValueError("Unidentified fill")
                activity_days.setdefault(row["order_id"], set()).add(when.date())
        elif kind in CORPORATE_ACTIVITY | SPLITS:
            event_day = date.fromisoformat(row["date"][:10])
            if kind in SPLITS and event_day == day and row.get("symbol") == symbol:
                confirmed = True
            if event_day > before.date() and (
                kind not in SPLITS or event_day != day or row.get("symbol") != symbol
            ):
                raise ValueError("Overlapping actions")

    if not confirmed:
        raise ValueError("Missing split activity")
    after = ZERO
    assets = {p["id"]: p.get("asset_ids", {}).get(symbol) for p in batches}
    for order in orders:
        if order["symbol"] != symbol:
            continue
        receipt = order.get("broker") or {}
        qty = decimal(receipt.get("filled_qty") or "0")
        if qty == ZERO:
            continue
        when = _stamp(receipt.get("filled_at") or order["updated_at"])
        if when <= before:
            continue
        days = activity_days.pop(receipt["id"], None)
        if (
            not days
            or len(days) != 1
            or assets[order["plan_id"]] != asset
            or qty < ZERO
            or order["side"] not in ("buy", "sell")
        ):
            raise ValueError("Unverified fill")
        trade_day = next(iter(days))
        if receipt.get("filled_at") and when.date() != trade_day:
            raise ValueError("Inconsistent fill date")
        delta = qty if order["side"] == "buy" else -qty
        if trade_day < day:
            initial += delta
        else:
            after += delta
    if activity_days or initial <= ZERO:
        raise ValueError("No verified starting quantity")
    return asset, initial, after, actual


def split_advice(store, reference):
    snapshot = store.preference("paper_snapshot") or {}
    check = store.preference("paper_fill_check") or {}
    review = check.get("adjustment_review") or {}
    if (
        not reference
        or reference != review.get("reference")
        or not snapshot.get("account_key")
        or snapshot["account_key"] != review.get("account_key")
        or check.get("account_key") != snapshot["account_key"]
        or review.get("observed_positions")
        != {
            p["symbol"]: str(decimal(p["qty"]).normalize())
            for p in snapshot["positions"]
        }
    ):
        return []
    batches = [
        p for p in paper.plans(store) if p["account_key"] == snapshot["account_key"]
    ]
    orders = paper.account_orders(store, snapshot["account_key"], batches=batches)
    events = {
        (e.get("symbol") or "", e["date"][:10])
        for e in review["activities"]
        if e["activity_type"] in SPLITS
    }
    results = []
    for symbol, stamp in sorted(events):
        result = {"symbol": symbol, "date": stamp, "status": "unavailable"}
        results.append(result)
        try:
            day = date.fromisoformat(stamp)
            asset, initial, after, actual = _quantities(
                symbol, day, snapshot, batches, orders
            )
            prior = calendar.sessions(
                day - timedelta(days=14), day - timedelta(days=1)
            )[-1]
            prices = verified_prices(
                store, [{"session": str(prior)}, {"session": stamp}], {symbol: asset}
            )
            factor = decimal(prices[symbol][stamp].split)
            if factor <= ZERO or factor == ONE or str(prior) not in prices[symbol]:
                continue
            # A repeating reverse ratio (e.g. 1/3) may leave a Decimal
            # arithmetic tail. Retain twelve fractional share digits.
            expected = round(initial * factor + after, 12)
            if expected < ZERO:
                continue
            result.update(
                status="match" if expected == actual else "difference",
                before=str(initial),
                factor=str(factor),
                after=str(after),
                expected=format(expected.normalize(), "f"),
                actual=str(actual),
            )
        except (
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            ArithmeticError,
            OSError,
            httpx.HTTPError,
        ):
            # Missing receipts, unsupported actions and unavailable providers
            # affect only this row. No broker state or approval is changed.
            result["status"] = "unavailable"
    return results

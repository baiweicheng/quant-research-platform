"""On-demand comparison to ideal fills of the account's saved weekly targets."""

import fcntl
import itertools
from datetime import date

from . import calendar, paper, providers
from .domain import ONE, ZERO, ResearchError, decimal
from .metrics import windows
from .staged import is_market_batch


def _history(store):
    key = (store.preference("paper_snapshot") or {}).get("account_key")
    report = store.preference("paper_performance") or {}
    if (
        not key
        or key != report.get("account_key")
        or not report.get("available")
        or store.is_live
        and key != (store.preference("live_connection") or {}).get("account_key")
    ):
        raise ResearchError(
            "Refresh the account after two funded closes to compare returns."
        )
    # Latest original per decision. A remaining-trades review never adds a second rebalance.
    selected = {}
    for p in paper.plans(store):
        if p.get("account_key") != key or p.get("recovery_of"):
            continue
        if (
            report["start"] <= p["decision_session"]
            and p["execute_session"] <= report["end"]
        ):
            selected.setdefault(p["decision_session"], p)
    series = []
    for _, p in sorted(selected.items(), reverse=True):
        recipe = p["strategy"]
        if (
            not is_market_batch(p["config"])
            or recipe.get("frequency", "weekly") != "weekly"
            or p["config"].get("environment", "paper") != store.environment
            or series
            and (recipe["id"], recipe["version"])
            != (series[-1]["strategy"]["id"], series[-1]["strategy"]["version"])
        ):
            break
        series.append(p)
    if not series:
        raise ResearchError(
            "A saved weekly review needs a funded decision close and a completed execution session. Refresh after the next close."
        )
    series.reverse()
    start = series[0]["decision_session"]
    rows = [r for r in report["curve"] if r["session"] >= start]
    days = calendar.sessions(
        date.fromisoformat(start), date.fromisoformat(report["end"])
    )
    if [row["session"] for row in rows] != list(map(str, days)):
        raise ResearchError(
            "Daily account values are missing. Refresh account history to compare all sessions."
        )
    return key, series, rows


def compare(store):
    key, series, rows = _history(store)
    # Some monthly selections are reviewed every week. The saved weights on
    # hold weeks are informational and must not trigger another rebalance.
    reviews = [p["execute_session"] for p in series]
    identities = {}
    targets = {}
    for p in series:
        decision = date.fromisoformat(p["decision_session"])
        if (
            not calendar.is_week_end(decision)
            or str(calendar.next_session(decision)) != p["execute_session"]
        ):
            raise ResearchError(
                "The review does not follow the weekly trading calendar."
            )
        weights = {t["symbol"]: decimal(t["weight"]) for t in p["targets"]}
        if (
            len(weights) != len(p["targets"])
            or any(w < ZERO for w in weights.values())
            or sum(weights.values(), ZERO) > ONE
        ):
            raise ResearchError(
                "Saved target weights are inconsistent. Check the weekly review."
            )
        if not (p.get("factor_coverage") or {}).get("hold"):
            targets[p["execute_session"]] = weights
        for symbol in targets.get(p["execute_session"], {}).keys() | (
            paper.expected_positions(p, []).keys() if p is series[0] else set()
        ):
            asset = p.get("asset_ids", {}).get(symbol)
            if not asset or identities.setdefault(symbol, asset) != asset:
                raise ResearchError(
                    f"{symbol} has missing or conflicting listing identities across reviews."
                )
    prices = verified_prices(store, rows, identities)
    if _history(store) != (key, series, rows):
        raise ResearchError(
            "Account history or reviews changed while loading. Compare again."
        )
    held = paper.expected_positions(series[0], [])
    trace = {}
    model = simulate(rows, held, targets, prices, dividends=True, trace=trace)
    without = (
        None
        if store.is_live
        else simulate(rows, held, targets, prices, dividends=False)
    )
    curve = [
        {
            **row,
            "model": str(model[i]),
            "without_dividends": str(without[i]) if without else None,
        }
        for i, row in enumerate(rows)
    ]
    periods = windows(curve)
    missing = [
        b["session"]
        for a, b in itertools.pairwise(rows)
        if calendar.is_week_end(date.fromisoformat(a["session"]))
        and b["session"] not in reviews
    ]
    for window in periods.values():
        i = window["start_index"]
        if i == len(curve) - 1:
            continue
        window["model_return"] = float(model[-1] / model[i] - ONE)
        if without:
            window["without_dividends_return"] = float(without[-1] / without[i] - ONE)
    recorded = {o["plan_id"] for o in paper.account_orders(store, key, batches=series)}
    unsubmitted = [
        p["execute_session"]
        for p in series
        if p.get("staged_orders") and p["id"] not in recorded
    ]
    from .model_gap import explain

    issue = explain(store, key, series, curve, periods, prices, identities, trace)
    if _history(store) != (key, series, rows):
        raise ResearchError("Account history changed. Load the comparison again.")
    recipe = series[0]["strategy"]
    return {
        "account_key": key,
        "name": recipe["name"],
        "version": recipe["version"],
        "curve": curve,
        "windows": periods,
        "gap_issue": issue,
        "reviews": reviews,
        "unsubmitted": unsubmitted,
        "missing": missing,
    }


def simulate(rows, initial, targets, prices, *, dividends, trace=None):
    """Match opening holdings, unitize end-of-day flows, and reinvest via weekly sizing."""
    held = initial.copy()

    def bar(symbol, day):
        value = prices.get(symbol, {}).get(day)
        if value is None:
            raise ResearchError(
                f"Missing {symbol} price on {day}. The comparison needs continuous coverage."
            )
        return value

    def value(day, field):
        return sum((qty * getattr(bar(s, day), field) for s, qty in held.items()), ZERO)

    previous = decimal(rows[0]["account_equity"])
    cash = previous - value(rows[0]["session"], "close")
    if previous <= ZERO or cash < ZERO or any(q < ZERO for q in held.values()):
        raise ResearchError(
            "Starting holdings cannot be matched to funded account equity without borrowing."
        )
    units = [ONE]
    for row in rows[1:]:
        day = row["session"]
        if trace is not None:
            trace[day] = {"before": held.copy(), "prior": previous}
        for symbol in held:
            mark = bar(symbol, day)
            held[symbol] *= mark.split
            if dividends:
                cash += held[symbol] * mark.dividend
        if day in targets:
            weights = targets[day]
            if any(bar(s, day).volume <= 0 for s in held.keys() | weights.keys()):
                raise ResearchError(
                    f"Cannot model a fill on a zero-volume bar on {day}."
                )
            equity = cash + value(day, "open")
            held = {s: equity * w / bar(s, day).open for s, w in weights.items() if w}
            cash = equity * (ONE - sum(weights.values(), ZERO))
        if trace is not None:
            trace[day]["after"] = held.copy()
        close = cash + value(day, "close")
        units.append(units[-1] * close / previous)
        flow = decimal(row["net_external_flow"])
        cash += flow
        previous = close + flow
        if cash < ZERO or previous <= ZERO or close <= ZERO:
            raise ResearchError(
                f"The model cannot fund the withdrawal on {day} without selling holdings. Comparison stopped."
            )
    return units


def verified_prices(store, rows, identities):
    prices = {}
    if identities:
        # The common importer checks actions and split units. Do not save a research dataset.
        with store.path.with_suffix(".model.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ResearchError(
                    "Another model comparison is loading. Try again when it finishes."
                ) from None
            dataset, _, _ = providers.download_market(
                store,
                {"start": rows[0]["session"], "end": rows[-1]["session"]},
                lambda *_: None,
                persist=False,
                resolved=(sorted(identities), None, {}),
            )
        listings = {s["symbol"]: s["id"] for s in dataset.metadata["securities"]}
        for symbol, asset in identities.items():
            if listings.get(symbol) != asset or symbol in dataset.metadata.get(
                "unavailable_symbols", {}
            ):
                raise ResearchError(
                    f"Cannot verify {symbol} against the saved review. Check listing and market coverage."
                )
            prices[symbol] = {str(b.session): b for b in dataset.bars[symbol]}
    return prices

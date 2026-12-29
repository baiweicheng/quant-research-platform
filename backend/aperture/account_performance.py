"""Daily broker equity with explicit cash-flow convention, independent SPY inputs."""

import fcntl
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from . import calendar
from .broker import NY
from .domain import ZERO, ResearchError, decimal
from .metrics import windows

FLOW_TYPES = {"CSD", "CSW", "JNLC"}
# These broker events change existing holdings or pay consideration. Their
# value is already in daily equity, never subtract it as fresh funding.
INTERNAL_ACTIONS = {
    "MA",
    "REO",
    "REORG",
    "NC",
    "SC",
    "SSO",
    "SPIN",
    "SSP",
    "SPLIT",
    "CIL",
}
SUPPORTED_INCOME = {
    "FILL",
    "DIV",
    "DIVFEE",
    "DIVNRA",
    "DIVCGL",
    "DIVCGS",
    "DIVROC",
    "DIVTXEX",
    "DIVFT",
    "FEE",
    "CFEE",
    "CGD",
    "INT",
    "INTNRA",
    "INTTW",
    "PTC",
    "PTR",
    "DIVTW",
    "DIVWH",
} | INTERNAL_ACTIONS
SPY_CACHE = "paper_spy_daily"
RETRY_AFTER = timedelta(minutes=5)
BENCHMARK_MODEL = (
    "SPY raw daily close plus split/dividend entitlements. Paid dividends are "
    "reinvested at that session close, with no hypothetical trading fees."
)


def spy_rows(dataset):
    if not dataset or "SPY" in dataset.metadata.get("unavailable_symbols", {}):
        return {}
    return {
        str(bar.session): [
            str(bar.close),
            str(bar.split),
            str(bar.dividend),
            str(bar.pay_date) if bar.pay_date else None,
        ]
        for bar in dataset.bars.get("SPY", ())
    }


def refresh_spy(store, cache, start, latest, at):
    from .providers import download_market

    cached = cache.get("rows", {})
    expected = [str(day) for day in calendar.sessions(start, latest)]
    if not expected or all(day in cached for day in expected):
        return cached
    attempted = store.preference("paper_spy_attempt") or {}
    if (
        attempted.get("end") == str(latest)
        and attempted["start"] <= str(start)
        and at < datetime.fromisoformat(attempted["at"]) + RETRY_AFTER
    ):
        return cached
    store.set_preference(
        "paper_spy_attempt",
        {"start": str(start), "end": str(latest), "at": at.isoformat()},
    )
    # Include the previous session for a newly funded account. The existing
    # checked market importer requires a range and verifies split units.
    download_start = min(
        start, calendar.sessions(latest - timedelta(days=7), latest)[-2]
    )
    try:
        dataset, _, _ = download_market(
            store,
            {"start": str(download_start), "end": str(latest)},
            lambda *_: None,
            persist=False,
            resolved=(["SPY"], None, {}),
        )
        rows = spy_rows(dataset)
        if all(day in rows for day in expected):
            store.set_preference(
                SPY_CACHE,
                {
                    "rows": rows,
                    "observation_ids": dataset.metadata["observation_ids"],
                },
            )
            return rows
    except (ValueError, KeyError, TypeError, ArithmeticError):
        # An unavailable or malformed response leaves the last accepted closes intact.
        pass
    return cached


def spy_reference(rows, start, end):
    reference = {}
    qty = ZERO
    pending = []
    for i, day in enumerate(
        calendar.sessions(date.fromisoformat(start), date.fromisoformat(end))
    ):
        session = str(day)
        if session not in rows:
            break
        close, split, dividend, pay = rows[session]
        close, split, dividend = Decimal(close), Decimal(split), Decimal(dividend)
        if i == 0:
            qty = Decimal(100) / close
        else:
            qty *= split
            if dividend > ZERO:
                pending.append((pay, qty * dividend))
            paid = sum((value for pay, value in pending if pay <= session), ZERO)
            pending = [(pay, value) for pay, value in pending if pay > session]
            qty += paid / close
        reference[session] = str(
            qty * close + sum((value for _, value in pending), ZERO)
        )
    return reference


def with_comparison(report, reference):
    curve = [
        {**row, "benchmark": reference.get(row["session"])} for row in report["curve"]
    ]
    display = windows(curve)
    expected = calendar.sessions(
        date.fromisoformat(report["start"]), date.fromisoformat(report["end"])
    )
    observed = {row["session"] for row in curve}
    gaps = [str(day) for day in expected if str(day) not in observed]
    for window in display.values():
        missing = [day for day in gaps if window["start"] < day < window["end"]]
        window["missing_sessions"] = missing
        if missing:
            for key in (
                "drawdown",
                "relative_drawdown",
                "volatility",
                "cagr",
                "benchmark_cagr",
                "annualized_difference",
            ):
                window["metrics"][key] = None
    return {
        **report,
        "curve": curve,
        "windows": display,
        "notes": [
            note
            for note in report["notes"]
            if not note.startswith(
                "SPY coverage is incomplete for this account interval."
            )
        ],
        "spy_as_of": max(
            (row["session"] for row in curve if row["benchmark"] is not None),
            default=None,
        ),
        "benchmark_model": BENCHMARK_MODEL,
    }


def history_rows(raw):
    if not isinstance(raw, dict) or not all(
        isinstance(raw.get(key), list) for key in ("timestamp", "equity")
    ):
        raise ResearchError(
            "Broker equity history must contain timestamp and equity arrays."
        )
    timestamps, equities = raw["timestamp"], raw["equity"]
    if len(timestamps) != len(equities):
        raise ResearchError("Broker equity-history arrays have different lengths.")
    rows = []
    for stamp, value in zip(timestamps, equities, strict=True):
        try:
            if type(stamp) is not int:
                raise ValueError
            day = datetime.fromtimestamp(stamp, UTC).astimezone(NY).date()
        except (ValueError, OverflowError, OSError):
            raise ResearchError(
                "Broker equity history has an invalid timestamp."
            ) from None
        eq = decimal(value, "Broker daily equity") if value is not None else None
        rows.append((day, stamp, eq))
    return rows


def completed_rows(rows, latest, start):
    daily = {}
    for day, stamp, eq in sorted(rows, key=lambda row: row[1]):
        if day > latest or (start and day < start) or not calendar.sessions(day, day):
            continue
        if day in daily and daily[day][1] != eq:
            raise ResearchError(
                "Broker equity history has conflicting values for " + str(day) + "."
            )
        daily[day] = stamp, eq
    return daily


def activity_day(row):
    try:
        if row.get("date"):
            return date.fromisoformat(row["date"])
        stamp = datetime.fromisoformat(row["transaction_time"])
        if stamp.tzinfo is None:
            raise ValueError
        return stamp.astimezone(NY).date()
    except (ValueError, TypeError, KeyError, OverflowError):
        raise ResearchError(
            "Broker activity has a missing or invalid date. Account returns are unavailable."
        ) from None


def validated_activities(rows):
    if not isinstance(rows, list):
        raise ResearchError("Invalid account activity list.")
    verified = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ResearchError("Malformed broker activity.")
        key, kind = row.get("id"), row.get("activity_type")
        if not isinstance(key, str) or not key.strip() or key != key.strip():
            raise ResearchError(
                "Missing or invalid broker activity ID. Cannot verify external funding."
            )
        if not isinstance(kind, str) or not kind.strip() or kind != kind.strip():
            raise ResearchError("Missing or invalid broker activity type.")
        activity_day(row)
        if kind in FLOW_TYPES or row.get("net_amount") is not None:
            amount = decimal(row.get("net_amount"), "Broker activity amount")
            if (kind == "CSD" and amount < ZERO) or (kind == "CSW" and amount > ZERO):
                raise ResearchError("Invalid funding activity sign.")
        item = {
            k: row[k]
            for k in (
                "id",
                "activity_type",
                "date",
                "transaction_time",
                "net_amount",
                "symbol",
                "qty",
                "price",
                "side",
                "order_id",
            )
            if k in row
        }
        if verified.setdefault(key, item) != item:
            raise ResearchError(
                "Conflicting broker activity ID. Cannot verify external funding."
            )
    return verified


def build(
    raw: dict, activities: list[dict], dataset=None, latest=None, start=None
) -> dict:
    latest = latest or calendar.latest_complete()
    daily = completed_rows(history_rows(raw), latest, start)
    flows = {}
    uncertain = []
    actions = []
    for a in activities:
        kind = a.get("activity_type")
        if (
            not (a.get("date") or a.get("transaction_time"))
            and kind not in FLOW_TYPES | SUPPORTED_INCOME
        ):
            uncertain.append(("", str(kind)))
            continue
        session = activity_day(a)
        if (start and session < start) or session > latest:
            continue
        day = str(session)
        if kind not in SUPPORTED_INCOME | FLOW_TYPES:
            uncertain.append((day, str(kind)))
        if kind in INTERNAL_ACTIONS:
            actions.append(
                {
                    "date": day,
                    "type": kind,
                    **(
                        {"symbol": a["symbol"]}
                        if a.get("symbol") and kind in {"SSP", "SPLIT"}
                        else {}
                    ),
                }
            )
        if kind not in FLOW_TYPES:
            continue
        amount = decimal(a.get("net_amount", "NaN"))
        if kind == "CSD" and amount < ZERO or kind == "CSW" and amount > ZERO:
            raise ResearchError(
                "A deposit/withdrawal sign is ambiguous. Account returns are unavailable."
            )
        flows[day] = flows.get(day, ZERO) + amount
    boundary = min(uncertain)[0] if uncertain else None
    rows = {}
    for day, (_, eq) in daily.items():
        if boundary is not None and str(day) >= boundary:
            continue
        if eq is None:
            continue
        if eq <= ZERO and rows:
            raise ResearchError(
                "The funded account returned to zero/nonpositive equity. Review an account reset before starting a new reporting period."
            )
        if eq > ZERO:
            rows[str(day)] = eq
    days = sorted(rows)
    notes = [
        "Actual broker daily equity. Returns use end-of-day net external cash flows; intraday-flow timing is an approximation, not exact time-weighted performance.",
        "Paper fills and valuations are simulated by the broker; research backtests are separate.",
        "Alpaca paper does not credit dividends. SPY includes dividend entitlements; the comparison gap includes this simulator difference and is not pure strategy attribution.",
    ]
    status = {"actions": sorted(actions, key=lambda item: item["date"])}
    if uncertain:
        blocked = ", ".join(
            f"{kind} on {day or 'unknown date'}" for day, kind in sorted(set(uncertain))
        )
        status["refresh_issue"] = (
            f"Unverified activity ({blocked}). Returns stop before the first affected interval. Check the activity with the broker."
        )
        notes.append(status["refresh_issue"])
    if not days:
        return {
            **status,
            "curve": [],
            "windows": {},
            "notes": notes
            + (
                []
                if uncertain
                else [
                    "No completed funded session is available yet. Refresh after the first market close."
                ]
            ),
            "available": False,
        }
    curve = []
    unit = Decimal(100)
    for i, d in enumerate(days):
        between = flows.get(d, ZERO)
        if i:
            previous = days[i - 1]
            between = sum((a for day, a in flows.items() if previous < day <= d), ZERO)
            growth = (rows[d] - between) / rows[previous]
            if growth <= ZERO:
                raise ResearchError(
                    "Cash flow or account reset makes the return path invalid. Start a new account tracking period."
                )
            unit *= growth
        curve.append(
            {
                "session": d,
                "equity": str(unit),
                "account_equity": str(rows[d]),
                "net_external_flow": str(between),
                "benchmark": None,
                "cash": None,
                "receivable": None,
                "balance_status": "unavailable",
            }
        )
    expected = calendar.sessions(
        date.fromisoformat(days[0]), date.fromisoformat(days[-1])
    )
    if len(expected) != len(days):
        notes.append(
            "Some daily valuations are missing. Affected periods omit drawdowns and annualized statistics. Endpoint returns use net flows between observed marks."
        )
    report = {
        **status,
        "available": len(curve) > 1,
        "curve": curve,
        "notes": notes,
        "start": days[0],
        "end": days[-1],
        "source": "Alpaca paper daily equity + paginated cash-flow activities",
        "flow_convention": "end_of_day_external_flows",
        "checked_at": datetime.now(UTC).isoformat(),
    }
    return with_comparison(report, spy_reference(spy_rows(dataset), days[0], days[-1]))


def refresh(store, broker, *, account_key, at):
    # The API requires a number + duration unit, not an invented period=all.
    raw = broker.read(
        "/v2/account/portfolio/history",
        {"period": "1A", "timeframe": "1D", "intraday_reporting": "market_hours"},
    )
    raw_rows = history_rows(raw)
    latest = calendar.latest_complete(at)
    tracking_key = "paper_tracking_" + account_key
    saved_tracking = store.preference(tracking_key)
    tracking = saved_tracking or str(latest)
    start = date.fromisoformat(tracking)
    incoming = completed_rows(raw_rows, latest, start)
    archive_key = "paper_equity_archive_" + account_key
    archive = store.preference(archive_key, {"rows": {}, "activities": {}})
    funded_at = min(
        (day for day, (_, eq) in incoming.items() if eq is not None and eq > ZERO),
        default=date.max,
    )
    for day, row in archive["rows"].items():
        session = date.fromisoformat(day)
        if (
            start <= session <= latest
            and row["equity"] is not None
            and decimal(row["equity"], "Saved broker daily equity") > ZERO
        ):
            funded_at = min(funded_at, session)
    if not raw_rows and funded_at != date.max:
        raise ResearchError(
            "Broker equity history is empty for a previously funded account."
        )
    for day, (stamp, eq) in incoming.items():
        if eq is None:
            if day >= funded_at:
                raise ResearchError(
                    f"Broker equity history has no completed valuation for {day}."
                )
            continue
        archive["rows"][str(day)] = {"timestamp": stamp, "equity": str(eq)}
    earliest = (
        datetime.fromtimestamp(min(stamp for _, stamp, _ in raw_rows), UTC).date()
        if raw_rows
        else at.date()
    )
    activities = broker.activities((earliest - timedelta(days=1)).isoformat())
    previous = validated_activities(list(archive["activities"].values()))
    incoming_activities = validated_activities(activities)
    for key, item in incoming_activities.items():
        old = previous.get(key)
        if (
            old
            and (
                old["activity_type"] in FLOW_TYPES
                or item["activity_type"] in FLOW_TYPES
            )
            and (
                old["activity_type"] != item["activity_type"]
                or activity_day(old) != activity_day(item)
                or decimal(old["net_amount"]) != decimal(item["net_amount"])
            )
        ):
            raise ResearchError(
                "Funding activity conflicts with the saved broker record. Verify the correction before extending performance."
            )
        previous[key] = item
    archive["activities"] = previous
    rows = [archive["rows"][d] for d in sorted(archive["rows"])]
    merged = {
        "timestamp": [r["timestamp"] for r in rows],
        "equity": [r["equity"] for r in rows],
    }
    result = build(
        merged,
        list(archive["activities"].values()),
        latest=latest,
        start=start,
    )
    if store.is_live:
        result["notes"] = [
            n for n in result.get("notes", []) if "paper" not in n.lower()
        ]
        result["source"] = "Alpaca Live daily equity and account activities"
    if (
        not result.get("refresh_issue")
        and result.get("end")
        and result["end"] < str(latest)
    ):
        missing_tail = calendar.sessions(
            date.fromisoformat(result["end"]) + timedelta(days=1), latest
        )
        result["missing_tail"] = list(map(str, missing_tail))
        result["refresh_issue"] = (
            f"Broker valuations are available through {result['end']}. The completed session on {latest} is still missing."
        )
        if len(missing_tail) > 1:
            result["refresh_issue"] += (
                " Missing sessions include " + ", ".join(result["missing_tail"]) + "."
            )
    result["tracking_start"] = tracking
    result["notes"].append(
        "Reporting begins with the first tracked completed session ("
        + tracking
        + "). Earlier broker history is excluded. Daily observations accumulate locally; downloaded revisions retain a source archive."
    )
    observation_id = store.observe(
        "alpaca-" + store.environment,
        "daily-equity-and-activities",
        json.dumps({"history": raw, "activities": activities}, sort_keys=True).encode(),
    )
    from .trading_history import record_activities

    result["observation_id"] = observation_id
    record_activities(store, account_key, incoming_activities.values(), observation_id)
    if not saved_tracking:
        store.set_preference(tracking_key, tracking)
    store.set_preference(archive_key, archive)
    return result


def refresh_report(store, broker, account_key, *, dataset=None, on_open=False):
    """Share one daily report between API launches and the existing paper worker."""
    with store.path.with_suffix(".performance.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        snapshot = store.preference("paper_snapshot") or {}
        if snapshot.get("account_key") != account_key:
            return
        at = datetime.now(UTC)
        latest = calendar.latest_complete(at)
        prior = store.preference("paper_performance") or {}
        if prior.get("account_key") != account_key:
            prior = {}
        report = prior

        last_check = prior.get("open_check") or {}
        recently_checked = (
            last_check.get("session") == str(latest)
            and at < datetime.fromisoformat(last_check["at"]) + RETRY_AFTER
        )
        needs_update = prior.get("end") != str(latest) or "actions" not in prior
        if not on_open or (needs_update and not recently_checked):
            try:
                if on_open:
                    broker.cash_balance(
                        account_key
                    )  # Verify identity before reading history.
                report = refresh(store, broker, account_key=account_key, at=at)
            except ResearchError as error:
                report = (
                    {
                        **prior,
                        "refresh_issue": (
                            f"Showing saved history through {prior['end']}. "
                            f"Latest refresh failed. {error}"
                        ),
                    }
                    if prior.get("end")
                    else {
                        "available": False,
                        "curve": [],
                        "windows": {},
                        "notes": [],
                        "refresh_issue": f"Could not refresh broker valuations. {error}",
                    }
                )
            if on_open:
                report["open_check"] = {"session": str(latest), "at": at.isoformat()}

        if report.get("curve"):
            start, end = report["start"], report["end"]
            saved_reference = (
                {
                    row["session"]: row["benchmark"]
                    for row in prior.get("curve", [])
                    if row.get("benchmark") is not None and row["session"] <= end
                }
                if prior.get("start") == start
                else {}
            )
            cache = store.preference(SPY_CACHE) or {}
            rows = cache.get("rows", {})
            if on_open and str(latest) not in saved_reference:
                rows = refresh_spy(store, cache, date.fromisoformat(start), latest, at)
            reference = spy_reference(rows, start, end)
            # A manual sync or weekly preparation can still use an existing
            # dataset when the daily cache has yet to cover the report.
            if not on_open and max(reference, default="") < end:
                if dataset is None and max(saved_reference, default="") < end:
                    candidate = next(
                        (
                            d
                            for d in store.datasets(include_paper=True)
                            if d.get("metadata", {}).get("provider") == "alpaca"
                        ),
                        None,
                    )
                    dataset = store.dataset(candidate["id"]) if candidate else None
                captured = spy_reference(spy_rows(dataset), start, end)
                reference = max(
                    (reference, captured), key=lambda values: max(values, default="")
                )
            reference = max(
                (reference, saved_reference), key=lambda values: max(values, default="")
            )
            report = with_comparison(report, reference)

        if (
            report != prior
            and (store.preference("paper_snapshot") or {}).get("account_key")
            == account_key
        ):
            store.set_preference(
                "paper_performance", {**report, "account_key": account_key}
            )

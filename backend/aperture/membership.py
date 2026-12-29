"""Versioned S&P rosters. Effective dates and observation times are distinct.

Public historical rosters are retrospective research evidence, not a certified
as-known archive. Never extrapolate either a current roster or a history tail.
"""

import csv
import hashlib
import io
import json
import re
from bisect import bisect_right
from datetime import UTC, date, datetime, timedelta
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

import httpx

from . import calendar
from .domain import Dataset, ResearchError, TemporaryReadFailure
from .store import Store, now

CURRENT_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
HISTORY_URL = "https://raw.githubusercontent.com/fja05680/sp500/master/S%26P%20500%20Historical%20Components.csv"
HISTORY_NOTE = "Retrospective public S&P 500 rosters: effective-date filtering is applied, but original announcement timestamps, historical security identities, delisted prices and sector histories are not certified. Not survivorship-safe."
MAX_SYMBOLS = 1500
MAX_BARS = 4_000_000


def symbols(values, *, allow_empty=False):
    result = sorted({s.strip().upper() for s in values if s.strip()})
    if (
        (not result and not allow_empty)
        or len(result) > MAX_SYMBOLS
        or any(not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,11}", s) for s in result)
    ):
        raise ResearchError(
            f"Use up to {MAX_SYMBOLS:,} US stock symbols with letters, digits, dots or hyphens."
        )
    return result


class ConstituentTable(HTMLParser):
    def __init__(self):
        super().__init__()
        self.depth = 0
        self.cell = None
        self.row = []
        self.rows = []

    def handle_starttag(self, tag, attrs):
        if tag == "table" and (self.depth or dict(attrs).get("id") == "constituents"):
            self.depth += 1
        if self.depth == 1:
            if tag == "tr":
                self.row = []
            elif tag in ("td", "th"):
                self.cell = []

    def handle_data(self, data):
        if self.depth == 1 and self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if self.depth == 1:
            if tag in ("td", "th") and self.cell is not None:
                self.row.append("".join(self.cell).strip())
                self.cell = None
            elif tag == "tr" and self.row:
                self.rows.append(self.row)
        if tag == "table" and self.depth:
            self.depth -= 1


def parse_current(text):
    parser = ConstituentTable()
    parser.feed(text)
    rows = parser.rows
    if not rows or rows[0][:3] != ["Symbol", "Security", "GICS Sector"]:
        raise ResearchError(
            "S&P 500 source table changed. Existing membership is unchanged."
        )
    members = []
    for row in rows[1:]:
        if len(row) != 8 or not re.fullmatch(r"\d{1,10}", row[6]):
            raise ResearchError(
                "S&P 500 source contains an incomplete constituent record."
            )
        symbol = symbols([row[0]])[0]
        if not row[1] or not row[2] or symbol == "SPY":
            raise ResearchError("S&P 500 source contains an invalid constituent.")
        members.append(
            {
                "symbol": symbol,
                "name": row[1],
                "sector": row[2],
                "cik": row[6].zfill(10),
                "date_added": re.search(r"\d{4}-\d{2}-\d{2}", row[5]).group(0)
                if re.search(r"\d{4}-\d{2}-\d{2}", row[5])
                else None,
            }
        )
    if not 490 <= len(members) <= 520 or len({m["symbol"] for m in members}) != len(
        members
    ):
        raise ResearchError(
            "S&P 500 roster is incomplete or duplicated; expected roughly 500 securities, including share classes."
        )
    return sorted(members, key=lambda m: m["symbol"])


def parse_history(text):
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")), strict=True)
    if reader.fieldnames != ["date", "tickers"]:
        raise ResearchError("Historical S&P 500 source format changed.")
    rosters = []
    try:
        for row in reader:
            if len(rosters) >= 15000 or None in row or not row.get("tickers"):
                raise ValueError("incomplete row")
            day = date.fromisoformat(row["date"])
            raw = row["tickers"].split(",")
            names = symbols(raw)
            if not 450 <= len(names) <= 550 or len(names) != len(raw) or "SPY" in names:
                raise ValueError("incomplete or duplicate roster")
            if (
                rosters and row["date"] <= rosters[-1]["effective"]
            ) or day > date.today():
                raise ValueError("unordered, duplicate or future date")
            rosters.append({"effective": str(day), "symbols": names})
    except (ValueError, TypeError, csv.Error) as error:
        raise ResearchError(f"Historical S&P 500 source is invalid: {error}.") from None
    if len(rosters) < 2:
        raise ResearchError("Historical membership needs at least two dated rosters.")
    return rosters


def summary(snapshot):
    if not snapshot:
        return None
    result = {k: v for k, v in snapshot.items() if k not in ("rosters", "members")}
    if snapshot["kind"] == "historical":
        result["unique_member_count"] = len(
            {s for row in snapshot["rosters"] for s in row["symbols"]}
        )
    return result


def refresh(store: Store, kind: str, client=None, *, historical_base=None):
    if kind not in ("current", "historical"):
        raise ResearchError("Choose current or historical S&P 500 membership.")
    if historical_base is not None and kind != "historical":
        raise ResearchError("Only historical S&P 500 membership can be extended.")
    url = CURRENT_URL if kind == "current" else HISTORY_URL
    owned = client is None
    client = client or httpx.Client(timeout=45, follow_redirects=False)

    def fetch(url):
        try:
            response = client.get(
                url,
                headers={
                    "User-Agent": "ApertureResearch/0.2 (local educational research)"
                },
            )
            response.raise_for_status()
        except httpx.HTTPError as error:
            source = {
                HISTORY_URL: "historical archive on GitHub",
                CURRENT_URL: "current roster on Wikipedia",
            }.get(url, "S&P announcement archive")
            reason = (
                f"HTTP {error.response.status_code}"
                if isinstance(error, httpx.HTTPStatusError)
                else "connection failed"
            )
            retryable = isinstance(error, httpx.TransportError) or (
                isinstance(error, httpx.HTTPStatusError)
                and error.response.status_code in {408, 429, 500, 502, 503, 504}
            )
            failure = TemporaryReadFailure if retryable else ResearchError
            raise failure(
                f"S&P 500 membership could not be refreshed from the {source} ({reason}). "
                "Existing snapshots are unchanged. No fallback roster was substituted."
            ) from None
        if len(response.content) > 16 * 1024 * 1024:
            raise ResearchError("Membership response exceeded the 16 MB limit.")
        return response

    try:
        captured = now()
        if kind == "historical" and historical_base is not None:
            from .membership_sources import VERSION as HISTORY_VERSION
            from .membership_sources import extend

            if (
                historical_base.get("kind") != "historical"
                or not historical_base.get("rosters")
                or historical_base.get("history_version") != HISTORY_VERSION
            ):
                raise ResearchError(
                    "Historical S&P 500 membership base cannot be extended safely."
                )
            base_rosters = list(historical_base["rosters"])
            anchor = base_rosters[-1]["effective"]
            through = calendar.latest_complete(datetime.fromisoformat(captured))
            if anchor > str(through):
                raise ResearchError(
                    "Historical S&P 500 membership base is ahead of the latest completed session."
                )
            rosters, verification, evidence = extend(base_rosters, captured, fetch)
            # Keep prior primary-event lineage without duplicating entries
            # re-parsed across the 45-day lookback window.
            prior_events = [
                e for e in historical_base.get("events", []) if e["effective"] <= anchor
            ]
            merged_events = {
                (e["effective"], e["action"], e["symbol"], e["source"]): e
                for e in [*prior_events, *verification["events"]]
            }
            merged_symbol_changes = {
                (c["effective"], c["old_symbol"], c["new_symbol"], c["source"]): c
                for c in [
                    *historical_base.get("reviewed_symbol_changes", []),
                    *verification["reviewed_symbol_changes"],
                ]
            }
            raw = json.dumps(
                {
                    "extended_from_membership_id": historical_base["id"],
                    "archive_source_digest": historical_base.get("source_digest"),
                    "evidence": evidence,
                },
                sort_keys=True,
            ).encode()
            body = {
                "kind": kind,
                "captured_at": captured,
                "source": historical_base["source"],
                "source_digest": hashlib.sha256(raw).hexdigest(),
                "knowledge_basis": historical_base.get(
                    "knowledge_basis", "retrospective_effective_dates"
                ),
                "rosters": rosters,
                "member_count": len(rosters[-1]["symbols"]),
                "coverage_start": rosters[0]["effective"],
                "coverage_end": rosters[-1]["effective"],
                "roster_count": len(rosters),
                "limitation": HISTORY_NOTE,
                **verification,
                "archive_last_change": historical_base.get(
                    "archive_last_change", anchor
                ),
                "extended_from_membership_id": historical_base["id"],
                "events": sorted(
                    merged_events.values(),
                    key=lambda e: (e["effective"], e["action"], e["symbol"]),
                ),
                "reviewed_symbol_changes": sorted(
                    merged_symbol_changes.values(),
                    key=lambda c: (c["effective"], c["old_symbol"], c["new_symbol"]),
                ),
            }
            body["id"] = hashlib.sha256(
                json.dumps(body, sort_keys=True).encode()
            ).hexdigest()[:24]
            return store.save_membership(body, raw)
        response = fetch(url)
        raw = response.content
        body = {
            "kind": kind,
            "captured_at": captured,
            "source": url,
            "source_digest": hashlib.sha256(response.content).hexdigest(),
            "knowledge_basis": "observed_current"
            if kind == "current"
            else "retrospective_effective_dates",
        }
        if kind == "current":
            from .membership_sources import current_members

            evidence = []

            def read(source):
                original = fetch(source)
                evidence.append(
                    {
                        "url": source,
                        "sha256": hashlib.sha256(original.content).hexdigest(),
                        "text": original.text,
                    }
                )
                return original.text

            captured_time = datetime.fromisoformat(captured)
            observed = str(
                captured_time.astimezone(ZoneInfo("America/New_York")).date()
            )
            members, replacements = current_members(response.text, observed, read)
            if replacements:
                raw = json.dumps(
                    {"roster": response.text, "evidence": evidence}, sort_keys=True
                ).encode()
                body.update(
                    knowledge_basis="observed_current_with_reviewed_replacements",
                    source_digest=hashlib.sha256(raw).hexdigest(),
                    reviewed_current_replacements=replacements,
                    sources=[
                        {
                            "url": url,
                            "sha256": hashlib.sha256(response.content).hexdigest(),
                        },
                        *[
                            {"url": item["url"], "sha256": item["sha256"]}
                            for item in evidence
                        ],
                    ],
                )
            previous = store.membership(kind)
            old = {m["symbol"] for m in previous["members"]} if previous else set()
            names = {m["symbol"] for m in members}
            # Current-screen decisions occur now using the latest completed
            # price session. This is never permission for a historical test.
            effective = calendar.latest_complete(captured_time)
            body.update(
                members=members,
                member_count=len(members),
                coverage_start=str(effective),
                coverage_end=str(effective),
                added=sorted(names - old) if previous else [],
                removed=sorted(old - names),
                initial=previous is None,
            )
        else:
            from .membership_sources import extend

            rosters = parse_history(response.text)
            rosters, verification, evidence = extend(rosters, captured, fetch)
            raw = json.dumps(
                {"archive": response.text, "evidence": evidence}, sort_keys=True
            ).encode()
            body.update(
                rosters=rosters,
                member_count=len(rosters[-1]["symbols"]),
                coverage_start=rosters[0]["effective"],
                coverage_end=rosters[-1]["effective"],
                roster_count=len(rosters),
                limitation=HISTORY_NOTE,
            )
            body.update(verification)
            body["source_digest"] = hashlib.sha256(raw).hexdigest()
        body["id"] = hashlib.sha256(
            json.dumps(body, sort_keys=True).encode()
        ).hexdigest()[:24]
        return store.save_membership(body, raw)
    finally:
        if owned:
            client.close()


def fresh(store, kind, *, include_paper=False):
    snapshot = (
        store.membership(kind, include_paper=True)
        if include_paper
        else store.membership(kind)
    )

    def renew():
        from .membership_sources import VERSION

        if (
            kind == "historical"
            and snapshot
            and snapshot.get("history_version") == VERSION
            and snapshot.get("rosters")
            and snapshot.get("verified_through")
            and snapshot["verified_through"] == snapshot["coverage_end"]
            and snapshot.get("id")
        ):
            return refresh(store, kind, historical_base=snapshot)
        return refresh(store, kind)

    if kind == "historical" and snapshot and not snapshot.get("history_version"):
        return refresh(store, kind)
    if (
        snapshot
        and (kind == "current" or snapshot.get("verified_through"))
        and snapshot["coverage_end"] < str(calendar.latest_complete())
    ):
        # A new completed session needs a new verification even if yesterday's
        # capture is less than 24 hours old. Otherwise daily downloads would
        # reproduce the same stale-tail failure for the most recent session.
        return renew()
    if (
        kind == "current"
        and snapshot
        and any("date_added" not in m for m in snapshot["members"])
    ):
        return refresh(store, kind)
    if kind == "current" and snapshot:
        from .membership_sources import reviewed_roster_due

        observed = str(datetime.now(ZoneInfo("America/New_York")).date())
        if reviewed_roster_due(snapshot["members"], observed):
            return refresh(store, kind)
    if snapshot and datetime.now(UTC) - datetime.fromisoformat(
        snapshot["captured_at"]
    ) < timedelta(hours=24):
        return snapshot
    return renew()


def refresh_all(store, *, historical_base=None):
    saved = {}
    try:
        for kind in ("current", "historical"):
            saved[kind] = (
                refresh(store, kind, historical_base=historical_base)
                if kind == "historical" and historical_base is not None
                else refresh(store, kind)
            )
    except ResearchError as error:
        raise ResearchError(
            "The two-source membership refresh did not complete. Any successful "
            f"capture is retained in Data; no price dataset changed. {error}"
        ) from None
    return saved


def history_slice(snapshot, start, end):
    start = max(str(start), snapshot["coverage_start"])
    end = min(str(end), snapshot["coverage_end"])
    if start > end:
        return None
    index = bisect_right([r["effective"] for r in snapshot["rosters"]], start) - 1
    return {
        **snapshot,
        "coverage_start": start,
        "coverage_end": end,
        "rosters": [r for r in snapshot["rosters"][index:] if r["effective"] <= end],
    }


def historical_names(snapshot, day):
    if snapshot is None:
        raise ResearchError(
            "This price snapshot has no supported historical S&P 500 membership "
            "for the selected dates. Download an earlier period or refresh membership."
        )
    if not snapshot["coverage_start"] <= str(day) <= snapshot["coverage_end"]:
        raise ResearchError(
            f"Historical S&P 500 membership covers {snapshot['coverage_start']} through {snapshot['coverage_end']}. In Data, use Update dataset to capture verified later membership and prices in a new snapshot, or choose dates inside this range; the last roster is never extrapolated without verified later coverage."
        )
    index = bisect_right([r["effective"] for r in snapshot["rosters"]], str(day)) - 1
    return set(snapshot["rosters"][index]["symbols"])


def weekly_current(store, day, previous_id):
    """Reconcile the completed decision session against dated primary events."""
    from .membership_sources import VERSION

    history = fresh(store, "historical")
    if history.get("history_version") != VERSION:
        history = refresh(store, "historical")
    expected = historical_names(history, day)
    current = fresh(store, "current")
    prior = store.membership("current", previous_id) if previous_id else None
    rows = {m["symbol"]: m for m in (prior or {}).get("members", [])}
    rows.update((m["symbol"], m) for m in current["members"])
    observed = {m["symbol"] for m in current["members"]}
    future = [e for e in history.get("upcoming", []) if e["effective"] > str(day)]
    # The live public table can switch before the effective session. It
    # must agree with the dated roster or a complete announced transition.
    possible = set(expected)
    for effective in sorted({e["effective"] for e in future}):
        if possible == observed:
            break
        group = [e for e in future if e["effective"] == effective]
        possible.difference_update(
            e["symbol"] for e in group if e["action"] == "Deletion"
        )
        possible.update(e["symbol"] for e in group if e["action"] == "Addition")
    if (
        observed != possible
        or expected - rows.keys()
        or current["coverage_end"] != str(day)
    ):
        raise ResearchError(
            "S&P 500 sources disagree on the completed session or lack member details. Retry preparation after the roster refresh. No orders submitted."
        )
    return {
        **current,
        "members": [rows[s] for s in sorted(expected)],
        "member_count": len(expected),
        # Retain the source of any pre-transition rows for a second review
        # during the same weekend, even if the public table has moved on.
        "weekly_previous_id": previous_id if expected - observed else current["id"],
        "weekly_history_id": history["id"],
        "upcoming": future,
    }


def resolve(store, payload, start, end, *, historical_id=None):
    # Legacy internal paper requests deliberately retain their explicitly
    # approved, frozen list. Membership refresh cannot widen an approval.
    mode = payload.get("universe", "custom")
    extra = symbols(payload.get("symbols", []), allow_empty=mode != "custom")
    if mode == "custom":
        return sorted(set(extra) | {"SPY"}), None, {}
    if mode == "sp500":
        current = fresh(store, "current")
        historical = (
            store.membership("historical", historical_id)
            if historical_id is not None
            else fresh(store, "historical")
        )
        if historical is None:
            raise ResearchError(
                "The pinned historical S&P 500 membership snapshot was not found."
            )
        history = history_slice(historical, start, end)
        names = {m["symbol"] for m in current["members"]}
        if history:
            names.update(s for row in history["rosters"] for s in row["symbols"])
        result = symbols(names | set(extra) | {"SPY"})
        return (
            result,
            {
                "kind": "combined",
                "mode": mode,
                "current": current,
                "historical": history,
                "historical_source": summary(historical),
                "additional_symbols": extra,
            },
            {},
        )
    if mode not in ("sp500_current", "sp500_historical"):
        raise ResearchError("Choose an S&P 500 universe or an explicit custom list.")
    kind = "historical" if mode == "sp500_historical" else "current"
    if kind == "historical" and historical_id is not None:
        snapshot = store.membership("historical", historical_id)
        if snapshot is None:
            raise ResearchError(
                "The pinned historical S&P 500 membership snapshot was not found."
            )
    else:
        snapshot = (
            weekly_current(store, end, payload["weekly_previous_id"])
            if kind == "current" and "weekly_previous_id" in payload
            else fresh(store, kind)
        )
    audit = {**snapshot, "mode": mode, "additional_symbols": extra}
    if kind == "historical":
        # Validate both boundaries before any stock downloads. Include the
        # roster in force at the start plus each in-range effective change.
        names = historical_names(snapshot, start) | historical_names(snapshot, end)
        for row in snapshot["rosters"]:
            if str(start) < row["effective"] <= str(end):
                names.update(row["symbols"])
        # Only the needed timeline travels with a price snapshot; the complete
        # original archive remains retrievable by its immutable membership ID.
        index = (
            bisect_right([r["effective"] for r in snapshot["rosters"]], str(start)) - 1
        )
        audit["rosters"] = [
            r for r in snapshot["rosters"][index:] if r["effective"] <= str(end)
        ]
        audit["coverage_start"], audit["coverage_end"] = str(start), str(end)
        sectors = {}
    else:
        names = {m["symbol"] for m in snapshot["members"]}
        sectors = {m["symbol"]: m["sector"] for m in snapshot["members"]}
    result = sorted(names | set(extra) | {"SPY"})
    if len(result) > MAX_SYMBOLS:
        raise ResearchError(
            "The union of historical members and extra symbols exceeds 1,500. Choose a shorter period."
        )
    return result, audit, sectors


def eligible(dataset: Dataset, decision: date):
    from .lifecycles import closed_names

    audit = dataset.metadata.get("membership")
    if not audit:
        return (
            set(dataset.metadata.get("custom_symbols", dataset.bars))
            - {"SPY"}
            - closed_names(dataset, decision)
        )
    if audit["kind"] == "combined":
        history = audit["historical"]
        if (
            history
            and history["coverage_start"] <= str(decision) <= history["coverage_end"]
        ):
            names = historical_names(history, decision)
        elif str(decision) >= audit["current"]["coverage_start"]:
            names = current_names(audit["current"], decision)
        else:
            # A current capture cannot fill the gap after the last dated row.
            names = historical_names(history, decision)
    elif audit["kind"] == "current":
        names = current_names(audit, decision)
    else:
        names = historical_names(audit, decision)
    return (
        (names | set(audit["additional_symbols"]))
        - {"SPY"}
        - closed_names(dataset, decision)
    )


def current_names(audit, decision):
    if str(decision) < audit["coverage_start"]:
        raise ResearchError(
            "This snapshot contains today's S&P 500 members, not historical membership. Download S&P 500 current and historical members in Data for a historical backtest."
        )
    captured = datetime.fromisoformat(audit["captured_at"])
    if decision > (captured + timedelta(days=7)).date():
        raise ResearchError(
            "S&P 500 roster was not yet observed or is over seven days old at this decision. Refresh membership and download a new snapshot."
        )
    return {m["symbol"] for m in audit["members"]}


MAX_LISTING_LEAD = 5


def listing_lead(member_days, quoted):
    """Roster sessions before a new listing's first regular-way trade.

    A retrospective roster can date an addition a few sessions before the new
    listing first trades. No position can be bought before that trade, so up
    to five such sessions at the start of membership need no prices. Longer
    gaps, or gaps after earlier quotes, remain missing inputs.
    """
    opening = min(quoted) if quoted else None
    leading = [day for day in member_days if opening and day < opening]
    if leading and len(leading) <= MAX_LISTING_LEAD and leading[0] == member_days[0]:
        return set(leading)
    return set()


def validate_coverage(dataset, start, end, dividend_model=None, excluded_names=None):
    audit = dataset.metadata.get("membership")
    if not audit:
        return
    if audit["kind"] == "current":
        raise ResearchError(
            "Current S&P 500 membership is for current reviews only. Download S&P 500 current and historical members for historical backtests; today's roster cannot be backdated."
        )
    if audit["kind"] == "combined":
        audit = audit["historical"]
    historical_names(audit, start)
    historical_names(audit, end)
    from .lifecycles import event_session, terminal_events

    ceased = {s: event_session(e) for s, e in terminal_events(dataset).items()}
    by_day = {s: {b.session for b in bars} for s, bars in dataset.bars.items()}
    sessions = calendar.sessions(start, end)
    roster = {day: historical_names(audit, day) for day in sessions}
    member_days = {}
    for day in sessions:
        for symbol in roster[day]:
            member_days.setdefault(symbol, []).append(day)
    lead = {
        symbol: listing_lead(days, by_day.get(symbol, set()))
        for symbol, days in member_days.items()
    }
    for day in sessions:
        from .research_data import blocked_inputs

        needed = roster[day] - (excluded_names or set())
        needed -= {s for s in needed if day in lead.get(s, ())}
        needed -= {s for s, effective in ceased.items() if effective <= day}

        blocked = blocked_inputs(
            dataset,
            needed,
            day,
            day,
            dividend_model
            or dataset.metadata.get("default_dividend_model", "pay_date"),
        )
        if blocked:
            raise ResearchError(
                "Historical S&P 500 coverage has unverified inputs for "
                + ", ".join(sorted(blocked)[:12])
                + f" on {day}. See per-stock Data reasons; these members cannot be dropped."
            )
        missing = sorted(s for s in needed if day not in by_day.get(s, set()))
        if missing:
            raise ResearchError(
                f"Historical S&P 500 coverage is incomplete on {day}: {', '.join(missing[:12])}. Departed or missing members cannot be dropped from the backtest. Supply supported historical prices/identities before running."
            )

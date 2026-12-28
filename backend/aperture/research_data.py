"""Dated research inputs, separate economic returns from payment-date cash."""

import hashlib
import json
import re
from collections import defaultdict
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from . import calendar, membership
from .action_evidence import (
    VERSION as ACTION_EVIDENCE_VERSION,
)
from .action_evidence import (
    supplement_splits,
    verified_continuation,
)
from .domain import ZERO, Bar, Dataset, ResearchError, decimal
from .lifecycles import native_ratio
from .research_overrides import ALIASES, CONFLICTS, PREDECESSORS, RENAMES
from .store import now

VERSION = "dated-research-inputs-v14-ticker-reuse"
MISSING_DIRECTORY = "Historical listing identity is unavailable in the captured directory; a raw-symbol fallback is not issuer verification."
MULTIPLE_DIRECTORY = "Multiple historical listing identities require dated issuer/share-basis verification."


def split_action(symbol, day, event):
    """Keep the dated native evidence even on a session with no price."""
    try:
        new, old = (
            (decimal(event.get("rate")), 1)
            if event["kind"] == "stock_dividends"
            else (decimal(event.get("new_rate")), decimal(event.get("old_rate")))
        )
        ratio = new / old if new > 0 and old > 0 else None
    except (ResearchError, ArithmeticError):
        ratio = None
    available = action_availability(day, event)
    return {
        "symbol": symbol,
        "date": str(day),
        "ratio": str(ratio) if ratio else None,
        "available_at": available.isoformat() if available else None,
        "source_record": event,
    }


def action_availability(day, event):
    # Dates alone use the same end-of-session convention as historical bars.
    # Publication can only delay use, never advance it before effectiveness.
    processed = max(day, date.fromisoformat(event.get("process_date") or str(day)))
    session = calendar.sessions(processed, processed + timedelta(days=10))[0]
    available = calendar.available_time(session) if event.get("process_date") else None
    if "available_at" in event:
        known = (
            datetime.fromisoformat(event["available_at"])
            if event["available_at"]
            else None
        )
        available = (
            max(calendar.available_time(session), known)
            if known and known.tzinfo
            else None
        )
    return available


def payout_class(event):
    subtype = event.get("sub_type")
    if event.get("special") is True or subtype in ("interest", "return_of_capital"):
        return "excluded"
    if event.get("special") is False and not subtype:
        return "ordinary"
    return "unknown"


def dividend_signature(symbol, day, event):
    return (
        symbol,
        day,
        decimal(event["rate"]),
        event.get("record_date"),
        event.get("payable_date"),
    )


def screen_dividends(records, set_aside, block):
    """Preserve reviewed exceptions. Never guess how many equal payments exist."""
    from .reviewed_events import distinct_dividends, single_special_dividend

    verified = {}
    for signature, group in records.items():
        cusips = {e.get("cusip") for e in group}
        if (
            len(group) == 1
            or single_special_dividend(signature, group)
            or distinct_dividends(signature, group)
            or (len(cusips) == len(group) and all(cusips))
        ):
            verified[signature] = group
            continue
        symbol, day = signature[:2]
        reason = f"{symbol} has ambiguous duplicate dividend terms on {day}. Verify distinct payments before using this input."
        for e in group:
            set_aside[e["id"]] = {
                "status": "unresolved",
                "symbol": symbol,
                "raw_symbol": e["symbol"],
                "kind": e["kind"],
                "date": str(day),
                "basis": reason,
            }
        block(symbol, day, reason)
    return verified


def distributions(rows, set_aside, conflicts, block=None):
    """Never count ambiguous terms, even when called without an issue ledger."""

    def reject(symbol, day, reason):
        raise ResearchError(reason)

    verified = screen_dividends(rows, set_aside, block or reject)
    yield from _verified_distributions(verified, set_aside, conflicts)


def _verified_distributions(rows, set_aside, conflicts):
    """One entitlement across CUSIPs, with agreement required for yield."""
    from .reviewed_events import single_special_dividend

    for signature, group in rows.items():
        symbol, day = signature[:2]
        reviewed = single_special_dividend(signature, group) if len(group) > 1 else None
        if not reviewed and len({e["cusip"] for e in group if e.get("cusip")}) < 2:
            for event in group:
                yield symbol, day, event
            continue
        matched = sorted(
            (e for e in group if e.get("cusip")),
            key=lambda e: (e["cusip"], e.get("process_date") or "", e["id"]),
        )
        primary = matched[0]
        for event in matched[1:]:
            set_aside[event["id"]] = {
                "status": "duplicate",
                "symbol": symbol,
                "raw_symbol": event["symbol"],
                "kind": event["kind"],
                "date": str(day),
                "duplicate_of": primary["id"],
                "basis": reviewed
                or "Matching distribution under multiple CUSIPs counted once.",
            }
        classes = {payout_class(e) for e in matched}
        if len(classes) > 1 or "unknown" in classes:
            conflicts.append(
                {
                    "symbol": symbol,
                    "date": str(day),
                    "ids": sorted(e["id"] for e in matched),
                    "reason": "Conflicting or unknown ordinary distribution classification across CUSIPs.",
                }
            )
            primary = {**primary, "special": None, "sub_type": None}
        yield symbol, day, primary
        for event in group:
            if not event.get("cusip"):
                yield symbol, day, event


def earlier_classifications(records, conflicts):
    """Before a delayed disagreement, use only then-visible classifications."""
    dates = {(c["symbol"], c["date"]) for c in conflicts}
    grouped = defaultdict(dict)
    for signature, rows in records.items():
        symbol, day = signature[:2]
        if (symbol, str(day)) in dates:
            grouped[symbol, day][signature] = rows

    for (symbol, day), payments in grouped.items():
        available = {
            row["id"]: action_availability(day, row)
            for rows in payments.values()
            for row in rows
        }
        # No reliable vintage for a conflicting row: keep the day unknown.
        if None in available.values():
            continue
        for until in sorted(set(available.values()), reverse=True):
            if until <= calendar.available_time(day):
                break
            visible = {
                key: [r for r in rows if available[r["id"]] < until]
                for key, rows in payments.items()
            }
            amount = None
            if all(visible.values()):
                amount = ZERO
                for _, _, row in distributions(visible, {}, []):
                    classification = payout_class(row)
                    if classification == "unknown":
                        amount = None
                        break
                    if classification == "ordinary":
                        amount += decimal(row["rate"])
            yield {
                "symbol": symbol,
                "date": str(day),
                "until": until.isoformat(),
                "ordinary": str(amount) if amount is not None else None,
            }


def ordinary_amount(bar, event, amount):
    """Accumulate only verified ordinary USD payouts. Unknown is sticky."""
    prior = bar.ordinary_dividend
    if prior is None:
        if bar.research_dividend or bar.dividend:
            return None
        prior = ZERO
    classification = payout_class(event)
    if classification == "excluded":
        return prior
    if classification == "unknown":
        return None
    return prior + amount


def unreconciled_mergers(events):
    issues = []
    # Separate cash/stock rows may be alternative elections or overlapping
    # instructions, not additive entitlements. Exact duplicates are harmless
    # for this gate; distinct economic instructions require reconciliation.
    # A vendor sometimes repeats one instruction with a later processing or
    # payment date; identical economic terms are the same entitlement.
    from .lifecycles import recipients

    merger_terms = defaultdict(set)
    for event in events:
        if event["kind"] in {"cash_mergers", "stock_mergers", "stock_and_cash_mergers"}:
            merger_terms[(event["source"], event["effective"])].add(
                (
                    event["kind"],
                    tuple(
                        sorted((s, str(r.normalize())) for s, r in recipients(event))
                    ),
                    str(decimal(event.get("cash") or 0).normalize()),
                )
            )
    for (symbol, effective), terms in merger_terms.items():
        if len(terms) > 1:
            issues.append(
                {
                    "symbol": symbol,
                    "start": effective,
                    "end": effective,
                    "kind": "action",
                    "reason": "Multiple merger instructions have unreconciled alternatives or overlapping consideration; no cash election, proration or additive recovery is assumed."
                    + (
                        " https://www.sec.gov/Archives/edgar/data/2041610/000119312525175046/d841914d8k12b.htm"
                        if symbol == "PARA"
                        else ""
                    ),
                }
            )
    return issues


def merger_issues(events):
    """Derive the same dated blockers for fresh captures and legacy events."""
    from .lifecycles import MERGERS, complete_consideration

    for event in events:
        if event.get("unpriced_consideration") or event["kind"] not in MERGERS:
            continue
        if not complete_consideration(event):
            reason = "Merger consideration lacks a verified recipient/ratio or cash amount; zero recovery is not assumed."
            if event["kind"] != "cash_mergers" and event.get("target"):
                native = event.get("source_record") or {}
                ratio = native_ratio(native)
                if ratio is None or ratio != decimal(event.get("ratio", 0)):
                    reason = "Stock merger requires positive verified acquirer_rate and acquiree_rate matching the recorded share ratio."
            yield {
                "symbol": event["source"],
                "start": event["effective"],
                "end": event["effective"],
                "kind": "action",
                "reason": reason,
            }


def input_issues(dataset):
    """Validation derived from captured evidence; never certify quote aliases alone.

    Recovering original-ticker prices does not establish that the action query
    under the later ticker covered all of the original security's distributions.
    """
    issues = list(dataset.metadata.get("input_issues", []))
    for symbol, identity in dataset.metadata.get("identity_resolution", {}).items():
        alias = identity.get("reviewed_alias") if isinstance(identity, dict) else None
        if alias and not identity.get("original_actions_reconciled"):
            issues.append(
                {
                    "symbol": symbol,
                    "start": dataset.metadata.get("download", {}).get(
                        "start", "2016-01-04"
                    ),
                    "end": str(
                        calendar.next_session(date.fromisoformat(alias["until"]))
                    ),
                    "kind": "action",
                    "reason": "Original-ticker prices were recovered, but corporate actions across that ticker transition are not fully reconciled. "
                    + alias["source"],
                }
            )
    for issue in unreconciled_mergers(dataset.metadata.get("corporate_actions", [])):
        if issue not in issues:
            issues.append(issue)
    for finding in merger_issues(dataset.metadata.get("corporate_actions", [])):
        if finding not in issues:
            issues.append(finding)
    return issues


def indexed_issues(dataset):
    if "input_issues" not in dataset.metadata:
        return None
    index = defaultdict(list)
    for issue in input_issues(dataset):
        index[issue["symbol"]].append(issue)
    return index


def blocked_inputs(dataset, names, start, end, mode="ex_date", *, issue_index=None):
    legacy = set()
    if "input_issues" not in dataset.metadata:
        legacy = set(names) & dataset.metadata.get("unavailable_symbols", {}).keys()
        if not dataset.metadata.get("corporate_actions"):
            return legacy
    issues = (
        (issue for symbol in names for issue in issue_index.get(symbol, ()))
        if issue_index is not None
        else input_issues(dataset)
    )
    return legacy | {
        issue["symbol"]
        for issue in issues
        if issue["symbol"] in names
        and issue.get("start", "0001-01-01") <= str(end)
        and issue.get("end", "9999-12-31") >= str(start)
        and not (issue["kind"] == "cash_payment" and mode != "pay_date")
    }


def security_events(portfolio, day, events, bars, model):
    """Verified contractual merger consideration; never invent a terminal price.

    Returns the recipient shares issued today, so same-day recipient
    entitlements stay with holders of record at the prior close.
    """
    from .lifecycles import complete_consideration, event_session, recipients

    issued = defaultdict(lambda: ZERO)
    for event in events:
        if (
            event["kind"]
            not in (
                "cash_mergers",
                "stock_mergers",
                "stock_and_cash_mergers",
            )
            or event_session(event) != day
        ):
            continue
        symbol = event["source"]
        quantity = portfolio.positions.get(symbol, ZERO)
        if not quantity:
            continue
        if event.get("unpriced_consideration"):
            raise ResearchError(
                f"{symbol} merger includes unlisted contingent rights ({event['unpriced_consideration']}) without a verified market value. This held position cannot be valued as cash-only."
            )
        if not complete_consideration(event):
            raise ResearchError(
                f"{symbol}: merger consideration is incomplete or invalid on {day}. A held position cannot be removed at an assumed zero recovery."
            )
        portfolio.positions.pop(symbol)
        for target, ratio in recipients(event):
            if target not in bars:
                raise ResearchError(
                    f"Missing merger consideration price: {target} on {day}."
                )
            portfolio.positions[target] = (
                portfolio.positions.get(target, ZERO) + quantity * ratio
            )
            if target != symbol:  # A same-issuer continuation keeps its record date.
                issued[target] += quantity * ratio
        if decimal(event.get("cash", "0")):
            pay = event.get("pay_date")
            if model == "pay_date" and (not pay or pay < str(day)):
                raise ResearchError(
                    f"{symbol}: verified merger cash settlement date is unavailable on {day}. Use total-return research or another period."
                )
            pay = max(pay or str(day), str(day))
            portfolio.receivables.append(
                (date.fromisoformat(pay), quantity * decimal(event["cash"]))
            )
    return dict(issued)


def _parse_pages(pages, symbols, first, last):
    output = {symbol: {} for symbol in symbols}
    for page in pages:
        for symbol, rows in page.get("bars", {}).items():
            if symbol not in output:
                raise ResearchError("Unexpected symbol in dated research prices.")
            for row in rows:
                day = (
                    datetime.fromisoformat(row["t"])
                    .astimezone(ZoneInfo("America/New_York"))
                    .date()
                )
                if not first <= day <= last:
                    continue
                if day in output[symbol]:
                    raise ResearchError(
                        f"Duplicate research price for {symbol} on {day}."
                    )
                volume = decimal(row["v"])
                if volume != volume.to_integral_value():
                    raise ResearchError(
                        f"Fractional source volume for {symbol} on {day}."
                    )
                output[symbol][day] = Bar(
                    symbol,
                    day,
                    *(decimal(row[k]) for k in ("o", "h", "l", "c")),
                    int(volume),
                    available_at=calendar.available_time(day),
                )
    return output


def action_digest(events, end):
    """Compare native terms through the same horizon, independent of paging.

    A rename can change historical ownership even if processed after the
    final quote. Include the complete rename evidence on both sides.
    """
    history = {
        key: row
        for key, row in events.items()
        if row["kind"] == "name_changes"
        or (
            row.get("ex_date")
            or row.get("effective_date")
            or row.get("process_date")
            or ""
        )
        <= end
    }
    return hashlib.sha256(json.dumps(history, sort_keys=True).encode()).hexdigest()


def action_history(api, names, first, last, base):
    from . import reviewed_events, separations
    from .historical_mergers import MERGERS
    from .providers import batch_pages

    pages, events, queried = [], {}, set()
    required = set(names)
    if base:
        required.update(base.bars)
    # Limit graph expansion and request each raw label at most once.
    for _ in range(20):
        required.update(separations.dependencies(required, first, last))
        required.update(reviewed_events.dependencies(required, first, last))
        required.update(
            r["target"]
            for s, r in MERGERS.items()
            if s in required
            and r["target"]
            and str(first) <= r["effective"] <= str(last)
        )
        for rename in RENAMES:
            if rename["old_symbol"] in required:
                required.add(rename["new_symbol"])
        required.update(
            a["quote"]
            for a in ALIASES
            if a["symbol"] in required and str(first) <= a["until"]
        )
        symbols = set(membership.symbols(s.removesuffix(".OLD") for s in required))
        pending = symbols - queried
        if not pending:
            return pages, events, queried
        queried.update(pending)
        batch = batch_pages(
            api,
            "/v1/corporate-actions",
            {
                "symbols": ",".join(sorted(pending)),
                "start": str(first - timedelta(days=90)),
                "end": str(last + timedelta(days=90)),
                "limit": 1000,
                "data_quality": "all",
            },
            "corporate_actions",
        )
        pages.extend(batch)
        for page in batch:
            for kind, items in page.get("corporate_actions", {}).items():
                for item in items:
                    key = item.get("id")
                    if not key:
                        raise ResearchError(
                            "Corporate action is missing its source identifier."
                        )
                    record = {"kind": kind, **item}
                    if key in events and events[key] != record:
                        raise ResearchError(
                            "Conflicting corporate-action records; no snapshot was published."
                        )
                    events[key] = record
        for event in events.values():
            kind = event["kind"]
            day = (
                event.get("effective_date")
                or event.get("ex_date")
                or event.get("process_date")
                or ""
            )
            if (
                kind == "name_changes"
                and event.get("old_cusip")
                and event.get("old_cusip") == event.get("new_cusip")
            ):
                required.update((event["old_symbol"], event["new_symbol"]))
            elif str(first) <= day <= str(last):
                if kind in ("stock_mergers", "stock_and_cash_mergers"):
                    symbol = event.get("acquirer_symbol")
                elif kind == "spin_offs":
                    symbol = (event.get("new_symbol") or "").removesuffix(".WI")
                else:
                    continue
                if symbol and re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,11}", symbol):
                    required.add(symbol)
    raise ResearchError("Corporate action dependencies exceed the supported depth.")


def download(
    store, payload, progress, provider=None, base=None, *, historical_id=None
):
    """Acquire raw prices with dated symbol mapping and complete event evidence."""
    from .config import PAPER_URL
    from .providers import Provider, batch_pages

    api = provider or Provider(store)
    first, last = (
        date.fromisoformat(payload["start"]),
        date.fromisoformat(payload["end"]),
    )
    if first < date(2016, 1, 4) or last > calendar.latest_complete() or first >= last:
        raise ResearchError("Choose a completed-session interval from 2016 onward.")
    try:
        names, audit, sectors = (
            membership.resolve(
                store, payload, first, last, historical_id=historical_id
            )
            if historical_id is not None
            else membership.resolve(store, payload, first, last)
        )
        progress(3, "Reading dated identities and corporate-action evidence")
        # Gather the entire action universe before building the dated identity
        # map and comparing digests. Secondary symbols never become primary ranks.
        action_pages, events, queried = action_history(api, names, first, last, base)
        # A changed or withdrawn action can affect earlier split-adjusted
        # quotes, aliases, successors and frozen listings. Rebuild from the
        # same pages as a clean capture, retaining lineage and identity guards.
        previous_snapshot = base
        if previous_snapshot and action_digest(
            events, previous_snapshot.metadata["download"]["end"]
        ) != previous_snapshot.metadata.get("action_digest"):
            progress(
                3,
                "Historical action evidence changed. Rechecking full price and action history",
            )
            base = None
        active = api.get(
            "alpaca",
            PAPER_URL + "/v2/assets",
            {"status": "active", "asset_class": "us_equity"},
            ttl=86400,
        )
        if not isinstance(active, list):
            raise ResearchError("The listing directory changed format.")
        inactive = api.get(
            "alpaca",
            PAPER_URL + "/v2/assets",
            {"status": "inactive", "asset_class": "us_equity"},
            ttl=86400,
        )
        if not isinstance(inactive, list):
            raise ResearchError("The archived listing directory changed format.")
        if any(
            not isinstance(a, dict)
            or not isinstance(a.get("symbol"), str)
            or not isinstance(a.get("id"), str)
            for a in active + inactive
        ):
            raise ResearchError(
                "The listing directory is incomplete or changed format; no snapshot was published."
            )
        listing_candidates = defaultdict(dict)
        for asset in active + inactive:
            listing_candidates[asset["symbol"]][asset.get("id", asset["symbol"])] = (
                asset
            )
        active_names = {a["symbol"] for a in active}
        # A symbol may later be reused by an unrelated issuer. Only connect a
        # rename near the indexed lifetime of that symbol, and follow links in
        # chronological order (e.g. FB -> META must not enter the older META ETF).
        original_history = (
            (audit or {}).get("historical")
            if (audit or {}).get("kind") == "combined"
            else (audit if (audit or {}).get("kind") == "historical" else None)
        )
        original_last = {}
        if original_history:
            for i, roster in enumerate(original_history["rosters"]):
                until = (
                    min(
                        last,
                        date.fromisoformat(
                            original_history["rosters"][i + 1]["effective"]
                        )
                        - timedelta(days=1),
                    )
                    if i + 1 < len(original_history["rosters"])
                    else last
                )
                for name in roster["symbols"]:
                    original_last[name] = until
        renames = sorted(
            [
                e
                for e in events.values()
                if e["kind"] == "name_changes"
                and e.get("old_cusip")
                and e.get("old_cusip") == e.get("new_cusip")
                and (
                    not original_history
                    or e["old_symbol"] not in original_last
                    or date.fromisoformat(e["process_date"])
                    <= original_last[e["old_symbol"]] + timedelta(days=7)
                )
            ],
            key=lambda e: e["process_date"],
        )
        from .security_identity import ticker_reuse

        selected = {
            m["symbol"] for m in (audit or {}).get("current", {}).get("members", [])
        }
        selected.update((audit or {}).get("additional_symbols", []))
        set_aside = ticker_reuse(renames, original_last, selected)
        reuse = {}
        for record in set_aside.values():
            reuse.setdefault(record["symbol"], record)
        renames = [e for e in renames if e["id"] not in set_aside]
        known = {(e["old_symbol"], e["new_symbol"]) for e in renames}
        renames = sorted(
            renames
            + [
                {"kind": "name_changes", "reviewed": True, **r}
                for r in RENAMES
                if (r["old_symbol"], r["new_symbol"]) not in known
            ],
            key=lambda e: e["process_date"],
        )

        def canonical(symbol, day):
            if symbol in PREDECESSORS and str(day) < PREDECESSORS[symbol][0]:
                return symbol + ".OLD"
            for alias in ALIASES:
                if (
                    symbol == alias["quote"] != alias["symbol"]
                    and str(day) <= alias["until"]
                ):
                    symbol = alias["symbol"]
                    break
            seen = set()
            after = str(day)
            for _ in range(20):
                link = next(
                    (
                        e
                        for e in renames
                        if e["old_symbol"] == symbol and e["process_date"] >= after
                    ),
                    None,
                )
                if not link:
                    return symbol
                if symbol in seen:
                    raise ResearchError("Cyclic historical ticker mapping.")
                seen.add(symbol)
                symbol = link["new_symbol"]
                after = link["process_date"]
            raise ResearchError("Historical ticker chain is too long.")

        if audit:
            audit = json.loads(json.dumps(audit))
            history = (
                audit.get("historical")
                if audit["kind"] == "combined"
                else (audit if audit["kind"] == "historical" else None)
            )
            if history:
                original_id = history.get("id")
                history["rosters"] = [
                    {
                        **r,
                        "symbols": sorted(
                            {canonical(s, r["effective"]) for s in r["symbols"]}
                        ),
                    }
                    for r in history["rosters"]
                ]
                history["identity_basis"] = {
                    "contract": VERSION,
                    "original_membership_id": original_id,
                    "same_cusip_name_changes": renames,
                }
            audit["additional_symbols"] = sorted(
                {canonical(s, last) for s in audit["additional_symbols"]}
            )
        else:
            history = None
        core_current = {
            m["symbol"] for m in (audit or {}).get("current", {}).get("members", [])
        }
        if audit and audit["kind"] == "current":
            core_current = {m["symbol"] for m in audit["members"]}
        renamed = {canonical(s, last) for s in names}
        if history:
            renamed = (
                {s for r in history["rosters"] for s in r["symbols"]}
                | core_current
                | set(audit["additional_symbols"])
                | {"SPY"}
            )
        names = membership.symbols(renamed)
        last_membership = {}
        first_membership = {}
        if history:
            for index, roster in enumerate(history["rosters"]):
                until = (
                    min(
                        last,
                        date.fromisoformat(history["rosters"][index + 1]["effective"])
                        - timedelta(days=1),
                    )
                    if index + 1 < len(history["rosters"])
                    else last
                )
                days = calendar.sessions(
                    max(first, date.fromisoformat(roster["effective"])), until
                )
                if days:
                    for symbol in roster["symbols"]:
                        first_membership.setdefault(symbol, days[0])
                        last_membership[symbol] = days[-1]
        primary_symbols = set(names)
        from .security_identity import (
            reconcile_current_listings,
            supplement_listing_directory,
        )

        current_members = {
            m["symbol"]: m for m in (audit or {}).get("current", {}).get("members", [])
        }
        if audit and audit["kind"] == "current":
            current_members = {m["symbol"]: m for m in audit["members"]}
        current_listing_audit = reconcile_current_listings(
            api, listing_candidates, current_members, first_membership
        )

        # Reviewed merger supplements also need the old listing identity, so
        # recover omitted primary listings before deriving recipient paths.
        listing_lookups = supplement_listing_directory(api, listing_candidates, names)
        custom_symbols = list(names) if not audit else None
        normalized_events = []
        dependencies = set()
        from .separations import dependencies as separation_dependencies

        dependencies.update(separation_dependencies(names, first, last))
        spin_events = []
        issues = []

        def issue(symbol, day, reason, kind="action", end=None, *, share_basis=False):
            issues.append(
                {
                    "symbol": symbol,
                    "start": str(day),
                    "end": str(end or day),
                    "kind": kind,
                    "reason": reason,
                    **({"share_basis": True} if share_basis else {}),
                }
            )

        from .historical_mergers import apply_missing
        from .historical_mergers import candidates as merger_candidates

        supplements = merger_candidates(
            names, listing_candidates, list(events.values()), first, last, api
        )
        dependencies.update(e["target"] for e in supplements if e.get("target"))
        from . import reviewed_events

        dependencies.update(reviewed_events.dependencies(names, first, last))
        displaced = reviewed_events.displaced_native()

        def excluded_native(event, raw, day, owner):
            """Reviewed rejections and displaced vendor proxies, kept in provenance."""
            reason = reviewed_events.rejected_native(event, raw, day, owner)
            later = reuse.get(raw)
            if later and owner == raw and str(day) >= later["date"]:
                reason = later["basis"]
            if reason:
                set_aside[event["id"]] = {
                    "status": "rejected",
                    "symbol": owner,
                    "raw_symbol": raw,
                    "kind": event["kind"],
                    "date": str(day),
                    "basis": reason,
                }
                return True
            if event["id"] in displaced and displaced[event["id"]] == owner:
                set_aside[event["id"]] = {
                    "status": "displaced",
                    "symbol": owner,
                    "raw_symbol": raw,
                    "kind": event["kind"],
                    "date": str(day),
                    "basis": "Superseded by a reviewed distribution with primary-source terms.",
                }
                return True
            return False

        for event in events.values():
            kind = event["kind"]
            effective = (
                event.get("ex_date")
                or event.get("effective_date")
                or event.get("process_date")
            )
            if not effective:
                raise ResearchError("Corporate action has no dated effect.")
            day = date.fromisoformat(effective)
            symbol = (
                event.get("symbol")
                or event.get("source_symbol")
                or event.get("acquiree_symbol")
                or event.get("old_symbol")
            )
            if not symbol or not first <= day <= last or kind == "name_changes":
                continue
            raw_symbol = symbol
            symbol = canonical(symbol, day)
            if symbol not in names:
                # Unmodeled conversions on non-primary paths must block a
                # held recipient, even if no primary asset traded that day.
                if raw_symbol in queried and kind not in (
                    "cash_dividends",
                    "forward_splits",
                    "reverse_splits",
                    "stock_dividends",
                ):
                    issue(
                        symbol,
                        day,
                        f"Unverified {kind} on a dependent listing.",
                        "action",
                    )
                continue
            if excluded_native(event, raw_symbol, day, symbol):
                continue
            record = {
                "id": event["id"],
                "kind": kind,
                "effective": str(day),
                "source": symbol,
                "pay_date": event.get("payable_date"),
                "source_record": event,
            }
            reviewed = verified_continuation(event, api)
            if reviewed and symbol == reviewed["symbol"]:
                normalized_events.append(
                    {
                        **record,
                        "kind": "identity_continuations",
                        "target": symbol,
                        "ratio": "1",
                        "cash": "0",
                        "reviewed_evidence": reviewed,
                    }
                )
                continue
            if kind in ("cash_mergers", "stock_mergers", "stock_and_cash_mergers"):
                target = (
                    event.get("acquirer_symbol") if kind != "cash_mergers" else None
                )
                if target:
                    target = canonical(target, day)
                    if re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,11}", target):
                        dependencies.add(target)
                    else:
                        record["unpriced_consideration"] = target
                        issue(
                            symbol,
                            day,
                            f"Merger has unlisted contingent consideration: {target}.",
                        )
                        target = None
                record.update(
                    target=target,
                    ratio="0",
                    cash=str(
                        event.get("cash_rate", event.get("rate", 0))
                        if kind != "stock_mergers"
                        else 0
                    ),
                )
                if kind != "cash_mergers":
                    ratio = native_ratio(event)
                    if ratio is None:
                        record.pop("ratio")
                    else:
                        record["ratio"] = str(ratio)
                if kind == "stock_and_cash_mergers":
                    # Never infer the cash leg from a generic rate or a default.
                    if event.get("cash_rate") in (None, ""):
                        record.pop("cash")
                    else:
                        record["cash"] = str(
                            decimal(event["cash_rate"], "Merger cash rate")
                        )
                if target == symbol and event.get("acquiree_symbol") != event.get(
                    "acquirer_symbol"
                ):
                    issue(
                        symbol,
                        day,
                        "A renamed predecessor has merger consideration requiring a separate verified price/share basis.",
                    )
                if decimal(record.get("cash", 0)) and (
                    not record["pay_date"] or record["pay_date"] < str(day)
                ):
                    issue(
                        symbol,
                        day,
                        "Merger cash payment date is unavailable.",
                        "cash_payment",
                    )
                normalized_events.append(record)
            elif kind == "spin_offs":
                child = event.get("new_symbol", "").removesuffix(".WI")
                if not child or decimal(event.get("source_rate", 0)) <= 0:
                    issue(symbol, day, "Spin-off allocation terms are incomplete.")
                    continue
                child = canonical(child, day)
                dependencies.add(child)
                record.update(
                    target=child,
                    ratio=str(
                        decimal(event["new_rate"]) / decimal(event["source_rate"])
                    ),
                )
                spin_events.append(record)
                issue(
                    symbol,
                    day,
                    "Spin-off cash-flow/share-delivery model is not supported in strict payment-date simulation.",
                    "cash_payment",
                )
            elif kind not in (
                "cash_dividends",
                "forward_splits",
                "reverse_splits",
                "stock_dividends",
            ):
                issue(symbol, day, f"Unsupported {kind.replace('_', ' ')}.")
        names = membership.symbols(
            set(names)
            | dependencies
            | (set(previous_snapshot.bars) if previous_snapshot else set())
        )
        uncovered = {s.removesuffix(".OLD") for s in names} - queried
        if uncovered:
            raise ResearchError(
                "Missing action coverage for " + ", ".join(sorted(uncovered))
            )
        issues = [i for i in issues if i["symbol"] in names]
        listing_lookups.update(
            supplement_listing_directory(
                api, listing_candidates, set(names) - listing_lookups.keys()
            )
        )

        def quote_asof(symbol):
            asof = (
                last
                if symbol in core_current
                or symbol in active_names
                or symbol not in last_membership
                else last_membership[symbol]
            )
            if (
                symbol in last_membership
                and symbol not in core_current
                and symbol not in dependencies
            ):
                asof = last_membership[symbol]
            from .separations import dependency_asof

            predecessor = PREDECESSORS.get(symbol.removesuffix(".OLD"))
            if symbol.endswith(".OLD") and predecessor:
                return date.fromisoformat(predecessor[1])
            if symbol not in primary_symbols and symbol in reviewed_asof:
                return reviewed_asof[symbol]
            return dependency_asof(symbol, primary_symbols, asof)

        reviewed_asof = reviewed_events.children_asof()

        from .historical_issuers import verify as verify_issuer

        issuer_evidence = {
            symbol: proof
            for symbol in names
            if (
                proof := verify_issuer(
                    symbol, quote_asof(symbol), api, sorted(listing_candidates[symbol])
                )
            )
            is not None
        }
        supported_listing_symbols = set()
        for symbol in names:
            rows = list(listing_candidates[symbol].values())
            if symbol in issuer_evidence:
                supported_listing_symbols.add(symbol)
            elif not rows:
                issue(
                    symbol,
                    first,
                    MISSING_DIRECTORY,
                    "identity",
                    last,
                )
            elif len(rows) > 1 and symbol != "IR":
                issue(
                    symbol,
                    first,
                    MULTIPLE_DIRECTORY,
                    "identity",
                    last,
                )
            elif any(
                r.get("class") != "us_equity"
                or r.get("exchange")
                not in ("NYSE", "NASDAQ", "AMEX", "ARCA", "BATS", "NYSEARCA")
                for r in rows
            ):
                issue(
                    symbol,
                    first,
                    "A supported US exchange listing identity could not be verified for this historical interval.",
                    "identity",
                    last,
                )
            elif symbol != "SPY" and any(
                re.search(
                    r"\b(ETF|ETN|Fund|iShares|SPDR)\b", r.get("name", ""), re.IGNORECASE
                )
                for r in rows
            ):
                issue(
                    symbol,
                    first,
                    "The listing directory identifies a fund; historical ordinary-company identity requires verification.",
                    "identity",
                    last,
                )
            else:
                supported_listing_symbols.add(symbol)
        overlap = (
            max(
                first,
                date.fromisoformat(base.metadata["download"]["end"])
                - timedelta(days=10),
            )
            if base
            else first
        )
        prior_sessions = calendar.sessions(first, overlap - timedelta(days=1))
        query_start = prior_sessions[-1] if prior_sessions else overlap
        if len(names) * len(calendar.sessions(first, last)) > membership.MAX_BARS:
            raise ResearchError("Research acquisition exceeds the 4,000,000-bar limit.")
        groups = defaultdict(list)
        frozen_quotes = set()
        from .security_identity import (
            BNY_GAP,
            DOW_GAP,
            freeze_historical_quotes,
            known_gaps,
        )

        identity = {}
        for symbol in names:
            asof = quote_asof(symbol)
            if previous_snapshot and symbol in previous_snapshot.metadata.get(
                "identity_resolution", {}
            ):
                old_identity = previous_snapshot.metadata["identity_resolution"][symbol]
                old_id = old_identity.get("listing_id")
                current_id = next(
                    (a.get("id") for a in active if a["symbol"] == symbol), None
                )
                if old_id and current_id and old_id != current_id:
                    raise ResearchError(
                        f"{symbol}: listing identity changed. Run a full historical identity review before combining prices."
                    )
            begin = query_start if base and base.bars.get(symbol) else first
            if freeze_historical_quotes(base, symbol, asof, query_start):
                frozen_quotes.add(symbol)
            else:
                groups[(str(asof), str(begin))].append(symbol)
            identity[symbol] = {
                # Historical quotes outside the overlap stay frozen, together
                # with their original-ticker evidence and unresolved action
                # gates. A recent refresh cannot certify that older history.
                **(
                    base.metadata.get("identity_resolution", {}).get(symbol, {})
                    if base and symbol in base.bars
                    else {}
                ),
                "asof": str(asof),
                "candidate_ids": sorted(listing_candidates[symbol]),
                "individual_lookup": listing_lookups.get(symbol),
                "current_listing_resolution": current_listing_audit.get(symbol),
                "historical_issuer_evidence": issuer_evidence.get(symbol),
                "listing_id": next(
                    (a.get("id") for a in active if a["symbol"] == symbol), None
                ),
                "basis": "Provider dated symbol mapping; permanent historical security identities are not certified",
            }
        bars = {symbol: {} for symbol in names}
        adjusted = {symbol: {} for symbol in names}
        acquisition = []
        for index, ((asof, begin), stocks) in enumerate(sorted(groups.items())):
            progress(
                8 + round(index / max(1, len(groups)) * 50),
                f"Downloading dated prices: {len(stocks)} symbols as of {asof}",
            )
            quote_names = {s: s.removesuffix(".OLD") for s in stocks}
            query = {
                "symbols": ",".join(quote_names.values()),
                "timeframe": "1Day",
                "start": begin,
                "end": calendar.close_time(last).isoformat(),
                "feed": "sip",
                "currency": "USD",
                "limit": 10000,
                "sort": "asc",
                "asof": asof,
            }
            raw_pages = batch_pages(
                api, "/v2/stocks/bars", {**query, "adjustment": "raw"}, "bars"
            )
            split_pages = batch_pages(
                api, "/v2/stocks/bars", {**query, "adjustment": "split"}, "bars"
            )
            raw_rows = _parse_pages(
                raw_pages, quote_names.values(), date.fromisoformat(begin), last
            )
            adj_rows = _parse_pages(
                split_pages, quote_names.values(), date.fromisoformat(begin), last
            )
            # A multi-symbol request can silently omit one of two symbols that
            # the provider links to related issuers (for example DOW with DD).
            # Request each omitted symbol alone before treating it as missing.
            for quote_name in sorted(set(quote_names.values())):
                if raw_rows[quote_name] and adj_rows[quote_name]:
                    continue
                single = {**query, "symbols": quote_name}
                for adjustment, parsed in (("raw", raw_rows), ("split", adj_rows)):
                    pages = batch_pages(
                        api,
                        "/v2/stocks/bars",
                        {**single, "adjustment": adjustment},
                        "bars",
                    )
                    rows = _parse_pages(
                        pages, [quote_name], date.fromisoformat(begin), last
                    )[quote_name]
                    if rows:
                        parsed[quote_name] = rows
                    acquisition.append(
                        {
                            "individual_retry": {**single, "adjustment": adjustment},
                            "digest": store.capture_source(
                                json.dumps(pages, sort_keys=True).encode()
                            ),
                        }
                    )
            for symbol, quote_name in quote_names.items():
                # A predecessor label keeps only quotes before its successor's
                # first session; the same ticker later denotes another issuer.
                cutoff = (
                    date.fromisoformat(PREDECESSORS[quote_name][0])
                    if symbol.endswith(".OLD") and quote_name in PREDECESSORS
                    else date.max
                )
                bars[symbol] = {
                    d: replace(b, symbol=symbol)
                    for d, b in raw_rows[quote_name].items()
                    if d < cutoff
                }
                adjusted[symbol] = {
                    d: replace(b, symbol=symbol)
                    for d, b in adj_rows[quote_name].items()
                    if d < cutoff
                }
            acquisition.append(
                {
                    "query": query,
                    "raw_digest": store.capture_source(
                        json.dumps(raw_pages, sort_keys=True).encode()
                    ),
                    "split_digest": store.capture_source(
                        json.dumps(split_pages, sort_keys=True).encode()
                    ),
                }
            )
        # The retrospective roster sometimes uses a later ticker before its
        # first trade. Recover the original traded label from reviewed evidence.
        for alias in ALIASES:
            symbol, quote_name = alias["symbol"], alias["quote"]
            until = min(last, date.fromisoformat(alias["until"]))
            alias_first = query_start if base and base.bars.get(symbol) else first
            if symbol not in bars or until < alias_first:
                continue
            query = {
                "symbols": quote_name,
                "asof": alias.get("asof", alias["until"]),
                "start": str(alias_first),
                "end": calendar.close_time(until).isoformat(),
                "timeframe": "1Day",
                "feed": "sip",
                "currency": "USD",
                "limit": 10000,
                "sort": "asc",
            }
            for adjustment, dest in (("raw", bars), ("split", adjusted)):
                pages = batch_pages(
                    api, "/v2/stocks/bars", {**query, "adjustment": adjustment}, "bars"
                )
                rows = _parse_pages(pages, [quote_name], alias_first, until)[quote_name]
                dest[symbol] = {d: b for d, b in dest[symbol].items() if d > until}
                dest[symbol].update(
                    {d: replace(b, symbol=symbol) for d, b in rows.items()}
                )
                acquisition.append(
                    {
                        "alias": alias,
                        "adjustment": adjustment,
                        "digest": store.capture_source(
                            json.dumps(pages, sort_keys=True).encode()
                        ),
                    }
                )
            identity[symbol]["reviewed_alias"] = alias
            # The original ticker's corporate actions were requested with the
            # indexed labels and mapped to this security through ``until``;
            # its split-adjusted quotes enter the same cross-check below.
            if quote_name in queried:
                identity[symbol]["original_actions_reconciled"] = True
                identity[symbol]["original_action_query"] = quote_name
        # New Ingersoll Rand (formerly GDI) is a different equity from the
        # old IR parent, which became TT. Do not use the old equity as warm-up.
        if "IR" in bars and any(
            e["old_symbol"] == "IR" and e["new_symbol"] == "TT" for e in renames
        ):
            bars["IR"] = {d: b for d, b in bars["IR"].items() if d >= date(2020, 3, 2)}
        foreign_names = {
            canonical(e["symbol"], e.get("ex_date") or e["process_date"])
            for e in events.values()
            if e["kind"] == "cash_dividends"
            and e.get("foreign")
            and not e.get("currency")
        }
        dividend_adjusted = {}
        for (asof, begin), stocks in sorted(groups.items()):
            chosen = sorted(set(stocks) & foreign_names)
            if not chosen:
                continue
            query = {
                "symbols": ",".join(chosen),
                "asof": asof,
                "start": begin,
                "end": calendar.close_time(last).isoformat(),
                "timeframe": "1Day",
                "feed": "sip",
                "currency": "USD",
                "adjustment": "dividend",
                "limit": 10000,
                "sort": "asc",
            }
            pages = batch_pages(api, "/v2/stocks/bars", query, "bars")
            dividend_adjusted.update(
                _parse_pages(pages, chosen, date.fromisoformat(begin), last)
            )
            acquisition.append(
                {
                    "dividend_unit_check": query,
                    "digest": store.capture_source(
                        json.dumps(pages, sort_keys=True).encode()
                    ),
                }
            )
        # Original-ticker sessions are checked against the same quote vintage
        # that supplied their prices, not the later listing's mapping.
        for alias in ALIASES:
            symbol, quote_name = alias["symbol"], alias["quote"]
            until = min(last, date.fromisoformat(alias["until"]))
            alias_first = query_start if base and base.bars.get(symbol) else first
            if (
                symbol not in foreign_names
                or identity.get(symbol, {}).get("reviewed_alias") != alias
                or until < alias_first
            ):
                continue
            query = {
                "symbols": quote_name,
                "asof": alias.get("asof", alias["until"]),
                "start": str(alias_first),
                "end": calendar.close_time(until).isoformat(),
                "timeframe": "1Day",
                "feed": "sip",
                "currency": "USD",
                "adjustment": "dividend",
                "limit": 10000,
                "sort": "asc",
            }
            pages = batch_pages(api, "/v2/stocks/bars", query, "bars")
            rows = _parse_pages(pages, [quote_name], alias_first, until)[quote_name]
            dividend_adjusted[symbol] = {
                **{
                    d: b
                    for d, b in dividend_adjusted.get(symbol, {}).items()
                    if d > until
                },
                **rows,
            }
            acquisition.append(
                {
                    "dividend_unit_check": query,
                    "alias": alias,
                    "digest": store.capture_source(
                        json.dumps(pages, sort_keys=True).encode()
                    ),
                }
            )
        progress(60, "Normalizing ex-date income and contractual corporate actions")
        dividend_records = defaultdict(list)
        dividend_conflicts = []
        share_actions = []
        missing_splits = defaultdict(dict)
        for event in events.values():
            kind = event["kind"]
            if kind not in (
                "cash_dividends",
                "forward_splits",
                "reverse_splits",
                "stock_dividends",
            ):
                continue
            raw_symbol = event.get("symbol")
            day = date.fromisoformat(event.get("ex_date") or event["process_date"])
            symbol = canonical(raw_symbol, day) if raw_symbol else None
            if (
                symbol not in bars
                or not first <= day <= last
                or excluded_native(event, raw_symbol, day, symbol)
            ):
                continue
            if (
                base
                and base.bars.get(symbol)
                and (day < query_start or symbol in frozen_quotes)
            ):
                continue
            bar = bars[symbol].get(day)
            if event["id"] in CONFLICTS:
                issue(symbol, day, CONFLICTS[event["id"]])
                if kind != "cash_dividends":
                    share_actions.append(
                        {
                            **split_action(symbol, day, event),
                            "ratio": None,
                            "missing_bar": bar is None,
                        }
                    )
                continue
            if kind == "cash_dividends":
                if bar is None:
                    continue
                if (
                    event.get("currency") not in (None, "", "USD")
                    or event.get("due_bill_on_date")
                    or event.get("due_bill_off_date")
                ):
                    issue(
                        symbol,
                        day,
                        "Dividend has unsupported currency or due-bill terms.",
                    )
                    continue
                signature = dividend_signature(symbol, day, event)
                dividend_records[signature].append(event)
                continue
            action = split_action(symbol, day, event)
            action["missing_bar"] = bar is None
            share_actions.append(action)
            if not action["ratio"]:
                issue(symbol, day, "Invalid split ratio.")
                continue
            ratio = decimal(action["ratio"])
            if bar is None:
                missing_splits[symbol].setdefault(day, []).append(action)
                issue(
                    symbol,
                    day,
                    "Split-day price is missing. Share terms alone cannot value the position.",
                )
            else:
                bars[symbol][day] = replace(bar, split=bar.split * ratio)
        dividend_records = screen_dividends(dividend_records, set_aside, issue)
        for symbol, day, event in _verified_distributions(
            dividend_records, set_aside, dividend_conflicts
        ):
            bar = bars[symbol][day]
            amount = decimal(event["rate"])
            pay = event.get("payable_date")
            valid_pay = bool(pay and pay >= str(day))
            if not valid_pay:
                issue(
                    symbol,
                    day,
                    "Verified dividend payment date is unavailable.",
                    "cash_payment",
                )
            if bar.dividend and valid_pay and bar.pay_date != date.fromisoformat(pay):
                issue(
                    symbol,
                    day,
                    "Separate same-day dividend payment dates require distinct entitlements.",
                    "cash_payment",
                )
                valid_pay = False
            bars[symbol][day] = replace(
                bar,
                ordinary_dividend=ordinary_amount(bar, event, amount),
                research_dividend=bar.research_dividend + amount,
                dividend=bar.dividend + amount if valid_pay else bar.dividend,
                pay_date=date.fromisoformat(pay) if valid_pay else bar.pay_date,
            )
        prior_payouts = list(
            earlier_classifications(dividend_records, dividend_conflicts)
        )
        normalized_events.extend(supplement_splits(bars, adjusted, identity, api))
        opening_income = {}
        for event in spin_events:
            day, parent, child = (
                date.fromisoformat(event["effective"]),
                event["source"],
                event["target"],
            )
            if day in bars.get(parent, {}) and day in bars.get(child, {}):
                bar = bars[parent][day]
                opening_income.setdefault(str(day), {})[parent] = str(
                    decimal(opening_income.get(str(day), {}).get(parent, 0))
                    + decimal(event["ratio"]) * bars[child][day].open
                )
                bars[parent][day] = replace(
                    bar,
                    research_distribution=bar.research_distribution
                    + decimal(event["ratio"]) * bars[child][day].close,
                )
            else:
                issue(
                    parent,
                    day,
                    f"Spin-off consideration {child} has no verified ex-date price.",
                )
        for symbol, rows in bars.items():
            gaps = missing_splits.get(symbol)
            for before, after in zip(sorted(rows), sorted(rows)[1:]):
                a, b = rows[before], rows[after]
                if before not in adjusted.get(symbol, {}) or after not in adjusted.get(
                    symbol, {}
                ):
                    issue(
                        symbol,
                        after,
                        "Split-adjusted cross-check is missing.",
                        share_basis=True,
                    )
                    continue
                pa, pb = adjusted[symbol][before].close, adjusted[symbol][after].close
                half = Decimal("0.005")
                if min(pa, pb) <= half:
                    issue(
                        symbol,
                        after,
                        "Adjusted-price precision is insufficient.",
                        share_basis=True,
                    )
                    continue
                expected = b.close * b.split / a.close
                # Compare across the gap without fabricating an executable quote.
                skipped = (
                    [
                        action
                        for day, actions in gaps.items()
                        if before < day < after
                        for action in actions
                    ]
                    if gaps
                    else []
                )
                for action in skipped:
                    expected *= decimal(action["ratio"])
                if (
                    not (pb - half) / (pa + half) - Decimal("0.00000001")
                    <= expected
                    <= (pb + half) / (pa - half) + Decimal("0.00000001")
                ):
                    issue(
                        symbol,
                        after,
                        reviewed_events.SPLIT_CONFLICT,
                        share_basis=True,
                    )
                elif skipped:
                    for action in skipped:
                        action["verified_at"] = b.available_at.isoformat()
        # A foreign flag without a currency is not permission to assume USD.
        # Compare the quoted distribution with the USD dividend-adjustment
        # series, allowing only its documented cent rounding uncertainty.
        for symbol in foreign_names:
            rows = bars.get(symbol, {})
            check = dividend_adjusted.get(symbol, {})
            for before, after in zip(sorted(rows), sorted(rows)[1:]):
                b = rows[after]
                if not b.research_dividend:
                    continue
                a = rows[before]
                if (
                    before not in check
                    or after not in check
                    or check[after].close <= Decimal(".005")
                ):
                    issue(symbol, after, "Dividend USD units could not be verified.")
                    continue
                pa, pb = check[before].close, check[after].close
                half = Decimal(".005")
                low = (a.close - b.close * (pa + half) / (pb - half)) / b.split
                high = (a.close - b.close * (pa - half) / (pb + half)) / b.split
                if not low - Decimal(".00001") <= b.research_dividend <= high + Decimal(
                    ".00001"
                ) and not reviewed_events.verified_dividend(
                    symbol, after, b.research_dividend
                ):
                    issue(
                        symbol,
                        after,
                        "Dividend amount conflicts with the USD adjusted-price evidence.",
                    )
        identity_revalidation = [
            {
                "symbol": i["symbol"],
                "prior_issue": i,
                "listing": listing_lookups.get(i["symbol"]),
                "issuer_evidence": issuer_evidence.get(i["symbol"]),
                "current_listing_resolution": current_listing_audit.get(i["symbol"]),
            }
            for i in (base.metadata.get("input_issues", []) if base else [])
            if i["kind"] == "identity"
            and i["reason"] in (MISSING_DIRECTORY, MULTIPLE_DIRECTORY)
            and i["symbol"] in supported_listing_symbols
            and (
                (
                    i["reason"] == MISSING_DIRECTORY
                    and listing_lookups.get(i["symbol"], {}).get("status") == "found"
                )
                or i["symbol"] in issuer_evidence
                or i["symbol"] in current_listing_audit
            )
        ]
        revalidated = {
            (i["symbol"], i["prior_issue"]["reason"]) for i in identity_revalidation
        }
        if base:

            def carry(field, fresh):
                def frozen(record):
                    name = record["symbol"]
                    return name in frozen_quotes or (
                        base.bars.get(name) and record["date"] < str(overlap)
                    )

                return [r for r in base.metadata.get(field, []) if frozen(r)] + [
                    r for r in fresh if not frozen(r)
                ]

            share_actions = carry("share_actions", share_actions)
            prior_payouts = carry("prior_payouts", prior_payouts)
            dividend_conflicts = carry("dividend_conflicts", dividend_conflicts)
            for key, value in base.metadata.get("set_aside_vendor_records", {}).items():
                if value.get("status") in {"duplicate", "unresolved"} and (
                    value["date"] < str(overlap) or value["symbol"] in frozen_quotes
                ):
                    set_aside[key] = value
            old_marks = {
                d: dict(m)
                for d, m in base.metadata.get("research_open_income", {}).items()
                if d < str(overlap)
            }
            for d, marks in opening_income.items():
                old_marks.setdefault(d, {}).update(
                    {
                        s: m
                        for s, m in marks.items()
                        if d >= str(overlap) or not base.bars.get(s)
                    }
                )
            opening_income = old_marks
            issues = [
                {
                    **i,
                    "end": i["end"]
                    if i["symbol"] in frozen_quotes
                    else min(i["end"], str(overlap - timedelta(days=1))),
                }
                for i in base.metadata.get("input_issues", [])
                if (base.bars.get(i["symbol"]) or i["symbol"] in frozen_quotes)
                and (i["start"] < str(overlap) or i["symbol"] in frozen_quotes)
                and not (
                    (i["symbol"], i["reason"]) in revalidated
                    and i["kind"] == "identity"
                    and i["reason"] in (MISSING_DIRECTORY, MULTIPLE_DIRECTORY)
                )
            ] + [
                {
                    **i,
                    "start": max(i["start"], str(overlap))
                    if base.bars.get(i["symbol"])
                    else i["start"],
                }
                for i in issues
                if i["symbol"] not in frozen_quotes
                and (i["end"] >= str(overlap) or not base.bars.get(i["symbol"]))
            ]
            for symbol in names:
                fresh = bars[symbol]
                if base.bars.get(symbol):
                    bars[symbol] = {
                        b.session: b for b in base.bars[symbol] if b.session < overlap
                    }
                    bars[symbol].update(
                        {d: b for d, b in fresh.items() if d >= overlap}
                    )
            normalized_events = [
                e
                for e in base.metadata.get("corporate_actions", [])
                if (base.bars.get(e["source"]) or e["source"] in frozen_quotes)
                and (e["effective"] < str(overlap) or e["source"] in frozen_quotes)
            ] + [
                e
                for e in normalized_events
                if e["source"] not in frozen_quotes
                and (e["effective"] >= str(overlap) or not base.bars.get(e["source"]))
            ]
        from .separations import apply as apply_separations

        separation_checks = []

        def separation_quotes(stocks, begin, end, asof, adjustment="raw"):
            query = {
                "symbols": ",".join(sorted(stocks)),
                "timeframe": "1Day",
                "start": str(begin),
                "end": str(end + timedelta(days=1)),
                "feed": "sip",
                "currency": "USD",
                "limit": 10000,
                "sort": "asc",
                **({"asof": asof} if asof else {}),
                "adjustment": adjustment,
            }
            pages = batch_pages(api, "/v2/stocks/bars", query, "bars")
            separation_checks.append(
                {
                    "query": query,
                    "digest": store.capture_source(
                        json.dumps(pages, sort_keys=True).encode()
                    ),
                }
            )
            return _parse_pages(pages, stocks, begin, end)

        normalized_events, separation_receipts = apply_separations(
            bars,
            identity,
            list(events.values()),
            normalized_events,
            opening_income,
            first,
            last,
            api,
            issue,
            separation_quotes,
        )
        from .historical_timing import apply_timing

        revalidated_timing_issues = []
        normalized_events = apply_timing(
            normalized_events,
            identity,
            bars,
            api,
            issue,
            revalidated=revalidated_timing_issues,
        )
        if revalidated_timing_issues:
            issues = [i for i in issues if i not in revalidated_timing_issues]
        normalized_events = apply_missing(normalized_events, supplements, bars, issue)
        # Carried vendor records later reviewed as another security's actions.
        normalized_events = [
            e
            for e in normalized_events
            if not reviewed_events.rejected_native(
                e.get("source_record") or {"id": e["id"]},
                (e.get("source_record") or {}).get("symbol")
                or (e.get("source_record") or {}).get("acquiree_symbol")
                or e["source"],
                e["effective"],
                e["source"],
            )
        ]
        quote_supplements = reviewed_events.supplement_quotes(
            bars, identity, first, last, issue, separation_quotes
        )
        normalized_events, issues, reviewed_receipts = reviewed_events.apply(
            bars,
            identity,
            normalized_events,
            opening_income,
            issues,
            first,
            last,
            api,
            issue,
        )
        receipt_ids = {r["id"] for r in reviewed_receipts}
        normalized_events = [
            e for e in normalized_events if e["id"] not in receipt_ids
        ] + reviewed_receipts
        reviewed_days = {
            (e["source"], e["effective"])
            for e in normalized_events
            if e["kind"] in ("reviewed_distributions", "reviewed_separations")
        }
        for finding in reviewed_events.implausible_share_factors(bars, reviewed_days):
            issue(*finding)
        issues = [i for i in issues if i["reason"] not in {BNY_GAP, DOW_GAP}]
        issues.extend(known_gaps(names, first, last))
        for finding in (
            *merger_issues(normalized_events),
            *unreconciled_mergers(normalized_events),
        ):
            if finding not in issues:
                issues.append(finding)
        expected_days = set(calendar.sessions(first, last))
        unavailable = {}
        for record in issues:
            unavailable.setdefault(record["symbol"], record["reason"])
        health = [
            {
                "symbol": s,
                "rows": len(r),
                "expected": len(expected_days),
                "missing_count": len(expected_days - r.keys()),
                "missing_examples": [
                    str(d) for d in sorted(expected_days - r.keys())[:10]
                ],
                "start": str(min(r)) if r else None,
                "end": str(max(r)) if r else None,
                "reason": unavailable.get(s),
            }
            for s, r in sorted(bars.items())
        ]
        provenance = {
            "contract": VERSION,
            "action_evidence_version": ACTION_EVIDENCE_VERSION,
            "reviewed_action_evidence": [
                event["reviewed_evidence"]
                for event in normalized_events
                if event.get("reviewed_evidence")
            ],
            "parent_digest": previous_snapshot.digest if previous_snapshot else None,
            "query": payload,
            "membership": audit,
            "action_symbols": sorted(queried),
            "events_digest": store.capture_source(
                json.dumps(action_pages, sort_keys=True).encode()
            ),
            "prices": acquisition,
            "identity": identity,
            "historical_issuer_evidence": issuer_evidence,
            "historical_identity_revalidation": identity_revalidation,
            "reviewed_separation_evidence": separation_receipts,
            "separation_price_checks": separation_checks,
            "reviewed_event_version": reviewed_events.VERSION,
            "set_aside_vendor_records": set_aside,
            "share_actions": share_actions,
            "dividend_conflicts": dividend_conflicts,
            "prior_payouts": prior_payouts,
            "reviewed_quote_supplements": quote_supplements,
            "research_open_income": opening_income,
            "input_issues": issues,
        }
        raw = json.dumps(provenance, sort_keys=True).encode()
        digest = hashlib.sha256(raw).hexdigest()
        meta = {
            "provider": "alpaca",
            "feed": "sip",
            "price_basis": "as_traded",
            "normalizer_version": VERSION,
            "action_symbols": sorted(queried),
            "action_digest": action_digest(events, str(last)),
            "action_evidence_version": ACTION_EVIDENCE_VERSION,
            "default_dividend_model": "ex_date",
            "custom_symbols": custom_symbols,
            "input_issues": issues,
            "unavailable_symbols": unavailable,
            "corporate_actions": normalized_events,
            "research_open_income": opening_income,
            "identity_resolution": identity,
            "historical_issuer_evidence": issuer_evidence,
            "historical_identity_revalidation": identity_revalidation,
            "reviewed_separation_evidence": separation_receipts,
            "separation_price_checks": separation_checks,
            "reviewed_event_version": reviewed_events.VERSION,
            "set_aside_vendor_records": set_aside,
            "share_actions": share_actions,
            "dividend_conflicts": dividend_conflicts,
            "prior_payouts": prior_payouts,
            "reviewed_quote_supplements": quote_supplements,
            "coverage": health,
            "membership": audit,
            "retrieved_at": now(),
            "observation_ids": list(api.observations),
            "download": {"symbols": names, "start": str(first), "end": str(last)},
            "dependency_symbols": sorted(set(names) - primary_symbols),
            "bundle_role": "prices",
            "update": {
                "parent_dataset_id": previous_snapshot.id,
                "parent_digest": previous_snapshot.digest,
                "overlap_start": str(overlap),
                "action_history_rebuilt": base is None,
                "end": str(last),
            }
            if previous_snapshot
            else None,
            "series_id": (
                previous_snapshot.metadata.get("series_id")
                if previous_snapshot
                else None
            )
            or hashlib.sha256(
                json.dumps(
                    {
                        "provider": "alpaca",
                        "name": payload.get("name", "S&P 500"),
                        "start": str(first),
                        "universe": "sp500" if audit else "custom",
                        "symbols": sorted(payload.get("symbols", [])),
                    },
                    sort_keys=True,
                ).encode()
            ).hexdigest()[:24],
        }
        dataset = Dataset(
            digest[:24],
            payload.get("name") or "S&P 500",
            "imported",
            previous_snapshot.revision + 1 if previous_snapshot else 1,
            {s: tuple(rows[d] for d in sorted(rows)) for s, rows in bars.items()},
            {s: sectors.get(s, "Unknown") for s in names},
            "Alpaca SIP · dated raw prices + primary-source action evidence"
            if any(event.get("reviewed_evidence") for event in normalized_events)
            else "Alpaca SIP · dated raw prices and corporate actions",
            digest,
            meta,
        )
        warnings = [
            membership.HISTORY_NOTE
            if audit
            else "Fixed-list exploratory research; membership history is not certified.",
            "Total-return research reinvests known ex-date distributions at the close. Payment-date cash simulation is a separate stricter mode. Missing prices, ambiguous effective inputs and unsupported terms remain blockers for the affected dates.",
            "Dated ticker mapping and same-CUSIP renames preserve departed companies; original identities/announcement vintages are not certified.",
        ]
        progress(78, "Saving dated research inputs and shared snapshot blocks")
        return store.save_dataset(dataset, raw, warnings)
    except ResearchError:
        raise
    except (KeyError, TypeError, ValueError):
        raise ResearchError(
            "The provider returned incomplete or malformed dated prices/actions. No research snapshot was published; existing snapshots are unchanged."
        ) from None
    finally:
        if provider is None:
            api.close()

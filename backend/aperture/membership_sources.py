"""Bridge a retrospective roster archive with primary effective-date evidence.

This is still retrospective research, not a licensed/as-known index feed. A
matching endpoint alone is insufficient: dated intervening events are required.
"""

import hashlib
import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

from . import calendar
from .domain import ResearchError

PRESS_URL = "https://press.spglobal.com/index.php?keywords=S%26P+500&l=100&s=2429"
RENAME_URL = "https://ir.skydance.com/news-releases/news-release-details/paramount-completes-acquisition-warner-bros-discovery-creating"
# Reviewed issuer evidence. This changes membership ticker labels only; it does
# not splice price series, infer security identity, or account for the merger.
SYMBOL_CHANGES = [("2026-10-06", "PSKY", "SKYD", RENAME_URL)]
VERSION = "primary-events-v3"

# The whole observed roster matched these dated replacements against the
# independently published SPY and IVV equity holdings. Apply them only to
# that roster and recheck the original S&P notices on every use.
REVIEWED_ROSTER_DIGEST = (
    "3e6637b144b33e4935018c1675604cda903b70fddfb86c25f83c1e88bda90065"
)
REVIEWED_ROSTER_REPLACEMENTS = (
    {
        "effective": "2026-12-02",
        "removed": "AES",
        "symbol": "SN",
        "name": "SharkNinja",
        "sector": "Consumer Discretionary",
        "cik": "0001957132",
        "issuer_source": "https://www.sec.gov/Archives/edgar/data/1957132/000195713226000056/R1.htm",
        "source": "https://press.spglobal.com/2026-11-23-SharkNinja-Set-to-Join-S-P-500-Others-to-Join-S-P-MidCap-400-and-S-P-SmallCap-600",
    },
    {
        "effective": "2026-12-04",
        "removed": "TECH",
        "symbol": "RKT",
        "name": "Rocket Companies",
        "sector": "Financials",
        "cik": "0001805284",
        "issuer_source": "https://www.sec.gov/Archives/edgar/data/1805284/000162828026068434/R1.htm",
        "source": "https://press.spglobal.com/2026-12-01-Rocket-Companies-Set-to-Join-S-P-500",
    },
)
# A separately announced rebalance takes effect on this date.
NEXT_REBALANCE = "2026-12-21"


def reviewed_roster_due(members, observed):
    if observed < REVIEWED_ROSTER_REPLACEMENTS[0]["effective"]:
        return False
    payload = "\n".join(sorted(member["symbol"] for member in members))
    return hashlib.sha256(payload.encode()).hexdigest() == REVIEWED_ROSTER_DIGEST


class Document(HTMLParser):
    """Read ordinary announcement tables and release links, never executable HTML."""

    def __init__(self):
        super().__init__()
        self.links, self.rows, self.text = [], [], []
        self.row = self.cell = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a":
            self.links.append(attrs.get("href", ""))
        elif tag == "tr":
            self.row = []
        elif tag in ("td", "th"):
            self.cell = []

    def handle_data(self, value):
        self.text.append(value)
        if self.cell is not None:
            self.cell.append(value)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None:
            if self.row is not None:
                self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.rows.append(self.row)
            self.row = None


def document(text):
    parsed = Document()
    parsed.feed(text)
    return parsed


def effective_day(value):
    value = re.sub(r"\bSept\b", "Sep", value).replace(".", "")
    value = re.sub(r"\s+", " ", value).strip()
    for fmt in ("%b %d, %Y", "%B %d, %Y", "%Y-%m-%d"):
        try:
            return str(datetime.strptime(value, fmt).date())
        except ValueError:
            pass
    raise ResearchError(f"S&P announcement has an unsupported effective date: {value}.")


def announcement_events(text, source):
    rows = document(text).rows
    events = []
    for row in rows:
        while row and not row[-1]:
            row = row[:-1]
        if "S&P 500" not in row:
            continue
        if (
            len(row) != 6
            or row[1] != "S&P 500"
            or row[2] not in ("Addition", "Deletion")
        ):
            raise ResearchError(
                f"S&P 500 announcement table changed at {source}; membership was not extended."
            )
        if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,11}", row[4]) or row[4] == "SPY":
            raise ResearchError("S&P announcement contains an invalid stock symbol.")
        events.append(
            {
                "effective": effective_day(row[0]),
                "action": row[2],
                "symbol": row[4],
                "source": source,
            }
        )
    return events


def current_members(text, observed, read):
    """Apply only corroborated replacements to the identified lagging roster."""
    from .membership import parse_current

    members = parse_current(text)
    if not reviewed_roster_due(members, observed):
        return members, []
    if observed >= NEXT_REBALANCE:
        raise ResearchError(
            "The public S&P 500 roster still predates the December 21 rebalance. "
            "Refresh after the constituent table is updated."
        )
    roster = {member["symbol"]: member for member in members}
    applied = []
    for change in REVIEWED_ROSTER_REPLACEMENTS:
        day, old, new = change["effective"], change["removed"], change["symbol"]
        if day > observed:
            break
        url = change["source"]
        events = {
            (e["effective"], e["action"], e["symbol"])
            for e in announcement_events(read(url), url)
        }
        if (
            (day, "Deletion", old) not in events
            or (day, "Addition", new) not in events
            or old not in roster
            or new in roster
        ):
            raise ResearchError(
                f"S&P did not confirm the reviewed {old} → {new} replacement on {day}."
            )
        del roster[old]
        roster[new] = {
            "symbol": new,
            "name": change["name"],
            "sector": change["sector"],
            "cik": change["cik"],
            "date_added": day,
        }
        applied.append(change)
    return [roster[symbol] for symbol in sorted(roster)], applied


def extend(rosters, captured, fetch):
    """Return a reconciled timeline and every raw response used as evidence."""
    from .membership import CURRENT_URL

    anchor = rosters[-1]["effective"]
    observed = str(
        datetime.fromisoformat(captured).astimezone(ZoneInfo("America/New_York")).date()
    )
    through = calendar.latest_complete(datetime.fromisoformat(captured))
    evidence = {}

    def read(url):
        if url not in evidence:
            response = fetch(url)
            evidence[url] = {
                "url": url,
                "sha256": hashlib.sha256(response.content).hexdigest(),
                "text": response.text,
            }
            if sum(len(e["text"]) for e in evidence.values()) > 16 * 1024 * 1024:
                raise ResearchError("Membership evidence exceeded the 16 MB limit.")
        return evidence[url]["text"]

    current, current_replacements = current_members(read(CURRENT_URL), observed, read)
    # Announcements can precede their effective dates. Include a look-back and
    # prove the listing reaches it; never assume a truncated first page is complete.
    cutoff = date.fromisoformat(anchor) - timedelta(days=45)
    links = set()
    for offset in range(0, 500, 100):
        page = document(read(PRESS_URL + f"&o={offset}"))
        releases = {
            url: date.fromisoformat(match[1])
            for url in page.links
            if (
                match := re.match(
                    r"^https://press\.spglobal\.com/(\d{4}-\d{2}-\d{2})-", url
                )
            )
        }
        if not releases:
            raise ResearchError(
                "S&P announcement listing changed; membership was not extended."
            )
        links.update(
            url
            for url, day in releases.items()
            if cutoff <= day and str(day) <= observed
        )
        if min(releases.values()) <= cutoff:
            break
    else:
        raise ResearchError(
            "S&P announcements do not reach the historical anchor within 500 releases."
        )

    events = []
    upcoming = []
    for url in sorted(links):
        parsed = announcement_events(read(url), url)
        # A release explicitly about an S&P 500 change must have a supported
        # table. Do not silently ignore prose-only or newly formatted changes.
        if (
            re.search(
                r"(?:Join|Added|Changes|Replace).*S-P-500|S-P-500.*(?:Changes|Replace)",
                url,
                re.IGNORECASE,
            )
            and not parsed
        ):
            raise ResearchError(
                f"No supported effective-date table in S&P announcement: {url}"
            )
        events.extend(e for e in parsed if anchor < e["effective"] <= observed)
        upcoming.extend(e for e in parsed if e["effective"] > observed)
    for day, old, new, url in SYMBOL_CHANGES:
        if anchor < day <= observed:
            events.extend(
                {"effective": day, "action": action, "symbol": symbol, "source": url}
                for action, symbol in [("Deletion", old), ("Addition", new)]
            )

    grouped = defaultdict(dict)
    for event in events:
        key = (event["action"], event["symbol"])
        grouped[event["effective"]][key] = event
    result = list(rosters)
    names = set(result[-1]["symbols"])
    for day, group in sorted(grouped.items()):
        added = {s for a, s in group if a == "Addition"}
        removed = {s for a, s in group if a == "Deletion"}
        if added & names or removed - names or added & removed:
            raise ResearchError(
                f"S&P dated changes conflict with the archive on {day}; no history was guessed."
            )
        names = (names - removed) | added
        if not 490 <= len(names) <= 520:
            raise ResearchError(
                f"Reconstructed S&P roster has an implausible size on {day}."
            )
        result.append({"effective": day, "symbols": sorted(names)})
    current_names = {m["symbol"] for m in current}
    # Some public tables switch ahead of the open. Accept only an exact
    # announced transition, without moving its effective date into history.
    # Monday before the open can still show Friday's verified close.
    through_names = next(
        (set(r["symbols"]) for r in reversed(result) if r["effective"] <= str(through)),
        None,
    )
    ahead = set(names)
    if names != current_names:
        for day in sorted({e["effective"] for e in upcoming}):
            additions = {
                e["symbol"]
                for e in upcoming
                if e["effective"] == day and e["action"] == "Addition"
            }
            deletions = {
                e["symbol"]
                for e in upcoming
                if e["effective"] == day and e["action"] == "Deletion"
            }
            if additions & ahead or deletions - ahead or additions & deletions:
                break
            ahead = (ahead - deletions) | additions
            if ahead == current_names:
                break
    if ahead != current_names and through_names != current_names:
        raise ResearchError(
            "Dated S&P changes do not reconcile with the observed current roster. "
            f"History-only: {', '.join(sorted(names - current_names)) or 'none'}; "
            f"current-only: {', '.join(sorted(current_names - names)) or 'none'}. Membership was not extended."
        )
    result = [r for r in result if r["effective"] <= str(through)]
    return (
        result,
        {
            "history_version": VERSION,
            "upcoming": sorted(
                [*upcoming, *(e for e in events if e["effective"] > str(through))],
                key=lambda e: (e["effective"], e["action"], e["symbol"]),
            ),
            "coverage_end": str(through),
            "verified_through": str(through),
            "last_change": result[-1]["effective"],
            "archive_last_change": anchor,
            "verification_basis": "Primary effective-date announcements, reviewed ticker changes and exact reconciliation with the current roster; retrospective, not a certified complete index feed."
            if not current_replacements
            else "Primary effective-date announcements and exact reconciliation with the public roster after holdings-corroborated, reviewed replacements; retrospective, not a certified complete index feed.",
            "events": sorted(
                events, key=lambda e: (e["effective"], e["action"], e["symbol"])
            ),
            "reviewed_symbol_changes": [
                {
                    "effective": d,
                    "old_symbol": old,
                    "new_symbol": new,
                    "source": url,
                    "reviewed_on": "2026-11-04",
                }
                for d, old, new, url in SYMBOL_CHANGES
                if anchor < d <= observed
            ],
            "reviewed_current_replacements": current_replacements,
            "sources": [
                {"url": e["url"], "sha256": e["sha256"]} for e in evidence.values()
            ],
        },
        list(evidence.values()),
    )

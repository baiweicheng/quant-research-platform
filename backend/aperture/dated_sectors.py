"""Point-in-time constituents-page revisions for Sector Peer Catch-up."""

import calendar as month_calendar
import gzip
import hashlib
import json
import re
import time
from bisect import bisect_right
from collections import defaultdict
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from functools import lru_cache
from importlib.resources import files

import httpx

from . import calendar
from .domain import ResearchError
from .sectors import LABELS
from .store import decode

SEED_END = date(2023, 12, 29)
SEED_DIGEST = "51d71186728ee50fe502a271127c698c332b48023a9fcf171baf42f6d95063ab"
PROVIDER = "dated_sector_history"
VERSION = "monthly-wikipedia-revisions-v1"
WIKI = "https://en.wikipedia.org/w/api.php"
TITLE = "List of S&P 500 companies"
SOURCE = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
RETRY_DELAYS = (5, 10, 20)
MAX_RETRY_WAIT = 60
NEEDS_HISTORY = (
    "Dated sector history is required through the last session. "
    "In Data, select Update dataset for this Research snapshot."
)
NOTE = (
    "Dated sector and issuer labels use archived monthly S&P 500 constituent page revisions. "
    "Only a revision published by the decision cutoff can supply an issuer or sector. "
    "Archived public classifications can lag changes and do not certify index membership."
)
WIKI_SECTORS = {*LABELS, "Telecommunication Services", "Telecommunications Services"}


@lru_cache(maxsize=1)
def development_archive():
    packed = (
        files("aperture")
        .joinpath("peer_catchup_sectors_through_2023.json.gz")
        .read_bytes()
    )
    if hashlib.sha256(packed).hexdigest() != SEED_DIGEST:
        raise ResearchError(
            "The bundled pre-2024 sector archive failed its integrity check."
        )
    return tuple(json.loads(gzip.decompress(packed)))


def historical_market(metadata):
    membership = metadata.get("membership") or {}
    return membership.get("kind") == "historical" or (
        membership.get("kind") == "combined" and bool(membership.get("historical"))
    )


def require_coverage(kind, metadata, end):
    if kind == "synthetic":
        return
    if not historical_market(metadata):
        raise ResearchError(
            "This strategy needs a dated S&P 500 Research snapshot. "
            "A custom list or current-only snapshot cannot run it."
        )
    if end > SEED_END and str(end) > metadata.get(PROVIDER, {}).get("through", ""):
        raise ResearchError(NEEDS_HISTORY)


def require_inputs(dataset, end):
    require_coverage(dataset.kind, dataset.metadata, end)
    if (
        dataset.kind != "synthetic"
        and end > SEED_END
        and dataset.dated_sector_history is None
    ):
        raise ResearchError(NEEDS_HISTORY)


class SectorTimeline:
    def __init__(self, records):
        self.labels_by_symbol = defaultdict(list)
        previous = {}
        for record in records:
            when = datetime.fromisoformat(record["timestamp"])
            for symbol, label in record["rows"].items():
                if previous.get(symbol) != label:
                    self.labels_by_symbol[symbol].append((when, tuple(label)))
                    previous[symbol] = label

    def at(self, cutoff):
        result = {}
        for symbol, versions in self.labels_by_symbol.items():
            index = bisect_right(versions, cutoff, key=lambda row: row[0]) - 1
            if index >= 0:
                result[symbol] = versions[index][1]
        return result


def page_rows(wikitext):
    for match in re.finditer(r"(?ms)^\{\|[^\n]*\n(.*?)^\|\}", wikitext):
        table = match[1]
        header = table[:1200]
        if "CIK" not in header or "Sector" not in header:
            continue
        headings = [
            name.strip()
            for line in header.splitlines()
            if line.startswith("!")
            for name in line[1:].split("!!")
        ]
        symbol_column = next(
            (
                i
                for i, name in enumerate(headings)
                if re.search(r"\bSymbol\b", name, re.IGNORECASE)
            ),
            0,
        )
        identity_column = next(
            (i for i, name in enumerate(headings) if re.search(r"\bCIK\b", name)),
            None,
        )
        records = {}
        for row in re.split(r"(?m)^\|-.*\n", table):
            row = re.sub(
                r"<!--.*?-->|<ref\b[^>]*>.*?</ref>|<ref\b[^>]*/>",
                "",
                row,
                flags=re.DOTALL | re.IGNORECASE,
            )
            row = re.sub(r"(?m)^\|(?![|}+-])", "||", row).strip()
            if not row.startswith("||"):
                continue
            cells = [x.strip() for x in row[2:].split("||")]
            sectors = [
                (i, label) for i, label in enumerate(cells) if label in WIKI_SECTORS
            ]
            if len(sectors) != 1:
                continue
            sector_index, sector = sectors[0]
            if symbol_column >= len(cells):
                continue
            ticker = re.sub(
                r"\{\{[^|{}]+\|([^|{}]+)(?:\|[^{}]*)?\}\}", r"\1", cells[symbol_column]
            ).strip()
            ticker = re.sub(r"\[\[(?:[^\]|]+\|)?([^\]|]+)\]\]", r"\1", ticker)
            linked = re.search(r"(?i)\bCIK=(\d+)\b", " ".join(cells[:sector_index]))
            cik_column = (
                identity_column if identity_column is not None else sector_index + 4
            )
            unlinked = (
                re.search(r"\b\d{4,10}\b", cells[cik_column])
                if len(cells) > cik_column
                else None
            )
            cik = linked[1] if linked else unlinked[0] if unlinked else None
            if not cik or not re.fullmatch(r"[A-Z][A-Z0-9.-]*", ticker):
                continue
            if sector in {"Telecommunication Services", "Telecommunications Services"}:
                sector = "Communication Services"
            records[ticker] = [sector, str(int(cik))]
        if 480 <= len(records) <= 550:
            return records
    raise ResearchError(
        "The dated sector source did not contain a complete constituents table. "
        "No new snapshot was saved."
    )


def checkpoints(end):
    """Use the latest public revision by each month-end and the final close."""
    for year in range(SEED_END.year + 1, end.year + 1):
        for month in range(1, 13):
            first = date(year, month, 1)
            if first > end:
                return
            last = date(year, month, month_calendar.monthrange(year, month)[1])
            if last < end:
                yield datetime(year, month, last.day, 23, 59, 59, tzinfo=UTC)
            else:
                yield calendar.available_time(end)


def _retry_delay(response, fallback):
    retry_after = response.headers.get("Retry-After", "")
    try:
        if retry_after.isdecimal():
            return max(fallback, int(retry_after))
        if retry_after:
            retry_at = parsedate_to_datetime(retry_after)
            if retry_at.tzinfo is not None:
                return max(fallback, (retry_at - datetime.now(UTC)).total_seconds())
    except (ValueError, OverflowError):
        pass
    return fallback


def revision(client, cutoff, on_wait=None):
    params = {
        "action": "query",
        "prop": "revisions",
        "format": "json",
        "formatversion": 2,
        "titles": TITLE,
        "rvstart": cutoff.isoformat(),
        "rvlimit": 1,
        "rvprop": "ids|timestamp|content",
        "rvslots": "main",
    }
    try:
        response = client.get(WIKI, params=params)
        for fallback in RETRY_DELAYS:
            if response.status_code not in (429, 503):
                break
            delay = _retry_delay(response, fallback)
            if delay > MAX_RETRY_WAIT:
                break
            if on_wait is not None:
                on_wait(delay)
            time.sleep(delay)
            response = client.get(WIKI, params=params)
        response.raise_for_status()
        data = response.json()["query"]["pages"][0]["revisions"][0]
        when = datetime.fromisoformat(data["timestamp"])
        if when.tzinfo is None or when > cutoff:
            raise ValueError("Revision is outside the request cutoff")
        article = data["slots"]["main"]["content"]
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (429, 503):
            raise ResearchError(
                f"Wikimedia is temporarily unavailable for {cutoff.date()} "
                f"(HTTP {exc.response.status_code}). Retry in Data later to resume "
                "from the saved revisions."
            ) from exc
        raise ResearchError(
            f"Wikimedia returned HTTP {exc.response.status_code} for dated sectors "
            f"on {cutoff.date()}. Retry in Data."
        ) from exc
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
        raise ResearchError(
            f"Dated sectors could not be retrieved for {cutoff.date()}. Retry in Data."
        ) from exc
    return {
        "revid": data["revid"],
        "timestamp": data["timestamp"],
        "article_sha256": hashlib.sha256(article.encode()).hexdigest(),
        "rows": page_rows(article),
    }


def attach(store, identifier, progress, *, refresh=False, client=None):
    """Derive a price-identical Research snapshot with pinned sector evidence."""
    owned = client is None
    client = client or httpx.Client(
        timeout=30,
        headers={"User-Agent": "Aperture Research dated sector classifications/1.0"},
    )
    try:
        return _attach(store, identifier, progress, client, refresh)
    finally:
        if owned:
            client.close()


def _attach(store, identifier, progress, client, refresh):
    with store.connect() as db:
        saved = db.execute(
            "SELECT body FROM datasets WHERE id=?", (identifier,)
        ).fetchone()
        if saved is None:
            raise ResearchError("Choose an available S&P 500 Research snapshot.")
        parent = decode(saved[0])
    summary = parent["summary"]
    metadata = summary.get("metadata", {})
    if summary["kind"] != "imported" or not historical_market(metadata):
        raise ResearchError("Choose an available S&P 500 Research snapshot.")
    end = date.fromisoformat(summary["end"])
    current = metadata.get(PROVIDER, {})
    if end <= SEED_END or (
        not refresh
        and current.get("version") == VERSION
        and current.get("through", "") >= str(end)
    ):
        return summary
    captures = {}
    months = list(checkpoints(end))
    seed_last = datetime.fromisoformat(development_archive()[-1]["timestamp"])
    for index, cutoff in enumerate(months):
        day = cutoff.date()
        percent = 10 + (80 * index // len(months))
        progress(percent, f"Checking dated sectors through {day}")
        key = f"{VERSION}:{cutoff.isoformat()}"
        cached = (
            None
            if refresh and index == len(months) - 1
            else store.cached(PROVIDER, key, 365 * 86400)
        )
        if cached:
            record, _ = cached
        else:
            record = revision(
                client,
                cutoff,
                lambda delay, percent=percent, day=day: progress(
                    percent,
                    f"Wikimedia asked us to wait. Retrying {day} in {delay:.0f} seconds.",
                ),
            )
            store.observe(PROVIDER, key, json.dumps(record, sort_keys=True).encode())
        when = datetime.fromisoformat(record["timestamp"])
        if seed_last < when <= cutoff:
            captures[record["revid"]] = record
    records = sorted(
        captures.values(), key=lambda row: (row["timestamp"], row["revid"])
    )
    raw = json.dumps(records, sort_keys=True, separators=(",", ":")).encode()
    digest = hashlib.sha256(raw).hexdigest()
    if (current.get("sha256"), current.get("version"), current.get("through")) == (
        digest,
        VERSION,
        str(end),
    ):
        try:
            load_extension(store, metadata)
        except ResearchError:
            pass  # Reattach the verified capture if the old observation is missing.
        else:
            return summary
    if current and current.get("sha256") != digest:
        # These inputs were prepared against a different dated issuer archive.
        from . import annual_signal_data, insider_data, patient_holders_data

        metadata = {
            key: value
            for key, value in metadata.items()
            if key
            not in {
                annual_signal_data.PROVIDER,
                insider_data.PROVIDER,
                patient_holders_data.PROVIDER,
            }
        }
    source_identity = json.dumps(
        {
            "parent": summary["digest"],
            "dated_sectors": digest,
            "through": str(end),
            "version": VERSION,
        },
        sort_keys=True,
    ).encode()
    observation_id = store.observe(PROVIDER, f"snapshot:{digest}", raw)
    metadata = {
        **metadata,
        PROVIDER: {
            "version": VERSION,
            "through": str(end),
            "observation_id": observation_id,
            "sha256": digest,
            "source": SOURCE,
            "revision_count": len(records),
            "seed_sha256": SEED_DIGEST,
        },
    }
    return store.save_metadata_snapshot(
        identifier,
        hashlib.sha256(source_identity).hexdigest(),
        parent["sectors"],
        metadata,
        source_identity,
        NOTE,
    )


def load_extension(store, metadata):
    info = metadata.get(PROVIDER)
    if not info:
        return ()
    with store.connect() as db:
        row = db.execute(
            "SELECT body, digest FROM observations WHERE id=? AND provider=?",
            (info["observation_id"], PROVIDER),
        ).fetchone()
        if row is None or row["digest"] != info["sha256"]:
            raise ResearchError(
                "The pinned dated sector archive is missing. Refresh dated sectors in Data."
            )
        raw = (
            store._read_blob(db, row["digest"])
            if row["body"].startswith(b"@blob:")
            else gzip.decompress(row["body"])
        )
    if hashlib.sha256(raw).hexdigest() != info["sha256"] or info["version"] != VERSION:
        raise ResearchError(
            "The pinned dated sector archive failed its integrity check."
        )
    return tuple(json.loads(raw))

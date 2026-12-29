"""Original annual share counts and assets from pinned SEC observations."""

import gzip
import hashlib
import json
import re
from collections import defaultdict
from datetime import date, timedelta
from functools import lru_cache
from importlib.resources import files
from math import isfinite

from . import calendar
from .dated_sectors import SEED_END
from .domain import ResearchError

SHARES_SEED = "0880ca4a9a547c310c0127342e033240ec263f6f15a3ef1700bd06b6d1ed2e18"
CU = re.compile(r"/companyfacts/CIK(\d{10})\.json\?\{\}$")
ACCESSION = re.compile(r"\d{10}-\d{2}-\d{6}")
SHARE_TAGS = (
    "CommonStockSharesOutstanding",
    "WeightedAverageNumberOfDilutedSharesOutstanding",
    "WeightedAverageNumberOfSharesOutstandingBasic",
)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def seed_file(name, expected):
    raw = files("aperture").joinpath(name).read_bytes()
    if digest(raw) != expected:
        raise ResearchError("The bundled SEC Research data failed its integrity check.")
    return gzip.decompress(raw)


@lru_cache(maxsize=1)
def seed_shares():
    # The archived raw annual share observations are shared by both Research recipes.
    return json.loads(seed_file("insider_shares_through_2023.json.gz", SHARES_SEED))


def available_after(filed):
    return calendar.sessions(filed + timedelta(days=1), filed + timedelta(days=10))[0]


def annual_shares(source, end, *, after=SEED_END):
    """Retain same-accession year-end assets and original outstanding/annual shares."""
    grouped = defaultdict(lambda: defaultdict(set))
    facts = source.get("facts", {}).get("us-gaap", {})
    for tag in ("Assets", *SHARE_TAGS):
        unit = "USD" if tag == "Assets" else "shares"
        for row in facts.get(tag, {}).get("units", {}).get(unit, ()):
            filed, period, accession = (
                row.get(k, "") for k in ("filed", "end", "accn")
            )
            if not (
                str(after) < filed <= str(end)
                and "1900-01-01" <= period <= filed
                and row.get("form") in ("10-K", "10-K/A")
                and ACCESSION.fullmatch(accession)
            ):
                continue
            start = row.get("start")
            instant = tag in ("Assets", SHARE_TAGS[0])
            if bool(start) == instant:
                continue
            if (
                start
                and not 330
                <= (date.fromisoformat(period) - date.fromisoformat(start)).days
                <= 400
            ):
                continue
            amount = row.get("val")
            if isinstance(amount, (int, float)) and isfinite(amount):
                grouped[filed, period, accession][tag].add((start, float(amount)))
    output = []
    for (filed, period, accession), values in sorted(grouped.items()):
        assets = values["Assets"]
        if len(assets) != 1:
            continue
        ((_, amount),) = assets
        if amount <= 0:
            continue
        for tag in SHARE_TAGS:
            candidates = values[tag]
            if len(candidates) != 1:
                continue
            ((_, count),) = candidates
            if count > 0:
                output.append([filed, period, accession, count, amount])
            break
    return output


def filed_extension(store, pinned, issuers, end, *, collect=None, include_shares=True):
    if not pinned:
        raise ResearchError(
            "Refresh SEC financial data for this Research snapshot before running this strategy."
        )
    shares = {}
    source_digests = {}
    with store.connect() as db:
        rows = db.execute(
            "SELECT id, resource, digest FROM observations WHERE provider='sec' "
            "AND resource LIKE '%/companyfacts/CIK%.json?{}'"
        )
        for item in rows:
            match = CU.search(item["resource"])
            if not match or item["id"] not in pinned:
                continue
            issuer = match[1].lstrip("0")
            if issuer not in issuers:
                continue
            if issuer in source_digests and source_digests[issuer] != item["digest"]:
                raise ResearchError(
                    "This snapshot has conflicting SEC observations for an issuer. Refresh SEC financial data."
                )
            content = observation_bytes(store, db, item)
            facts = json.loads(content)
            if str(facts.get("cik")).lstrip("0") != issuer:
                raise ResearchError(
                    "An original SEC companyfacts capture has an inconsistent issuer."
                )
            if collect is not None:
                collect(issuer, facts)
            if include_shares:
                shares[issuer] = annual_shares(facts, end)
            source_digests[issuer] = item["digest"]
    return shares, source_digests


def observation_bytes(store, db, item):
    packed = db.execute(
        "SELECT body FROM observations WHERE id=?", (item["id"],)
    ).fetchone()[0]
    raw = (
        store._read_blob(db, item["digest"])
        if packed.startswith(b"@blob:")
        else gzip.decompress(packed)
    )
    if digest(raw) != item["digest"]:
        raise ResearchError("A pinned Research observation failed its integrity check.")
    return raw

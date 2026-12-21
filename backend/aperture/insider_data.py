"""Pinned annual share counts and direct Form 4 purchase disclosures for Research."""

import csv
import hashlib
import io
import json
import re
from collections import defaultdict
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from . import dated_sectors
from .domain import ResearchError
from .filed_shares import (
    available_after,  # noqa: F401 - used by the insider selection model
    digest,
    filed_extension,
    observation_bytes,
    seed_file,
    seed_shares,
)
from .store import decode

PROVIDER = "insider_research"
VERSION = "original-form4-and-annual-shares-v1"
SEED_END = dated_sectors.SEED_END
EXTENSION_START = date(2024, 1, 1)
MIRROR = "https://huggingface.co/datasets/austin-starks/sec-ownership-disclosures"
TABLES = ("insider_filings", "insider_transactions")
PURCHASE_SEED = "1cd150a0d9188a6d494aad3558d7143080ec1031a543d611109c4fdfebdeeb3a"
NEEDS_INPUTS = "In Data, choose your S&P 500 Research snapshot and select Update dataset, or Add insider research inputs under More refresh options."
NOTE = (
    "Recent Insider Investment uses archived Form 4 purchase disclosures and estimated market values "
    "from original SEC annual filings. Missing disclosures stay neutral and older trading-plan flags "
    "can be incomplete. Estimated shares are not official index weights."
)


@lru_cache(maxsize=1)
def seed():
    purchases = defaultdict(list)
    raw = seed_file("insider_purchases_through_2023.csv.gz", PURCHASE_SEED)
    for row in csv.DictReader(io.StringIO(raw.decode())):
        purchases[row["issuer"].lstrip("0")].append(
            [row["filed"], row["reporting_owner"], float(row["dollars"])]
        )
    return seed_shares(), dict(purchases)


def require_coverage(kind, metadata, end):
    if kind != "imported" or not dated_sectors.historical_market(metadata):
        raise ResearchError(
            "Choose a historical S&P 500 Research snapshot for Recent Insider Investment."
        )
    if end > SEED_END and metadata.get(PROVIDER, {}).get("through", "") < str(end):
        through = metadata.get(PROVIDER, {}).get("through")
        raise ResearchError(
            f"Insider research inputs cover through {through}. Choose an earlier end date or refresh the inputs."
            if through
            else NEEDS_INPUTS
        )
    if end > SEED_END and metadata.get(dated_sectors.PROVIDER, {}).get(
        "through", ""
    ) < str(end):
        raise ResearchError(NEEDS_INPUTS)


def require_inputs(dataset, end):
    require_coverage(dataset.kind, dataset.metadata, end)
    if end > SEED_END and (
        dataset.insider_research is None or dataset.dated_sector_history is None
    ):
        raise ResearchError(NEEDS_INPUTS)


def download_table(client, table, manifest, year, directory):
    (catalog,) = (
        r for r in manifest["tables"][table]["manifests"] if r["year"] == year
    )
    (file,) = catalog["files"]
    path = f"data/{table}/{year}.parquet"
    expected_size = file["size"]
    if (
        file["publicPath"] != path
        or not isinstance(expected_size, int)
        or not 0 < expected_size <= 100_000_000
        or not re.fullmatch(r"[a-f0-9]{64}", file["sha256"])
    ):
        raise ResearchError(
            "The Form 4 archive manifest returned unexpected file details."
        )
    target = directory / f"{table}-{year}.parquet"
    hasher = hashlib.sha256()
    size = 0
    with client.stream("GET", f"{MIRROR}/resolve/main/{path}") as response:
        response.raise_for_status()
        with target.open("wb") as handle:
            for chunk in response.iter_bytes():
                size += len(chunk)
                if size > expected_size:
                    raise ResearchError(
                        "The Form 4 archive changed while downloading. Retry the input refresh."
                    )
                hasher.update(chunk)
                handle.write(chunk)
    if size != expected_size or hasher.hexdigest() != file["sha256"]:
        raise ResearchError(
            "The Form 4 archive changed while downloading. Retry the input refresh."
        )
    return target, {"year": year, "table": table, "sha256": file["sha256"]}


def read_purchases(paths, issuers, end):
    import duckdb

    with duckdb.connect(config={"threads": 2}) as con:
        for table, files_for_table in paths.items():
            con.from_parquet(
                [str(p) for p in files_for_table], union_by_name=True
            ).create_view(table)
        coverage = con.execute(
            "SELECT max(filingDate) FROM insider_filings WHERE formType = '4'"
        ).fetchone()[0]
        if not coverage:
            raise ResearchError("The archive supplied no original Form 4 filings.")
        through = min(end, coverage)
        con.execute("CREATE TABLE chosen_issuers (cik VARCHAR)")
        con.executemany(
            "INSERT INTO chosen_issuers VALUES (?)", [(cik,) for cik in sorted(issuers)]
        )
        rows = con.execute(
            r"""
            WITH sole AS (
                SELECT accession, issuerCik, sha256(min(ownerCik))[:16] AS owner,
                       max(filingDate) AS filed
                FROM insider_filings
                JOIN chosen_issuers ON ltrim(issuerCik, '0') = cik
                WHERE formType = '4' AND filingDate BETWEEN ? AND ?
                GROUP BY accession, issuerCik
                HAVING count(DISTINCT ownerCik) = 1 AND bool_or(isOfficer OR isDirector)
                    AND NOT bool_or(coalesce(aff10b5One, false))
            )
            SELECT DISTINCT ltrim(t.issuerCik, '0') AS issuer, sole.owner, t.accession,
                   t.rowSk AS row_key, greatest(sole.filed, t.availableAt::DATE) AS disclosed,
                   t.shares * t.pricePerShare AS dollars
            FROM insider_transactions t JOIN sole USING(accession, issuerCik)
            WHERE t.availableAt >= CAST(? AS DATE) AND t.availableAt < CAST(? AS DATE) + INTERVAL 1 DAY
                AND t.formType = '4' AND t.rowKind = 'nonderiv' AND t.transactionCode = 'P'
                AND t.acquiredDisposed = 'A' AND t.directIndirect = 'D'
                AND NOT coalesce(t.equitySwapInvolved, false)
                AND t.shares > 0 AND t.pricePerShare > 0
                AND isfinite(t.shares * t.pricePerShare)
                AND datediff('day', t.transactionDate, sole.filed) BETWEEN 0 AND 10
                AND regexp_matches(lower(t.securityTitle), '(common (stock|shares)|ordinary shares)')
            ORDER BY disclosed, issuer, sole.owner, t.accession, row_key
            """,
            (EXTENSION_START, through, EXTENSION_START, through),
        ).fetchall()
    purchases = defaultdict(list)
    for issuer, owner, _, _, filed, dollars in rows:
        purchases[issuer].append([str(filed), owner, dollars])
    return dict(purchases), through


def mirror_purchases(client, issuers, end, progress, *, start=EXTENSION_START):
    import duckdb

    try:
        response = client.get(f"{MIRROR}/raw/main/snapshot.json")
        response.raise_for_status()
        manifest = response.json()
        timestamp = datetime.fromisoformat(manifest["generatedAt"])
        if (
            manifest["schemaVersion"] != 1
            or manifest["dataset"] != MIRROR.split("/datasets/")[1]
        ):
            raise ResearchError(
                "This version of the Form 4 archive manifest is unsupported."
            )
        wanted = min(end, timestamp.date())
        if wanted < EXTENSION_START:
            raise ResearchError(
                "The Form 4 archive does not cover the requested period."
            )
        years = range(max(start, EXTENSION_START).year, wanted.year + 1)
        receipts = []
        with TemporaryDirectory(prefix="aperture-form4-") as scratch:
            paths = {table: [] for table in TABLES}
            for table in TABLES:
                for year in years:
                    progress(
                        45 + 40 * len(receipts) // (len(TABLES) * len(years)),
                        f"Checking original Form 4 archive for {year}",
                    )
                    path, receipt = download_table(
                        client, table, manifest, year, Path(scratch)
                    )
                    paths[table].append(path)
                    receipts.append(receipt)
            purchases, through = read_purchases(paths, issuers, wanted)
        return (
            purchases,
            through,
            {"manifest_sha256": digest(response.content), "files": receipts},
        )
    except ResearchError:
        raise
    except (
        httpx.HTTPError,
        KeyError,
        TypeError,
        ValueError,
        OSError,
        duckdb.Error,
    ) as exc:
        raise ResearchError(
            "The public Form 4 archive could not be verified. Retry the insider research inputs in Data."
        ) from exc


def attach(store, identifier, progress, *, refresh=False, client=None):
    summary = next((r for r in store.datasets() if r["id"] == identifier), None)
    if (
        not summary
        or summary["kind"] != "imported"
        or not dated_sectors.historical_market(summary.get("metadata", {}))
    ):
        raise ResearchError("Choose an available historical S&P 500 Research snapshot.")
    end = date.fromisoformat(summary["end"])
    metadata = summary.get("metadata", {})
    if end <= SEED_END or (
        not refresh and metadata.get(PROVIDER, {}).get("through", "") >= str(end)
    ):
        return summary

    # Use the same dated archive as the older research workflows. This derives
    # a new snapshot when necessary and never modifies the price parent.
    summary = dated_sectors.attach(
        store, identifier, lambda n, msg: progress(n // 3, msg)
    )
    metadata = summary["metadata"]
    with store.connect() as db:
        (parent,) = db.execute(
            "SELECT body FROM datasets WHERE id=?", (summary["id"],)
        ).fetchone()
        sectors = decode(parent)["sectors"]
    timeline = (
        *dated_sectors.development_archive(),
        *dated_sectors.load_extension(store, metadata),
    )
    issuers = {
        row[1].lstrip("0")
        for revision in timeline
        for row in revision["rows"].values()
        if row[1]
    }
    progress(35, "Checking original annual shares and reported assets")
    shares, captures = filed_extension(
        store,
        set(metadata.get("fundamentals", {}).get("observation_ids", ())),
        issuers,
        end,
    )
    if not captures:
        raise ResearchError(
            "No original SEC companyfacts captures were found. Refresh SEC financial data and retry."
        )
    if client is None:
        with httpx.Client(timeout=45, follow_redirects=True) as owned:
            purchases, through, source = mirror_purchases(owned, issuers, end, progress)
    else:
        purchases, through, source = mirror_purchases(client, issuers, end, progress)
    if through < EXTENSION_START:
        raise ResearchError(
            "The Form 4 archive did not supply any coverage after 2023."
        )
    shares = {
        cik: [r for r in records if r[0] <= str(through)]
        for cik, records in shares.items()
    }
    raw = json.dumps(
        {"shares": shares, "purchases": purchases},
        separators=(",", ":"),
        sort_keys=True,
    ).encode()
    checksum = digest(raw)
    identity = json.dumps(
        {
            "parent": summary["digest"],
            "data": checksum,
            "through": str(through),
            "source": source,
            "version": VERSION,
            "companyfacts": captures,
        },
        sort_keys=True,
    ).encode()
    observation = store.observe(PROVIDER, f"snapshot:{checksum}", raw)
    new = {
        **metadata,
        PROVIDER: {
            "version": VERSION,
            "through": str(through),
            "observation_id": observation,
            "sha256": checksum,
            "form4_count": sum(len(rows) for rows in purchases.values()),
            "share_count": sum(len(rows) for rows in shares.values()),
            "source": MIRROR,
        },
    }
    return store.save_metadata_snapshot(
        summary["id"], digest(identity), sectors, new, identity, NOTE
    )


def load_extension(store, metadata):
    info = metadata.get(PROVIDER)
    if not info:
        return None
    with store.connect() as db:
        row = db.execute(
            "SELECT id, digest FROM observations WHERE id=? AND provider=?",
            (info["observation_id"], PROVIDER),
        ).fetchone()
        if not row or row["digest"] != info["sha256"] or info["version"] != VERSION:
            raise ResearchError(
                "The pinned insider research inputs are missing or incompatible. Refresh them in Data."
            )
        raw = observation_bytes(store, db, row)
    return json.loads(raw)

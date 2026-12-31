"""Bundled pre-2024 and live free FRED + Ken French FF5 daily inputs for Research."""

from __future__ import annotations

import csv
import io
import json
import math
import time
import zipfile
from datetime import date, timedelta
from functools import lru_cache

import httpx

from . import calendar, dated_sectors
from .domain import ResearchError
from .filed_shares import digest, observation_bytes, seed_file
from .store import decode

PROVIDER = "macro_factors"
VERSION = "fred-kf-ff5-v1"
SEED_END = dated_sectors.SEED_END
EXTENSION_START = date(2024, 1, 1)
SEED_FILE = "macro_factors_through_2023.json.gz"
SEED_SHA256 = "5b8eeec52872eca0183c9ec1920aaa1d9f7c99752f2a61fc7e0987959eb1d17b"

FRED_SERIES = ("VIXCLS", "DAAA", "DBAA", "DFII10", "T10Y2Y")
FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}&cosd=2023-12-01&coed={end}"
FF5_URL = (
    "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/"
    "F-F_Research_Data_5_Factors_2x3_daily_CSV.zip"
)
FF5_LAG_DAYS = 45
USER_AGENT = "ApertureQuantResearch research@aperture.local"

NEEDS_INPUTS = (
    "In Data, choose your S&P 500 Research snapshot and select Update dataset, "
    "or Add macro and factor inputs under More refresh options."
)
NOTE = (
    "Extra-Trees Volume Spike and Quantile GBDT Tail-Risk Enhanced Indexes use free daily "
    "FRED series (VIXCLS, DAAA, DBAA, DFII10, T10Y2Y; 2-session lag) and Ken French daily "
    "5-factor returns (FF5; 45-calendar-day lag). Pre-2024 values are bundled; 2024 onward "
    "values are fetched and SHA-pinned when updating the snapshot."
)


@lru_cache(maxsize=1)
def seed() -> dict:
    raw = seed_file(SEED_FILE, SEED_SHA256)
    payload = json.loads(raw)
    if payload.get("version") != VERSION:
        raise ResearchError("Bundled macro/factor archive version is incompatible.")
    return payload


def merged_data(extension: dict | None) -> dict:
    base = seed()
    fred = {sid: dict(base["fred"][sid]) for sid in FRED_SERIES}
    ff5 = dict(base["ff5"])
    if extension:
        ext_fred = extension.get("fred") or {}
        for sid in FRED_SERIES:
            for ds, val in (ext_fred.get(sid) or {}).items():
                if ds > "2023-12-29" or ds not in fred[sid]:
                    fred[sid][ds] = float(val)
        for ds, row in (extension.get("ff5") or {}).items():
            if ds > "2023-12-29" or ds not in ff5:
                ff5[ds] = [float(v) for v in row]
    return {"fred": fred, "ff5": ff5}


def _effective_through(fred_through: str, ff5_through: str, end: date) -> date:
    """Latest session <= end whose 2-session-lagged FRED and 45-day-lagged FF5 are covered."""
    fd = date.fromisoformat(fred_through)
    # FRED is queried at index t - 2 (2 exchange sessions prior to decision date).
    # Advance up to 2 exchange sessions strictly past `fd` (bounded by `end`).
    ahead = calendar.sessions(fd + timedelta(days=1), fd + timedelta(days=12))
    fred_cap = ahead[1] if len(ahead) >= 2 else (ahead[0] if ahead else fd)
    ff5_cap = date.fromisoformat(ff5_through) + timedelta(days=FF5_LAG_DAYS)
    return min(end, fred_cap, ff5_cap)


def require_coverage(kind, metadata, end):
    if kind != "imported" or not dated_sectors.historical_market(metadata):
        raise ResearchError(
            "Choose a historical S&P 500 Research snapshot for macro-assisted ML strategies."
        )
    if end > SEED_END:
        info = metadata.get(PROVIDER) or {}
        through = info.get("through", "")
        if not through:
            raise ResearchError(NEEDS_INPUTS)
        if through < str(end):
            fred_t = info.get("fred_through", "unknown")
            ff5_t = info.get("ff5_through", "unknown")
            raise ResearchError(
                f"Macro and factor inputs cover through {through} "
                f"(FRED through {fred_t}, Ken French FF5 through {ff5_t}). "
                "Choose an earlier end date or refresh the inputs in Data."
            )


def require_inputs(dataset, end):
    require_coverage(dataset.kind, dataset.metadata, end)
    if end > SEED_END and dataset.macro_factors is None:
        raise ResearchError(NEEDS_INPUTS)


def _get_bytes(client: httpx.Client, url: str) -> bytes:
    headers = {"User-Agent": USER_AGENT}
    for attempt in range(4):
        try:
            response = client.get(url, headers=headers)
            if response.status_code == 200:
                return response.content
            if response.status_code not in (429, 500, 502, 503, 504):
                raise ResearchError(
                    f"Download failed from {url} (HTTP {response.status_code})."
                )
        except httpx.HTTPError as exc:
            if attempt == 3:
                raise ResearchError(f"Network error downloading {url}: {exc}") from exc
        if attempt < 3:
            time.sleep(0.5 * (attempt + 1))
    raise ResearchError(f"Download repeatedly failed from {url}.")


def parse_fred_csv(raw: bytes, series: str, cutoff: str) -> dict[str, float]:
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ResearchError(f"FRED {series} CSV was not valid UTF-8.") from exc
    reader = csv.reader(io.StringIO(text))
    header = next(reader, None)
    if not header or len(header) < 2:
        raise ResearchError(f"FRED {series} CSV was empty or malformed.")
    out: dict[str, float] = {}
    for row in reader:
        if len(row) < 2:
            continue
        ds, val = row[0].strip(), row[1].strip()
        if not ds or ds > cutoff or val in ("", "."):
            continue
        try:
            date.fromisoformat(ds)
            fv = float(val)
        except ValueError:
            continue
        if math.isfinite(fv):
            out[ds] = fv
    if not out:
        raise ResearchError(f"FRED {series} returned no usable observations.")
    return out


def parse_ff5_zip(raw: bytes, cutoff: str) -> dict[str, list[float]]:
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as exc:
        raise ResearchError("Ken French FF5 archive was not a valid ZIP.") from exc
    csv_names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
    if not csv_names:
        raise ResearchError("Ken French FF5 ZIP contained no CSV file.")
    text = zf.read(csv_names[0]).decode("utf-8-sig", errors="replace")
    out: dict[str, list[float]] = {}
    started = False
    for line in text.splitlines():
        parts = [x.strip() for x in line.split(",")]
        if len(parts) >= 7 and parts[0].isdigit() and len(parts[0]) == 8:
            started = True
            iso = f"{parts[0][:4]}-{parts[0][4:6]}-{parts[0][6:8]}"
            if iso > cutoff:
                continue
            try:
                vals = [float(v) / 100.0 for v in parts[1:7]]
            except ValueError:
                continue
            if all(math.isfinite(v) for v in vals):
                out[iso] = vals
        elif started and line.strip():
            # Stop at footer text after the daily factor table.
            break
    if not out:
        raise ResearchError("Ken French FF5 ZIP contained no usable daily rows.")
    return out


def mirror(
    client: httpx.Client, end: date, progress
) -> tuple[dict, date, str, str, dict]:
    cutoff = str(end)
    ext_fred: dict[str, dict[str, float]] = {}
    source_hashes: dict[str, str] = {}
    total_steps = len(FRED_SERIES) + 1
    for idx, sid in enumerate(FRED_SERIES):
        progress(int(100 * idx / total_steps), f"Downloading FRED {sid}")
        raw = _get_bytes(client, FRED_URL.format(series=sid, end=cutoff))
        parsed = parse_fred_csv(raw, sid, cutoff)
        ext_fred[sid] = {k: v for k, v in parsed.items() if k > "2023-12-29"}
        source_hashes[f"fred_{sid}"] = digest(raw)
    progress(int(100 * len(FRED_SERIES) / total_steps), "Downloading Ken French FF5")
    ff5_raw = _get_bytes(client, FF5_URL)
    ff5_all = parse_ff5_zip(ff5_raw, cutoff)
    ext_ff5 = {k: v for k, v in ff5_all.items() if k > "2023-12-29"}
    source_hashes["kf_ff5"] = digest(ff5_raw)

    fred_through = min(
        (max(ext_fred[s]) if ext_fred[s] else str(SEED_END)) for s in FRED_SERIES
    )
    ff5_through = max(ext_ff5) if ext_ff5 else str(SEED_END)
    eff = _effective_through(fred_through, ff5_through, end)
    payload = {"version": VERSION, "fred": ext_fred, "ff5": ext_ff5}
    return payload, eff, fred_through, ff5_through, source_hashes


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

    with store.connect() as db:
        (parent,) = db.execute(
            "SELECT body FROM datasets WHERE id=?", (summary["id"],)
        ).fetchone()
        sectors = decode(parent)["sectors"]

    if client is None:
        with httpx.Client(timeout=120, follow_redirects=True) as owned:
            payload, eff, fred_t, ff5_t, hashes = mirror(owned, end, progress)
    else:
        payload, eff, fred_t, ff5_t, hashes = mirror(client, end, progress)

    if fred_t < str(EXTENSION_START) and ff5_t < str(EXTENSION_START):
        raise ResearchError(
            "Neither FRED nor Ken French returned any observations after 2023."
        )
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    checksum = digest(raw)
    identity = json.dumps(
        {
            "parent": summary["digest"],
            "data": checksum,
            "through": str(eff),
            "fred_through": fred_t,
            "ff5_through": ff5_t,
            "sources": hashes,
            "version": VERSION,
        },
        sort_keys=True,
    ).encode()
    observation = store.observe(PROVIDER, f"snapshot:{checksum}", raw)
    new_meta = {
        **metadata,
        PROVIDER: {
            "version": VERSION,
            "through": str(eff),
            "fred_through": fred_t,
            "ff5_through": ff5_t,
            "observation_id": observation,
            "sha256": checksum,
            "fred_series": list(FRED_SERIES),
            "sources": [
                "https://fred.stlouisfed.org",
                FF5_URL,
            ],
        },
    }
    return store.save_metadata_snapshot(
        summary["id"], digest(identity), sectors, new_meta, identity, NOTE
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
                "The pinned macro/factor inputs are missing or incompatible. Refresh them in Data."
            )
        raw = observation_bytes(store, db, row)
    return json.loads(raw)

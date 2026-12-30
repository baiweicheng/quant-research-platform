"""Bundled pre-2024 and live SEC Form 13F patient-holder churn inputs for Research."""

import bisect
import csv
import hashlib
import io
import json
import math
import re
import time
import zipfile
from collections import defaultdict
from datetime import date, datetime, timedelta
from functools import lru_cache

import httpx
import numpy as np

from . import dated_sectors
from .domain import ResearchError
from .filed_shares import digest, observation_bytes, seed_file
from .store import decode

PROVIDER = "patient_holders"
VERSION = "sec-13f-patient-churn-v1"
SEED_END = dated_sectors.SEED_END
EXTENSION_START = date(2024, 1, 1)
SEED_FILE = "patient_holders_through_2023.json.gz"
SEED_SHA256 = "757ffb155d0ad733301c69856cd29e716eab1a78ebc2f33097ea9f355a24536f"
F13_INDEX = "https://www.sec.gov/data-research/sec-markets-data/form-13f-data-sets"
FTD_INDEX = "https://www.sec.gov/data-research/sec-markets-data/fails-deliver-data"
USER_AGENT = "ApertureQuantResearch research@aperture.local"
MIN_HOLDINGS = 20
MAX_HOLDINGS = 500
AVAIL_LAG_DAYS = 48
MAX_STALE_DAYS = 160
NEEDS_INPUTS = (
    "In Data, choose your S&P 500 Research snapshot and select Update dataset, "
    "or Add patient-holder inputs under More refresh options."
)
NOTE = (
    "Patient Institutional Holders Enhanced Index uses SEC Form 13F quarterly holdings "
    "with a 48-calendar-day availability lag to compute trailing portfolio churn rates "
    "(Gaspar, Massa & Matos, 2005) among active managers holding 20–500 securities. "
    "Share counts are split-adjusted from snapshot prices. Missing or delayed 13F filings "
    "remain excluded."
)

# Verified CIK-matched historical ticker renames matching the pre-2024 study bridge.
_RENAME_ALIASES: dict[str, tuple[str, ...]] = {
    "BNY": ("BK",),
    "DOC": ("PEAK", "HCP"),
    "MRSH": ("MMC",),
    "SW": ("WRK",),
    "VMRK": ("EQR",),
    "COR": ("ABC",),
    "EG": ("RE",),
    "RVTY": ("PKI",),
    "FBIN": ("FBHS",),
    "ELV": ("ANTM",),
    "META": ("FB",),
    "BALL": ("BLL",),
    "WTW": ("WLTW",),
    "GEN": ("NLOK", "SYMC"),
    "CTRA": ("COG",),
    "BBWI": ("LB",),
    "DAY": ("CDAY",),
    "PARA": ("VIAC", "CBS"),
    "LUMN": ("CTL",),
    "RTX": ("UTX",),
    "TT": ("IR",),
    "J": ("JEC",),
    "TFC": ("BBT",),
    "LHX": ("HRS",),
    "CPRI": ("KORS",),
}


@lru_cache(maxsize=1)
def seed() -> dict[str, dict]:
    raw = seed_file(SEED_FILE, SEED_SHA256)
    payload = json.loads(raw)
    if payload.get("version") != VERSION:
        raise ResearchError("Bundled patient-holder archive version is incompatible.")
    return payload["waves"]


def merged_waves(extension: dict | None) -> dict[str, dict]:
    waves = dict(seed())
    if extension and extension.get("waves"):
        for per, rec in extension["waves"].items():
            if per > "2023-09-30" or per not in waves:
                waves[per] = rec
    return waves


def latest_wave(
    waves: dict[str, dict], day: date, max_stale_days: int = MAX_STALE_DAYS
) -> tuple[str, dict] | None:
    ds = str(day)
    best_per = None
    best_rec = None
    for per in sorted(waves):
        rec = waves[per]
        if rec["avail"] <= ds:
            best_per = per
            best_rec = rec
    if best_per is None or best_rec is None:
        return None
    if (day - date.fromisoformat(best_per)).days > max_stale_days:
        return None
    return best_per, best_rec


def require_coverage(kind, metadata, end):
    if kind != "imported" or not dated_sectors.historical_market(metadata):
        raise ResearchError(
            "Choose a historical S&P 500 Research snapshot for Patient Institutional Holders Enhanced Index."
        )
    if end > SEED_END and metadata.get(PROVIDER, {}).get("through", "") < str(end):
        through = metadata.get(PROVIDER, {}).get("through")
        raise ResearchError(
            f"Patient-holder 13F inputs cover through {through}. Choose an earlier end date or refresh the inputs."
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
        dataset.patient_holders is None or dataset.dated_sector_history is None
    ):
        raise ResearchError(NEEDS_INPUTS)


def _get_bytes(client: httpx.Client, url: str) -> bytes:
    headers = {"User-Agent": USER_AGENT}
    for attempt in range(4):
        try:
            response = client.get(url, headers=headers)
            if response.status_code == 200:
                return response.content
            if response.status_code in (429, 500, 502, 503, 504):
                time.sleep(2.0 * (attempt + 1))
                continue
            raise ResearchError(
                f"SEC archive returned HTTP {response.status_code} for {url.rsplit('/', 1)[-1]}."
            )
        except httpx.HTTPError as exc:
            if attempt == 3:
                raise ResearchError(
                    "Could not reach the SEC public archive for patient-holder inputs. Retry later."
                ) from exc
            time.sleep(2.0 * (attempt + 1))
    raise ResearchError("Could not download SEC Form 13F archive data.")


def _parse_sec_date(text: str) -> str:
    s = (text or "").strip()
    if not s:
        return ""
    for fmt in ("%d-%b-%Y", "%d%b%Y", "%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return ""


def _symbol_normalizer(symbols: set[str]) -> dict[str, str]:
    norm: dict[str, str] = {}
    expanded = set(symbols)
    for sym, olds in _RENAME_ALIASES.items():
        if sym in symbols:
            expanded.update(olds)
    for sym in sorted(expanded):
        up = sym.upper()
        norm[up] = up
        norm[up.replace(".", "")] = up
        norm[up.replace(".", "-")] = up
        norm[up.replace(".", "/")] = up
    return norm


def _archive_sort_key(path: str) -> tuple[str, str]:
    name = path.rsplit("/", 1)[-1].lower()
    m_q = re.match(r"(\d{4})q([1-4])_form13f\.zip$", name)
    if m_q:
        year, qtr = int(m_q.group(1)), int(m_q.group(2))
        month = (qtr - 1) * 3 + 1
        return (f"{year:04d}-{month:02d}-01", name)
    m_span = re.match(r"(\d{2}[a-z]{3}\d{4})-(\d{2}[a-z]{3}\d{4})_form13f\.zip$", name)
    if m_span:
        start = _parse_sec_date(m_span.group(1))
        end = _parse_sec_date(m_span.group(2))
        if start and end:
            return (start, end)
    return ("", name)


def _price_tables(bars: dict[str, tuple], end: date):
    sym_dates: dict[str, list[str]] = {}
    sym_close: dict[str, np.ndarray] = {}
    sym_split: dict[str, np.ndarray] = {}
    for sym, rows in bars.items():
        if sym == "SPY":
            continue
        kept = [b for b in rows if b.session <= end]
        if not kept:
            continue
        ds, cs, sps = [], [], []
        csp = 1.0
        for i, b in enumerate(kept):
            if i > 0:
                csp *= float(b.split)
            ds.append(str(b.session))
            cs.append(float(b.close))
            sps.append(csp)
        sym_dates[sym] = ds
        sym_close[sym] = np.array(cs, dtype=np.float64)
        sym_split[sym] = np.array(sps, dtype=np.float64)
    return sym_dates, sym_close, sym_split


def _val_at(
    dates_list: list[str], arr: np.ndarray, target_d: str
) -> tuple[float | None, int]:
    idx = bisect.bisect_right(dates_list, target_d) - 1
    if idx < 0:
        return None, -1
    if (date.fromisoformat(target_d) - date.fromisoformat(dates_list[idx])).days > 15:
        return None, -1
    return float(arr[idx]), idx


def _prev_quarter_end(per: str) -> str:
    d = date.fromisoformat(per)
    if d.month == 3:
        return f"{d.year - 1:04d}-12-31"
    if d.month == 6:
        return f"{d.year:04d}-03-31"
    if d.month == 9:
        return f"{d.year:04d}-06-30"
    return f"{d.year:04d}-09-30"


def _quarter_ends_between(start: date, end: date) -> list[str]:
    out = []
    for yr in range(start.year, end.year + 1):
        for mo, dy in ((3, 31), (6, 30), (9, 30), (12, 31)):
            d = date(yr, mo, dy)
            if start <= d <= end:
                out.append(str(d))
    return out


def compute_waves_from_zips(
    f13_zips: list[bytes],
    ftd_bridge: dict[str, list[tuple[str, str, str]]],
    bars: dict[str, tuple],
    end: date,
    *,
    warmup_start: date = date(2022, 12, 31),
) -> tuple[dict[str, dict], date]:
    """Compute strictly PIT Gaspar-Massa-Matos (2005) churn waves from Form 13F ZIP payloads."""
    sym_dates, sym_close, sym_split = _price_tables(bars, end)
    alias_rev: dict[str, list[str]] = defaultdict(list)
    for cur_sym, olds in _RENAME_ALIASES.items():
        if cur_sym in sym_dates:
            for old_sym in olds:
                alias_rev[old_sym].append(cur_sym)

    c_to_s: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
    for cusip, entries in ftd_bridge.items():
        for sym, d0, d1 in entries:
            cands = [sym] if sym in sym_dates else alias_rev.get(sym, [])
            for cs in cands:
                c_to_s[cusip].append((cs, d0, d1))
    valid_cusips = set(c_to_s)
    if not valid_cusips:
        raise ResearchError("No CUSIP mappings matched the saved S&P 500 symbols.")

    # Parse all Form 13F archives, deduplicating strictly per (filer_cik, period, cusip)
    # keeping earliest original 13F-HR filing_date < period + AVAIL_LAG_DAYS.
    max_end_str = str(end)
    seen_fp: dict[tuple[str, str], tuple[str, str]] = {}  # (fcik, pr) -> (fd, accn)
    accn_meta: dict[str, tuple[str, str, str]] = {}  # accn -> (pr, fd, fcik)
    filer_counts: dict[tuple[str, str], int] = {}
    holdings_by_per: dict[str, dict[str, dict[str, float]]] = defaultdict(
        lambda: defaultdict(dict)
    )
    max_filing_date = ""

    for raw in f13_zips:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            names = {n.upper().rsplit("/", 1)[-1]: n for n in zf.namelist()}
            if "SUBMISSION.TSV" not in names or "INFOTABLE.TSV" not in names:
                raise ResearchError(
                    "Form 13F archive is missing SUBMISSION.tsv or INFOTABLE.tsv."
                )
            local_subs: dict[str, tuple[str, str, str]] = {}
            with zf.open(names["SUBMISSION.TSV"]) as handle:
                reader = csv.DictReader(
                    io.TextIOWrapper(handle, "utf-8", "replace"), delimiter="\t"
                )
                for row in reader:
                    if (row.get("SUBMISSIONTYPE") or "").strip().upper() != "13F-HR":
                        continue
                    fd = _parse_sec_date(row.get("FILING_DATE") or "")
                    pr = _parse_sec_date(row.get("PERIODOFREPORT") or "")
                    if not fd or not pr or fd > max_end_str or pr > max_end_str:
                        continue
                    if date.fromisoformat(pr) < warmup_start:
                        continue
                    avail_str = str(
                        date.fromisoformat(pr) + timedelta(days=AVAIL_LAG_DAYS)
                    )
                    if fd >= avail_str:
                        continue
                    max_filing_date = max(max_filing_date, fd)
                    fcik = (row.get("CIK") or "").strip().zfill(10)
                    accn = (row.get("ACCESSION_NUMBER") or "").strip()
                    if not accn:
                        continue
                    key = (fcik, pr)
                    prev = seen_fp.get(key)
                    if prev is not None and fd >= prev[0]:
                        continue
                    seen_fp[key] = (fd, accn)
                    local_subs[accn] = (pr, fd, fcik)
                    accn_meta[accn] = (pr, fd, fcik)

            cusip_sets: dict[str, set[str]] = defaultdict(set)
            agg: dict[tuple[str, str], float] = defaultdict(float)
            with zf.open(names["INFOTABLE.TSV"]) as handle:
                reader = csv.DictReader(
                    io.TextIOWrapper(handle, "utf-8", "replace"), delimiter="\t"
                )
                for row in reader:
                    accn = (row.get("ACCESSION_NUMBER") or "").strip()
                    if accn not in local_subs:
                        continue
                    if (row.get("PUTCALL") or "").strip():
                        continue
                    if (row.get("SSHPRNAMTTYPE") or "").strip().upper() != "SH":
                        continue
                    cusip = (row.get("CUSIP") or "").strip().upper()
                    if len(cusip) != 9:
                        continue
                    try:
                        sh = float(row.get("SSHPRNAMT") or "0")
                    except ValueError:
                        continue
                    if not math.isfinite(sh) or sh <= 0:
                        continue
                    cusip_sets[accn].add(cusip)
                    if cusip in valid_cusips:
                        agg[(accn, cusip)] += sh

            for accn, cs in cusip_sets.items():
                pr, fd, fcik = local_subs[accn]
                if seen_fp.get((fcik, pr)) == (fd, accn):
                    filer_counts[(fcik, pr)] = len(cs)
            for (accn, cusip), sh in agg.items():
                pr, fd, fcik = local_subs[accn]
                if seen_fp.get((fcik, pr)) == (fd, accn):
                    holdings_by_per[pr][fcik][cusip] = sh

    periods = _quarter_ends_between(warmup_start, end)
    periods = [p for p in periods if p in holdings_by_per]
    if not periods:
        raise ResearchError("No usable Form 13F quarters were found for this period.")

    def pick_sym(cusip: str, per: str) -> str | None:
        cands = c_to_s.get(cusip)
        if not cands:
            return None
        live = [s for s, d0, d1 in cands if d0 <= per <= d1]
        if live:
            return min(live)
        return min(
            cands,
            key=lambda x: (
                abs((date.fromisoformat(x[1]) - date.fromisoformat(per)).days),
                x[0],
            ),
        )[0]

    prev_pos: dict[str, tuple[str, dict[str, tuple[float, float, float]]]] = {}
    filer_churn_hist: dict[str, list[float]] = defaultdict(list)
    waves: dict[str, dict] = {}
    last_avail = ""

    for qi, per in enumerate(periods):
        avail = str(date.fromisoformat(per) + timedelta(days=AVAIL_LAG_DAYS))
        if avail > max_end_str:
            continue
        per_map = holdings_by_per[per]
        cusip_sym: dict[str, str] = {}
        cusip_px: dict[str, float] = {}
        cusip_sp: dict[str, float] = {}
        for c in valid_cusips:
            s = pick_sym(c, per)
            if s is None or s not in sym_dates:
                continue
            px, i = _val_at(sym_dates[s], sym_close[s], per)
            if px is None or px <= 0:
                continue
            cusip_sym[c] = s
            cusip_px[c] = px
            cusip_sp[c] = float(sym_split[s][i])

        prev_per = _prev_quarter_end(per)
        w1_num: dict[str, float] = defaultdict(float)
        w1_den: dict[str, float] = defaultdict(float)
        cur_pos: dict[str, tuple[str, dict[str, tuple[float, float, float]]]] = {}

        for fcik, cmap_raw in per_map.items():
            n_h = filer_counts.get((fcik, per), 0)
            c_map = {
                c: (sh, cusip_sp[c], cusip_px[c])
                for c, sh in cmap_raw.items()
                if c in cusip_px
            }
            cur_pos[fcik] = (per, c_map)
            pp = prev_pos.get(fcik)
            if pp is not None and pp[0] == prev_per:
                p_map = pp[1]
                abs_trade = 0.0
                v_prev = 0.0
                v_cur = 0.0
                for c in set(c_map) | set(p_map):
                    cur = c_map.get(c)
                    prv = p_map.get(c)
                    if prv is not None:
                        sh0, sp0, px0 = prv
                        v_prev += sh0 * px0
                        sp1 = cusip_sp.get(c)
                        px1 = cusip_px.get(c)
                        if sp1 is not None and px1 is not None and sp0 > 0:
                            ratio = sp1 / sp0
                            if 0.01 < ratio < 100.0 and px1 > 0:
                                sh0_adj = sh0 * ratio
                                sh1 = cur[0] if cur is not None else 0.0
                                v_cur += sh1 * px1
                                abs_trade += abs(sh1 - sh0_adj) * px1
                    elif cur is not None:
                        sh1, _, px1 = cur
                        v1 = sh1 * px1
                        v_cur += v1
                        abs_trade += v1
                avg_v = 0.5 * (v_prev + v_cur)
                if avg_v > 0.0:
                    cr = min(2.0, abs_trade / avg_v)
                    hist = filer_churn_hist[fcik]
                    hist.append(cr)
                    if len(hist) > 4:
                        filer_churn_hist[fcik] = hist[-4:]

            if MIN_HOLDINGS <= n_h <= MAX_HOLDINGS and filer_churn_hist.get(fcik):
                avg_cr = float(np.mean(filer_churn_hist[fcik]))
                for c, (sh1, _, _) in c_map.items():
                    w1_num[c] += avg_cr * sh1
                    w1_den[c] += sh1

        prev_pos = cur_pos
        if per <= "2023-09-30":
            continue
        inv: dict[str, list[str]] = defaultdict(list)
        for c, sym in cusip_sym.items():
            inv[sym].append(c)
        scores: dict[str, float] = {}
        for sym, cs in sorted(inv.items()):
            c = min(cs)
            if w1_den.get(c, 0.0) > 0:
                scores[sym] = -(w1_num[c] / w1_den[c])
        if scores:
            waves[per] = {"avail": avail, "scores": scores}
            last_avail = max(last_avail, avail)

    if not waves:
        raise ResearchError(
            "No post-2023 Form 13F waves are yet available within this snapshot."
        )
    # Coverage extends through end only if the newest required 13F wave <= end is present.
    latest_needed = None
    for per in _quarter_ends_between(date(2023, 12, 31), end):
        avail = str(date.fromisoformat(per) + timedelta(days=AVAIL_LAG_DAYS))
        if avail <= max_end_str:
            latest_needed = per
    if latest_needed and latest_needed in waves:
        through = end
    else:
        through = date.fromisoformat(last_avail) if last_avail else SEED_END
    return waves, through


def mirror_waves(
    client: httpx.Client,
    bars: dict[str, tuple],
    end: date,
    progress,
) -> tuple[dict[str, dict], date, dict]:
    """Stream official SEC FTD bridge and Form 13F archives covering 2022-12-31 through `end`."""
    sym_norm = _symbol_normalizer({s for s in bars if s != "SPY"})
    progress(35, "Checking SEC fails-to-deliver CUSIP index")
    ftd_html = _get_bytes(client, FTD_INDEX).decode("utf-8", "replace")
    all_ftd = sorted(
        set(
            re.findall(
                r'href="(/files/[^"]*cnsfails20\d{4}[ab]\.zip)"',
                ftd_html,
                re.IGNORECASE,
            )
        )
    )
    max_ym = f"{end.year:04d}{end.month:02d}"
    ftd_paths = [
        p
        for p in all_ftd
        if (m := re.search(r"cnsfails(\d{6})([ab])\.zip$", p, re.IGNORECASE))
        and "202301" <= m.group(1) <= max_ym
        and (m.group(2).lower() == "a" or m.group(1)[4:] in ("03", "06", "09", "12"))
    ]
    if not ftd_paths:
        raise ResearchError("No SEC fails-to-deliver CUSIP files matched this period.")

    seen_pairs: dict[tuple[str, str], list[str]] = defaultdict(
        lambda: ["9999-99-99", "0000-00-00"]
    )
    ftd_hashes: dict[str, str] = {}
    end_str = str(end)
    for idx, rel in enumerate(ftd_paths, 1):
        progress(
            38 + 20 * idx // len(ftd_paths),
            f"Reading SEC CUSIP bridge ({idx}/{len(ftd_paths)})",
        )
        raw = _get_bytes(client, "https://www.sec.gov" + rel)
        tag = rel.rsplit("/", 1)[-1]
        ftd_hashes[tag] = hashlib.sha256(raw).hexdigest()
        with (
            zipfile.ZipFile(io.BytesIO(raw)) as zf,
            zf.open(zf.namelist()[0]) as handle,
        ):
            txt = io.TextIOWrapper(handle, "latin-1", "replace")
            next(txt, None)
            for line in txt:
                parts = line.rstrip("\r\n").split("|")
                if len(parts) < 4:
                    continue
                sd_raw, cusip, sym_raw = (
                    parts[0],
                    parts[1].strip().upper(),
                    parts[2].strip().upper(),
                )
                if len(cusip) != 9 or not sd_raw.isdigit() or len(sd_raw) != 8:
                    continue
                sd = f"{sd_raw[:4]}-{sd_raw[4:6]}-{sd_raw[6:8]}"
                if sd > end_str:
                    continue
                canon = sym_norm.get(sym_raw)
                if canon is None:
                    continue
                rec = seen_pairs[(canon, cusip)]
                rec[0] = min(rec[0], sd)
                rec[1] = max(rec[1], sd)

    bridge: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
    for (sym, cusip), (d0, d1) in seen_pairs.items():
        bridge[cusip].append((sym, d0, d1))

    progress(60, "Checking SEC Form 13F data set index")
    f13_html = _get_bytes(client, F13_INDEX).decode("utf-8", "replace")
    all_f13 = sorted(
        set(re.findall(r'href="([^"]*form13f[^"]*\.zip)"', f13_html, re.IGNORECASE)),
        key=_archive_sort_key,
    )
    selected = []
    for rel in all_f13:
        start_key, _ = _archive_sort_key(rel)
        if start_key and "2023-01-01" <= start_key <= end_str:
            selected.append(rel)
    if not selected:
        raise ResearchError("No SEC Form 13F archive files matched this period.")

    zips: list[bytes] = []
    f13_hashes: dict[str, str] = {}
    for idx, rel in enumerate(selected, 1):
        progress(
            62 + 30 * idx // len(selected),
            f"Downloading SEC Form 13F archive ({idx}/{len(selected)})",
        )
        url = rel if rel.startswith("http") else "https://www.sec.gov" + rel
        raw = _get_bytes(client, url)
        f13_hashes[rel.rsplit("/", 1)[-1]] = hashlib.sha256(raw).hexdigest()
        zips.append(raw)

    progress(94, "Computing quarterly patient-holder churn scores")
    waves, through = compute_waves_from_zips(zips, bridge, bars, end)
    return (
        waves,
        through,
        {"ftd_files": ftd_hashes, "f13_files": f13_hashes},
    )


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

    summary = dated_sectors.attach(
        store, identifier, lambda n, msg: progress(n // 3, msg)
    )
    metadata = summary["metadata"]
    dataset = store.dataset(summary["id"])
    with store.connect() as db:
        (parent,) = db.execute(
            "SELECT body FROM datasets WHERE id=?", (summary["id"],)
        ).fetchone()
        sectors = decode(parent)["sectors"]

    if client is None:
        with httpx.Client(timeout=180, follow_redirects=True) as owned:
            waves, through, source = mirror_waves(owned, dataset.bars, end, progress)
    else:
        waves, through, source = mirror_waves(client, dataset.bars, end, progress)

    if through < EXTENSION_START:
        raise ResearchError(
            "The SEC Form 13F archive did not supply any coverage after 2023."
        )
    raw = json.dumps(
        {"version": VERSION, "waves": waves},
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
        },
        sort_keys=True,
    ).encode()
    observation = store.observe(PROVIDER, f"snapshot:{checksum}", raw)
    new_meta = {
        **metadata,
        PROVIDER: {
            "version": VERSION,
            "through": str(through),
            "observation_id": observation,
            "sha256": checksum,
            "wave_count": len(waves),
            "source": F13_INDEX,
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
                "The pinned patient-holder 13F inputs are missing or incompatible. Refresh them in Data."
            )
        raw = observation_bytes(store, db, row)
    return json.loads(raw)

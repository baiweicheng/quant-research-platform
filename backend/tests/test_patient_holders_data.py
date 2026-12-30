"""Synthetic tests for Form 13F patient-holder churn inputs (no real 2024+ data)."""

import hashlib
import io
import json
import zipfile
from datetime import date, timedelta
from decimal import Decimal

import httpx
import pytest
from aperture import (
    calendar,
    dataset_updates,
    dated_sectors,
    patient_holders_data,
)
from aperture.api import create_app
from aperture.domain import PATIENT_HOLDERS, Bar, Dataset, ResearchError
from aperture.store import Store
from fastapi.testclient import TestClient


def _zip_bytes(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return buf.getvalue()


def _make_13f_zip(subs: list[dict], infos: list[dict]) -> bytes:
    sub_cols = [
        "ACCESSION_NUMBER",
        "CIK",
        "SUBMISSIONTYPE",
        "FILING_DATE",
        "PERIODOFREPORT",
    ]
    info_cols = [
        "ACCESSION_NUMBER",
        "CUSIP",
        "SSHPRNAMT",
        "SSHPRNAMTTYPE",
        "PUTCALL",
    ]
    sub_tsv = "\n".join(
        [
            "\t".join(sub_cols),
            *("\t".join(str(row.get(c, "")) for c in sub_cols) for row in subs),
        ]
    )
    info_tsv = "\n".join(
        [
            "\t".join(info_cols),
            *("\t".join(str(row.get(c, "")) for c in info_cols) for row in infos),
        ]
    )
    return _zip_bytes({"SUBMISSION.tsv": sub_tsv, "INFOTABLE.tsv": info_tsv})


def _make_ftd_zip(rows: list[tuple[str, str, str]]) -> bytes:
    lines = ["SETTLEMENT DATE|CUSIP|SYMBOL|QUANTITY"]
    for sd, cusip, sym in rows:
        lines.append(f"{sd}|{cusip}|{sym}|100")
    return _zip_bytes({"cnsfails.txt": "\n".join(lines) + "\n"})


def _bars_for_syms(start: date, end: date, split_on: dict[str, date] | None = None):
    days = calendar.sessions(start, end)
    split_on = split_on or {}
    bars: dict[str, tuple[Bar, ...]] = {}
    for sym in ("AAA", "BBB", "SPY"):
        rows = []
        px = Decimal("100.00")
        sp_day = split_on.get(sym)
        for day in days:
            sp = Decimal(1)
            if sp_day and day == sp_day:
                px = px / Decimal(2)
                sp = Decimal(2)
            rows.append(
                Bar(
                    sym,
                    day,
                    px,
                    px,
                    px,
                    px,
                    1_000_000,
                    split=sp,
                    available_at=calendar.available_time(day),
                )
            )
        bars[sym] = tuple(rows)
    return bars, days


def _filler_rows(accn: str, count: int, start_idx: int = 0):
    return [
        {
            "ACCESSION_NUMBER": accn,
            "CUSIP": f"99{start_idx + i:07d}",
            "SSHPRNAMT": "10",
            "SSHPRNAMTTYPE": "SH",
            "PUTCALL": "",
        }
        for i in range(count)
    ]


def test_seed_archive_integrity_and_ordering():
    waves = patient_holders_data.seed()
    assert len(waves) == 21
    assert min(waves) == "2018-09-30"
    assert max(waves) == "2023-09-30"
    for per, rec in waves.items():
        expected_avail = str(
            date.fromisoformat(per)
            + timedelta(days=patient_holders_data.AVAIL_LAG_DAYS)
        )
        assert rec["avail"] == expected_avail
        assert rec["scores"]
        assert all(-2.0 <= v <= 0.0 for v in rec["scores"].values())

    paths = [
        "/files/datastandardsinnovation/data/form-13f-data-sets/01jun2026-31aug2026_form13f.zip",
        "/files/structureddata/data/form-13f-data-sets/01dec2024-28feb2025_form13f.zip",
        "/files/structureddata/data/form-13f-data-sets/2023q4_form13f.zip",
        "/files/structureddata/data/form-13f-data-sets/2023q1_form13f.zip",
    ]
    assert [
        p.rsplit("/", 1)[-1]
        for p in sorted(paths, key=patient_holders_data._archive_sort_key)
    ] == [
        "2023q1_form13f.zip",
        "2023q4_form13f.zip",
        "01dec2024-28feb2025_form13f.zip",
        "01jun2026-31aug2026_form13f.zip",
    ]


def test_compute_waves_split_adjusts_and_filters_pit():
    # AAA splits 2:1 on 2023-11-15. Patient manager holds 100 -> 200 shares (0 churn).
    # Active manager flips BBB -> AAA in Q4 2023 (high churn).
    # Late filing (2024-02-17 == 2023-12-31 + 48d), amendment (13F-HR/A), PUT option,
    # PRN line, and small manager (<20 holdings) must all be ignored.
    bars, _ = _bars_for_syms(
        date(2023, 6, 1), date(2024, 3, 29), split_on={"AAA": date(2023, 11, 15)}
    )
    bridge = {
        "000000AAA": [("AAA", "2023-06-01", "2024-03-29")],
        "000000BBB": [("BBB", "2023-06-01", "2024-03-29")],
    }
    q3_zip = _make_13f_zip(
        subs=[
            {
                "ACCESSION_NUMBER": "P-Q3",
                "CIK": "1",
                "SUBMISSIONTYPE": "13F-HR",
                "FILING_DATE": "10-NOV-2023",
                "PERIODOFREPORT": "30-SEP-2023",
            },
            {
                "ACCESSION_NUMBER": "T-Q3",
                "CIK": "2",
                "SUBMISSIONTYPE": "13F-HR",
                "FILING_DATE": "10-NOV-2023",
                "PERIODOFREPORT": "30-SEP-2023",
            },
            {
                "ACCESSION_NUMBER": "SMALL-Q3",
                "CIK": "3",
                "SUBMISSIONTYPE": "13F-HR",
                "FILING_DATE": "10-NOV-2023",
                "PERIODOFREPORT": "30-SEP-2023",
            },
        ],
        infos=[
            {
                "ACCESSION_NUMBER": "P-Q3",
                "CUSIP": "000000AAA",
                "SSHPRNAMT": "100",
                "SSHPRNAMTTYPE": "SH",
                "PUTCALL": "",
            },
            *_filler_rows("P-Q3", 19),
            {
                "ACCESSION_NUMBER": "T-Q3",
                "CUSIP": "000000BBB",
                "SSHPRNAMT": "100",
                "SSHPRNAMTTYPE": "SH",
                "PUTCALL": "",
            },
            *_filler_rows("T-Q3", 19),
            {
                "ACCESSION_NUMBER": "SMALL-Q3",
                "CUSIP": "000000AAA",
                "SSHPRNAMT": "9999",
                "SSHPRNAMTTYPE": "SH",
                "PUTCALL": "",
            },
        ],
    )
    q4_zip = _make_13f_zip(
        subs=[
            {
                "ACCESSION_NUMBER": "P-Q4",
                "CIK": "1",
                "SUBMISSIONTYPE": "13F-HR",
                "FILING_DATE": "10-FEB-2024",
                "PERIODOFREPORT": "31-DEC-2023",
            },
            {
                "ACCESSION_NUMBER": "P-Q4-AMD",
                "CIK": "1",
                "SUBMISSIONTYPE": "13F-HR/A",
                "FILING_DATE": "12-FEB-2024",
                "PERIODOFREPORT": "31-DEC-2023",
            },
            {
                "ACCESSION_NUMBER": "P-Q4-LATE",
                "CIK": "4",
                "SUBMISSIONTYPE": "13F-HR",
                "FILING_DATE": "17-FEB-2024",
                "PERIODOFREPORT": "31-DEC-2023",
            },
            {
                "ACCESSION_NUMBER": "T-Q4",
                "CIK": "2",
                "SUBMISSIONTYPE": "13F-HR",
                "FILING_DATE": "10-FEB-2024",
                "PERIODOFREPORT": "31-DEC-2023",
            },
            {
                "ACCESSION_NUMBER": "SMALL-Q4",
                "CIK": "3",
                "SUBMISSIONTYPE": "13F-HR",
                "FILING_DATE": "10-FEB-2024",
                "PERIODOFREPORT": "31-DEC-2023",
            },
        ],
        infos=[
            # Patient manager: 100*2 == 200 shares -> zero churn
            {
                "ACCESSION_NUMBER": "P-Q4",
                "CUSIP": "000000AAA",
                "SSHPRNAMT": "200",
                "SSHPRNAMTTYPE": "SH",
                "PUTCALL": "",
            },
            # Option and PRN lines must be ignored
            {
                "ACCESSION_NUMBER": "P-Q4",
                "CUSIP": "000000BBB",
                "SSHPRNAMT": "500",
                "SSHPRNAMTTYPE": "SH",
                "PUTCALL": "Put",
            },
            {
                "ACCESSION_NUMBER": "P-Q4",
                "CUSIP": "000000BBB",
                "SSHPRNAMT": "500",
                "SSHPRNAMTTYPE": "PRN",
                "PUTCALL": "",
            },
            *_filler_rows("P-Q4", 19),
            # Amendment trying to overwrite P-Q4
            {
                "ACCESSION_NUMBER": "P-Q4-AMD",
                "CUSIP": "000000BBB",
                "SSHPRNAMT": "9999",
                "SSHPRNAMTTYPE": "SH",
                "PUTCALL": "",
            },
            # Late filer (avail date 2024-02-17, must be excluded)
            {
                "ACCESSION_NUMBER": "P-Q4-LATE",
                "CUSIP": "000000BBB",
                "SSHPRNAMT": "9999",
                "SSHPRNAMTTYPE": "SH",
                "PUTCALL": "",
            },
            *_filler_rows("P-Q4-LATE", 19),
            # Active manager switches BBB -> AAA (100 shares of AAA vs patient 200)
            {
                "ACCESSION_NUMBER": "T-Q4",
                "CUSIP": "000000AAA",
                "SSHPRNAMT": "100",
                "SSHPRNAMTTYPE": "SH",
                "PUTCALL": "",
            },
            *_filler_rows("T-Q4", 19),
            # Small manager (< 20 holdings) ignored from stock-level weighting
            {
                "ACCESSION_NUMBER": "SMALL-Q4",
                "CUSIP": "000000BBB",
                "SSHPRNAMT": "5000",
                "SSHPRNAMTTYPE": "SH",
                "PUTCALL": "",
            },
        ],
    )
    waves, through = patient_holders_data.compute_waves_from_zips(
        [q3_zip, q4_zip], bridge, bars, date(2024, 3, 29)
    )
    assert through == date(2024, 3, 29)
    assert set(waves) == {"2023-12-31"}
    rec = waves["2023-12-31"]
    assert rec["avail"] == "2024-02-17"
    # BBB only held by excluded small manager / ignored options / amendments / late filer
    assert "BBB" not in rec["scores"]
    # Patient manager churn = 0.0 (200 sh), active manager churn = 2.0 (100 sh)
    # -> weighted average churn = (0.0 * 200 + 2.0 * 100) / 300 = 0.6666...
    assert rec["scores"]["AAA"] == pytest.approx(-200.0 / 300.0, abs=1e-9)


def test_attach_handles_new_sec_naming_and_dated_sector_invalidation(tmp_path):
    store = Store(tmp_path / "isolated.sqlite")
    end = date(2025, 3, 28)
    bars, days = _bars_for_syms(date(2023, 6, 1), end)
    labels = {
        "AAA": ["Information Technology", "0000000001"],
        "BBB": ["Financials", "0000000002"],
    }
    archive = json.dumps(
        [{"revid": 1, "timestamp": "2025-03-27T18:00:00+00:00", "rows": labels}]
    ).encode()
    sec_obs = store.observe(
        dated_sectors.PROVIDER, "https://example.invalid/sectors", archive
    )
    ds = Dataset(
        id="syn-f13",
        name="Synthetic 13F",
        kind="imported",
        revision=0,
        bars=bars,
        sectors={s: labels[s][0] for s in labels},
        source="synthetic",
        digest="syn-f13",
        metadata={
            "membership": {
                "kind": "historical",
                "coverage_start": str(days[0]),
                "coverage_end": str(end),
                "rosters": [{"effective": str(days[0]), "symbols": ["AAA", "BBB"]}],
                "additional_symbols": [],
            },
            dated_sectors.PROVIDER: {
                "observation_id": sec_obs,
                "sha256": hashlib.sha256(archive).hexdigest(),
                "version": dated_sectors.VERSION,
                "through": str(end),
            },
        },
    )
    store.save_dataset(ds, b"syn-f13", [])

    # Check API route + post-2023 coverage guard before attaching extension
    with TestClient(
        create_app(store.path, None), headers={"X-Aperture-Client": "1"}
    ) as client:
        blocked = client.post(
            "/api/tasks/backtest",
            json={
                "strategy_id": PATIENT_HOLDERS,
                "dataset_id": ds.id,
                "start": "2024-01-04",
                "end": str(end),
            },
        )
        assert blocked.status_code == 422
        assert "Add patient-holder inputs" in blocked.json()["detail"]

        queued = client.post(f"/api/datasets/{ds.id}/patient-holders")
        assert queued.status_code == 202
        assert queued.json()["kind"] == "patient_holders_update"

    ftd_zip = _make_ftd_zip([("20230103", "000000AAA", "AAA")])
    q3 = _make_13f_zip(
        [
            {
                "ACCESSION_NUMBER": "A1",
                "CIK": "1",
                "SUBMISSIONTYPE": "13F-HR",
                "FILING_DATE": "10-NOV-2023",
                "PERIODOFREPORT": "30-SEP-2023",
            }
        ],
        [
            {
                "ACCESSION_NUMBER": "A1",
                "CUSIP": "000000AAA",
                "SSHPRNAMT": "100",
                "SSHPRNAMTTYPE": "SH",
                "PUTCALL": "",
            },
            *_filler_rows("A1", 19),
        ],
    )
    q4_2024 = _make_13f_zip(
        [
            {
                "ACCESSION_NUMBER": "A2",
                "CIK": "1",
                "SUBMISSIONTYPE": "13F-HR",
                "FILING_DATE": "10-FEB-2025",
                "PERIODOFREPORT": "31-DEC-2024",
            },
            {
                "ACCESSION_NUMBER": "A0",
                "CIK": "1",
                "SUBMISSIONTYPE": "13F-HR",
                "FILING_DATE": "10-NOV-2024",
                "PERIODOFREPORT": "30-SEP-2024",
            },
        ],
        [
            {
                "ACCESSION_NUMBER": "A0",
                "CUSIP": "000000AAA",
                "SSHPRNAMT": "100",
                "SSHPRNAMTTYPE": "SH",
                "PUTCALL": "",
            },
            *_filler_rows("A0", 19),
            {
                "ACCESSION_NUMBER": "A2",
                "CUSIP": "000000AAA",
                "SSHPRNAMT": "100",
                "SSHPRNAMTTYPE": "SH",
                "PUTCALL": "",
            },
            *_filler_rows("A2", 19),
        ],
    )

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/fails-deliver-data"):
            return httpx.Response(
                200,
                text='<a href="/files/node/data/fails-deliver-data/cnsfails202301a.zip">ftd</a>',
            )
        if request.url.path.endswith("cnsfails202301a.zip"):
            return httpx.Response(200, content=ftd_zip)
        if request.url.path.endswith("/form-13f-data-sets"):
            return httpx.Response(
                200,
                text=(
                    '<a href="/files/structureddata/data/form-13f-data-sets/2023q4_form13f.zip">q4</a>'
                    '<a href="/files/structureddata/data/form-13f-data-sets/01dec2024-28feb2025_form13f.zip">span</a>'
                ),
            )
        if request.url.path.endswith("2023q4_form13f.zip"):
            return httpx.Response(200, content=q3)
        if request.url.path.endswith("01dec2024-28feb2025_form13f.zip"):
            return httpx.Response(200, content=q4_2024)
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as client:
        saved = patient_holders_data.attach(
            store, ds.id, lambda *_: None, client=client
        )
    assert saved["metadata"][patient_holders_data.PROVIDER]["through"] == str(end)
    assert saved["metadata"][patient_holders_data.PROVIDER]["wave_count"] == 1
    assert any("01dec2024-28feb2025_form13f.zip" in p for p in calls)

    ext = patient_holders_data.load_extension(store, saved["metadata"])
    assert ext["waves"]["2024-12-31"]["scores"]["AAA"] == 0.0

    # No-op refresh=False keeps existing snapshot without refetching
    before = len(calls)
    with httpx.Client(transport=transport) as client:
        same = patient_holders_data.attach(
            store, saved["id"], lambda *_: None, client=client
        )
    assert same["id"] == saved["id"] and len(calls) == before

    # Verify dataset_updates registers patient_holders_data
    assert any(
        src is patient_holders_data for _, _, src in dataset_updates.RESEARCH_INPUTS
    )

    # Corrupting observation sha triggers clean ResearchError
    bad_meta = {
        **saved["metadata"],
        patient_holders_data.PROVIDER: {
            **saved["metadata"][patient_holders_data.PROVIDER],
            "sha256": "0" * 64,
        },
    }
    with pytest.raises(ResearchError, match="missing or incompatible"):
        patient_holders_data.load_extension(store, bad_meta)

    # Verify dated_sectors hash change invalidates patient_holders metadata
    alt_archive = json.dumps(
        [
            {
                "revid": 1,
                "timestamp": "2025-03-27T18:00:00+00:00",
                "rows": {**labels, "AAA": ["Health Care", "0000000001"]},
            }
        ]
    ).encode()
    wiki_rows = "\n".join(
        [
            "|-\n| AAA || A Corp || Health Care || X || Y || 2020-01-01 || 0000000001",
            "|-\n| BBB || B Corp || Financials || X || Y || 2020-01-01 || 0000000002",
            *(
                f"|-\n| Z{i:03d} || Z Corp || Industrials || X || Y || 2020-01-01 || {10000 + i:010d}"
                for i in range(498)
            ),
        ]
    )
    alt_meta_res = dated_sectors.attach(
        store,
        saved["id"],
        lambda *_: None,
        refresh=True,
        client=httpx.Client(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(
                    200,
                    json={
                        "query": {
                            "pages": [
                                {
                                    "revisions": [
                                        {
                                            "revid": 2,
                                            "timestamp": req.url.params["rvstart"],
                                            "slots": {
                                                "main": {
                                                    "content": (
                                                        "{| class='wikitable'\n"
                                                        "! Symbol !! Security !! GICS Sector !! GICS Sub-Industry !! HQ !! Date !! CIK\n"
                                                        + wiki_rows
                                                        + "\n|}"
                                                    )
                                                }
                                            },
                                        }
                                    ]
                                }
                            ]
                        }
                    },
                )
            )
        ),
    )
    assert patient_holders_data.PROVIDER not in alt_meta_res["metadata"]
    assert alt_archive  # silence unused check

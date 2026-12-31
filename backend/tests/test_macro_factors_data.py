"""Synthetic tests for free FRED + Ken French FF5 macro_factors_data pipeline."""

from __future__ import annotations

import io
import zipfile
from datetime import date
from decimal import Decimal

import httpx
import pytest
from aperture import macro_factors_data
from aperture.api import create_app
from aperture.domain import Bar, Dataset, ResearchError
from aperture.store import Store
from aperture.worker import process_one
from fastapi.testclient import TestClient

HEADER = {"X-Aperture-Client": "1"}


def _fred_csv(series: str, rows: list[tuple[str, str]]) -> bytes:
    lines = [f"observation_date,{series}"] + [f"{d},{v}" for d, v in rows]
    return ("\n".join(lines) + "\n").encode()


def _ff5_zip(rows: list[tuple[str, str, str, str, str, str, str]]) -> bytes:
    lines = [
        "This file was created using synthetic data.",
        "",
        ",Mkt-RF,SMB,HML,RMW,CMA,RF",
        *[",".join(r) for r in rows],
        "",
        "Copyright synthetic test footer",
    ]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("F-F_Research_Data_5_Factors_2x3_daily.CSV", "\n".join(lines))
    return buf.getvalue()


def _mock_client(fred_end="2024-03-28", ff5_end="20240229") -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "fredgraph.csv" in url:
            sid = request.url.params["id"]
            val = {
                "VIXCLS": "14.25",
                "DAAA": "4.80",
                "DBAA": "5.55",
                "DFII10": "1.90",
                "T10Y2Y": "-0.35",
            }[sid]
            return httpx.Response(
                200,
                content=_fred_csv(
                    sid,
                    [
                        ("2023-12-29", "99.99"),  # Must NOT overwrite bundled seed!
                        ("2024-01-02", val),
                        ("2024-01-15", "."),  # Holiday blank ignored cleanly
                        (fred_end, val),
                    ],
                ),
            )
        if "ken.french" in url:
            return httpx.Response(
                200,
                content=_ff5_zip(
                    [
                        ("20231229", "9.99", "0.00", "0.00", "0.00", "0.00", "0.00"),
                        ("20240102", "0.50", "-0.20", "0.10", "0.30", "-0.05", "0.02"),
                        (ff5_end, "0.25", "0.10", "-0.15", "0.05", "0.12", "0.02"),
                    ]
                ),
            )
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler))


def _save_sp500_2024(store: Store, end: date = date(2024, 3, 28)):
    ds = Dataset(
        id="sp24",
        name="S&P 500 Test 2024",
        kind="imported",
        revision=1,
        bars={
            "SPY": (
                Bar(
                    symbol="SPY",
                    session=end,
                    open=Decimal(100),
                    high=Decimal(101),
                    low=Decimal(99),
                    close=Decimal(100),
                    volume=1000,
                ),
            )
        },
        sectors={"SPY": "Index"},
        source="alpaca",
        digest="d2024",
        metadata={
            "provider": "alpaca",
            "membership": {
                "kind": "historical",
                "rosters": [{"effective": "2016-01-04", "symbols": ["AAA"]}],
                "coverage_start": "2016-01-04",
                "coverage_end": str(end),
            },
        },
    )
    return store.save_dataset(ds, b"{}", [])


def test_seed_integrity_and_boundary():
    seed = macro_factors_data.seed()
    assert seed["version"] == macro_factors_data.VERSION
    assert seed["cutoff"] == "2023-12-29"
    for sid in macro_factors_data.FRED_SERIES:
        assert max(seed["fred"][sid]) == "2023-12-29"
        assert min(seed["fred"][sid]) == "2016-01-04"
    assert max(seed["ff5"]) == "2023-12-29"
    assert min(seed["ff5"]) == "2016-01-04"


def test_parsers_and_errors():
    parsed = macro_factors_data.parse_fred_csv(
        _fred_csv(
            "VIXCLS",
            [("2024-01-02", "13.2"), ("2024-01-03", "."), ("2024-01-10", "15.0")],
        ),
        "VIXCLS",
        "2024-01-05",
    )
    assert parsed == {"2024-01-02": 13.2}
    with pytest.raises(ResearchError):
        macro_factors_data.parse_fred_csv(b"", "VIXCLS", "2024-01-05")
    with pytest.raises(ResearchError):
        macro_factors_data.parse_fred_csv(b"\xff\xfe", "VIXCLS", "2024-01-05")

    ff5 = macro_factors_data.parse_ff5_zip(
        _ff5_zip(
            [
                ("20240102", "1.0", "-0.5", "0.2", "0.3", "-0.1", "0.02"),
                ("20240110", "2.0", "0", "0", "0", "0", "0"),
            ]
        ),
        "2024-01-05",
    )
    assert ff5 == {"2024-01-02": [0.01, -0.005, 0.002, 0.003, -0.001, 0.0002]}
    with pytest.raises(ResearchError):
        macro_factors_data.parse_ff5_zip(b"not-a-zip", "2024-01-05")


def test_attach_merge_lag_and_tamper_detection(tmp_path):
    store = Store(tmp_path / "macro.sqlite")
    saved = _save_sp500_2024(store, date(2024, 3, 28))
    with pytest.raises(ResearchError, match="macro and factor inputs"):
        macro_factors_data.require_coverage(
            saved["kind"], saved["metadata"], date(2024, 3, 28)
        )

    msgs = []
    with _mock_client(fred_end="2024-03-26", ff5_end="20240229") as client:
        # 2024-03-26 + 2 trading sessions = 2024-03-28; 2024-02-29 + 45d = 2024-04-14 -> fully covers 2024-03-28!
        attached = macro_factors_data.attach(
            store,
            saved["id"],
            lambda n, m: msgs.append((n, m)),
            refresh=True,
            client=client,
        )
    info = attached["metadata"][macro_factors_data.PROVIDER]
    assert info["through"] == "2024-03-28"
    assert info["fred_through"] == "2024-03-26"
    assert info["ff5_through"] == "2024-02-29"
    assert msgs

    ext = macro_factors_data.load_extension(store, attached["metadata"])
    merged = macro_factors_data.merged_data(ext)
    # Bundled 2023-12-29 must remain untouched (12.45 for VIXCLS, not synthetic 99.99)
    assert merged["fred"]["VIXCLS"]["2023-12-29"] == pytest.approx(12.45)
    assert merged["fred"]["VIXCLS"]["2024-01-02"] == pytest.approx(14.25)
    assert merged["ff5"]["2023-12-29"][0] == pytest.approx(-0.0043)
    assert merged["ff5"]["2024-01-02"][0] == pytest.approx(0.005)
    macro_factors_data.require_coverage(
        attached["kind"], attached["metadata"], date(2024, 3, 28)
    )
    with pytest.raises(ResearchError, match="cover through 2024-03-28"):
        macro_factors_data.require_coverage(
            attached["kind"], attached["metadata"], date(2024, 4, 15)
        )

    # Tampered checksum must fail cleanly
    bad_meta = {
        **attached["metadata"],
        macro_factors_data.PROVIDER: {**info, "sha256": "0" * 64},
    }
    with pytest.raises(ResearchError, match="missing or incompatible"):
        macro_factors_data.load_extension(store, bad_meta)


def test_api_endpoint_and_worker_job(tmp_path, monkeypatch):
    store = Store(tmp_path / "api_macro.sqlite")
    saved = _save_sp500_2024(store, date(2024, 3, 28))
    with TestClient(create_app(store.path, None), headers=HEADER) as client:
        res = client.post(f"/api/datasets/{saved['id']}/macro-factors")
        assert res.status_code == 202
        job = res.json()
        assert job["kind"] == "macro_factors_update"
        orig_attach = macro_factors_data.attach

        def _fake_attach(s, ident, progress, *, refresh=False):
            with _mock_client() as hc:
                return orig_attach(s, ident, progress, refresh=refresh, client=hc)

        monkeypatch.setattr(macro_factors_data, "attach", _fake_attach)
        assert process_one(store)
        state = client.get("/api/state").json()
        done = next(j for j in state["jobs"] if j["id"] == job["id"])
        assert done["state"] == "complete"
        assert "FRED 2024-03-28" in done["message"]
        assert "FF5 2024-02-29" in done["message"]

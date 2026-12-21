"""Check the one-time release and archived purchase timing with fictional filings."""

import json
from datetime import date
from decimal import Decimal

import duckdb
import httpx
import pytest
from aperture import annual_signal_data, dataset_updates, dated_sectors, insider_data
from aperture.api import create_app
from aperture.config import Settings
from aperture.domain import Bar, Dataset, ResearchError, paper_strategy, strategy
from aperture.periodic_income import research_dataset
from aperture.store import Store
from aperture.worker import process_one
from fastapi.testclient import TestClient

RECIPE = "recent_insider_investment"
START = date(2023, 12, 29)
END = date(2024, 1, 12)
ISSUER = "1234567"


def archive_fixture(tmp_path):
    paths = {}
    with duckdb.connect() as con:
        con.execute("""
            CREATE TABLE insider_filings(
                accession VARCHAR, issuerCik VARCHAR, ownerCik VARCHAR,
                filingDate DATE, formType VARCHAR, isOfficer BOOLEAN,
                isDirector BOOLEAN, aff10b5One BOOLEAN
            )
        """)
        con.execute("""
            INSERT INTO insider_filings VALUES
            ('valid', '0001234567', '010', '2024-01-05', '4', true, false, false),
            ('plan', '0001234567', '011', '2024-01-05', '4', true, false, true),
            ('multi', '0001234567', '012', '2024-01-05', '4', true, false, false),
            ('multi', '0001234567', '013', '2024-01-05', '4', false, true, false),
            ('future', '0001234567', '010', '2024-01-16', '4', true, false, false)
        """)
        con.execute("""
            CREATE TABLE insider_transactions(
                accession VARCHAR, issuerCik VARCHAR, rowSk VARCHAR,
                shares DOUBLE, pricePerShare DOUBLE, availableAt TIMESTAMP,
                formType VARCHAR, rowKind VARCHAR, transactionCode VARCHAR,
                acquiredDisposed VARCHAR, directIndirect VARCHAR,
                equitySwapInvolved BOOLEAN, transactionDate DATE, securityTitle VARCHAR
            )
        """)
        con.execute("""
            INSERT INTO insider_transactions
            SELECT accession, issuerCik, accession, 500, 100, filingDate + INTERVAL 4 HOUR,
                   '4', 'nonderiv', 'P', 'A', 'D', false, filingDate, 'Common Stock'
            FROM insider_filings WHERE accession <> 'valid'
            UNION ALL
            SELECT 'valid', '0001234567', 'valid', 1000, 50, '2024-01-08 16:00:00',
                   '4', 'nonderiv', 'P', 'A', 'D', false, '2024-01-03', 'Common Stock'
        """)
        for table in insider_data.TABLES:
            path = tmp_path / f"{table}.parquet"
            con.execute(f"COPY {table} TO '{path}' (FORMAT parquet)")
            paths[table] = path.read_bytes()
    manifest = {
        "dataset": insider_data.MIRROR.split("/datasets/")[1],
        "schemaVersion": 1,
        "generatedAt": "2024-01-16T18:00:00+00:00",
        "tables": {
            table: {
                "manifests": [
                    {
                        "year": 2024,
                        "files": [
                            {
                                "publicPath": f"data/{table}/2024.parquet",
                                "size": len(payload),
                                "sha256": insider_data.digest(payload),
                            }
                        ],
                    }
                ]
            }
            for table, payload in paths.items()
        },
    }

    def respond(request):
        if request.url.path.endswith("/snapshot.json"):
            return httpx.Response(200, json=manifest)
        return httpx.Response(200, content=paths[request.url.path.split("/")[-2]])

    return httpx.MockTransport(respond), paths


def setup_snapshot(store):
    fact = {
        "val": 1_000_000_000,
        "filed": "2024-01-04",
        "end": "2023-12-31",
        "accn": "0001234567-24-000001",
        "form": "10-K",
    }
    company = {
        "cik": int(ISSUER),
        "facts": {
            "us-gaap": {
                "Assets": {"units": {"USD": [fact]}},
                "CommonStockSharesOutstanding": {
                    "units": {
                        "shares": [
                            {**fact, "val": 200_000_000},
                            {**fact, "val": 999_000_000, "filed": "2024-01-16"},
                        ]
                    }
                },
            }
        },
    }
    company_id = store.observe(
        "sec",
        "https://data.sec.gov/api/xbrl/companyfacts/CIK0001234567.json?{}",
        json.dumps(company).encode(),
    )
    labels = json.dumps(
        [
            {
                "revid": 7,
                "timestamp": "2024-01-04T18:00:00+00:00",
                "rows": {"FAKE": ["Industrials", "0001234567"]},
            }
        ]
    ).encode()
    sha = insider_data.digest(labels)
    sector_id = store.observe(dated_sectors.PROVIDER, "test sector revision", labels)
    metadata = {
        "provider": "alpaca",
        "membership": {
            "kind": "historical",
            "rosters": [
                {"effective": str(START), "symbols": ["FAKE"]},
            ],
        },
        "fundamentals": {
            "observation_ids": [company_id],
            "annual_income_count": 1,
            "record_count": 1,
        },
        dated_sectors.PROVIDER: {
            "observation_id": sector_id,
            "sha256": sha,
            "through": str(END),
            "version": dated_sectors.VERSION,
        },
    }
    bars = {
        s: tuple(Bar(s, day, *([Decimal(100)] * 4), 1_000_000) for day in (START, END))
        for s in ("FAKE", "SPY")
    }
    dataset = Dataset(
        "fictional-market",
        "Fictional Research archive",
        "imported",
        1,
        bars,
        {"FAKE": "Industrials"},
        "test",
        "fictional-market",
        metadata,
    )
    return store.save_dataset(dataset, b"fictional-market", [])


def test_archive_attachment_and_paper_scope(tmp_path, monkeypatch):
    db = tmp_path / "research.sqlite3"
    store = Store(db)
    parent = setup_snapshot(store)
    transport, _ = archive_fixture(tmp_path)
    original = insider_data.mirror_purchases

    def mocked_purchases(_client, *args):
        with httpx.Client(transport=transport) as vendor:
            return original(vendor, *args)

    monkeypatch.setattr(insider_data, "mirror_purchases", mocked_purchases)
    assert paper_strategy(RECIPE)["paper_sp500_only"]
    with pytest.raises(ResearchError, match="Live"):
        paper_strategy(RECIPE, live=True)
    assert not strategy(RECIPE)["research_only"]

    with TestClient(create_app(db, web_path=None)) as browser:
        headers = {"x-aperture-client": "1"}
        body = {
            "dataset_id": parent["id"],
            "strategy_id": RECIPE,
            "start": str(START),
            "end": str(END),
        }
        refused = browser.post("/api/tasks/backtest", headers=headers, json=body)
        assert refused.status_code == 422
        assert "Add insider research inputs" in refused.text
        response = browser.post(
            f"/api/datasets/{parent['id']}/insider-research", headers=headers, json={}
        )
        assert response.status_code == 202

    assert process_one(store)
    saved, original_parent = store.datasets()
    assert original_parent == parent
    assert saved["id"] != parent["id"]
    assert saved["metadata"][insider_data.PROVIDER]["through"] == str(END)
    prepared = research_dataset(store, saved["id"], strategy(RECIPE))
    raw = prepared.insider_research
    assert len(raw["purchases"][ISSUER]) == 1
    disclosed, _, dollars = raw["purchases"][ISSUER][0]
    assert disclosed == "2024-01-08" and dollars == 50_000
    assert insider_data.available_after(date.fromisoformat(disclosed)) == date(
        2024, 1, 9
    )
    assert raw["shares"][ISSUER][0][-2:] == [200_000_000, 1_000_000_000]
    assert prepared.bars == store.dataset(parent["id"]).bars
    assert insider_data.attach(store, saved["id"], lambda *_: None)["id"] == saved["id"]


def test_archive_rejects_content_not_matching_manifest(tmp_path):
    transport, _ = archive_fixture(tmp_path)

    def intercept(request):
        if request.url.path.endswith(".parquet"):
            return httpx.Response(200, content=b"bad bytes")
        return transport.handle_request(request)

    with (
        httpx.Client(transport=httpx.MockTransport(intercept)) as client,
        pytest.raises(ResearchError, match="changed while downloading"),
    ):
        insider_data.mirror_purchases(client, {ISSUER}, END, lambda *_: None)


def test_dataset_update_adds_new_strategy_inputs_and_retries_partial_refresh(
    tmp_path, monkeypatch
):
    store = Store(tmp_path / "research.sqlite3")
    existing = setup_snapshot(store)
    parent = store.dataset(existing["id"])
    transport, _ = archive_fixture(tmp_path)
    mirror_purchases = insider_data.mirror_purchases
    renewal = {"fail": True}
    steps = []

    def market(store, requested, base, progress, provider, *, complete):
        assert complete
        steps.append("market")
        progress(98, "Finished SEC stage")
        raw = f"market refresh {len(steps)}".encode()
        return store.save_metadata_snapshot(
            existing["id"],
            insider_data.digest(raw),
            parent.sectors,
            {k: v for k, v in parent.metadata.items() if k != dated_sectors.PROVIDER},
            raw,
            "Fictional market refresh",
        )

    def dated_revision(client, cutoff, on_wait):
        steps.append("dated")
        return {
            "revid": 7,
            "timestamp": "2024-01-04T18:00:00+00:00",
            "rows": {"FAKE": ["Industrials", "0001234567"]},
        }

    def filing_shard(*args, listing_research=False):
        assert listing_research
        steps.append("annual")
        if renewal["fail"]:
            raise ResearchError("Test SEC annual archive outage")
        return []

    def purchases(_client, *args):
        steps.append("insider")
        with httpx.Client(transport=transport) as vendor:
            data, _, proof = mirror_purchases(vendor, *args)
        return data, date(2024, 1, 10), proof

    monkeypatch.setattr(dataset_updates, "_update_market", market)
    monkeypatch.setattr(dated_sectors, "revision", dated_revision)
    monkeypatch.setattr(insider_data, "mirror_purchases", purchases)
    monkeypatch.setattr(annual_signal_data, "read_issuer", filing_shard)
    monkeypatch.setattr("aperture.reference_signals.filing_coverage", lambda _: {})
    monkeypatch.setattr(
        "aperture.api.settings", lambda: Settings("test", "test", "qa@example.com")
    )
    monkeypatch.setattr(
        dataset_updates,
        "STRATEGIES",
        [
            strategy(RECIPE),
            {
                "id": "new_filing_strategy",
                "implemented": True,
                "requires_filing_signals": True,
            },
        ],
    )

    with TestClient(create_app(store.path, web_path=None)) as client:
        path = f"/api/datasets/{existing['id']}/update"
        headers = {"x-aperture-client": "1"}
        assert client.post(path, headers=headers, json={}).status_code == 202
        assert process_one(store)
        assert steps == ["market", "dated", "annual", "insider"]
        failed = store.jobs()[0]
        assert failed["state"] == "failed"
        assert "Test SEC annual archive outage" in failed["message"]
        assert (
            store.datasets()[0]["metadata"][insider_data.PROVIDER]["through"]
            == "2024-01-10"
        )
        assert store.dataset(existing["id"]) == parent

        renewal["fail"] = False
        assert client.post(path, headers=headers, json={}).status_code == 202
        assert process_one(store)

    assert steps[4:] == ["market", "annual", "insider"]  # Dated source reuse.
    done = store.jobs()[0]
    assert done["state"] == "complete"
    assert "Insider research inputs through 2024-01-10" in done["message"]
    result = store.result(done["result_id"])
    final = store.dataset(result["dataset_id"])
    assert final.bars == parent.bars
    assert final.metadata[annual_signal_data.PROVIDER]["through"] == str(END)
    assert final.metadata[dated_sectors.PROVIDER]["through"] == str(END)
    assert store.dataset(existing["id"]) == parent

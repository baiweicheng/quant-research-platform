"""Exercise pinned next-session shares and dated sectors using fictional observations."""

import json
from datetime import date
from decimal import Decimal

import pytest
from aperture import calendar, dated_sectors, filed_shares
from aperture.api import create_app
from aperture.domain import Bar, Dataset, ResearchError, paper_strategy, strategy
from aperture.periodic_income import research_dataset
from aperture.sector_balanced_index_sampling import (
    STRATEGY_ID,
    SectorBalancedIndexSampling,
)
from aperture.store import Store
from aperture.worker import process_one
from fastapi.testclient import TestClient

START = date(2024, 1, 5)
END = date(2024, 3, 22)
ISSUER = 9000000


def save_fictional_snapshot(store):
    dates = calendar.sessions(date(2022, 12, 1), END)
    names = [f"ZZ{chr(65 + i // 9)}{chr(65 + i % 9)}" for i in range(27)]
    sectors = dict(zip(names, sorted(dated_sectors.WIKI_SECTORS)[:9] * 3, strict=True))
    observation_ids = []
    labels = {}
    for i, symbol in enumerate(names):
        issuer = ISSUER + i
        cik = f"{issuer:010d}"
        labels[symbol] = [sectors[symbol], cik]
        filing = {
            "filed": "2024-01-04",
            "end": "2023-12-31",
            "accn": f"{cik}-24-000001",
            "form": "10-K",
        }
        later = {
            **filing,
            "filed": "2024-01-05",
            "accn": f"{cik}-24-000002",
        }
        assets = [{**filing, "val": 1_000_000_000}]
        shares = [{**filing, "val": 20_000_000 + 500_000 * i}]
        if i == 0:
            assets.append({**later, "val": 1_000_000_000})
            shares.append({**later, "val": 23_000_000})
        facts = {
            "cik": issuer,
            "facts": {
                "us-gaap": {
                    "Assets": {"units": {"USD": assets}},
                    "CommonStockSharesOutstanding": {"units": {"shares": shares}},
                }
            },
        }
        observation_ids.append(
            store.observe(
                "sec",
                f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json?{{}}",
                json.dumps(facts).encode(),
            )
        )
    archive = json.dumps(
        [
            {
                "revid": 1,
                "timestamp": "2024-01-04T18:00:00+00:00",
                "rows": labels,
            }
        ]
    ).encode()
    bars = {}
    for i, symbol in enumerate([*names, "SPY"]):
        rows = []
        for j, day in enumerate(dates):
            close = Decimal(100 + i + j % 17) + Decimal((i * j) % 37) / 100
            rows.append(
                Bar(
                    symbol,
                    day,
                    close,
                    close,
                    close,
                    close,
                    1_000_000,
                    available_at=calendar.available_time(day),
                )
            )
        bars[symbol] = tuple(rows)

    data = Dataset(
        "fictional-index-sampling",
        "Fictional index sampling archive",
        "imported",
        1,
        bars,
        sectors,
        "Fictional fixtures only",
        "fictional-index-sampling",
        {
            "provider": "alpaca",
            "membership": {
                "kind": "historical",
                "coverage_start": str(dates[0]),
                "coverage_end": str(END),
                "additional_symbols": [],
                "rosters": [{"effective": str(dates[0]), "symbols": names}],
            },
            "fundamentals": {
                "observation_ids": observation_ids,
                "record_count": len(names),
            },
            dated_sectors.PROVIDER: {
                "observation_id": store.observe(
                    dated_sectors.PROVIDER, "fictional archive", archive
                ),
                "sha256": filed_shares.digest(archive),
                "through": str(END),
                "version": dated_sectors.VERSION,
            },
        },
    )
    return store.save_dataset(data, b"fictional-index-sampling", [])


def test_research_catalog_timing_and_worker(tmp_path):
    db = tmp_path / "research.sqlite3"
    store = Store(db)
    saved = save_fictional_snapshot(store)
    recipe = strategy(STRATEGY_ID)
    assert paper_strategy(STRATEGY_ID)["paper_sp500_only"]
    with pytest.raises(ResearchError, match="Live"):
        paper_strategy(STRATEGY_ID, live=True)

    earlier = research_dataset(store, saved["id"], recipe, end=date(2023, 12, 31))
    assert earlier.filed_share_history == {} and earlier.dated_sector_history is None
    dataset = research_dataset(store, saved["id"], recipe, end=END)
    book = SectorBalancedIndexSampling(dataset)
    issuer = str(ISSUER)
    first = next(row for row in book.candidates(START) if row.issuer == issuer)
    second = next(
        row for row in book.candidates(date(2024, 1, 8)) if row.issuer == issuer
    )
    assert first.filing[1] == "2024-01-04"
    assert second.filing[1] == "2024-01-05"

    with TestClient(
        create_app(db, web_path=None), headers={"X-Aperture-Client": "1"}
    ) as client:
        item = next(
            item
            for item in client.get("/api/state").json()["strategies"]
            if item["id"] == STRATEGY_ID
        )
        assert (
            not item["research_only"]
            and item["validation_inputs"]["cost_profile"] == "higher"
        )
        response = client.post(
            "/api/tasks/backtest",
            json={
                "strategy_id": STRATEGY_ID,
                "dataset_id": saved["id"],
                "start": str(START),
                "end": str(END),
                "cost_profile": "higher",
                "dividend_model": "ex_date",
                "coverage_mode": "strict",
            },
        )
        assert response.status_code == 202, response.json()
        assert process_one(store)
        job = next(job for job in store.jobs() if job["id"] == response.json()["id"])
        assert job["state"] == "complete", job["message"]
        body = client.get(f"/api/results/{job['result_id']}").json()
        assert body.get("decisions"), body
        assert len(body["decisions"][0]["targets"]) == 20
        assert body["decisions"][0]["execute_session"] == "2024-01-08"
        assert len(body["decisions"]) == 3
        for decision in body["decisions"]:
            weights = [Decimal(value) for value in decision["targets"].values()]
            assert max(weights) <= Decimal(".06")
            assert sum(weights) <= Decimal(".97")

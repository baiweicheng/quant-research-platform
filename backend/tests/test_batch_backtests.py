import json
from dataclasses import replace
from datetime import date
from decimal import Decimal as D

import pytest
from aperture import calendar
from aperture.api import create_app
from aperture.backtest import run
from aperture.domain import AnnualStatement, Bar, Dataset, Policy, ResearchError
from aperture.ingest import parse_csv
from aperture.worker import process_one
from fastapi.testclient import TestClient
from test_storage_api import CSV, HEADER


@pytest.fixture
def batch(tmp_path, expose_archived):
    expose_archived("momentum", "value_momentum")
    app = create_app(tmp_path / "batch.sqlite3", None)
    dataset, raw, warnings = parse_csv(CSV, "Captured inputs", "Independent fixture")
    filing = AnnualStatement(
        symbol="ABC",
        cik="0000000001",
        start=date(2023, 10, 1),
        end=date(2024, 9, 30),
        filed=date(2024, 12, 16),
        available_at=calendar.available_time(date(2024, 12, 17)),
        accession="0000000001-24-000001",
        form="10-K",
        assets=None,
        gross_profit=None,
        eps=D(4),
        eps_compatible=True,
    )
    dataset = replace(
        dataset,
        metadata={"fundamentals": {"record_count": 1}},
        fundamentals={"ABC": (filing,)},
    )
    app.state.store.save_dataset(dataset, raw, warnings)
    payload = {
        "dataset_id": dataset.id,
        "strategy_ids": ["momentum", "value_momentum"],
        "start": "2025-01-06",
        "end": "2025-01-07",
        "capital": "123456",
        "coverage_mode": "coverage_limited",
        "dividend_model": "ex_date",
        "cost_profile": "higher",
    }
    return app, TestClient(app), payload


def test_one_submission_keeps_common_inputs_and_saves_independent_results(batch):
    app, client, payload = batch
    response = client.post("/api/tasks/backtests", json=payload, headers=HEADER)
    assert response.status_code == 202, response.text
    accepted = response.json()
    assert accepted["count"] == 2
    assert len({j["id"] for j in accepted["jobs"]}) == 2
    for job, identifier in zip(accepted["jobs"], payload["strategy_ids"]):
        assert job["kind"] == "backtest"
        assert json.loads(job["payload"]) == {
            **{k: v for k, v in payload.items() if k != "strategy_ids"},
            "strategy_id": identifier,
        }
    repeated = client.post(
        "/api/tasks/backtests",
        json={
            **payload,
            "strategy_ids": ["value_momentum", "momentum", "momentum"],
        },
        headers=HEADER,
    ).json()
    assert {j["id"] for j in repeated["jobs"]} == {j["id"] for j in accepted["jobs"]}
    assert len(app.state.store.jobs()) == 2
    assert {j["strategy_id"] for j in app.state.store.jobs()} == set(
        payload["strategy_ids"]
    )
    assert all("payload" not in j for j in app.state.store.jobs())
    assert process_one(app.state.store) and process_one(app.state.store)
    jobs = app.state.store.jobs()
    assert all(j["state"] == "complete" for j in jobs), jobs
    results = app.state.store.results("backtest")
    assert {r["strategy"]["id"] for r in results} == set(payload["strategy_ids"])
    assert all(r["dataset_id"] == payload["dataset_id"] for r in results)
    for result in results:
        saved = app.state.store.result(result["id"])
        assert saved["policy"]["cost_model"] == "liquidity-v1"
        assert saved["policy"]["slippage_bps"] == "15"


@pytest.mark.parametrize(
    "change",
    [
        {"strategy_ids": []},
        {"strategy_ids": ["momentum", "unknown"]},
        {"strategy_ids": ["momentum", "diversified_earnings_size"]},
        {"strategy_ids": ["momentum", "liquidity_volatility_rotation"]},
        {"strategy_ids": ["momentum", "profitable_liquidity_leaders"]},
        {"dataset_id": "deleted"},
        {"start": "2024-01-01"},
        {"capital": "NaN"},
        {"cost_profile": "invalid"},
        {"end": "2025-01-06"},
    ],
)
def test_invalid_selection_queues_nothing(batch, change):
    app, client, payload = batch
    r = client.post("/api/tasks/backtests", json={**payload, **change}, headers=HEADER)
    assert r.status_code == 422
    assert app.state.store.jobs() == []


def test_transaction_rolls_back_earlier_tasks_when_a_later_input_disappears(batch):
    app, _, payload = batch
    task = {k: v for k, v in payload.items() if k != "strategy_ids"}
    task["strategy_id"] = "momentum"
    with pytest.raises(ResearchError, match="no longer available"):
        app.state.store.enqueue_many(
            "backtest", [task, {**task, "dataset_id": "removed"}]
        )
    assert app.state.store.jobs() == []


@pytest.mark.parametrize("fixed_list", [False, True])
def test_strict_reports_supplement_or_custom_decision_gap_without_blocking(fixed_list):
    days = calendar.sessions(date(2024, 1, 2), date(2025, 2, 4))
    decision, end = days[-2:]
    meta = (
        {"custom_symbols": ["AAA", "BBB"]}
        if fixed_list
        else {
            "membership": {
                "kind": "historical",
                "coverage_start": str(days[0]),
                "coverage_end": str(end),
                "rosters": [{"effective": str(days[0]), "symbols": ["AAA"]}],
                "additional_symbols": ["BBB"],
            }
        }
    )
    ds = Dataset(
        "test",
        "Supplement gap",
        "imported",
        1,
        {
            name: tuple(
                Bar(name, day, *([D(10 + i * inc)] * 4), 10_000)
                for i, day in enumerate(days)
            )
            for name, inc in (("AAA", 1), ("BBB", 2))
        },
        {"AAA": "A", "BBB": "B"},
        "fixture",
        "digest",
        meta,
    )
    clean = run(ds, "momentum", decision, end, D(1000), Policy(positions=1))
    assert set(clean["decisions"][0]["targets"]) == {"BBB"}
    assert not clean["coverage"]["decision_exclusions"]
    gapped = replace(
        ds,
        bars={
            **ds.bars,
            "BBB": tuple(b for b in ds.bars["BBB"] if b.session != decision),
        },
    )
    report = run(gapped, "momentum", decision, end, D(1000), Policy(positions=1))
    assert set(report["decisions"][0]["targets"]) == {"AAA"}
    assert report["coverage"]["excluded_count"] == 0  # No whole-run exclusions.
    assert report["coverage"]["decision_scope"] == (
        "fixed_list" if fixed_list else "supplemental"
    )
    assert report["coverage"]["decision_exclusions"] == [
        {
            "symbol": "BBB",
            "reason": "Needs 253 complete sessions available by this decision.",
            "decisions": 1,
            "first": str(decision),
            "last": str(decision),
        }
    ]

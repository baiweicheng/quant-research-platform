"""Low Accrual research only, using invented later filings."""

import json
from dataclasses import replace
from datetime import date

import pytest
from aperture import accrual_filings as filings
from aperture.api import create_app
from aperture.backtest import weekly_model
from aperture.domain import (
    ACCRUAL_FILTERED,
    LOW_ACCRUAL,
    ResearchError,
    backtest_policy,
    strategy,
)
from aperture.low_accrual import latest, resolve
from aperture.periodic_income import research_dataset
from aperture.store import Store
from aperture.worker import process_one
from fastapi.testclient import TestClient
from test_sector_balanced_index_sampling import (
    END,
    ISSUER,
    START,
    save_fictional_snapshot,
)


def add_income(source):
    tags = source["facts"]["us-gaap"]
    assets = tags["Assets"]["units"]["USD"]
    first = assets[0]
    assets.append({**first, "end": "2022-12-31", "val": 800_000_000})
    flow = {**first, "start": "2023-01-01"}
    tags[filings.CASH] = {
        "units": {"USD": [{**flow, "val": 90_000_000 + source["cik"] - ISSUER}]}
    }
    tags["ProfitLoss"] = {"units": {"USD": [{**flow, "val": 45_000_000}]}}


def test_original_annual_only_and_conflicts():
    fact = {
        "accn": "0000000001-24-000001",
        "form": "10-K",
        "filed": "2024-01-04",
        "end": "2023-12-31",
        "val": 1_000_000_000,
    }
    tags = {"Assets": {"units": {"USD": [fact]}}}
    source = {"cik": ISSUER, "facts": {"us-gaap": tags}}
    add_income(source)
    flows = tags[filings.CASH]["units"]["USD"]
    flows.extend(
        [
            {**flows[0], "form": "10-K/A", "val": 2},
            {
                **flows[0],
                "accn": "0000000001-24-000002",
                "filed": "2024-03-28",
                "val": 3,
            },
        ]
    )
    assert not filings.annual_reports(source, date(2024, 1, 3))
    rows = filings.annual_reports(source, END)
    assert len(rows) == 1
    assert latest(rows, date(2024, 1, 4)) is None
    assert latest(rows, START)["score"] == pytest.approx(0.05)
    assert latest(rows, date(2025, 8, 1)) is None
    flows.append({**flows[0], "val": 12})
    assert latest(rows + filings.annual_reports(source, END), START) is None


def test_alias_requires_the_dated_issuer():
    assert resolve("META", {"FB": ("Communication Services", "1326801")}, START) == (
        "Communication Services",
        "1326801",
    )
    assert resolve("META", {"FB": ("Communication Services", "999")}, START) is None


@pytest.mark.parametrize("identifier", [LOW_ACCRUAL, ACCRUAL_FILTERED])
def test_pinned_inputs_and_research_job(
    tmp_path, monkeypatch, identifier, expose_archived
):
    expose_archived(LOW_ACCRUAL)
    store = Store(tmp_path / "isolated.sqlite")
    original = store.observe

    def observe(provider, resource, body):
        if provider == "sec":
            obj = json.loads(body)
            add_income(obj)
            body = json.dumps(obj).encode()
        return original(provider, resource, body)

    monkeypatch.setattr(store, "observe", observe)
    saved = save_fictional_snapshot(store)
    recipe = strategy(identifier)
    if identifier == ACCRUAL_FILTERED:

        def unexpected_shares(*_):
            pytest.fail("The enhanced index does not use a share count")

        monkeypatch.setattr("aperture.filed_shares.annual_shares", unexpected_shares)
    data = research_dataset(store, saved["id"], recipe, end=END)
    assert len(data.accrual_history) == 27
    if identifier == ACCRUAL_FILTERED:
        assert data.filed_share_history is None
    model = weekly_model(data, recipe)
    policy = backtest_policy("higher")
    ranks, _, weights, _, audit = model.decision(START, policy, {})
    assert len(weights) == 20 and max(weights.values()) <= policy.max_weight
    assert audit["assessed"] == audit["members"] == 27
    assert all(r.components["available"] == str(START) and r.score > 0 for r in ranks)
    assert model.decision(date(2024, 1, 12), policy, weights) is None
    # The fictional sector history starts January 4. Give the review a
    # one-year warm-up so its first completed week is January 5.
    review_data = replace(
        data,
        bars={
            s: tuple(row for row in rows if row.session >= date(2023, 1, 3))
            for s, rows in data.bars.items()
        },
    )
    day, proposal = weekly_model(review_data, recipe).weekly_review(END, policy)
    assert day == END and len(proposal[2]) == 20
    missing = replace(
        data, accrual_history=dict(list(data.accrual_history.items())[2:])
    )
    with pytest.raises(ResearchError, match="25 of 27"):
        weekly_model(missing, recipe).decision(START, policy, {})
    with TestClient(
        create_app(store.path, None), headers={"X-Aperture-Client": "1"}
    ) as client:
        payload = {
            "strategy_id": identifier,
            "dataset_id": saved["id"],
            "start": "2024-01-04",
            "end": str(END),
        }
        for key, bad in [
            ("cost_profile", "standard"),
            ("coverage_mode", "coverage_limited"),
            ("dividend_model", "pay_date"),
        ]:
            assert (
                client.post(
                    "/api/tasks/backtest", json={**payload, key: bad}
                ).status_code
                == 422
            )
        response = client.post("/api/tasks/backtest", json=payload)
        assert response.status_code == 202, response.text
        assert process_one(store)
        job = next(j for j in store.jobs() if j["id"] == response.json()["id"])
        assert job["state"] == "complete", job["message"]

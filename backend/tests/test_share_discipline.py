"""Fictional later filings and share-count sampling tests."""

import json
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from aperture import share_discipline as sd
from aperture.api import create_app
from aperture.backtest import weekly_model
from aperture.domain import (
    SHARE_DISCIPLINE,
    STRATEGY_RELEASE_ORDER,
    ResearchError,
    backtest_policy,
    paper_strategy,
    strategy,
)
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


def test_ranks_and_strict_challenge():
    assert sd.percentiles({"a": 1, "b": 1, "c": 3, "d": None}) == {
        "a": 0.25,
        "b": 0.25,
        "c": 1,
    }
    order = list("ABCDEFGHIJKLMNOPQRSTU")
    scores = dict.fromkeys(order, 0.5)
    scores["A"] = 0.58
    sectors = {s: s for s in order}
    old = order[1:]
    assert sd.select(order, scores, sectors, old, True) == old
    scores["A"] = 0.581
    assert sd.select(order, scores, sectors, old, False) == old
    assert set(sd.select(order, scores, sectors, old, True)) == set(order[:-1])
    sectors.update(dict.fromkeys(order[:6], "one"))
    assert sd.select(order, scores, sectors, old, True) == old
    assert len(sd.select(order, scores, dict.fromkeys(order, "one"), [], True)) == 20


def test_roe_clipping_age_and_gap():
    years = [
        (date(y, 12, 31), n, e, s)
        for y, n, e, s in [
            (2023, 15, 200, 90),
            (2022, 500, 100, 100),
            (2021, 10, -10, 90),
        ]
    ]
    assert sd.metrics(years, START) == pytest.approx((0.1 / 3, 0.1))
    assert sd.metrics(years[:2], START)[0] is None
    assert sd.metrics(years[::2], START) == (None, None)
    assert sd.metrics(years, date(2025, 9, 1)) == (None, None)


def test_cover_date_and_versions():
    rows = [
        ["2024-02-01", "2023-12-31", "a", sd.INCOME[0], 12, "2023-01-01"],
        ["2024-02-01", "2023-12-31", "a", sd.BALANCE[0], 100, ""],
        ["2024-02-01", "2023-12-31", "a", sd.BALANCE[1], 60, ""],
        ["2024-02-01", "2024-01-29", "a", sd.SHARES[-1], 42, ""],
    ]
    assert sd.annual_records(rows) == [(date(2023, 12, 31), 12, 40, 42)]
    rows.append(["2025-02-01", "2023-12-31", "b", sd.INCOME[0], 15, "2023-01-01"])
    assert sd.annual_records(rows)[0][1] == 15


def test_discipline_pinned_snapshot(tmp_path, monkeypatch):
    recipe = strategy(SHARE_DISCIPLINE)
    assert recipe["version"] == "1.1.0" and recipe["issuer_cap"]
    assert STRATEGY_RELEASE_ORDER[-1] == SHARE_DISCIPLINE
    assert (
        recipe["research_only"]
        and not recipe["live_enabled"]
        and not recipe["paper_enabled"]
    )
    with pytest.raises(ResearchError):
        paper_strategy(SHARE_DISCIPLINE)
    store = Store(tmp_path / "fixture.db")
    original = store.observe

    def observe(provider, resource, body):
        if provider == "sec":
            obj = json.loads(body)
            gaap = obj["facts"]["us-gaap"]
            shares = gaap[sd.SHARES[2]]["units"]["shares"]
            base = shares[0]
            income = []
            book = []
            for year in (2021, 2022, 2023):
                period = {**base, "end": f"{year}-12-31"}
                income.append({**period, "start": f"{year}-01-01", "val": 10})
                book.append({**period, "val": 50})
                if year < 2023:
                    shares.append({**period, "val": 25_000_000})
            gaap[sd.INCOME[0]] = {"units": {"USD": income}}
            gaap[sd.BOOK[0]] = {"units": {"USD": book}}
            body = json.dumps(obj).encode()
        return original(provider, resource, body)

    monkeypatch.setattr(store, "observe", observe)
    saved = save_fictional_snapshot(store)
    data = research_dataset(store, saved["id"], recipe, end=END)
    policy = backtest_policy("higher")
    model = weekly_model(data, recipe)
    rows, _, targets, _, audit = model.decision(START, policy, {})
    assert audit["members"] == audit["assessed"] == 27
    assert audit["selection_refresh"] and len(targets) == 20
    assert max(targets.values()) <= Decimal(".06") and sum(targets.values()) <= Decimal(
        ".97"
    )

    def shrink(rows):
        return next(
            s.components["share_reduction"]
            for s in rows
            if s.components["cik"] == str(ISSUER)
        )

    assert shrink(rows) == pytest.approx(0.2)
    following = model.decision(date(2024, 1, 12), policy, targets)
    assert not following[4]["selection_refresh"]
    assert following[2].keys() == targets.keys()
    assert shrink(following[0]) == pytest.approx(0.08)
    # Start the review after this fixture's invented sector history begins.
    review_data = replace(
        data,
        bars={
            s: tuple(b for b in rows if b.session >= date(2023, 1, 3))
            for s, rows in data.bars.items()
        },
    )
    assert weekly_model(review_data, recipe).weekly_review(END, policy)[0] == END
    missing = replace(
        data, discipline_history=dict(list(data.discipline_history.items())[2:])
    )
    with pytest.raises(ResearchError, match="25 of 27"):
        weekly_model(missing, recipe).decision(START, policy, {})
    with TestClient(
        create_app(store.path, None), headers={"X-Aperture-Client": "1"}
    ) as client:
        payload = {
            "strategy_id": SHARE_DISCIPLINE,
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
        assert response.status_code == 202
        assert process_one(store)
        job = next(j for j in store.jobs() if j["id"] == response.json()["id"])
        assert job["state"] == "complete", job["message"]


def test_issuer_budget_and_class_split():
    policy = backtest_policy("higher")
    selected = list("ABCDEFGHIJKLMNOPQRST")
    labels = {s: (str(i // 5), str(i + 1)) for i, s in enumerate(selected)}
    scales = dict.fromkeys(selected, Decimal(1))
    single, totals, _ = sd.issuer_weights(selected, labels, scales, policy)
    assert set(single.values()) == {Decimal(".0485")} and len(totals) == 20
    labels["B"] = ("0", "00001")
    scales["A"] = Decimal("1.25")
    weights, totals, _ = sd.issuer_weights(selected, labels, scales, policy)
    assert len(weights) == 20 and len(totals) == 19
    assert weights["A"] == Decimal(".033333333")
    assert weights["B"] == Decimal(".026666666")
    assert totals["1"] == weights["A"] + weights["B"]
    assert max(totals.values()) <= policy.max_weight
    assert Decimal(".96999997") <= sum(weights.values()) <= Decimal(".97")
    for sector in range(4):
        assert sum(
            v for s, v in weights.items() if labels[s][0] == str(sector)
        ) <= Decimal(".25")
    labels["B"] = ("1", "1")
    with pytest.raises(ResearchError, match="Conflicting sectors"):
        sd.issuer_weights(selected, labels, scales, policy)


def test_issuer_capacity_leaves_cash():
    policy = backtest_policy("higher")
    selected = list("ABCDEFGHIJKLMNOPQRST")
    labels = {s: (str(i // 4), str(i // 2 + 1)) for i, s in enumerate(selected)}
    labels["A"] = ("0", "0001001039")
    labels["B"] = ("0", "1744489")
    weights, totals, notes = sd.issuer_weights(
        selected, labels, dict.fromkeys(selected, Decimal(1)), policy
    )
    assert totals["1744489"] == Decimal(".06")
    assert len(totals) == 10 and len(weights) == 20
    assert sum(weights.values()) == Decimal(".60") and notes
    labels["A"] = ("0", "")
    with pytest.raises(ResearchError, match="dated issuer"):
        sd.issuer_weights(selected, labels, dict.fromkeys(selected, Decimal(1)), policy)

import json
from dataclasses import replace
from datetime import date
from decimal import Decimal as D

import pytest
from aperture import calendar
from aperture.api import create_app
from aperture.backtest import run
from aperture.domain import (
    HIDDEN_STRATEGIES,
    Bar,
    Dataset,
    Policy,
    ResearchError,
    backtest_policy,
    strategy,
)
from aperture.experiments import create, enqueue, history, protocol, trial
from aperture.store import Store
from aperture.worker import process_one
from fastapi.testclient import TestClient

HEADER = {"X-Aperture-Client": "1"}


@pytest.fixture
def experiment(tmp_path):
    store = Store(tmp_path / "research.sqlite")
    days = calendar.sessions(date(2022, 1, 3), date(2025, 1, 10))
    rows = tuple(
        Bar(
            "ABC",
            d,
            *([D(100) + D(i) / 10] * 4),
            10000,
            available_at=calendar.available_time(d),
        )
        for i, d in enumerate(days)
    )
    ds = Dataset(
        "d",
        "Known path",
        "imported",
        1,
        {"ABC": rows},
        {"ABC": "A"},
        "Independent fixture",
        "fixture",
    )
    store.save_dataset(ds, b"fixture", [])
    payload = {
        "name": "Frozen study",
        "hypothesis": "Persistent momentum should survive higher costs.",
        "dataset_id": "d",
        "strategy_id": "momentum",
        "start": "2023-02-01",
        "holdout_start": "2024-08-01",
        "end": "2025-01-10",
        "capital": "100000",
    }
    return store, ds, payload


@pytest.fixture
def momentum_experiment(experiment, expose_archived):
    expose_archived("momentum")
    return experiment


@pytest.mark.parametrize("identifier", sorted(HIDDEN_STRATEGIES))
def test_archived_strategy_is_unavailable_to_research_and_queued_jobs(
    experiment, identifier, monkeypatch
):
    store, _, data = experiment
    with monkeypatch.context() as past:
        past.setattr(
            "aperture.domain.ARCHIVED_STRATEGIES", HIDDEN_STRATEGIES - {"momentum"}
        )
        p = create(store, data)
    archived = {**p, "strategy_id": identifier, "strategy": strategy(identifier)}
    with store.connect() as db:
        db.execute(
            "UPDATE protocols SET body=? WHERE id=?", (json.dumps(archived), p["id"])
        )

    task = {
        **{k: data[k] for k in ("dataset_id", "start", "end")},
        "strategy_id": identifier,
    }
    with TestClient(create_app(store.path, None), headers=HEADER) as client:
        state = client.get("/api/state").json()
        assert [s["id"] for s in state["strategies"]] == [
            "recent_insider_investment",
            "sector_balanced_index_sampling",
            "anchor_satellite_buffer",
            "coverage_capped_shareholder_yield",
            "backward_elimination_ols",
            "drawdown_buffer_coverage_capped_yield",
            "buffered_yield_faster_rotation",
            "volatility_filtered_index",
            "low_accrual_enhanced_index",
            "expected_shortfall_filtered_index",
            "downside_semicov_index",
            "patient_holders_index",
            "volume_spike_index",
            "trading_depth_index",
            "volume_spike_index_quarterly",
            "trading_depth_index_quarterly",
            "extra_trees_volume_spike_index",
            "pinball_gbdt_tail_index",
            "share_discipline_index",
        ]
        registry = client.get("/api/research/protocols").json()
        assert not registry["protocols"]
        assert registry["hidden_holdouts"][0]["id"] == p["id"]
        for path, body in (
            ("/api/tasks/backtest", task),
            ("/api/tasks/review", task),
            (
                "/api/tasks/backtests",
                {**task, "strategy_ids": [identifier, "anchor_satellite_buffer"]},
            ),
            ("/api/research/protocols", {**data, "strategy_id": identifier}),
            (f"/api/research/protocols/{p['id']}/evaluate", {"phase": "development"}),
            (
                f"/api/research/protocols/{p['id']}/evaluate",
                {"phase": "holdout", "acknowledge": True},
            ),
        ):
            r = client.post(path, json=body)
            assert r.status_code == 422 and "is archived" in r.json()["detail"]
    assert not store.jobs()
    assert protocol(store, p["id"])["holdout_state"] == "locked"

    store.enqueue("backtest", {**task, "end": p["development_end"]})
    store.enqueue("review", task)
    store.enqueue("validation", {"protocol_id": p["id"], "phase": "development"})
    for _ in range(3):
        assert process_one(store)
    assert len(store.jobs()) == 3
    assert all(
        j["state"] == "failed" and "is archived" in j["message"] for j in store.jobs()
    )
    assert not store.results("backtest") and not store.results("review")
    assert protocol(store, p["id"])["holdout_state"] == "locked"


def test_earnings_weighted_freezes_registered_validation_inputs(
    experiment, monkeypatch, expose_archived
):
    expose_archived("diversified_earnings_size")
    store, dataset, data = experiment
    monkeypatch.setattr(
        "aperture.experiments.research_dataset", lambda *_, **__: dataset
    )
    path = "/api/research/protocols"
    payload = {**data, "strategy_id": "diversified_earnings_size"}
    with TestClient(create_app(store.path, None), headers=HEADER) as client:
        for extra in (
            {"cost_profile": "standard"},
            {"coverage_mode": "coverage_limited"},
            {"dividend_model": "pay_date"},
        ):
            response = client.post(path, json={**payload, **extra})
            assert response.status_code == 422
            assert "Higher costs" in response.json()["detail"]

        response = client.post(path, json=payload)
        assert response.status_code == 201
        frozen = response.json()
        assert frozen["cost_profile"] == "higher"
        assert frozen["coverage_mode"] == "strict"
        assert frozen["dividend_model"] == "ex_date"
        assert frozen["policy"]["slippage_bps"] == "15"
        assert frozen["policy"]["positions"] == "20"
        assert frozen["policy"]["max_weight"] == "0.06"
        assert frozen["policy"]["cash_reserve"] == "0.03"
        assert frozen["holdout_state"] == "locked"
    assert not store.jobs()


def test_revised_strategy_rejects_old_protocol_before_releasing_holdout(
    experiment, monkeypatch, expose_archived
):
    expose_archived("diversified_earnings_size")
    store, dataset, data = experiment
    identifier = "diversified_earnings_size"
    monkeypatch.setattr(
        "aperture.experiments.research_dataset", lambda *_, **__: dataset
    )
    with monkeypatch.context() as previous:
        recipe = strategy(identifier)
        previous.setitem(recipe, "version", "1.0.0")
        previous.setattr(
            "aperture.experiments.backtest_policy",
            lambda profile: backtest_policy(profile, positions=80),
        )
        old = create(store, {**data, "strategy_id": identifier})
        job = enqueue(store, old["id"], "development")
    with store.connect() as db:
        db.execute("UPDATE jobs SET state='complete' WHERE id=?", (job["id"],))

    path = f"/api/research/protocols/{old['id']}/evaluate"
    with TestClient(create_app(store.path, None), headers=HEADER) as client:
        response = client.post(path, json={"phase": "holdout", "acknowledge": True})
    assert response.status_code == 422
    assert "frozen recipe or engine changed" in response.json()["detail"]
    saved = protocol(store, old["id"])
    assert saved["holdout_state"] == "locked"
    assert saved["strategy"]["version"] == "1.0.0"
    assert saved["policy"]["positions"] == "80"
    assert len(store.jobs()) == 1


@pytest.mark.parametrize(
    "hidden_id", ["liquidity_weighted_momentum", "fundamental_momentum_quality"]
)
def test_hidden_research_history_stays_saved_and_holds_reserved_dates(
    momentum_experiment, hidden_id
):
    store, _, data = momentum_experiment
    p = create(store, data)
    with store.connect() as db:
        db.execute(
            "UPDATE protocols SET body=? WHERE id=?",
            (
                json.dumps(
                    {**p, "strategy_id": hidden_id, "strategy": strategy(hidden_id)}
                ),
                p["id"],
            ),
        )
    for kind in ("backtest", "review"):
        job = store.enqueue(
            kind,
            {
                "strategy_id": hidden_id,
                "dataset_id": data["dataset_id"],
                "start": p["start"],
                "end": p["development_end"],
            },
        )
        store.finish(job, {"strategy": strategy(hidden_id), "exposure": {}})
    validation = store.enqueue("validation", {"protocol_id": p["id"]})
    store.fail(validation["id"], "Old validation failure")
    with store.connect() as db:
        db.execute(
            "INSERT INTO trials VALUES (?,?,?,?,?,?,?,'{}',NULL)",
            (
                "saved-trial",
                p["id"],
                validation["id"],
                "Baseline",
                "development",
                "failed",
                p["created_at"],
            ),
        )
    backtest = store.results("backtest")[0]

    with TestClient(create_app(store.path, None), headers=HEADER) as client:
        state = client.get("/api/state").json()
        assert not state["runs"] and not state["reviews"] and not state["jobs"]
        registry = client.get("/api/research/protocols").json()
        assert not registry["trials"]
        assert not registry["protocols"]
        assert registry["hidden_holdouts"] == [
            {"id": p["id"], "holdout_start": p["holdout_start"], "end": p["end"]}
        ]
        library = client.get("/api/research/library").json()
        assert {item["kind"] for item in library["items"]} == {"dataset"}
        report = client.get(f"/api/results/{backtest['id']}?download=true")
        assert report.json()["strategy"] == strategy(hidden_id)
        task = {k: data[k] for k in ("strategy_id", "dataset_id", "start", "end")}
        blocked = client.post("/api/tasks/backtest", json=task)
        assert blocked.status_code == 422 and "hidden strategy protocol" in blocked.text
        assert client.post(f"/api/research/protocols/{p['id']}/retire").is_success
        assert not client.get("/api/research/protocols").json()["hidden_holdouts"]

    assert store.results("backtest") == [backtest]
    assert store.results("review")[0]["strategy"]["id"] == hidden_id
    assert history(store, p["id"])[0]["id"] == "saved-trial"


def test_research_metadata_changes_preserve_frozen_recipe(
    momentum_experiment, monkeypatch
):
    store, _, data = momentum_experiment
    saved = create(store, data)
    recipe = strategy(saved["strategy_id"])
    monkeypatch.setitem(recipe, "category", "Technical + fundamental")
    monkeypatch.setitem(recipe, "research_only", False)
    assert enqueue(store, saved["id"], "development")["id"]
    assert protocol(store, saved["id"])["fingerprint"] == saved["fingerprint"]


def test_protocol_dates_frozen_disjoint_folds_and_fingerprint(momentum_experiment):
    store, ds, data = momentum_experiment
    p = create(store, data)
    assert p["source_digest"] == ds.digest
    assert p["strategy"]["version"] == "1.2.0"
    assert p["policy"]["positions"] == "20"
    assert p["holdout_state"] == "locked" and p["prior_exposures"] == []
    assert len(p["fingerprint"]) == 64
    development = calendar.sessions(date(2023, 2, 1), date(2024, 7, 31))
    assert p["folds"][0]["start"] == str(development[len(development) // 2])
    assert p["folds"][0]["train_end"] < p["folds"][0]["start"]
    assert all(a["end"] < b["start"] for a, b in zip(p["folds"], p["folds"][1:]))
    assert p["folds"][-1]["end"] < p["holdout_start"]
    assert protocol(Store(store.path), p["id"]) == p


def test_standard_protocol_scores_five_years_before_the_final_test(momentum_experiment):
    store, ds, data = momentum_experiment
    first_bar = ds.bars["ABC"][0]
    warmup = calendar.sessions(date(2016, 1, 4), date(2021, 12, 31))
    bars = (
        tuple(
            replace(first_bar, session=day, available_at=calendar.available_time(day))
            for day in warmup
        )
        + ds.bars["ABC"]
    )
    dataset = replace(ds, id="standard", digest="standard-fixture", bars={"ABC": bars})
    store.save_dataset(dataset, b"standard fixture", [])

    with TestClient(create_app(store.path, None), headers=HEADER) as client:
        response = client.post(
            "/api/research/protocols",
            json={
                **data,
                "dataset_id": dataset.id,
                "start": "2017-01-01",
                "holdout_start": "2024-01-01",
            },
        )
    assert response.status_code == 201, response.text
    p = response.json()
    assert p["folds"] == [
        {
            "train_start": "2017-01-03",
            "train_end": train_end,
            "start": start,
            "end": end,
        }
        for train_end, start, end in [
            ("2018-12-31", "2019-01-02", "2020-08-28"),
            ("2020-08-28", "2020-08-31", "2022-04-28"),
            ("2022-04-28", "2022-04-29", "2023-12-29"),
        ]
    ]
    assert p["holdout_start"] == "2024-01-02"
    assert p["holdout_state"] == "locked"
    assert protocol(Store(store.path), p["id"]) == p


def test_backtest_rejects_an_oversized_recipe_output(experiment, monkeypatch):
    _, dataset, data = experiment
    monkeypatch.setattr(
        "aperture.backtest.target_weights",
        lambda *args, **kwargs: ({f"S{i}": D(".04") for i in range(21)}, []),
    )
    with pytest.raises(ResearchError, match="more than 20 stocks"):
        run(
            dataset,
            data["strategy_id"],
            date.fromisoformat(data["start"]),
            date(2023, 3, 1),
            D(100_000),
            backtest_policy(),
        )


def test_holdout_guards_other_snapshots_and_all_api_backtests(momentum_experiment):
    store, _, data = momentum_experiment
    p = create(store, data)
    with pytest.raises(ResearchError, match="locked holdout"):
        store.enqueue(
            "backtest",
            {
                "dataset_id": "different",
                "strategy_id": "profitable_liquidity_leaders",
                "start": "2024-09-01",
                "end": "2024-10-01",
            },
        )
    app = create_app(store.path, None)
    with TestClient(app) as c:
        r = c.post(
            "/api/tasks/backtest",
            json={k: data[k] for k in ("dataset_id", "strategy_id", "start", "end")},
            headers=HEADER,
        )
        assert r.status_code == 422 and "locked holdout" in r.json()["detail"]
        batch = c.post(
            "/api/tasks/backtests",
            json={
                "dataset_id": data["dataset_id"],
                "strategy_ids": ["momentum"],
                "start": data["start"],
                "end": data["end"],
            },
            headers=HEADER,
        )
        assert batch.status_code == 422 and "locked holdout" in batch.json()["detail"]
        assert store.jobs() == []
    assert protocol(store, p["id"])["holdout_state"] == "locked"


def test_existing_failed_and_pending_attempts_disclose_exposure(momentum_experiment):
    store, _, data = momentum_experiment
    old = store.enqueue(
        "backtest",
        {
            "dataset_id": "d",
            "strategy_id": "momentum",
            "start": "2024-09-01",
            "end": "2025-01-10",
        },
    )
    p = create(store, data)
    assert p["prior_exposures"] == [old["id"]]
    assert p["holdout_label"] == "Previously explored period"


def test_insufficient_periods_or_fundamentals_rejected(momentum_experiment):
    store, _, data = momentum_experiment
    for changes in (
        {"holdout_start": "2025-01-01"},
        {"start": "2024-05-01"},
        {"end": "2026-01-01"},
        {"strategy_id": "value_momentum"},
        {"capital": "NaN"},
    ):
        with pytest.raises(ResearchError):
            create(store, {**data, **changes})


def test_validation_results_trials_once_only_and_restart(momentum_experiment):
    store, _, data = momentum_experiment
    p = create(store, data)
    with pytest.raises(ResearchError, match="Complete development"):
        enqueue(store, p["id"], "holdout", True)
    enqueue(store, p["id"], "development")
    with pytest.raises(ResearchError, match="already has"):
        enqueue(store, p["id"], "development")
    assert process_one(store)
    assert store.jobs()[0]["state"] == "complete", store.jobs()
    trials = history(store, p["id"])
    assert len(trials) == 8 and all(t["state"] == "complete" for t in trials)
    baseline = trial(store, trials[0]["id"])
    assert baseline["source_digest"] == "fixture"
    assert all(d["session"] < p["holdout_start"] for d in baseline["decisions"])
    stressed = next(t for t in trials if t["label"].startswith("Higher costs"))
    assert (
        stressed["metrics"]["return"] < baseline["windows"]["All"]["metrics"]["return"]
    )
    with pytest.raises(ResearchError, match="Acknowledge"):
        enqueue(store, p["id"], "holdout")
    enqueue(store, p["id"], "holdout", True)
    assert protocol(Store(store.path), p["id"])["holdout_state"] == "released"
    with pytest.raises(ResearchError, match="already has"):
        enqueue(store, p["id"], "holdout", True)
    process_one(store)
    assert len(history(store, p["id"])) == 9
    with pytest.raises(ResearchError, match="already been released"):
        enqueue(store, p["id"], "holdout", True)
    with pytest.raises(ResearchError, match="Further tuning"):
        enqueue(store, p["id"], "development")


def test_failed_trial_and_interruption_remain_in_registry(
    momentum_experiment, monkeypatch
):
    store, _, data = momentum_experiment
    p = create(store, data)

    def fail(*args, **kwargs):
        raise ResearchError("Missing held-stock price.")

    monkeypatch.setattr("aperture.experiments.run", fail)
    enqueue(store, p["id"], "development")
    process_one(store)
    assert history(store)[0]["state"] == "failed"
    assert "Missing held-stock" in history(store)[0]["error"]
    with pytest.raises(ResearchError, match="no completed"):
        trial(store, history(store)[0]["id"])
    with store.connect() as db:
        db.execute("UPDATE trials SET state='running'")
    store.recover()
    assert history(store)[0]["state"] == "interrupted"


def test_future_final_data_cannot_change_development(momentum_experiment):
    store, ds, data = momentum_experiment
    p = create(store, data)
    enqueue(store, p["id"], "development")
    process_one(store)
    first = [trial(store, t["id"]) for t in history(store)]
    changed = replace(
        ds,
        id="changed",
        digest="changed",
        bars={
            "ABC": tuple(
                replace(b, open=D(9999), high=D(9999), low=D(9999), close=D(9999))
                if str(b.session) >= p["holdout_start"]
                else b
                for b in ds.bars["ABC"]
            )
        },
    )
    store.save_dataset(changed, b"changed", [])
    original_run = run(
        ds,
        "momentum",
        date.fromisoformat(p["start"]),
        date.fromisoformat(p["development_end"]),
        D(100000),
        Policy(),
    )
    changed_run = run(
        changed,
        "momentum",
        date.fromisoformat(p["start"]),
        date.fromisoformat(p["development_end"]),
        D(100000),
        Policy(),
    )
    assert original_run["curve"] == changed_run["curve"]
    assert original_run["decisions"] == changed_run["decisions"]
    # Same locked protocol can rerun development, but its immutable input stays fixed.
    enqueue(store, p["id"], "development")
    process_one(store)
    again = [trial(store, t["id"]) for t in history(store)[8:]]
    assert [r["curve"] for r in first] == [r["curve"] for r in again]
    assert [r["decisions"] for r in first] == [r["decisions"] for r in again]


def test_retire_unlocks_dates_without_deleting_evidence(momentum_experiment):
    from aperture.experiments import retire

    store, _, data = momentum_experiment
    p = create(store, data)
    assert retire(store, p["id"])["holdout_state"] == "retired"
    store.enqueue("backtest", {"start": "2024-09-01", "end": "2024-10-01"})
    assert protocol(store, p["id"])["fingerprint"] == p["fingerprint"]
    with pytest.raises(ResearchError, match="Further tuning"):
        enqueue(store, p["id"], "development")


def test_backtest_api_rejects_current_membership_dataset_before_queuing(
    momentum_experiment,
):
    store, ds, data = momentum_experiment
    current_ds = replace(
        ds,
        id="paper-u",
        name="Paper universe",
        digest="paper-digest",
        metadata={"membership": {"kind": "current", "mode": "sp500_current"}},
    )
    store.save_dataset(current_ds, b"paper", [])
    with TestClient(create_app(store.path, None), headers=HEADER) as client:
        for path, body in (
            (
                "/api/tasks/backtest",
                {
                    "dataset_id": "paper-u",
                    "strategy_id": "momentum",
                    "start": data["start"],
                    "end": data["end"],
                },
            ),
            (
                "/api/tasks/backtests",
                {
                    "dataset_id": "paper-u",
                    "strategy_ids": ["momentum", "liquidity_breadth"],
                    "start": data["start"],
                    "end": data["end"],
                },
            ),
        ):
            r = client.post(path, json=body)
            assert r.status_code == 422
            assert "current reviews only" in r.json()["detail"]
        review = client.post(
            "/api/tasks/review",
            json={"dataset_id": "paper-u", "strategy_id": "momentum"},
        )
        assert review.status_code == 202


@pytest.mark.parametrize("phase", ["development", "holdout"])
@pytest.mark.parametrize("state", ["queued", "running", "interrupted", "complete"])
def test_validation_exposure_before_first_trial(momentum_experiment, phase, state):
    store, _, data = momentum_experiment
    first = create(store, data)
    job = enqueue(store, first["id"], "development")
    if phase == "holdout":
        assert process_one(store) and store.jobs()[0]["state"] == "complete"
        job = enqueue(store, first["id"], "holdout", True)
        second = {**data, "name": "Overlapping test"}
    else:
        second = {
            **data,
            "name": "Earlier test",
            "holdout_start": "2024-03-01",
            "end": "2024-07-31",
        }
    if state in {"running", "interrupted"}:
        assert store.claim()["id"] == job["id"]
        if state == "interrupted":
            store.recover()
    elif state == "complete":
        assert process_one(store) and store.jobs()[0]["state"] == "complete"
    if state in {"queued", "running"}:
        with pytest.raises(ResearchError, match="queued or running validation"):
            create(store, second)
        if state == "queued":
            assert process_one(store) and store.jobs()[0]["state"] == "complete"
        else:
            store.recover()
    saved = create(store, second)
    if state in {"running", "interrupted"}:
        assert saved["prior_exposures"] == [job["id"]]
    else:
        overlapping = [
            t["id"]
            for t in history(store, first["id"])
            if t["start"] <= saved["end"] and t["end"] >= saved["holdout_start"]
        ]
        assert overlapping and saved["prior_exposures"] == sorted(overlapping)
    assert saved["holdout_label"] == "Previously explored period"


def test_existing_queue_respects_later_holdout_on_worker_start(momentum_experiment):
    store, _, data = momentum_experiment
    first = create(store, data)
    enqueue(store, first["id"], "development")
    # Simulate a conflicting reservation persisted by a previous release.
    other = {
        **first,
        "id": "older-conflict",
        "holdout_start": "2024-05-01",
        "end": "2024-07-31",
    }
    with store.connect() as db:
        db.execute(
            "INSERT INTO protocols (id,created_at,body) VALUES (?,?,?)",
            (other["id"], other["created_at"], json.dumps(other)),
        )
    assert process_one(store)
    assert store.jobs()[0]["state"] == "failed"
    assert "locked holdout" in store.jobs()[0]["message"]
    assert not history(store, first["id"])

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import numpy as np
import pytest
from aperture import calendar
from aperture.api import create_app
from aperture.domain import TECHNICAL_BASELINE_WARMUPS, Bar, Dataset, Policy
from aperture.technical_baselines import (
    TechnicalBaseline,
    _long_signals,
    _macd,
    _rsi,
    _sma,
)
from aperture.worker import process_one
from fastapi.testclient import TestClient


def test_classic_indicator_formulas_and_crossovers():
    sma, slow = _sma(np.array([100] * 150 + [101] * 50))
    assert sma[0] == 101
    assert slow[0] == 100.25
    assert _long_signals("sma_crossover", (sma, slow)).tolist() == [True]

    closes = np.array([100] * 34 + [112])
    macd, signal = _macd(closes)
    expected_macd = 12 * (2 / 13 - 2 / 27)
    assert macd == pytest.approx([0, expected_macd])
    assert signal == pytest.approx([0, expected_macd * 2 / 10])
    assert _long_signals("macd_crossover", (macd, signal)).tolist() == [False, True]

    (rsi,) = _rsi(np.array(list(range(100, 85, -1)) + [98, 158, 118]))
    assert rsi[:2] == pytest.approx([0, 48])
    assert rsi[2] > 70 > rsi[3]
    assert _long_signals("rsi_reversal", (rsi,)).tolist() == [False, True, True, False]
    assert _rsi(np.full(15, 100))[0][0] == 50


def _fixture():
    days = calendar.sessions(date(2020, 1, 2), date(2023, 2, 1))

    def bar(symbol, day, close):
        return Bar(symbol, day, *([close] * 4), 10_000_000)

    bars = {
        "AAA": tuple(
            bar("AAA", day, Decimal(100 + min(i % 120, 120 - i % 120)))
            for i, day in enumerate(days)
        ),
        "SPY": tuple(
            bar("SPY", day, Decimal(100) + Decimal(i) / 10)
            for i, day in enumerate(days)
        ),
    }
    return Dataset(
        "baseline",
        "Fictional stocks",
        "imported",
        1,
        bars,
        {"AAA": "Technology"},
        "Fixture",
        "fixture",
    ), days


def test_split_consistency_and_no_signals_from_a_late_close():
    dataset, days = _fixture()
    index = 210
    split_bars = tuple(
        bar
        if i < index
        else replace(
            bar,
            open=bar.open / 2,
            high=bar.high / 2,
            low=bar.low / 2,
            close=bar.close / 2,
            split=Decimal(2 if i == index else 1),
        )
        for i, bar in enumerate(dataset.bars["AAA"])
    )
    split = replace(dataset, bars={**dataset.bars, "AAA": split_bars})
    for identifier in TECHNICAL_BASELINE_WARMUPS:
        original = TechnicalBaseline(dataset, identifier, days[-1])
        adjusted = TechnicalBaseline(split, identifier, days[-1])
        assert np.array_equal(original._history("AAA")[1], adjusted._history("AAA")[1])

    late_bars = list(dataset.bars["AAA"])
    late_bars[index] = replace(
        late_bars[index],
        available_at=calendar.available_time(days[index]) + timedelta(seconds=1),
    )
    late = TechnicalBaseline(
        replace(dataset, bars={**dataset.bars, "AAA": late_bars}),
        "sma_crossover",
        days[-1],
    )
    policy = Policy()
    assert not late.decision(days[index], policy)[2]
    assert "200 consecutive" in late.decision(days[index + 199], policy)[1][0]["reason"]
    assert (
        late.decision(days[index + 200], policy)[1][0]["reason"]
        == "No active long signal."
    )


def test_baselines_have_standard_spy_metrics_and_next_open_fills(
    tmp_path, monkeypatch, expose_archived
):
    expose_archived("momentum", *TECHNICAL_BASELINE_WARMUPS)
    app = create_app(tmp_path / "baselines.sqlite", None)
    dataset, days = _fixture()
    store = app.state.store
    store.save_dataset(dataset, b"baseline fixture", [])
    identifiers = list(TECHNICAL_BASELINE_WARMUPS)
    with TestClient(app, headers={"X-Aperture-Client": "1"}) as client:
        ordered = client.get("/api/state").json()["strategies"]
        # Restored archive fixtures are outside the active release order.
        baselines = [recipe for recipe in ordered if recipe["id"] in identifiers]
        assert [recipe["id"] for recipe in baselines] == identifiers
        for recipe in baselines:
            response = client.post(
                "/api/paper/config",
                json={"strategy_id": recipe["id"], "data_start": str(days[0])},
            )
            assert response.status_code == 422
            assert "available for research only" in response.text
        response = client.post(
            "/api/tasks/backtests",
            json={
                "dataset_id": dataset.id,
                "strategy_ids": [*identifiers, "momentum"],
                "start": str(days[252]),
                "end": str(days[-1]),
                "capital": "100000",
                "dividend_model": "ex_date",
                "cost_profile": "higher",
            },
        )
        assert response.status_code == 202, response.text
        for _ in range(4):
            assert process_one(store)

        runs = {
            summary["strategy"]["id"]: client.get(
                f"/api/results/{summary['id']}?view=true"
            ).json()
            for summary in store.results("backtest")
        }
        monkeypatch.setattr(calendar, "latest_complete", lambda: days[-1])
        review = client.post(
            "/api/tasks/review",
            json={
                "dataset_id": dataset.id,
                "strategy_id": "macd_crossover",
            },
        )
        assert review.status_code == 202, review.text
        assert process_one(store)
        (review_summary,) = store.results("review")
        saved_review = store.result(review_summary["id"])
        assert saved_review["decision_session"] == str(days[-1])
        assert saved_review["strategy"]["id"] == "macd_crossover"

    control = runs["momentum"]
    for identifier in identifiers:
        result = runs[identifier]
        assert result["frequency"] == "daily"
        assert [row["benchmark"] for row in result["curve"]] == [
            row["benchmark"] for row in control["curve"]
        ]
        assert result["benchmark_trades"] == control["benchmark_trades"]
        assert result["windows"].keys() == control["windows"].keys()
        for period, window in result["windows"].items():
            assert (
                window["metrics"].keys() == control["windows"][period]["metrics"].keys()
            )
        for metric in (
            "benchmark_return",
            "annualized_difference",
            "relative_drawdown",
        ):
            assert result["windows"]["All"]["metrics"][metric] is not None
        assert result["calendar_year_returns"]
        assert {fill["side"] for fill in result["trades"]} == {"Buy", "Sell"}
        executions = {decision["execute_session"] for decision in result["decisions"]}
        assert {fill["session"] for fill in result["trades"]} <= executions
        for decision in result["decisions"]:
            assert (
                str(calendar.next_session(date.fromisoformat(decision["session"])))
                == decision["execute_session"]
            )

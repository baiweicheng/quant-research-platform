"""Frozen technical signals and their Research entry points with invented data."""

import hashlib
import json
import math
from datetime import date, timedelta
from decimal import Decimal

import numpy as np
import pytest
from aperture import calendar, dated_sectors
from aperture.api import create_app
from aperture.domain import PRICE_VOLUME_RECIPES, Bar, Dataset, strategy
from aperture.price_volume_strategies import (
    PriceVolumeStrategy,
    candle_efficiency,
    downside_liquidity,
    gap_exhaustion,
    narrow_leadership,
    quiet_liquidity,
    stress_branch,
)
from aperture.store import Store
from aperture.worker import process_one
from fastapi.testclient import TestClient

START = date(2024, 1, 5)
END = date(2025, 6, 27)
SOURCE = "fictional-price-volume"


def save_price_volume_fixture(store):
    days = calendar.sessions(date(2023, 1, 3), END)
    names = [f"ZZ{chr(65 + i // 6)}{chr(65 + i % 6)}" for i in range(36)]
    industries = (
        "Energy",
        "Financials",
        "Health Care",
        "Industrials",
        "Information Technology",
        "Utilities",
    )
    sectors = {symbol: industries[i // 6] for i, symbol in enumerate(names)}
    labels = {
        symbol: [sectors[symbol], str(9700000 + i)] for i, symbol in enumerate(names)
    }
    revision = json.dumps(
        [
            {
                "timestamp": "2024-01-02T19:00:00+00:00",
                "rows": labels,
            }
        ]
    ).encode()
    metadata = {
        "provider": "alpaca",
        "membership": {
            "kind": "historical",
            "coverage_start": str(days[0]),
            "coverage_end": str(END),
            "additional_symbols": [],
            "rosters": [{"effective": str(days[0]), "symbols": names}],
        },
        dated_sectors.PROVIDER: {
            "observation_id": store.observe(
                dated_sectors.PROVIDER, "fictional sectors", revision
            ),
            "sha256": hashlib.sha256(revision).hexdigest(),
            "through": str(END),
            "version": dated_sectors.VERSION,
        },
    }
    bars = {}
    for i, symbol in enumerate([*names, "SPY"]):
        rows = []
        for j, day in enumerate(days):
            opening = Decimal(str(round(60 + i + 6 * math.sin(j / (7 + i % 5) + i), 4)))
            close = opening + Decimal(str(round(1.2 * math.cos(j / 3 + i), 4)))
            rows.append(
                Bar(
                    symbol,
                    day,
                    opening,
                    max(opening, close) + 1,
                    min(opening, close) - 1,
                    close,
                    1_000_000 + i * 13_579,
                    available_at=calendar.available_time(day),
                )
            )
        bars[symbol] = tuple(rows)
    fixture = Dataset(
        SOURCE,
        "Fictional price and volume history",
        "imported",
        1,
        bars,
        sectors,
        "Invented prices and issuers",
        SOURCE,
        metadata,
    )
    return store.save_dataset(fixture, b"fictional-price-volume", [])


def test_independent_signal_definitions():
    spy = np.zeros(22)
    spy[0] = -0.12
    assert not stress_branch(spy)
    spy[-1] = -0.02
    assert stress_branch(spy)
    values = np.zeros((63, 2))
    values[0] = -0.02
    dollars = np.full_like(values, 2_000_000)
    dollars[-3:, 0] = 0
    dollars[-4:, 1] = 0
    impact, samples = downside_liquidity(values, dollars)
    assert list(samples) == [60, 59]
    assert impact[0] == pytest.approx(-0.01 / 60)
    assert np.isnan(impact[1])

    o, h, low, c = [np.full((63, 1), p) for p in (9.0, 12.0, 8.0, 11.0)]
    prior = np.full_like(o, 8)
    prior[:2] = 10
    actions = np.zeros_like(o, dtype=bool)
    actions[1] = True
    gap = gap_exhaustion(o, h, low, c, prior, ~np.zeros_like(actions), actions)
    assert gap[0][0] == pytest.approx(0.5 * abs(np.log(0.9)) / 62)
    assert gap[1][0] == 62
    assert candle_efficiency(o, h, low, c)[0][0] == pytest.approx(0.5)

    spy = np.linspace(-0.07, 0.07, 126)
    log = spy[:, None] * np.linspace(0.5, 1.3, 5) + [
        0.001,
        0.003,
        0.005,
        -0.001,
        -0.003,
    ]
    peers, selected = narrow_leadership(
        log, spy, list("ABCDE"), [8, 9, 8, 7, 1], {"Sector": list(range(5))}
    )
    assert selected["A"] == ["B", "C", "D"]
    assert selected["E"] == ["B", "A", "C"]
    assert peers[4] == pytest.approx(0.006)

    z = np.full((126, 1), 0.06)
    z[:21] = 0.02
    raw, count, quiet = quiet_liquidity(z, np.zeros(126), np.full_like(z, 2_000_000))
    assert quiet.tolist() == list(range(42))
    assert count[0] == 42
    assert raw[0] == pytest.approx(-0.02)


def test_market_inputs_do_not_use_late_releases_before_the_cutoff(tmp_path):
    from dataclasses import replace

    store = Store(tmp_path / "late.sqlite3")
    saved = save_price_volume_fixture(store)
    ds = store.dataset(saved["id"])
    column = ds.bars["ZZAA"]
    bar = next(bar for bar in column if bar.session == START)
    late = replace(
        bar, available_at=calendar.available_time(START) + timedelta(hours=1)
    )
    ds = replace(
        ds, bars={**ds.bars, "ZZAA": tuple(late if b == bar else b for b in column)}
    )
    model = PriceVolumeStrategy(ds, "failed_gap_exhaustion")
    end = model.index[START] + 1
    prices, _, _, _, ready = model.trailing_inputs(end, [model.columns["ZZAA"]])
    assert np.isnan(prices[:, -1, 0]).all()
    prices, _, _, _, ready = model.trailing_inputs(end + 1, [model.columns["ZZAA"]])
    assert not ready[-2, 0]
    assert prices[-1, -2, 0] == float(bar.close)


def test_research_registration_batch_and_locked_inputs(
    tmp_path, monkeypatch, expose_archived
):
    expose_archived(
        "momentum", "value_momentum", *(row[0] for row in PRICE_VOLUME_RECIPES)
    )
    store = Store(tmp_path / "research.sqlite3")
    saved = save_price_volume_fixture(store)
    recipes = [identifier for identifier, *_ in PRICE_VOLUME_RECIPES]
    with TestClient(
        create_app(store.path, None), headers={"X-Aperture-Client": "1"}
    ) as client:
        catalog = {
            item["id"]: item for item in client.get("/api/state").json()["strategies"]
        }
        assert (
            catalog["sector_balanced_index_sampling"]["category"]
            == "Technical + fundamental"
        )
        assert "fundamental_momentum_quality" not in catalog
        assert (
            catalog["momentum"]["research_only"]
            and catalog["value_momentum"]["research_only"]
        )
        for key in recipes:
            assert catalog[key]["category"] == "Technical"
            assert catalog[key]["research_only"]
        payload = {"dataset_id": saved["id"], "start": str(START), "end": "2024-03-28"}
        r = client.post(
            "/api/tasks/backtest",
            json={**payload, "strategy_id": recipes[0], "cost_profile": "standard"},
        )
        assert r.status_code == 422 and "Higher costs" in r.text
        batch = client.post(
            "/api/tasks/backtests", json={**payload, "strategy_ids": recipes}
        )
        assert batch.status_code == 202, batch.text
        assert batch.json()["count"] == 5
        for _ in recipes:
            assert process_one(store)
        runs = []
        for job in store.jobs():
            assert job["state"] == "complete", job["message"]
            result = store.result(job["result_id"])
            runs.append(result)
            assert result["strategy"]["id"] == job["strategy_id"]
            assert result["coverage"]["mode"] == "strict"
            assert result["dividend_model"] == "ex_date"
            assert result["policy"]["slippage_bps"] == "15"
            first, second = result["decisions"][:2]
            assert first["execute_session"] == str(calendar.next_session(START))
            assert len(first["targets"]) == 20
            assert all(not s["components"]["incumbent"] for s in first["signals"])
            assert {
                s["symbol"] for s in second["signals"] if s["components"]["incumbent"]
            } <= set(first["targets"])
        assert len({frozenset(r["decisions"][0]["targets"]) for r in runs}) == len(
            recipes
        )

        for key in (*recipes, "momentum", "value_momentum"):
            resp = client.post(
                "/api/paper/config",
                json={
                    "strategy_id": key,
                    "universe": "custom",
                    "symbols": ["ZZAA", "SPY"],
                    "data_start": "2023-01-03",
                },
            )
            assert resp.status_code == 422 and "research only" in resp.text
        assert not store.preference("paper_config")

        monkeypatch.setattr(calendar, "latest_complete", lambda: END)
        rv = client.post(
            "/api/tasks/review",
            json={"dataset_id": saved["id"], "strategy_id": recipes[0]},
        )
        assert rv.status_code == 202, rv.text
        assert process_one(store)
        review = next(job for job in store.jobs() if job["id"] == rv.json()["id"])
        assert review["state"] == "complete", review["message"]
        assert len(store.result(review["result_id"])["targets"]) == 20

        # The registry intentionally reserves a final-test interval once.
        proto = client.post(
            "/api/research/protocols",
            json={
                "name": strategy(recipes[0])["name"],
                "hypothesis": "Review the supplied frozen market signal on fictional input.",
                "strategy_id": recipes[0],
                "dataset_id": saved["id"],
                "start": str(START),
                "holdout_start": "2025-03-03",
                "end": str(END),
            },
        )
        assert proto.status_code == 201, proto.text
        protocol = proto.json()
        assert protocol["cost_profile"] == "higher"
        assert protocol["coverage_mode"] == "strict"
        assert protocol["holdout_state"] == "locked"
        trial = client.post(
            f"/api/research/protocols/{protocol['id']}/evaluate",
            json={"phase": "development"},
        )
        assert trial.status_code == 202, trial.text
        assert process_one(store)
        history = client.get("/api/research/protocols").json()
        assert len(history["trials"]) == 5
        assert all(row["state"] == "complete" for row in history["trials"])
        assert history["protocols"][0]["holdout_state"] == "locked"

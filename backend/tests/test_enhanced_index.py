"""Enhanced index research recipes and archived downside beta."""

import json
from dataclasses import replace
from datetime import date
from decimal import Decimal

import numpy as np
import pytest
from aperture import calendar, dated_sectors, volume_forecasts
from aperture.api import create_app
from aperture.domain import (
    DOWNSIDE_BETA_FILTERED,
    DOWNSIDE_SEMICOV,
    EXPECTED_SHORTFALL,
    EXTRATREES_VOLUME_SPIKE,
    PATIENT_HOLDERS,
    PINBALL_GBDT_TAIL,
    QUARTERLY_DEPTH,
    QUARTERLY_SPIKE,
    TRADING_DEPTH,
    VOLATILITY_FILTERED,
    VOLUME_FORECAST_IDS,
    VOLUME_SPIKE,
    Bar,
    Dataset,
    ResearchError,
    backtest_policy,
    paper_strategy,
    strategy,
)
from aperture.enhanced_index import (
    FilteredIndex,
    apply_sector_negative_screen,
    dedup_by_cik,
    downside_beta_scores,
    optimize_tracking_portfolio,
)
from aperture.periodic_income import research_dataset
from aperture.store import Store
from aperture.worker import process_one
from fastapi.testclient import TestClient

START = date(2024, 1, 5)
END = date(2024, 3, 22)


def _save_fictional_36(store, *, full_history=False):
    rng = np.random.default_rng(123)
    dates = calendar.sessions(
        date(2016, 1, 1) if full_history else date(2022, 12, 1), END
    )
    sectors_list = sorted(dated_sectors.WIKI_SECTORS)[:9]
    names = [
        f"ZZ{s_i}{k}" for s_i in range(9) for k in range(4)
    ]  # 36 stocks, 4 per sector
    labels = {}
    for i, sym in enumerate(names):
        labels[sym] = [sectors_list[i // 4], f"{9000000 + i:010d}"]
    archive = json.dumps(
        [{"revid": 1, "timestamp": "2016-01-01T18:00:00+00:00", "rows": labels}]
    ).encode()
    spy_r = rng.normal(0.0004, 0.011, len(dates))
    bars = {}
    for idx, sym in enumerate([*names, "SPY"]):
        if sym == "SPY":
            rets = spy_r
        else:
            beta_dn = 0.6 + 0.4 * (idx % 4)
            rets = np.where(spy_r < 0, beta_dn * spy_r, spy_r) + rng.normal(
                0.0, 0.008, len(dates)
            )
        px = 100.0
        rows = []
        for j, day in enumerate(dates):
            if j > 0:
                px = max(5.0, px * (1.0 + float(rets[j])))
            c = Decimal(f"{px:.2f}")
            rows.append(
                Bar(
                    sym,
                    day,
                    c,
                    c,
                    c,
                    c,
                    20_000_000 if full_history else 1_000_000,
                    available_at=calendar.available_time(day),
                )
            )
        bars[sym] = tuple(rows)
    import hashlib

    sec_obs = store.observe(
        dated_sectors.PROVIDER, "https://example.invalid/sectors", archive
    )
    ds = Dataset(
        id="fictional-36",
        name="Fictional 36",
        kind="imported",
        revision=0,
        bars=bars,
        sectors={s: labels[s][0] for s in names},
        source="fictional",
        digest="fictional-36",
        metadata={
            "membership": {
                "kind": "historical",
                "coverage_start": str(dates[0]),
                "coverage_end": str(END),
                "rosters": [{"effective": str(dates[0]), "symbols": names}],
                "additional_symbols": [],
            },
            dated_sectors.PROVIDER: {
                "observation_id": sec_obs,
                "sha256": hashlib.sha256(archive).hexdigest(),
                "version": dated_sectors.VERSION,
                "through": str(END),
            },
        },
    )
    store.save_dataset(ds, b"fictional-36", [])
    return ds


def test_downside_beta_formula_and_guard():
    rng = np.random.default_rng(7)
    spy = rng.normal(0.0005, 0.01, 252)
    a = np.where(spy < 0, 0.5 * spy, 1.0 * spy)
    b = np.where(spy < 0, 1.8 * spy, 1.0 * spy)
    mat = np.column_stack([a, b])
    scores, neg_n = downside_beta_scores(mat, spy, ["A", "B"])
    assert neg_n >= 20
    assert scores["A"] == pytest.approx(-0.5, abs=1e-12)
    assert scores["B"] == pytest.approx(-1.8, abs=1e-12)
    assert scores["A"] > scores["B"]

    pos_spy = np.full(252, 0.001)
    pos_spy[:10] = -0.001
    empty, n2 = downside_beta_scores(mat, pos_spy, ["A", "B"])
    assert empty == {} and n2 == 10


def test_negative_screen_ties_and_small_sector_skip():
    syms = ["A", "B", "C", "D", "E", "F", "G", "H", "I", "J", "U1", "U2", "U3"]
    sec_map = {s: ("Tech" if len(s) == 1 else "Util") for s in syms}
    raw = {s: (-2.0 if s in "ABCD" else -0.5) for s in syms}
    kept, info = apply_sector_negative_screen(syms, raw, sec_map, drop_q=0.30)
    assert kept == ["D", "E", "F", "G", "H", "I", "J", "U1", "U2", "U3"]
    assert info["Tech"] == {"total": 10, "dropped": 3, "kept": 7}
    assert info["Util"] == {"total": 3, "dropped": 0, "kept": 3}


def test_dedup_prefers_incumbent_then_liquidity():
    labels = {
        "GOOG": ("Communication Services", "0001652044"),
        "GOOGL": ("Communication Services", "0001652044"),
        "AAPL": ("Information Technology", "0000320193"),
    }
    adv = {"GOOG": 100.0, "GOOGL": 200.0, "AAPL": 300.0}
    kept, drop = dedup_by_cik(["AAPL", "GOOG", "GOOGL"], labels, adv, {"GOOG"})
    assert kept == ["AAPL", "GOOG"] and drop == 1
    kept2, _ = dedup_by_cik(["AAPL", "GOOG", "GOOGL"], labels, adv, set())
    assert kept2 == ["AAPL", "GOOGL"]


def test_qp_non_contiguous_sectors_respect_all_caps():
    rng = np.random.default_rng(19)
    mkt = rng.normal(0.0004, 0.01, 252)
    syms = [f"S{i:03d}" for i in range(120)]
    secs = [f"SEC{i % 11:02d}" for i in range(120)]
    ret = np.column_stack(
        [
            (
                mkt + rng.normal(0.0, 0.002, 252)
                if s in ("SEC01", "SEC04", "SEC06", "SEC08", "SEC10")
                else rng.normal(0.0, 0.03, 252)
            )
            for s in secs
        ]
    )
    weights, info = optimize_tracking_portfolio(ret, mkt, syms, secs, {})
    assert info["n_pos"] <= 20
    assert sum(weights.values()) == pytest.approx(0.97, abs=1e-6)
    assert max(weights.values()) <= 0.06 + 1e-9
    by_sec: dict[str, float] = {}
    for sym, wt in weights.items():
        sc = secs[syms.index(sym)]
        by_sec[sc] = by_sec.get(sc, 0.0) + wt
    assert max(by_sec.values()) <= 0.25 + 1e-9


@pytest.mark.parametrize(
    "identifier",
    [
        DOWNSIDE_BETA_FILTERED,
        VOLATILITY_FILTERED,
        EXPECTED_SHORTFALL,
        VOLUME_SPIKE,
        TRADING_DEPTH,
    ],
)
def test_fictional_backtest_weekly_review_and_guards(
    tmp_path, identifier, expose_archived
):
    expose_archived(DOWNSIDE_BETA_FILTERED)
    store = Store(tmp_path / "isolated.sqlite")
    saved = _save_fictional_36(store)
    recipe = strategy(identifier)
    assert recipe["research_only"] is True
    assert recipe["category"] == "Technical"
    assert not recipe.get("paper_enabled") and not recipe.get("live_enabled")

    data = research_dataset(store, saved.id, recipe, end=END)
    assert data.accrual_history is None and data.filed_share_history is None
    model = FilteredIndex(data, identifier)
    policy = backtest_policy("higher")
    ranks, excluded, weights, _, audit = model.decision(START, policy, {})
    assert len(weights) == 20 and max(weights.values()) <= policy.max_weight
    assert audit["assessed"] == audit["members"] == 36
    # 9 sectors x 4 stocks -> floor(0.30 * 4) = 1 dropped per sector = 9 excluded, 27 kept
    assert audit["dropped_count"] == 9 and audit["screened_pool"] == 27
    assert len(excluded) == 9
    if identifier in (VOLATILITY_FILTERED, EXPECTED_SHORTFALL):
        for r in ranks:
            prices = [
                float(b.close) for b in data.bars[r.symbol] if b.session <= START
            ][-253:]
            daily = np.diff(prices) / prices[:-1]
            if identifier == EXPECTED_SHORTFALL:
                assert r.components["tail_sessions"] == 13
                assert r.components["expected_shortfall"] == r.score
                assert r.score == pytest.approx(-sum(sorted(daily)[:13]) / 13)
            else:
                assert r.score == pytest.approx(np.std(daily))
                assert r.components["daily_volatility"] == r.score
            assert r.components["sector_rank"] <= 3
    elif identifier in VOLUME_FORECAST_IDS:
        assert audit["model_effective"] == "2022-04-29"
        assert audit["trained_through"] == "2022-03-31"
        assert audit["training_observations"] == 29848
        assert all(r.components["volume_score"] == r.score for r in ranks)
        assert all(r.components["sector_rank"] <= 3 for r in ranks)
        for live in (False, True):
            with pytest.raises(ResearchError, match="research only"):
                paper_strategy(identifier, live=live)
        # Changing all later data cannot change today's ranks or targets.
        clipped = replace(
            data,
            bars={
                s: tuple(b for b in rows if b.session <= START)
                for s, rows in data.bars.items()
            },
        )
        before = FilteredIndex(clipped, identifier).decision(START, policy, {})
        assert before[2] == weights
        assert [r.score for r in before[0]] == [r.score for r in ranks]
        # A zero-volume session outside the 63-day liquidity window still invalidates the ML inputs.
        patch = dict(data.bars)
        for symbol in ("ZZ00", "ZZ01"):
            rows = list(patch[symbol])
            rows[40] = replace(rows[40], volume=0)
            patch[symbol] = tuple(rows)
        with pytest.raises(ResearchError, match="34 of 36"):
            FilteredIndex(replace(data, bars=patch), identifier).decision(
                START, policy, {}
            )
    else:
        assert all("downside_beta" in r.components for r in ranks)
    assert model.decision(date(2024, 1, 12), policy, weights) is None

    review_data = replace(
        data,
        bars={
            s: tuple(row for row in rows if row.session >= date(2023, 1, 3))
            for s, rows in data.bars.items()
        },
    )
    day, proposal = FilteredIndex(review_data, identifier).weekly_review(END, policy)
    assert day == END and len(proposal[2]) == 20

    # Drop 2 of 36 stocks -> 34/36 = 94.4% < 95% -> ResearchError
    trimmed = {
        s: rows
        for i, (s, rows) in enumerate(sorted(data.bars.items()))
        if s == "SPY" or i >= 3
    }
    with pytest.raises(ResearchError, match="At least 95% is required"):
        FilteredIndex(replace(data, bars=trimmed), identifier).decision(
            START, policy, {}
        )

    with TestClient(
        create_app(store.path, None), headers={"X-Aperture-Client": "1"}
    ) as client:
        payload = {
            "strategy_id": identifier,
            "dataset_id": saved.id,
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


def test_downside_semicov_no_screen_504_sessions_and_guard(tmp_path):
    store = Store(tmp_path / "semicov.sqlite")
    rng = np.random.default_rng(2026)
    dates = calendar.sessions(date(2021, 11, 1), END)
    sectors_list = sorted(dated_sectors.WIKI_SECTORS)[:9]
    names = [f"SC{s_i}{k}" for s_i in range(9) for k in range(4)]
    labels = {
        sym: [sectors_list[i // 4], f"{8100000 + i:010d}"]
        for i, sym in enumerate(names)
    }
    archive = json.dumps(
        [{"revid": 1, "timestamp": "2021-10-01T18:00:00+00:00", "rows": labels}]
    ).encode()
    spy_r = rng.normal(0.0004, 0.011, len(dates))
    bars = {}
    for idx, sym in enumerate([*names, "SPY"]):
        rets = (
            spy_r
            if sym == "SPY"
            else np.where(spy_r < 0, (0.7 + 0.3 * (idx % 4)) * spy_r, spy_r)
            + rng.normal(0.0, 0.007, len(dates))
        )
        px = 100.0
        rows = []
        for j, day in enumerate(dates):
            if j > 0:
                px = max(5.0, px * (1.0 + float(rets[j])))
            c = Decimal(f"{px:.2f}")
            rows.append(
                Bar(
                    sym,
                    day,
                    c,
                    c,
                    c,
                    c,
                    1_000_000,
                    available_at=calendar.available_time(day),
                )
            )
        bars[sym] = tuple(rows)
    import hashlib

    sec_obs = store.observe(
        dated_sectors.PROVIDER, "https://example.invalid/s4", archive
    )
    ds = Dataset(
        id="fictional-s4",
        name="Fictional S4",
        kind="imported",
        revision=0,
        bars=bars,
        sectors={s: labels[s][0] for s in names},
        source="fictional",
        digest="fictional-s4",
        metadata={
            "membership": {
                "kind": "historical",
                "coverage_start": str(dates[0]),
                "coverage_end": str(END),
                "rosters": [{"effective": str(dates[0]), "symbols": names}],
                "additional_symbols": [],
            },
            dated_sectors.PROVIDER: {
                "observation_id": sec_obs,
                "sha256": hashlib.sha256(archive).hexdigest(),
                "version": dated_sectors.VERSION,
                "through": str(END),
            },
        },
    )
    store.save_dataset(ds, b"fictional-s4", [])
    recipe = strategy(DOWNSIDE_SEMICOV)
    assert recipe["research_only"] is True
    assert recipe["category"] == "Technical"
    assert not recipe.get("paper_enabled") and not recipe.get("live_enabled")

    data = research_dataset(store, ds.id, recipe, end=END)
    model = FilteredIndex(data, DOWNSIDE_SEMICOV)
    policy = backtest_policy("higher")
    ranks, excluded, weights, _, audit = model.decision(START, policy, {})
    assert audit["dropped_count"] == 0
    assert audit["screened_pool"] == audit["dedup_issuers"] == 36
    assert len(excluded) == 0
    assert len(weights) == 20 and max(weights.values()) <= policy.max_weight
    assert all(
        "downside_beta" in r.components and r.components["sector_dropped"] == 0
        for r in ranks
    )
    assert audit["pred_te"] >= 0.0 and 0.0 <= audit["lw_delta"] <= 1.0

    # Short history (<504 sessions) raises clean error
    short = replace(
        data,
        bars={
            s: tuple(r for r in rows if r.session >= date(2022, 6, 1))
            for s, rows in data.bars.items()
        },
    )
    with pytest.raises(ResearchError, match="504 earlier trading sessions"):
        FilteredIndex(short, DOWNSIDE_SEMICOV).decision(START, policy, {})

    # Zero negative SPY days raises clean error (no KeyError)
    flat_spy = tuple(
        replace(
            b,
            open=Decimal(100),
            high=Decimal(100),
            low=Decimal(100),
            close=Decimal(100),
        )
        for b in data.bars["SPY"]
    )
    with pytest.raises(ResearchError, match="negative SPY sessions"):
        FilteredIndex(
            replace(data, bars={**data.bars, "SPY": flat_spy}), DOWNSIDE_SEMICOV
        ).decision(START, policy, {})

    day, proposal = model.weekly_review(END, policy)
    assert day == END and len(proposal[2]) == 20


def test_patient_holders_index_screen_and_missing_coverage(tmp_path):
    store = Store(tmp_path / "w1.sqlite")
    saved = _save_fictional_36(store)
    names = sorted(s for s in saved.bars if s != "SPY")
    churn_scores = {sym: -0.05 * (i % 4 + 1) for i, sym in enumerate(names)}
    waves = {"2023-12-31": {"avail": "2024-02-17", "scores": churn_scores}}
    # Provide an earlier wave for START=2024-01-05 (2023-09-30 -> avail 2023-11-17)
    waves["2023-09-30"] = {"avail": "2023-11-17", "scores": churn_scores}
    raw_ext = json.dumps(
        {"version": "sec-13f-patient-churn-v1", "waves": waves},
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    import hashlib

    from aperture import patient_holders_data

    obs = store.observe(patient_holders_data.PROVIDER, "snapshot:test", raw_ext)
    with store.connect() as db:
        from aperture.store import decode

        sectors = decode(
            db.execute("SELECT body FROM datasets WHERE id=?", (saved.id,)).fetchone()[
                0
            ]
        )["sectors"]
    meta = {
        **saved.metadata,
        patient_holders_data.PROVIDER: {
            "version": patient_holders_data.VERSION,
            "through": str(END),
            "observation_id": obs,
            "sha256": hashlib.sha256(raw_ext).hexdigest(),
            "wave_count": len(waves),
            "source": "synthetic",
        },
    }
    snap = store.save_metadata_snapshot(
        saved.id, "w1-snap", sectors, meta, b"w1-snap", "test"
    )
    recipe = strategy(PATIENT_HOLDERS)
    assert recipe["research_only"] is True
    assert recipe["category"] == "Technical + fundamental"
    assert recipe["requires_patient_holders"] is True

    data = research_dataset(store, snap["id"], recipe, end=END)
    model = FilteredIndex(data, PATIENT_HOLDERS)
    policy = backtest_policy("higher")
    w1_start = date(2024, 2, 23)
    ranks, excluded, weights, _, audit = model.decision(w1_start, policy, {})
    assert len(weights) == 20
    assert audit["dropped_count"] == 9 and audit["screened_pool"] == 27
    assert audit["f13_period"] == "2023-12-31"
    assert audit["f13_available"] == "2024-02-17"
    assert all(
        r.components["holder_churn"]
        == pytest.approx(0.05 * (names.index(r.symbol) % 4 + 1))
        for r in ranks
    )
    assert all(r.components["holder_churn"] < 0.20 for r in ranks)
    assert len(excluded) == 9 and all("holder churn" in e["reason"] for e in excluded)

    # Check weekly review uses latest available 13F wave (2023-12-31 on 2024-03-22)
    review_data = replace(
        data,
        bars={
            s: tuple(r for r in rows if r.session >= date(2023, 2, 21))
            for s, rows in data.bars.items()
        },
    )
    day, proposal = FilteredIndex(review_data, PATIENT_HOLDERS).weekly_review(
        END, policy
    )
    assert day == END and proposal[4]["f13_period"] == "2023-12-31"

    # Drop 13F scores for 2 stocks -> 34/36 < 95% -> ResearchError
    sparse_scores = {
        s: v for i, (s, v) in enumerate(sorted(churn_scores.items())) if i >= 2
    }
    sparse_model = FilteredIndex(
        replace(
            data,
            patient_holders={
                "version": patient_holders_data.VERSION,
                "waves": {
                    "2023-12-31": {"avail": "2024-02-17", "scores": sparse_scores}
                },
            },
        ),
        PATIENT_HOLDERS,
    )
    with pytest.raises(ResearchError, match="At least 95% is required"):
        sparse_model.decision(w1_start, policy, {})


@pytest.mark.parametrize(
    "day,cutoff,months",
    [
        (date(2019, 1, 2), "2018-12-31", 21),
        (date(2020, 8, 28), "2018-12-31", 21),
        (date(2020, 8, 31), "2020-07-31", 40),
        (date(2022, 4, 28), "2020-07-31", 40),
        (date(2022, 4, 29), "2022-03-31", 60),
        (date(2026, 1, 2), "2022-03-31", 60),
    ],
)
def test_volume_fit_schedule(day, cutoff, months):
    fit = volume_forecasts.fit_at(day)
    assert fit["trained_through"] == cutoff < str(day)
    assert fit["months"] == months
    assert len(fit["ac1"]) == len(fit["ac5"]) == 105


def test_volume_fit_pre_history_and_ranks():
    with pytest.raises(ResearchError, match="January 2, 2019"):
        volume_forecasts.fit_at(date(2018, 12, 31))
    np.testing.assert_allclose(
        volume_forecasts._midrank(np.array([4.0, 1.0, 1.0])),
        np.sqrt(3) * np.array([2, -1, -1]) / 3,
    )
    rng = np.random.default_rng(5)
    x = rng.normal(0, 0.01, (252, 5))
    spy = rng.normal(0, 0.01, 252)
    v = np.broadcast_to(np.arange(1, 6) * 1e8, x.shape).copy()
    v[-1, 4] *= 30
    with pytest.raises(ResearchError, match="varying"):
        volume_forecasts.scores(TRADING_DEPTH, START, list("ABCDE"), x, spy * 0, v)
    ac1 = volume_forecasts.scores(TRADING_DEPTH, START, list("ABCDE"), x, spy, v)[0]
    ac5 = volume_forecasts.scores(VOLUME_SPIKE, START, list("ABCDE"), x, spy, v)[0]
    assert max(ac1, key=ac1.get) == "E"
    assert ac5 != ac1


@pytest.mark.parametrize("identifier", [QUARTERLY_SPIKE, QUARTERLY_DEPTH])
def test_quarterly_volume_expands_without_future_observations(tmp_path, identifier):
    store = Store(tmp_path / "quarterly.sqlite")
    saved = _save_fictional_36(store, full_history=True)
    recipe = strategy(identifier)
    assert recipe["version"] == "2.0.0" and recipe["research_only"]
    for live in (False, True):
        with pytest.raises(ResearchError, match="research only"):
            paper_strategy(identifier, live=live)
    ds = research_dataset(store, saved.id, recipe, end=END)
    model = FilteredIndex(ds, identifier)
    policy = backtest_policy("higher")
    day = date(2023, 4, 6)
    first = model.decision(day, policy, {})
    evidence = first[4]
    assert evidence["model_effective"] == "2023-04-03"
    assert evidence["trained_through"] == "2023-03-31"
    assert evidence["training_months"] == 72
    assert evidence["training_observations"] == 72 * 36
    assert evidence["training_omitted"] == 0
    assert len(evidence["model_coefficients"]) == 105
    fits = model.volume_fits
    april = fits.fit_at(day)
    assert fits.fit_at(date(2023, 6, 30)) is april
    july = fits.fit_at(date(2023, 7, 3))
    assert july[1]["trained_through"] == "2023-06-30"
    assert july[1]["training_months"] == 75
    assert not np.array_equal(april[0], july[0])
    # A cold start and a backward lookup must never include a later cohort.
    # Perturb the first month after the cutoff. Only the next fit may change.
    j = model.panel.day_idx[date(2023, 4, 10)]
    fresh = FilteredIndex(ds, identifier)
    fresh.panel.dvol[j, :] = np.nan
    assert np.array_equal(fresh.volume_fits.fit_at(day)[0], april[0])
    with pytest.raises(ResearchError, match="Insufficient completed volume outcomes"):
        fresh.volume_fits.fit_at(date(2023, 7, 3))
    early = fits.fit_at(date(2019, 1, 2))
    assert early[1]["trained_through"] == "2018-12-31"
    assert early[1]["training_observations"] == 21 * 36
    clipped = replace(
        ds,
        bars={
            s: tuple(b for b in rows if b.session <= day) for s, rows in ds.bars.items()
        },
    )
    before = FilteredIndex(clipped, identifier).decision(day, policy, {})
    assert before[4] == evidence
    assert before[2] == first[2]
    assert [r.score for r in before[0]] == [r.score for r in first[0]]
    assert model.decision(START, policy, {})[4]["trained_through"] == "2023-12-29"
    with pytest.raises(ResearchError, match="January 2, 2019"):
        fits.fit_at(date(2018, 12, 31))
    with pytest.raises(ResearchError, match="253 price sessions"):
        FilteredIndex(
            replace(ds, bars={s: rows[-300:] for s, rows in ds.bars.items()}),
            identifier,
        )


def test_volume_training_outcomes_and_quarter_cutoff():
    dollars = np.array([[5, 7, 1], [5, 7, 2], [30, 7, 3]], float)
    y = volume_forecasts._outcomes(dollars)
    assert list(y[:, 0].argsort()) == [0, 2, 1]
    assert list(y[:, 1].argsort()) == [2, 0, 1]
    for day, end in [
        (date(2023, 1, 3), date(2022, 12, 30)),
        (date(2023, 3, 31), date(2022, 12, 30)),
        (date(2023, 4, 3), date(2023, 3, 31)),
        (date(2023, 10, 2), date(2023, 9, 29)),
    ]:
        assert (
            volume_forecasts._month_ends(volume_forecasts.quarter_start(day))[-1] == end
        )


@pytest.mark.parametrize("identifier", [EXTRATREES_VOLUME_SPIKE, PINBALL_GBDT_TAIL])
def test_quarterly_ml_strategies_expand_pit_and_block_trading(tmp_path, identifier):
    from aperture import ml_enhanced

    store = Store(tmp_path / "ml_enhanced.sqlite")
    saved = _save_fictional_36(store, full_history=True)
    recipe = strategy(identifier)
    assert recipe["version"] == "1.0.0" and recipe["research_only"]
    assert (
        recipe["requires_macro_factors"] and recipe["category"] == "Technical + macro"
    )
    for live in (False, True):
        with pytest.raises(ResearchError, match="research only"):
            paper_strategy(identifier, live=live)
    ds = research_dataset(store, saved.id, recipe, end=END)
    model = FilteredIndex(ds, identifier)
    policy = backtest_policy("higher")
    day = date(2023, 4, 6)
    first = model.decision(day, policy, {})
    evidence = first[4]
    assert evidence["model_effective"] == "2023-04-03"
    assert evidence["trained_through"] == "2023-03-31"
    assert evidence["training_months"] == 72
    assert evidence["training_observations"] == 72 * 36
    assert evidence["training_omitted"] == 0
    assert evidence["refit_schedule"] == "quarterly"
    assert evidence["feature_count"] == 44
    assert evidence["fred_through"] == "2023-12-29"
    assert evidence["ff5_through"] == "2023-12-29"
    assert all("ml_score" in r.components for r in first[0])

    # Cached inside the same quarter, refreshed at next quarter.
    fits = model.ml_fits
    april = fits.fit_at(day)
    assert fits.fit_at(date(2023, 6, 30)) is april
    july = fits.fit_at(date(2023, 7, 3))
    assert july[1]["trained_through"] == "2023-06-30"
    assert july[1]["training_months"] == 75

    # Perturbing post-cutoff observations must NOT alter April's fitted model.
    j = model.panel.day_idx[date(2023, 4, 10)]
    fresh = FilteredIndex(ds, identifier)
    fresh.panel.dvol[j, :] = np.nan
    _, x_probe = ml_enhanced.compute_features(
        model.panel,
        model.ml_fits.macro,
        day,
        sorted(s for s in ds.bars if s != "SPY"),
        {
            s: ("Technology", f"{i:010d}")
            for i, s in enumerate(sorted(s for s in ds.bars if s != "SPY"))
        },
    )
    assert np.array_equal(fresh.ml_fits.fit_at(day)[0](x_probe), april[0](x_probe))
    with pytest.raises(ResearchError, match="Insufficient completed ML outcomes"):
        fresh.ml_fits.fit_at(date(2023, 7, 3))

    # Prefix-truncation PIT check: removing all bars after `day` matches identically.
    clipped = replace(
        ds,
        bars={
            s: tuple(b for b in rows if b.session <= day) for s, rows in ds.bars.items()
        },
    )
    before = FilteredIndex(clipped, identifier).decision(day, policy, {})
    assert before[4] == evidence
    assert before[2] == first[2]
    assert [r.score for r in before[0]] == [r.score for r in first[0]]

    # Guardrails: pre-2019 start & truncated training history.
    with pytest.raises(ResearchError, match="January 2, 2019"):
        fits.fit_at(date(2018, 12, 31))
    with pytest.raises(ResearchError, match="253 price sessions"):
        FilteredIndex(
            replace(ds, bars={s: rows[-300:] for s, rows in ds.bars.items()}),
            identifier,
        )

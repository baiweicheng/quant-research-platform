"""Anchor and tracker acceptance with invented markets."""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import numpy as np
import pytest
from aperture import annual_signal_data as data
from aperture import backtest, calendar, dated_sectors
from aperture.anchor_strategies import AnchorStrategy, dated_labels, eliminate, sleeve
from aperture.api import create_app
from aperture.domain import (
    ANCHOR_RECIPES,
    COMBINED_YIELD,
    FASTER_ROTATION,
    OLS_TRACKER,
    ResearchError,
    backtest_policy,
    paper_strategy,
    runnable_strategy,
)
from aperture.periodic_income import research_dataset
from aperture.store import Store
from fastapi.testclient import TestClient
from test_price_volume_strategies import END, save_price_volume_fixture
from test_reference_signals import FictionalProvider, original_xml


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    store = Store(tmp_path_factory.mktemp("anchors") / "fictional.sqlite3")
    base = save_price_volume_fixture(store)
    ready = data.attach(
        store, base["id"], lambda *_: None, provider=FictionalProvider()
    )
    return store, base, ready


def test_buffered_strategies_can_be_submitted_together(prepared):
    store, _, ready = prepared
    with TestClient(
        create_app(store.path, None), headers={"X-Aperture-Client": "1"}
    ) as client:
        response = client.post(
            "/api/tasks/backtests",
            json={
                "dataset_id": ready["id"],
                "strategy_ids": [COMBINED_YIELD, FASTER_ROTATION],
                "start": "2024-03-25",
                "end": "2024-04-19",
            },
        )
    assert response.status_code == 202, response.text
    assert response.json()["count"] == 2
    assert {job["strategy_id"] for job in store.jobs()} == {
        COMBINED_YIELD,
        FASTER_ROTATION,
    }


@pytest.mark.parametrize("identifier", [r[0] for r in ANCHOR_RECIPES])
def test_weekly_paper_scope_and_next_open(
    prepared, identifier, expose_archived, monkeypatch
):
    expose_archived("drawdown_state_buffer")
    store, base, ready = prepared
    recipe = runnable_strategy(identifier)
    if identifier == "drawdown_state_buffer":
        monkeypatch.setitem(recipe, "research_only", True)
    if identifier in (FASTER_ROTATION, OLS_TRACKER):
        assert paper_strategy(identifier)["paper_sp500_only"]
    else:
        with pytest.raises(ResearchError, match="research only"):
            paper_strategy(identifier)
    assert (
        recipe["backtest_inputs"]
        == recipe["validation_inputs"]
        == {
            "cost_profile": "higher",
            "coverage_mode": "strict",
            "dividend_model": "ex_date",
        }
    )
    if identifier != OLS_TRACKER:
        with pytest.raises(ResearchError, match="annual filing"):
            research_dataset(store, base["id"], recipe, end=END)
        assert ready["metadata"][data.PROVIDER]["coverage"][identifier]["below_95"] == 0
    ds = research_dataset(
        store, (base if identifier == OLS_TRACKER else ready)["id"], recipe, end=END
    )
    if identifier == OLS_TRACKER:
        assert not ds.annual_signal_history
    policy = backtest_policy("higher")
    start = date(2024, 3, 25)
    result = backtest.run(
        ds,
        identifier,
        start,
        date(2024, 4, 19),
        Decimal(100000),
        policy,
        dividend_model="ex_date",
    )
    decisions = result["decisions"]
    assert result["entry"] == {
        "strategy": "2024-04-01",
        "spy": "2024-03-26",
        "initial_cash_sessions": 4,
    }
    assert "opportunity-cost" in result["benchmark_model"]
    assert decisions[0]["session"] == "2024-03-28"  # Good Friday closure
    assert decisions[0]["execute_session"] == "2024-04-01"
    for d in decisions:
        assert len(d["targets"]) == 20
        assert max(map(Decimal, d["targets"].values())) <= Decimal(".06")
        assert sum(map(Decimal, d["targets"].values())) <= Decimal(".97")
    if identifier == OLS_TRACKER:
        assert [r["factor_coverage"]["refit"] for r in decisions] == [
            "2024-03-28",
            "2024-04-05",
            "2024-04-05",
        ]
        assert decisions[0]["factor_coverage"]["horizon"] == 252
    else:
        assert decisions[0]["factor_coverage"]["complete_filings"] == 36
    day, review = AnchorStrategy(ds, identifier).weekly_review(
        date(2024, 4, 17), policy
    )
    assert day == date(2024, 4, 12)
    assert len(review[2]) == 20


@pytest.mark.parametrize(
    "identifier, spy_close, keep",
    [
        (COMBINED_YIELD, 90, (14, 36)),
        (COMBINED_YIELD, 89, (20, 54)),
        (FASTER_ROTATION, 90, (14, 18)),
        (FASTER_ROTATION, 89, (20, 23)),
    ],
)
def test_combined_uses_adjusted_ranks_for_entry_and_retention(
    prepared, identifier, spy_close, keep
):
    store, _, ready = prepared
    recipe = runnable_strategy(identifier)
    assert recipe["research_only"] is (identifier != FASTER_ROTATION)
    assert recipe["requires_filing_signals"]
    dataset = research_dataset(store, ready["id"], recipe, end=END)
    model = AnchorStrategy(dataset, identifier)
    day = date(2024, 4, 12)
    t = model.index[day]
    spy = model.close[:, model.columns["SPY"]]
    spy[t - 251 : t] = 100
    spy[t] = spy_close
    names = [f"S{i}" for i in range(70)]
    size = {s: -i for i, s in enumerate(names)}
    # S8 leads the raw ranking but falls outside even the wide adjusted buffer.
    adjusted_yield = {**size, "S8": -100}
    universe = SimpleNamespace(
        t=t,
        eligible=names,
        scores=lambda day, adjusted, incumbents: (
            size,
            adjusted_yield if adjusted else size,
        ),
        sectors={s: str(i % 8) for i, s in enumerate(names)},
        audit={"complete_filings": len(names), "roster": len(names)},
    )
    model.sleeves(universe, day)
    assert universe.audit["anchors"] == names[:8]
    assert universe.audit["satellites"] == names[9:21]
    model.anchors = {"S19"}  # Size rank 20.
    # With S8 demoted, the pool starts at S9. A retained S19 also
    # leaves the pool when the anchor band widens.
    last = keep[1] + 8 + (spy_close < 90)
    model.satellites = {"S8", f"S{last}", f"S{last + 1}"}
    model.sleeves(universe, day)
    audit = universe.audit
    assert (audit["ka"], audit["ks"]) == keep
    assert ("S19" in audit["anchors"]) == (spy_close < 90)
    assert audit["yield_ranks"][f"S{last}"] == keep[1]
    assert f"S{last}" in audit["satellites"]
    assert f"S{last + 1}" not in audit["satellites"]
    assert "S8" not in audit["satellites"]


def test_matching_units_and_old_snapshot():
    with pytest.raises(ResearchError, match="annual filing"):
        data.require_coverage(
            {
                data.PROVIDER: {
                    "through": str(END),
                    "version": "original-annual-signal-facts-v1",
                }
            },
            END,
        )
    raw = original_xml().replace(
        b"</xbrl>",
        b"""
    <unit id="per"><divide><unitNumerator><measure>usd:USD</measure></unitNumerator>
    <unitDenominator><measure xmlns:x="http://www.xbrl.org/2003/instance">x:shares</measure></unitDenominator></divide></unit>
    <g:EarningsPerShareDiluted contextRef="now" unitRef="currency">999</g:EarningsPerShareDiluted>
    <g:EarningsPerShareDiluted contextRef="now" unitRef="per">2.25</g:EarningsPerShareDiluted>
    </xbrl>""",
    )
    facts = data.instance_facts(raw, "9700000", "2024-12-31")
    key = ("EarningsPerShareDiluted", "2024-01-01", "2024-12-31")
    assert facts[key] == {Decimal("2.25")}
    args = ("9700000", "0009700000-25-000001", ("2025-02-20", "2024-12-31", "", ""))
    assert data.normalize_filing(*args, facts)["eps"] == "2.25"
    facts[key].add(Decimal("1.0"))
    assert "eps" not in data.normalize_filing(*args, facts)


def test_issuer_continuity_and_frozen_cutoff():
    days = [dated_sectors.SEED_END, date(2024, 1, 5)]
    timeline = SimpleNamespace(
        at=lambda _: {"EQR": ("Real Estate", "906107"), "PSKY": ("Energy", "1")}
    )
    m = SimpleNamespace(
        days=days, cutoffs=list(map(calendar.available_time, days)), timeline=timeline
    )
    assert "VMRK" not in dated_labels(m, 0)
    assert dated_labels(m, 1)["VMRK"] == ("Real Estate", "906107")
    assert "SKYD" not in dated_labels(m, 1)


def test_buffer_boundaries_sector_cap_and_ridge_solution():
    order = list("ABCDEFGHI")
    sectors = dict.fromkeys(order, "Energy") | {"H": "Other", "I": "Other"}
    assert sleeve(order, {"G", "I"}, 7, 6, sectors) == list("GABCDH")
    rng = np.random.default_rng(204)
    x = rng.normal(size=(252, 21))
    y = x[:, :20].mean(axis=1)
    idx, w = eliminate(x, y)
    assert list(idx) == list(range(20))
    np.testing.assert_allclose(w, 0.97 / 20, rtol=0.001)
    with pytest.raises(ResearchError):
        eliminate(np.zeros_like(x), y)


def test_saved_combined_label_preserves_frozen_recipe():
    from aperture.presentation import result_label, result_view

    saved = {"strategy": {"id": COMBINED_YIELD, "name": "Original", "version": "1.0.0"}}
    for displayed in (result_label(saved), result_view(saved, "/results/old")):
        assert displayed["strategy"] == {
            **saved["strategy"],
            "name": "Buffered Shareholder Yield",
        }
    assert saved["strategy"]["name"] == "Original"


@pytest.mark.parametrize("minutes", [1, 60 * 24 * 400, None])
def test_split_publication_repairs_only_future_units(prepared, minutes):
    from dataclasses import replace
    from datetime import timedelta

    from aperture.anchor_strategies import Universe

    store, _, ready = prepared
    ds = research_dataset(
        store, ready["id"], runnable_strategy(COMBINED_YIELD), end=END
    )
    name = "ZZAA"
    rows = list(ds.bars[name])
    event = next(i for i, b in enumerate(rows) if b.session == date(2024, 4, 1))
    assert event + 275 < len(rows)
    cutoff = calendar.available_time(rows[event].session)

    def market(available):
        patched = rows.copy()
        patched[event] = replace(rows[event], split=Decimal(2), available_at=available)
        return AnchorStrategy(
            replace(ds, bars={**ds.bars, name: tuple(patched)}), COMBINED_YIELD
        )

    late = market(cutoff + timedelta(minutes=minutes) if minutes else None)
    verified = market(cutoff)
    col = late.columns[name]
    assert np.isnan(late.close[event, col])
    assert late.split_close[event - 1, col] == late.close[event - 1, col]
    for idx in [event + 75, event + 275, len(rows) - 1]:
        day = rows[idx].session
        available = minutes and late.cutoffs[idx] >= cutoff + timedelta(minutes=minutes)
        actual = Universe(late, day)
        size, _ = actual.scores(day, True)
        if available:
            assert late.split_close[idx, col] == 2 * late.close[idx, col]
            assert size == Universe(verified, day).scores(day, True)[0]
            assert name in size
        else:
            assert name not in size and np.isnan(late.split_close[idx, col])

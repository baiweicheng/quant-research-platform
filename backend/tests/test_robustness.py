from dataclasses import replace
from datetime import date
from decimal import Decimal as D

import pytest
from aperture import calendar, dated_sectors, domain, experiments, ledger, robustness
from aperture.store import Store
from aperture.worker import process_one
from test_anchor_strategies import prepared  # noqa: F401
from test_price_volume_strategies import save_price_volume_fixture


def fictional(store, monkeypatch):
    original = store.dataset(save_price_volume_fixture(store)["id"])
    days = calendar.sessions(date(2016, 1, 4), date(2024, 5, 31))
    rows = {
        s: [sector, str(9700000 + i)]
        for i, (s, sector) in enumerate(original.sectors.items())
    }
    monkeypatch.setattr(
        dated_sectors,
        "development_archive",
        lambda: [{"timestamp": "2016-01-01T00:00:00+00:00", "rows": rows}],
    )
    bars = {
        s: tuple(
            replace(
                prices[i % len(prices)],
                session=day,
                available_at=calendar.available_time(day),
            )
            for i, day in enumerate(days)
        )
        for s, prices in original.bars.items()
    }
    metadata = original.metadata.copy()
    metadata["membership"] = {
        **metadata["membership"],
        "coverage_start": str(days[0]),
        "coverage_end": str(days[-1]),
        "rosters": [{"effective": str(days[0]), "symbols": list(rows)}],
    }
    dataset = replace(
        original,
        id="full",
        name="Fictional long history",
        digest="full",
        metadata=metadata,
        bars=bars,
    )
    store.save_dataset(dataset, b"fixture", [])
    return {
        "dataset_id": "full",
        "strategy_id": "open_close_range_efficiency",
        "robustness": True,
        "name": "Stress",
        "hypothesis": "Fictional study only",
        "start": "2017-01-01",
        "holdout_start": "2024-01-01",
        "end": str(days[-1]),
    }


def test_development_suite(tmp_path, monkeypatch, expose_archived):
    expose_archived("open_close_range_efficiency")
    store = Store(tmp_path / "fixture.sqlite")
    settings = fictional(store, monkeypatch)
    with pytest.raises(domain.ResearchError, match="standard dates"):
        experiments.create(store, {**settings, "holdout_start": "2023-01-01"})
    protocol = experiments.create(store, settings)
    ident = protocol["id"]
    assert protocol["folds"][0]["start"] == "2019-01-02"
    assert protocol["holdout_start"] == "2024-01-02"
    experiments.enqueue(store, ident, "development")
    original = experiments.run
    calls = 0

    def inspect(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 5:
            assert not experiments.history(store)
            with store.connect() as db:
                previous = db.execute(
                    "SELECT id FROM trials WHERE state='complete' LIMIT 1"
                ).fetchone()
            with pytest.raises(domain.ResearchError):
                experiments.trial(store, previous["id"])
        return original(*args, **kwargs)

    monkeypatch.setattr(experiments, "run", inspect)
    assert process_one(store)
    trials = experiments.history(store)
    assert store.jobs()[0]["state"] == "complete", store.jobs()[0]["message"]
    with pytest.raises(domain.ResearchError, match="Development is complete"):
        experiments.enqueue(store, ident, "development")
    assert len(trials) == 38
    assert max(t["end"] for t in trials) == "2023-12-29"
    score = trials[-1]["scorecard"]
    assert score["count"] == 8 and len(score["checks"]) == 7
    assert len(score["leaders"]) == 2
    assert experiments.protocol(store, ident)["holdout_state"] == "locked"
    first = {t["label"]: t for t in trials}

    def get(label):
        return experiments.trial(store, first[label + " · 1"]["id"])

    base = get("Base")
    later = get("One session later")
    double = get("Double costs")
    assert later["benchmark_trades"] == base["benchmark_trades"]
    assert later["trades"][0]["session"] == str(
        calendar.next_session(date.fromisoformat(base["trades"][0]["session"]))
    )
    assert later["decisions"][0]["targets"] == base["decisions"][0]["targets"]
    assert double["benchmark_trades"][0]["fee"] != base["benchmark_trades"][0]["fee"]
    omitted = {x["issuer"] for x in score["leaders"]}
    for t in trials:
        if t.get("group") == "Exclude top two":
            assert not any(
                s["components"]["cik"] in omitted
                for d in experiments.trial(store, t["id"])["decisions"]
                for s in d["signals"]
            )
    with pytest.raises(domain.ResearchError, match="Acknowledge"):
        experiments.enqueue(store, ident, "holdout")
    experiments.enqueue(store, ident, "holdout", True)
    assert process_one(store)
    assert "confirmation" in experiments.history(store)[-1]


def test_double_wedges_and_chaining():
    policy = domain.backtest_policy("higher")
    double = replace(
        policy, slippage_bps=D(30), fee_bps=D(2), cost_model="liquidity-2x"
    )
    for volume in [None, D(2000000)]:
        assert ledger.slippage_bps(double, D(1234), volume) == 2 * ledger.slippage_bps(
            policy, D(1234), volume
        )

    def fold(start, end):
        return [
            {"session": "2019-01-02", "equity": str(start), "benchmark": "100"},
            {"session": "2020-01-02", "equity": str(end), "benchmark": "100"},
        ]

    result = robustness.chain([fold(100, 110), fold(100, 95), fold(100, 95)])
    assert result["relative"] == pytest.approx(0.0975) and not result["risk_pass"]
    assert robustness.chain([fold(100, 92)])["risk_pass"]
    for r in domain.STRATEGIES:
        if r["id"] in domain.ARCHIVED_STRATEGIES:
            continue
        if r["id"] in domain.ENHANCED_INDEX_IDS or r["id"] == domain.SHARE_DISCIPLINE:
            # The legacy 2017 robustness preset is disabled for these fixed recipes.
            assert r["robustness_available"] is False
            with pytest.raises(domain.ResearchError, match="registered stress suite"):
                robustness.registration(r["id"])
            continue
        reg = robustness.registration(r["id"])
        for v in reg["variants"]:
            assert len(v) == 1 and all(
                value != reg["base"][k] for k, value in v.items()
            )


@pytest.mark.parametrize(
    "identifier",
    [r[0] for r in domain.ANCHOR_RECIPES]
    + ["sector_balanced_index_sampling", "recent_insider_investment"],
)
def test_registered_replays(prepared, identifier, expose_archived):  # noqa: F811
    expose_archived("drawdown_state_buffer")
    from aperture import backtest, insider_data
    from aperture.periodic_income import research_dataset
    from test_sector_balanced_index_sampling import END, START, save_fictional_snapshot

    store, base, ready = prepared
    recipe = domain.runnable_strategy(identifier)
    if identifier in domain.ANCHOR_IDS:
        first, last = date(2024, 3, 25), date(2024, 4, 19)
        dataset = research_dataset(
            store,
            (base if identifier == domain.OLS_TRACKER else ready)["id"],
            recipe,
            end=last,
        )
    else:
        first, last = START, END
        dataset = research_dataset(
            store,
            save_fictional_snapshot(store)["id"],
            domain.strategy("sector_balanced_index_sampling"),
            end=last,
        )
        if identifier == "recent_insider_investment":
            dataset = replace(
                dataset,
                metadata={
                    **dataset.metadata,
                    insider_data.PROVIDER: {"through": str(last)},
                },
                insider_research={
                    "shares": dataset.filed_share_history,
                    "purchases": {},
                },
            )

    def replay(**options):
        return backtest.run(
            dataset,
            identifier,
            first,
            last,
            D(100000),
            domain.backtest_policy("higher"),
            dividend_model="ex_date",
            **options,
        )

    gains = robustness.Contributions()
    base_run = replay(contributions=gains)
    assert abs(
        sum(gains.totals.values()) - D(base_run["curve"][-1]["equity"]) + 100000
    ) < D(".01")
    omit = [row["issuer"] for row in gains.leaders()]
    check = robustness.Contributions()
    replay(omit=omit, contributions=check)
    assert check.totals and not set(omit).intersection(check.totals)
    for scenario in robustness.registration(identifier)["variants"]:
        assert replay(variation=scenario)["trades"]
    assert replay(delay=True)["benchmark_trades"] == base_run["benchmark_trades"]
    assert replay()["trades"] == base_run["trades"]

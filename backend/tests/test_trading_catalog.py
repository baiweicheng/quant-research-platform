"""Current environment permissions and weekly reviews with invented inputs."""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest
from aperture import bundles, calendar, domain, insider_data, membership
from aperture.api import create_app
from aperture.backtest import weekly_model
from aperture.paper import (
    approval,
    configuration,
    require_runnable_plan,
    save_configuration,
    set_state,
)
from aperture.periodic_income import research_dataset
from aperture.store import Store
from fastapi.testclient import TestClient
from test_paper import paper, prepared  # noqa: F401
from test_sector_balanced_index_sampling import ISSUER, save_fictional_snapshot

INSIDER = "recent_insider_investment"
SECTOR = "sector_balanced_index_sampling"
PAPER = {domain.FASTER_ROTATION, domain.OLS_TRACKER, INSIDER, SECTOR}
LIVE = {domain.FASTER_ROTATION}


def test_catalog_and_direct_requests(tmp_path, monkeypatch):
    store = Store(tmp_path / "isolated.sqlite")
    monkeypatch.setattr(
        membership,
        "fresh",
        lambda *a, **k: {"members": [{"symbol": "ABC"}], "id": "index"},
    )
    with TestClient(
        create_app(store.path, None), headers={"X-Aperture-Client": "1"}
    ) as client:
        recipes = client.get("/api/state").json()["strategies"]
        assert tuple(r["id"] for r in recipes) == domain.STRATEGY_RELEASE_ORDER
        assert next(r for r in recipes if r["id"] == domain.ACCRUAL_FILTERED)[
            "research_only"
        ]
        assert next(r for r in recipes if r["id"] == domain.VOLATILITY_FILTERED)[
            "research_only"
        ]
        for env, allowed in [("paper", PAPER), ("live", LIVE)]:
            assert {r["id"] for r in recipes if r[env + "_enabled"]} == allowed
            account = store.live() if env == "live" else store
            for recipe in recipes:
                identifier = recipe["id"]
                old = configuration(account)
                response = client.post(
                    f"/api/{env}/config",
                    json={"strategy_id": identifier, "data_start": "2020-01-02"},
                )
                if identifier in allowed:
                    assert response.status_code == 200, response.text
                    assert response.json()["strategy_version"] == (
                        "2.0.0" if identifier == domain.FASTER_ROTATION else "1.0.0"
                    )
                    assert not approval(account)
                else:
                    assert response.status_code == 422
                    assert configuration(account) == old
                    with pytest.raises(domain.ResearchError):
                        require_runnable_plan(account, {"strategy": recipe})


@pytest.mark.parametrize(
    "env,identifier",
    [
        ("paper", domain.COMBINED_YIELD),
        ("live", domain.OLS_TRACKER),
        ("live", domain.COMBINED_YIELD),
    ],
)
def test_ineligible_saved_config_cannot_resume_or_queue(tmp_path, env, identifier):
    store = Store(tmp_path / "isolated.sqlite")
    account = store.live() if env == "live" else store
    cfg = {
        "strategy_id": identifier,
        "strategy_version": domain.strategy(identifier)["version"],
        "mode": "manual",
        "paused": True,
        "hash": "old",
    }
    account.set_preference("paper_config", cfg)
    with TestClient(
        create_app(store.path, None), headers={"X-Aperture-Client": "1"}
    ) as client:
        view = client.get(f"/api/{env}").json()
        assert view["settings_issue"] and not view["approval"]
        assert view["config"] == cfg
        for action in ("resume", "prepare"):
            assert client.post(f"/api/{env}/actions/{action}").status_code == 422
        assert configuration(account) == cfg
        assert not store.jobs()


@pytest.mark.parametrize("identifier", [INSIDER, SECTOR, domain.OLS_TRACKER])
def test_weekly_tracker_restart_and_monthly_eligibility(paper, monkeypatch, identifier):  # noqa: F811
    store, broker, old = paper
    first = date(2024, 3, 1)
    broker.at = calendar.available_time(first)
    broker.is_open = False
    snapshot = broker.snapshot
    monkeypatch.setattr(
        broker, "snapshot", lambda: {**snapshot(), "buying_power": "100000"}
    )
    base = save_fictional_snapshot(store)
    ds = research_dataset(store, base["id"], domain.strategy(SECTOR), end=first)
    purchases = {str(ISSUER): [["2024-02-29", "owner", 1_000_000]]}
    ds = replace(
        ds, insider_research={"shares": ds.filed_share_history, "purchases": purchases}
    )
    members = [
        {"symbol": s, "sector": sector, "cik": str(ISSUER + i)}
        for i, (s, sector) in enumerate(sorted(ds.sectors.items()))
    ]
    current = {
        "id": "index",
        "kind": "current",
        "members": members,
        "additional_symbols": [],
    }
    monkeypatch.setattr(membership, "fresh", lambda *a, **k: current)
    monkeypatch.setattr(membership, "weekly_current", lambda *_: current)
    lag = False

    def archive(client, issuers, end, progress, *, start):
        assert identifier == INSIDER and str(ISSUER) in issuers
        assert start == end - timedelta(days=44)
        return purchases, end - timedelta(days=int(lag)), {}

    monkeypatch.setattr(insider_data, "mirror_purchases", archive)
    cfg = save_configuration(
        store,
        {
            **old["policy"],
            "strategy_id": identifier,
            "mode": "manual",
            "execution": "broker_market",
            "funding_policy": "paper_margin",
            "universe": "sp500",
            "symbols": [],
            "max_drift": old["max_drift"],
            "data_start": "2022-12-01",
        },
    )

    def review(day):
        broker.at = calendar.available_time(day)
        current.update(coverage_start=str(day), captured_at=broker.at.isoformat())
        bars = {
            s: tuple(b for b in series if b.session <= day)
            for s, series in ds.bars.items()
        }
        saved = store.save_dataset(
            replace(
                ds,
                id=str(day),
                digest=str(day),
                bars=bars,
                metadata={
                    "membership": current,
                    "provider": "alpaca",
                    "fundamentals": ds.metadata["fundamentals"],
                    "identity_resolution": {
                        s: {"listing_id": "asset-" + s} for s in bars
                    },
                },
            ),
            str(day).encode(),
            [],
        )
        monkeypatch.setattr(bundles, "download", lambda *a, **k: saved)
        return prepared((Store(store.path), broker, cfg))

    if identifier == INSIDER:
        lag = True
        with pytest.raises(domain.ResearchError, match="Form 4 disclosures"):
            review(first)
        lag = False
    draft = review(first)
    model = weekly_model(ds, domain.strategy(identifier))
    expected = model.decision(first, domain.Policy(), {})[2]
    assert {t["symbol"]: Decimal(t["weight"]) for t in draft["targets"]} == expected
    assert len(draft["staged_orders"]) == 20
    if identifier == INSIDER:
        assert draft["factor_coverage"]["form4"]["through"] == "2024-02-29"
    set_state(store, draft["id"], "complete", "Fictional completion")
    broker.held = {s: Decimal(1) for s in expected}
    second = review(date(2024, 3, 8))
    if identifier == domain.OLS_TRACKER:
        assert second["factor_coverage"]["refit"] == str(first)
        assert (
            second["factor_coverage"]["fit_weights"]
            == draft["factor_coverage"]["fit_weights"]
        )
        assert second["staged_orders"]
    else:
        assert second["state"] == "complete"
        assert (
            second["factor_coverage"]["hold"]
            and not second["changes"]
            and not second["staged_orders"]
        )
        departed = next(iter(expected))
        members[:] = [m for m in members if m["symbol"] != departed]
        third = review(date(2024, 3, 15))
        assert departed not in {t["symbol"] for t in third["targets"]}
        assert any(
            o["symbol"] == departed and o["side"] == "sell"
            for o in third["staged_orders"]
        )
    assert not broker.submissions and not approval(store)


def test_new_strategy_appears_last_even_if_declared_first(monkeypatch):
    current = domain.available_strategies(domain.ARCHIVED_STRATEGIES)
    new = {**current[0], "id": "future_strategy"}
    monkeypatch.setattr(domain, "STRATEGIES", [new, *domain.STRATEGIES])
    assert domain.available_strategies(domain.ARCHIVED_STRATEGIES) == [*current, new]

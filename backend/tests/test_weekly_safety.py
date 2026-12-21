"""Independent final checks and automatic index rollovers, using fictional brokers."""

from dataclasses import replace
from datetime import date
from decimal import Decimal as D

import pytest
from aperture import membership, membership_sources, worker
from aperture import paper as trading
from aperture.domain import Policy, ResearchError, strategy, validate_targets
from aperture.store import Store, encode
from test_live import authorize, pair, paper, prepared, staged, submit  # noqa: F401
from test_live_safety import mixed  # noqa: F401
from test_paper import allow, enable_legacy_recipes


@pytest.mark.parametrize(
    "field",
    [
        "oversell",
        "overspend",
        "duplicate",
        "symbol",
        "policy",
        "side",
        "small_buy",
        "wrong_price",
    ],
)
def test_invalid_batch_rejected_before_first_post(mixed, field):  # noqa: F811
    store, client, sim, broker, p, _ = mixed
    sell, buy = p["staged_orders"]
    if field == "oversell":
        sell["qty"] = "291"
    elif field == "overspend":
        buy["notional"] = "9000"
    elif field == "duplicate":
        p["staged_orders"].append(buy)
    elif field == "symbol":
        buy["symbol"] = "OTHER"
    elif field == "policy":
        p["targets"][0]["weight"] = ".061"
    elif field == "small_buy":
        buy["notional"] = "10"
    elif field == "wrong_price":
        p["changes"][0]["reference_price"] = "0"
    else:
        buy["side"] = "sell"
    with store.connect() as db:
        db.execute("UPDATE live_plans SET body=? WHERE id=?", (encode(p), p["id"]))
    assert submit(client, p["id"]).status_code == 422
    assert not broker.submissions and not sim.submissions
    assert not trading.orders(store)


@pytest.mark.parametrize(
    "n,w,sectors",
    [
        (21, ".01", 6),
        (1, ".061", 1),
        (5, ".06", 1),
        (20, ".05", 5),
        (1, "NaN", 1),
        (1, "-1", 1),
        (5, ".06", 0),
    ],
)
def test_combined_policy(n, w, sectors):
    targets = {str(i): D(w) for i in range(n)}
    labels = {s: str(int(s) % sectors) for s in targets} if sectors else {}
    with pytest.raises(ResearchError):
        validate_targets(targets, labels, Policy())


def test_failed_keychain_never_reuses_confirmation(mixed, monkeypatch):  # noqa: F811
    store, client, sim, broker, p, _ = mixed
    store.set_preference(
        "paper_cancellation",
        {
            "status": "confirmed",
            "account_key": broker.account_key,
            "client_ids": [],
            "message": "old",
        },
    )
    assert submit(client, p["id"]).is_success
    assert client.post("/api/live/actions/cancel").is_success
    assert trading.configuration(store)["paused"]
    assert client.get("/api/live").json()["cancellation"]["status"] == "pending"

    def locked(_):
        raise ResearchError("Locked Keychain")

    monkeypatch.setattr("aperture.live.broker_for", locked)
    assert worker.process_one(store, cancellation=True)
    assert not broker.cancellations and not sim.cancellations
    trading.update_cancellation(store, broker.account_key)
    status = client.get("/api/live").json()["cancellation"]
    assert status["status"] == "attention" and "Alpaca" in status["message"]
    assert not Store(store.path).preference("paper_cancellation")


def test_priority_and_independent_liveness(mixed):  # noqa: F811
    live, client, _, broker, p, _ = mixed
    base = Store(live.path)
    base.enqueue("download", {})
    base.enqueue("live_sync", {})
    base.enqueue("paper_cancel", {})
    assert base.claim()["kind"] == "live_sync"
    assert base.claim(cancellation=True)["kind"] == "paper_cancel"
    assert live.worker_health()["worker_busy"]
    base.worker_pulse()
    live.set_preference("paper_worker_pulse", None)
    assert (
        base.worker_health()["worker_ready"]
        and not live.worker_health()["worker_ready"]
    )
    assert submit(client, p["id"]).status_code == 422
    assert not broker.submissions
    live.worker_pulse()
    assert submit(client, p["id"]).is_success


def test_worker_loss_during_staging_stops_next_post(mixed):  # noqa: F811
    live, client, _, broker, p, _ = mixed
    original = broker.submit

    def interrupted(*args, **kwargs):
        result = original(*args, **kwargs)
        live.set_preference("paper_worker_pulse", None)
        return result

    broker.submit = interrupted
    assert submit(client, p["id"]).status_code == 422
    assert len(broker.submissions) == 1


@pytest.mark.parametrize("is_live", [False, True])
@pytest.mark.parametrize("fail", [False, True])
@pytest.mark.parametrize("paused", [False, True])
def test_index_change_uses_existing_mandate_and_only_sells_departure(
    pair,  # noqa: F811
    monkeypatch,
    is_live,
    fail,
    paused,
):
    root, client, sim, real = pair
    store = root.live() if is_live else root
    other = root if is_live else root.live()
    enable_legacy_recipes(monkeypatch, "diversified_earnings_size")
    monkeypatch.setitem(strategy("diversified_earnings_size"), "live_enabled", True)
    before = trading.configuration(other)
    broker = real if is_live else sim
    broker.held = {"AAPL": D(10)}
    original = trading.configuration(store)
    old = {
        "kind": "current",
        "id": "old",
        "members": [{"symbol": "AAPL", "sector": "Tech"}],
    }
    store.save_membership(dict(old, captured_at=broker.at.isoformat()), b"fixture")
    monkeypatch.setattr(membership, "fresh", lambda *a, **k: old)
    cfg = trading.save_configuration(
        store,
        {
            **original["policy"],
            "strategy_id": "diversified_earnings_size",
            "mode": "manual",
            "execution": "broker_market",
            "universe": "sp500",
            "symbols": [],
            "data_start": original["data_start"],
            "max_drift": original["max_drift"],
            "funding_policy": "live_staging" if is_live else "paper_margin",
        },
    )
    trading.reconcile(store, broker)
    if is_live:
        authorize(client, cfg)
    else:
        allow(store)
    if paused:
        trading.stop(store)
        cfg = trading.configuration(store)
    prior = trading.approval(store)
    current = dict(
        old,
        id="new",
        members=[{"symbol": "MSFT", "sector": "Tech"}],
        weekly_history_id="hist",
        additional_symbols=["AAPL"],
    )
    monkeypatch.setattr(membership, "weekly_current", lambda *a: current)
    monkeypatch.setattr(trading, "load_reports", lambda *_: {})
    from types import SimpleNamespace

    def model(ds, recipe):
        assert ds.metadata["trading_roster"] == ["MSFT"]
        assert "AAPL" in ds.metadata["research_exclusions"]
        return SimpleNamespace(
            previous={}, decision=lambda *a, **k: ([], [], {"MSFT": D(".05")}, [], {})
        )

    monkeypatch.setattr(trading, "weekly_model", model)
    ds = store.dataset("staged-prices")
    saved = store.save_dataset(
        replace(
            ds,
            id="changed",
            digest="changed",
            metadata={**ds.metadata, "membership": current},
        ),
        b"changed",
        [],
    )

    def download(_, payload, progress):
        assert payload["symbols"] == ["AAPL"]
        if fail:
            raise ResearchError("provider offline")
        return saved

    monkeypatch.setattr("aperture.bundles.download", download)
    if fail:
        with pytest.raises(ResearchError, match="offline"):
            prepared((store, broker, cfg))
        assert trading.configuration(store) == cfg
        assert not trading.plans(store)
    else:
        plan = prepared((store, broker, cfg))
        assert plan["roster_change"]["added"] == ["MSFT"]
        assert plan["roster_change"]["removed"] == ["AAPL"]
        assert plan["config"]["exit_symbols"] == ["AAPL"]
        assert [(o["side"], o["symbol"]) for o in plan["staged_orders"]] == [
            ("sell", "AAPL"),
            ("buy", "MSFT"),
        ]
        assert trading.public_state(store)["roster_notice"] == plan["roster_change"]
    assert trading.configuration(store)["paused"] == paused
    assert trading.approval(store) == prior
    assert trading.configuration(other) == before and not trading.approval(other)
    assert not real.submissions and not sim.submissions


def test_decision_day_membership_does_not_depend_on_early_public_table(
    tmp_path, monkeypatch
):
    store = Store(tmp_path / "fixture.db")
    day = date(2026, 12, 18)
    old = {
        "kind": "current",
        "id": "old",
        "members": [{"symbol": "OLD"}],
        "captured_at": "2026-12-18",
        "coverage_end": str(day),
    }
    store.save_membership(old, b"old")
    future = [
        {"effective": "2026-12-21", "symbol": s, "action": a}
        for s, a in [("OLD", "Deletion"), ("NEW", "Addition")]
    ]
    history = {
        "id": "hist",
        "history_version": membership_sources.VERSION,
        "coverage_start": str(day),
        "coverage_end": str(day),
        "rosters": [{"effective": str(day), "symbols": ["OLD"]}],
        "upcoming": future,
    }
    current = dict(old, id="early", members=[{"symbol": "NEW"}])
    monkeypatch.setattr(
        membership, "fresh", lambda s, k: history if k == "historical" else current
    )
    result = membership.weekly_current(store, day, "old")
    assert result["members"] == old["members"]
    assert membership.weekly_current(store, day, result["weekly_previous_id"]) == result
    # The next completed session uses the new list with no intervention.
    history.update(coverage_end="2026-12-21", upcoming=[])
    history["rosters"].append({"effective": "2026-12-21", "symbols": ["NEW"]})
    current["coverage_end"] = "2026-12-21"
    day = date(2026, 12, 21)
    updated = membership.weekly_current(store, day, result["weekly_previous_id"])
    assert updated["members"] == current["members"]
    assert updated["weekly_previous_id"] == "early"
    current["members"] = [{"symbol": "UNKNOWN"}]
    with pytest.raises(ResearchError, match="disagree"):
        membership.weekly_current(store, day, "old")

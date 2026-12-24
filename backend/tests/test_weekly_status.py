from datetime import UTC, datetime, timedelta

import pytest
from aperture import domain, membership, worker
from aperture import paper as trading
from aperture.readiness import weekly_status
from aperture.store import Store
from test_paper import allow, paper  # noqa: F401
from test_staged import approve_and_stage, staged  # noqa: F401


def automatic(staged, monkeypatch):  # noqa: F811
    store, broker, cfg = staged
    monkeypatch.setattr(
        membership,
        "fresh",
        lambda *a, **k: {"id": "index", "members": [{"symbol": "ABC"}]},
    )
    trading.save_configuration(
        store,
        {
            **cfg,
            **cfg["policy"],
            "mode": "automatic",
            "execution": "broker_market",
            "strategy_id": domain.FASTER_ROTATION,
            "universe": "sp500",
            "symbols": [],
        },
    )
    allow(store, automatic=True)
    trading.tick(store, broker.at, broker)
    assert len(store.jobs()) == 1
    return store, broker


@pytest.mark.parametrize(
    "change", ["retry", "permanent", "expired", "revoked", "interrupt", "paused"]
)
def test_preparation_retry(staged, monkeypatch, change):  # noqa: F811
    store, broker = automatic(staged, monkeypatch)

    def fail(*args):
        raise (
            domain.ResearchError
            if change == "permanent"
            else domain.TemporaryReadFailure
        )("temporary")

    monkeypatch.setattr(worker, "execute", fail)
    if change == "interrupt":
        store.claim()
        store.recover()
    else:
        assert worker.process_one(store)
    store = Store(store.path)
    if change == "revoked":
        trading.revoke(store)
    if change == "paused":
        trading.stop(store)
    if change == "expired":
        broker.at += timedelta(days=1)
    broker.at += timedelta(seconds=59)
    trading.tick(store, broker.at, broker)
    assert len(store.jobs()) == 1
    for minutes in [1, 6, 15]:
        broker.at += timedelta(minutes=minutes)
        trading.tick(store, broker.at, broker)
        trading.tick(store, broker.at, broker)
        worker.process_one(store)
    assert len(store.jobs()) == (3 if change == "retry" else 1)
    assert not trading.plans(store) and not broker.submissions


def test_weekend_poll(staged, monkeypatch):  # noqa: F811
    store, broker, _ = staged
    assert approve_and_stage(staged)["state"] == "broker_staged"
    from aperture import staged as dispatch

    calls = []
    original = dispatch.fill_check

    def count(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(dispatch, "fill_check", count)
    monkeypatch.setattr(trading, "Broker", lambda: broker)
    monkeypatch.setattr(broker, "close", lambda: None, raising=False)
    for seconds in [0, 5, 10, 300]:
        trading.tick(store, broker.at + timedelta(seconds=seconds))
    assert len(calls) == 2
    dispatch.fill_check(store, broker, performance=False)
    assert len(calls) == 3
    for seconds in [0, 5]:
        trading.tick(
            store,
            datetime(2026, 11, 2, 14, 29, 30, tzinfo=UTC) + timedelta(seconds=seconds),
        )
    assert len(calls) == 5 and len(broker.submissions) == 2


def test_early_close_and_advisory_state():
    at = datetime(2026, 11, 27, 18, 15, tzinfo=UTC)
    base = weekly_status(at, None, None, [], [], None, None)
    assert base["opens"] == at.isoformat() and base["broker"] is None
    assert base["deadline"].startswith("2026-11-30T14:30")
    plan = {
        "id": "p",
        "config_hash": "c",
        "account_key": "a",
        "state": "prepared",
        "decision_session": "2026-11-27",
        "stage_before": "2026-11-30T14:27:00+00:00",
        "input_checks": {"market": "2026-11-27"},
    }

    def status(key):
        return weekly_status(
            at,
            {"hash": "c"},
            {"account_key": key, "checked_at": (at - timedelta(minutes=6)).isoformat()},
            [plan],
            [{"plan_id": "p", "state": "unknown"}],
            None,
            None,
        )

    assert (
        status("a")["exact"] and status("a")["stale"] and status("a")["unresolved"] == 1
    )
    assert (
        not status("b")["exact"]
        and status("b")["inputs"] is None
        and not status("b")["unresolved"]
    )


def test_worker_retries_broker_read_then_stops(staged, monkeypatch):  # noqa: F811
    from aperture.broker import BrokerReadFailure

    store, broker = automatic(staged, monkeypatch)
    monkeypatch.setattr(trading, "Broker", lambda: broker)
    monkeypatch.setattr(broker, "close", lambda: None, raising=False)

    def offline(*args, **kwargs):
        raise BrokerReadFailure("Simulated connection timeout")

    monkeypatch.setattr(broker, "snapshot", offline)
    assert worker.process_one(store)
    assert "retry" in store.preference("paper_auto_status").lower()
    broker.at += timedelta(seconds=60)
    trading.tick(store, broker.at)
    monkeypatch.setattr(
        trading, "prepare", lambda *args: {"completion_message": "test complete"}
    )
    assert worker.process_one(store)
    assert store.jobs()[0]["state"] == "complete"
    broker.at += timedelta(minutes=10)
    trading.tick(store, broker.at)
    assert len(store.jobs()) == 2 and not broker.submissions

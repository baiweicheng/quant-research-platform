"""Cross-account, restart, recovery and market-unit checks using fictional evidence."""

import json
from datetime import date, timedelta
from decimal import Decimal as D
from unittest.mock import Mock

import pytest
from aperture import (
    calendar,
    execution_basis,
    executions,
    live,
    paper,
    staged,
    workspace_reset,
)
from aperture import performance_attribution as attribution
from aperture import trading_history as history
from aperture.api import create_app
from aperture.domain import Bar, ResearchError
from aperture.store import Store, now
from fastapi.testclient import TestClient
from test_performance_monitor import synthetic


@pytest.mark.parametrize("env", ["live", "paper"])
def test_short_day_offline_missing_and_late(tmp_path, monkeypatch, env):
    store = Store(tmp_path / "short.sqlite")
    if env == "live":
        store = store.live()
    key = "fiction-" + env
    fake = Mock(spec=["snapshot", "close"])
    monkeypatch.setattr(history, "Broker", lambda: fake)
    monkeypatch.setattr(live, "broker_for", lambda _: fake)
    close = calendar.close_time(date(2026, 11, 27))
    assert close.hour == 18
    history.capture_close(store, close)
    store.set_preference("paper_snapshot", {"account_key": key})
    store.set_preference("live_connection", {"account_key": key})
    history.capture_close(store, close - timedelta(seconds=1))
    history.capture_close(store, close + timedelta(days=1))
    fake.snapshot.assert_not_called()
    snap = {
        "account_key": key,
        "equity": "100",
        "cash": "29",
        "issues": [],
        "checked_at": close.isoformat(),
        "positions": [
            {
                "symbol": "A",
                "asset_id": "listing",
                "qty": "2",
                "market_value": "70",
                "current_price": "35",
            }
        ],
    }
    fake.snapshot.return_value = dict(snap, account_key="unrelated")
    history.capture_close(store, close)
    assert not history.export(store)["observations"]
    fake.snapshot.return_value = snap
    history.capture_close(store, close)
    history.capture_close(store, close)
    assert fake.snapshot.call_count == fake.close.call_count == 2
    nxt = calendar.close_time(date(2026, 11, 30)) + timedelta(minutes=16)
    fake.snapshot.return_value = dict(snap, checked_at=nxt.isoformat())
    history.capture_close(store, nxt)
    observations = history.export(store)["observations"]
    assert [r["timing"] for r in observations] == ["after_close", "delayed"]
    assert observations[0]["body"]["positions"] == snap["positions"]
    assert observations[0]["body"]["unexplained"] == "1"
    curve = [
        {"session": s, "cash": "0", "receivable": "0"}
        for s in ("2026-11-25", "2026-11-27", "2026-11-30")
    ]
    result = history.with_balances(store, {"account_key": key, "curve": curve})
    assert [p["cash"] for p in result["curve"]] == [None, "29", None]
    assert all(p["receivable"] is None for p in result["curve"])
    assert [p["balance_status"] for p in result["curve"]] == [
        "unavailable",
        "after_close",
        "delayed",
    ]
    fake.snapshot.side_effect = ResearchError("offline")
    attempts = {}
    for i in range(3):
        with pytest.raises(ResearchError):
            history.capture_close(store, nxt + timedelta(days=1, minutes=i), attempts)
    history.capture_close(store, nxt + timedelta(days=1, minutes=4), attempts)
    assert fake.snapshot.call_count == fake.close.call_count == 6


def test_corrections_reset_backup_account_scope(tmp_path):
    store = Store(tmp_path / "events.sqlite")
    for s in (store, store.live()):
        synthetic(s)
        key = "test-" + s.environment
        snap = s.preference("paper_snapshot")
        event = s.preference("paper_equity_archive_" + key)["activities"]["first"]
        history.record_snapshot(s, dict(snap, broker_activities=[event]))
        history.record_activities(s, key, [event])
        history.record_activities(s, key, [dict(event, price="102")], "revision")
        history.record_snapshot(s, dict(snap, account_key="other"))
        with s.connect() as db:
            row = paper.orders(s)[0]
            revised = {
                "broker": dict(row["broker"], filled_avg_price="102"),
                "request": row["request"],
            }
            for _ in range(2):
                db.execute(
                    f"UPDATE {s.environment}_orders SET body=?,updated_at=?",
                    (json.dumps(revised), now()),
                )
        with pytest.raises(RuntimeError), s.connect() as db:
            db.execute(f"UPDATE {s.environment}_orders SET state='canceled'")
            raise RuntimeError("rollback")
    workspace_reset.reset(
        store,
        workspace_reset.preview(store)["fingerprint"],
        workspace_reset.CONFIRMATION,
    )
    backup = Store(tmp_path / "restored.sqlite")
    with store.connect() as db, backup.connect() as target:
        db.backup(target)
    with TestClient(create_app(backup.path)) as client:
        for s in [backup, backup.live()]:
            response = client.get("/api/" + s.environment + "/performance/evidence")
            assert (
                response.status_code == 200
                and response.headers["cache-control"] == "no-store"
            )
            data = response.json()
            assert (
                data["environment"] == s.environment
                and data["account_key"] == "test-" + s.environment
            )
            assert (
                len(data["observations"]) == 1
                and data["observations"][0]["account_key"] == data["account_key"]
            )
            assert len(data["execution_basis"]) == 1
            assert [r["state"] for r in data["order_history"]] == ["filled", "filled"]
            assert [r["body"]["price"] for r in data["activities"]] == (
                ["101", "102"] if s.is_live else ["100", "102"]
            )
            assert data["activities"][-1]["observation_id"] == "revision"
            assert all(
                r["instruction"] == {"plan_id": "fixture", "client_id": "first"}
                for r in data["activities"]
            )
            s.set_preference("paper_snapshot", {"account_key": "other"})
            if s.is_live:
                with pytest.raises(ResearchError):
                    history.export(s)
            else:
                other = history.export(s)
                assert not any(
                    other[k]
                    for k in (
                        "activities",
                        "order_history",
                        "reviews",
                        "execution_basis",
                    )
                )


@pytest.mark.parametrize("cumulative", [False, True])
def test_verified_replacement_not_repeated(cumulative):
    parent = {
        "id": "root",
        "symbol": "A",
        "side": "buy",
        "status": "replaced",
        "replaced_by": "child",
        "filled_qty": "1",
        "filled_avg_price": "90",
    }
    successor = {
        "id": "child",
        "symbol": "A",
        "side": "buy",
        "status": "filled",
        "replaces": "root",
        "filled_qty": "2" if cumulative else "1",
        "filled_avg_price": "100" if cumulative else "110",
    }
    request = {"client_order_id": "intent", "notional": "200"}
    order = {
        "plan_id": "p",
        "client_id": "intent",
        "request": request,
        "state": "replaced",
        "broker": parent,
        "replacements": [successor],
        "symbol": "A",
        "side": "buy",
    }
    a = {
        "order_id": "root",
        "id": "a",
        "side": "buy",
        "symbol": "A",
        "activity_type": "FILL",
        "qty": "1",
        "price": "90",
    }
    b = dict(a, order_id="child", id="b", price="110")
    with pytest.raises(ResearchError, match="individual execution"):
        executions.totals(order)
    with pytest.raises(ResearchError):
        executions.totals(order, [a])
    with pytest.raises(ResearchError):
        executions.totals(order, [a, dict(b, id="a")])
    order["executions"] = [a, b, b]
    assert executions.totals(order) == (D(2), D(200))
    p = {"id": "p", "staged_orders": [request]}
    assert not paper.remaining_instructions(p, [order])
    assert staged.batch_status(p, [order])["filled"] == 1
    request["notional"] = "300"
    assert paper.remaining_instructions(p, [order]) == [request]
    assert staged.batch_status(p, [order])["ended"] == 1


@pytest.mark.parametrize("ratio", [D(2), D(".5")])
def test_split_reference_to_fill_and_gaps(tmp_path, ratio):
    store = Store(tmp_path / "split.sqlite")
    first, second, last = "2026-01-02", "2026-01-05", "2026-01-06"
    dates = [first, second, last]
    price = D(100) / ratio
    bars = {
        "A": {
            d: Bar(
                "A",
                date.fromisoformat(d),
                price,
                price,
                price,
                price,
                1000,
                ratio if d == second else D(1),
            )
            for d in dates
        }
    }
    plan = {
        "id": "p",
        "decision_session": first,
        "execute_session": last,
        "changes": [{"symbol": "A"}],
        "asset_ids": {"A": "verified"},
    }
    events = [{"activity_type": "SPLIT", "symbol": "A", "date": second}]
    basis = execution_basis.capture(store, "key", plan, bars, plan["asset_ids"], events)
    assert D(basis["factors"]["A"]) == ratio and D(basis["opens"]["A"]) == price
    assert not execution_basis.compatible(plan, basis, [dict(events[0], date=last)])
    assert execution_basis.saved(Store(store.path), "key") == {"p": basis}
    rows = [{"session": d, "account_equity": "200"} for d in dates]
    trades = {
        last: [
            {
                "symbol": "A",
                "reference": D(100),
                "reference_session": first,
                "side": "buy",
                "qty": str(ratio),
                "price": str(price),
            }
        ]
    }
    analysis = attribution.replay(rows, first, {}, trades, bars, {}, {})
    assert analysis["execution"] == {
        "total": 1,
        "covered": 1,
        "to_open": 0,
        "from_open": 0,
    }
    del bars["A"][second]
    with pytest.raises(ResearchError, match="Missing split"):
        execution_basis.capture(store, "key", plan, bars, plan["asset_ids"], events)


def test_pending_basis_preserves_executions_and_withholds_compare(
    tmp_path, monkeypatch
):
    from aperture import model_portfolio, performance_monitor

    store = Store(tmp_path / "absent.sqlite")
    for s in (store, store.live()):
        bars = synthetic(s)
        with s.connect() as db:
            db.execute(f"DELETE FROM {s.environment}_execution_basis")
    pending = performance_monitor.compare_accounts(store, "All")
    assert pending["allocation"] is None
    for env in ("live", "paper"):
        summary = pending[env]["execution"]
        assert (
            summary["filled"] == 1
            and summary["traded"] > 0
            and summary["difference"] is None
        )
    source = Mock(return_value=bars)
    monkeypatch.setattr(model_portfolio, "verified_prices", source)
    for s in (store, store.live()):
        for _ in range(2):
            execution_basis.refresh(s, "test-" + s.environment, date(2026, 6, 30))
    assert source.call_count == 2
    verified = performance_monitor.compare_accounts(store, "All")
    assert verified["allocation"]
    assert verified["live"]["execution"]["difference"] == 5
    assert verified["paper"]["execution"]["difference"] == 0


@pytest.mark.parametrize("environment", ["live", "paper"])
def test_reconcile_archived_successor_after_restart(tmp_path, environment):
    store = Store(tmp_path / "older.sqlite")
    if environment == "live":
        store = store.live()
    synthetic(store)
    key = "test-" + environment
    order = paper.orders(store)[0]
    parent = dict(
        order["broker"],
        symbol="ABC",
        side="buy",
        status="replaced",
        client_order_id="first",
        filled_qty="1",
        filled_avg_price="100",
        replaced_by="child",
    )
    child = {
        "id": "child",
        "replaces": "broker",
        "status": "filled",
        "symbol": "ABC",
        "side": "buy",
        "filled_qty": "2",
        "filled_avg_price": "100",
    }
    paper.record_order_observation(store, order, parent, replacements=([child], True))
    archive_key = "paper_equity_archive_" + key
    archive = store.preference(archive_key)
    first = archive["activities"]["first"]
    first.update(qty="1", price="100")
    archive["activities"]["next"] = dict(first, id="next", order_id="child")
    store.set_preference(archive_key, archive)
    reopened = Store(store.path)
    if environment == "live":
        reopened = reopened.live()
    broker = Mock(spec=[])
    for _ in range(2):
        paper.reconcile_orders(reopened, broker, key, [])
        latest = paper.orders(reopened)[0]
        assert latest["state"] == "replaced"
        assert executions.totals(latest) == (D(2), D(200))
    assert len(history.export(reopened)["order_history"]) == 3

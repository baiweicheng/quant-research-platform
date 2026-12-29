"""Weekly trading audit regressions with fictional accounts and offline inputs."""

# ruff: noqa: F811 - shared pytest fixtures
import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
from unittest.mock import Mock

import httpx
import pytest
from aperture import account_performance as account
from aperture import annual_signal_data as annual
from aperture import bundles, calendar, domain, live, membership, readiness, worker
from aperture import paper as t
from aperture import paper_adjustments as adj
from aperture import performance_monitor as monitor
from aperture import staged as st
from aperture import trading_reports as reports
from aperture.store import Store, encode, now
from test_live import authorize, pair, paper, prepared, staged  # noqa: F401
from test_price_volume_strategies import END, save_price_volume_fixture
from test_reference_signals import FictionalProvider
from test_weekly_status import automatic


@pytest.mark.parametrize("missing", [False, True])
@pytest.mark.parametrize("env", ["paper", "live", "live_capacity"])
def test_held_input_guard_and_capacity(paper, monkeypatch, missing, env):
    store, b, old = paper
    capacity = env == "live_capacity"
    if env.startswith("live"):
        store.set_preference("live_connection", {"account_key": b.account_key})
        store = store.live()
    b.at = calendar.available_time(END)
    b.is_open = False
    snap = b.snapshot

    def consistent_marks():
        row = snap()
        px = base.bars["ZZBA"][-1].close
        row["positions"][0].update(
            current_price=str(px), market_value=str(px * b.held["ZZBA"])
        )
        row.update(
            equity=str(b.cash + px * b.held["ZZBA"]),
            buying_power="0" if capacity else str(b.cash),
        )
        return row

    monkeypatch.setattr(b, "snapshot", consistent_marks)
    b.held = {"ZZBA": D(200 if capacity else 1)}
    base = store.dataset(save_price_volume_fixture(store)["id"])
    members = [
        {"symbol": s, "sector": v, "cik": str(9700000 + i).zfill(10)}
        for i, (s, v) in enumerate(sorted(base.sectors.items()))
    ]
    cik = next(m["cik"] for m in members if m["symbol"] == "ZZBA")
    current = {
        "id": "today",
        "kind": "current",
        "members": members,
        "additional_symbols": [],
        "coverage_start": str(END),
        "captured_at": b.at.isoformat(),
    }
    monkeypatch.setattr(membership, "fresh", lambda *a, **kw: current)
    monkeypatch.setattr(membership, "weekly_current", lambda *a, **kw: current)
    monkeypatch.setattr(annual, "Provider", lambda _: FictionalProvider())
    capture = annual.capture_annual

    def filings(*a, **kw):
        result = capture(*a, **kw)
        if missing:
            result.pop(next(i for i in result if int(i) == int(cik)))
        return result

    monkeypatch.setattr(annual, "capture_annual", filings)
    cfg = t.save_configuration(
        store,
        {
            **old["policy"],
            "strategy_id": domain.FASTER_ROTATION,
            "mode": "manual",
            "execution": "broker_market",
            "funding_policy": "live_staging" if store.is_live else "paper_margin",
            "universe": "sp500",
            "symbols": [],
            "max_drift": old["max_drift"],
            "data_start": "2023-01-03",
        },
    )
    saved = store.save_dataset(
        replace(
            base,
            id="today",
            digest="today",
            metadata={
                "membership": current,
                "provider": "alpaca",
                "identity_resolution": {
                    s: {"listing_id": "asset-" + s} for s in base.bars
                },
            },
        ),
        b"fictional",
        [],
    )
    monkeypatch.setattr(bundles, "download", lambda *a, **kw: saved)
    if missing:
        with pytest.raises(domain.ResearchError, match="ZZBA"):
            prepared((store, b, cfg))
        assert not t.plans(store) and not b.submissions
        missing = False
    p = prepared((store, b, cfg))
    if capacity:
        assert p["state"] == "blocked" and len(p["deferred_buys"]) == 19
        t.approve_strategy(
            store,
            {
                "config_hash": cfg["hash"],
                "confirmation": f"APPROVE LIVE {cfg['strategy_id']} {cfg['strategy_version']}",
                "rationale": "Fictional test account",
                "acknowledge_limits": True,
            },
        )
        with pytest.raises(domain.ResearchError, match="recovery review"):
            t.prepare(
                store,
                {
                    "payload": {
                        "config_hash": cfg["hash"],
                        "recover_from": p["id"],
                        "reference_session": str(END),
                    }
                },
                lambda *_: None,
                b,
            )
        assert not b.submissions
        return
    z = next(r for r in p["changes"] if r["symbol"] == "ZZBA")
    assert (
        p["state"] == "prepared"
        and not b.submissions
        and D(z["target_weight"]) == D(".06")
    )
    st.validate_orders(p, cfg, b.snapshot())
    if store.is_live:
        live.validate_batch(store, p, b.snapshot())


@pytest.mark.parametrize("restored", [False, True])
def test_blocked_live_requires_full_preparation(pair, monkeypatch, restored):
    store, client, _clock, b = pair
    s = store.live()
    cfg = t.configuration(s)
    monkeypatch.setitem(t.strategy(cfg["strategy_id"]), "frequency", "weekly")
    b.held = {"AAPL": D(290)}
    b.cash = D(1000)
    b.buying_power = D(0)
    p = prepared((s, b, cfg))
    assert p["state"] == "blocked" and p["deferred_buys"][0]["symbol"] == "MSFT"
    authorize(client, cfg)
    if restored:
        b.buying_power = D(30000)
    for _ in range(2):
        response = client.post(
            f"/api/live/plans/{p['id']}/recover", json={"acknowledge": True}
        )
        assert response.status_code == 422
    q = prepared((s, b, cfg))
    assert q["state"] == ("prepared" if restored else "blocked")
    if restored:
        assert [r["side"] for r in q["staged_orders"]] == ["sell", "buy"]
    assert not b.submissions


def test_recovery_deadline():
    at = datetime(2026, 11, 2, 22, tzinfo=UTC)
    p = {
        "id": "new",
        "account_key": "a",
        "config_hash": "c",
        "decision_session": "2026-10-30",
        "execute_session": "2026-11-03",
        "reference_session": "2026-11-02",
        "recovery_of": "original",
        "state": "prepared",
        "stage_before": "2026-11-03T14:28:48+00:00",
    }

    def result(**changes):
        return readiness.weekly_status(
            at,
            {"hash": "c"},
            {"account_key": "a", "checked_at": at.isoformat()},
            [dict(p, **changes)],
            [],
            None,
            None,
        )

    assert (
        result()["deadline"] == p["stage_before"] and "recovery" in result()["action"]
    )
    assert (
        not result(state="expired")["exact"]
        and not result(account_key="another")["exact"]
    )
    at = datetime(2026, 11, 3, 14, 29, tzinfo=UTC)
    assert "cutoff passed" in result()["action"]
    at += timedelta(minutes=2)
    assert not result()["exact"]


def test_successor_baseline(tmp_path):
    s = Store(tmp_path / "orders.sqlite")
    orig = {
        "id": "o",
        "symbol": "A",
        "side": "buy",
        "status": "replaced",
        "replaced_by": "c",
        "filled_qty": "0",
    }
    child = {
        "id": "c",
        "symbol": "A",
        "side": "buy",
        "status": "filled",
        "replaces": "o",
        "filled_qty": "2",
        "filled_avg_price": "100",
    }
    chain, terminal = t.replacement_outcome(None, orig, [child])
    broker, replacements, _, resolved = t.replacement_observation(
        {}, orig, chain, terminal, []
    )
    assert resolved and replacements == [child]
    a = {
        "plan_id": "p",
        "symbol": "A",
        "side": "buy",
        "state": "replaced",
        "broker": broker,
        "replacements": replacements,
    }
    b = {
        "plan_id": "p",
        "symbol": "B",
        "side": "buy",
        "state": "filled",
        "broker": {"id": "b", "filled_qty": "1", "filled_avg_price": "50"},
    }
    p = {"id": "p", "account": {"cash": "1000", "positions": []}}
    snap = {
        "account_key": "fake",
        "cash": "750",
        "positions": [{"symbol": "A", "qty": "2"}, {"symbol": "B", "qty": "1"}],
    }
    cash, pos = adj.differences(s, p, [a, b], snap)
    assert cash == 0 and not pos and adj.last_filled_batch([p], [a]) is p


def test_terminal_receipt_refresh(tmp_path):
    s = Store(tmp_path / "repair.sqlite")
    parent = {"account_key": "fake", "account": {"cash": "1000", "positions": []}}
    receipt = {
        "id": "o",
        "symbol": "A",
        "side": "buy",
        "status": "filled",
        "filled_qty": "2",
        "filled_avg_price": None,
    }
    with s.connect() as db:
        db.execute(
            "insert into paper_plans values (?,?,?,?,?,?)",
            ("p", now(), now(), "blocked", "", encode(parent)),
        )
        db.execute(
            "insert into paper_orders values (?,?,?,?,?,?,?)",
            (
                "cl",
                "p",
                "A",
                "buy",
                "filled",
                json.dumps({"request": {}, "broker": receipt}),
                now(),
            ),
        )
    b = Mock()
    b.order_by_id.return_value = dict(receipt, filled_avg_price="100")
    t.reconcile_orders(s, b, "fake", [])
    b.order_by_id.assert_called_once_with("o")
    assert t.orders(s)[0]["broker"]["filled_avg_price"] == "100"
    t.reconcile_orders(Store(s.path), b, "fake", [])
    b.order_by_id.assert_called_once_with("o")


@pytest.mark.parametrize("fault", [429, 503, "timeout", "SEC"])
def test_automatic_transient_source_retry(staged, monkeypatch, fault):
    s, b = automatic(staged, monkeypatch)

    def fail(*args):
        if fault == "SEC":
            api = Mock(spec=["get"])
            api.get.side_effect = domain.TemporaryReadFailure("try later")
            annual.capture_annual(
                s, ["9700000"], END, lambda _: END, lambda *_: None, provider=api
            )
        else:

            def handler(req):
                if fault == "timeout":
                    raise httpx.ReadTimeout("timeout", request=req)
                return httpx.Response(fault)

            with httpx.Client(transport=httpx.MockTransport(handler)) as client:
                membership.refresh(s, "current", client)

    monkeypatch.setattr(worker, "execute", fail)
    assert worker.process_one(s)
    b.at += timedelta(minutes=8)
    t.tick(s, b.at, b)
    assert len(s.jobs()) == 2 and not b.submissions
    with pytest.raises(domain.ResearchError) as err:
        fail()
    assert isinstance(err.value, domain.TemporaryReadFailure)


def test_mid_batch_sector_limit(staged):
    _, _, cfg = staged
    cfg = dict(cfg, symbols=list("ABCDEZ"), funding_policy="paper_margin")
    held = [{"symbol": x, "qty": "4.995", "market_value": "499.50"} for x in "ABCD"]
    held.append({"symbol": "Z", "qty": "1", "market_value": "100"})
    snap = {
        "equity": "10000",
        "positions": held,
        "cash": "7902",
        "buying_power": "7902",
    }
    targets = [{"symbol": x, "sector": "Tech", "weight": ".05"} for x in "ABCDE"]
    changes = [
        {
            "symbol": "Z",
            "sector": "Other",
            "side": "sell",
            "quantity": "1",
            "max_notional": "100",
            "target_weight": "0",
            "reference_price": "100",
        },
        {
            "symbol": "E",
            "sector": "Tech",
            "side": "buy",
            "quantity": "4.995",
            "max_notional": "499.50",
            "target_weight": ".05",
            "reference_price": "100",
        },
    ]
    orders, deferred = st.instructions("p", cfg, snap, changes, targets)
    p = {
        "id": "p",
        "config": cfg,
        "account": snap,
        "changes": changes,
        "staged_orders": orders,
        "targets": targets,
        "asset_ids": {x: x for x in "ABCDEZ"},
    }
    assert not deferred and orders[0]["side"] == "sell"
    st.validate_orders(p, cfg, snap)
    fresh = dict(
        snap,
        equity="10050",
        positions=[dict(held[0], market_value="549.50"), *held[1:]],
    )
    with pytest.raises(domain.ResearchError, match="sector limit"):
        st.validate_orders(p, cfg, fresh)
    with pytest.raises(domain.ResearchError, match="sector limit"):
        st.validate_orders(p, cfg, fresh, {orders[0]["client_order_id"]})

    # A partially filled buy is in current holdings. Reserve only the rest.
    snap = dict(snap, positions=held[1:4])
    changes = [dict(changes[1], symbol="A"), changes[1]]
    orders, deferred = st.instructions("p", cfg, snap, changes, targets)
    assert not deferred
    p.update(account=snap, changes=changes, staged_orders=orders)
    sent = orders[0]["client_order_id"]
    receipt = {
        "client_id": sent,
        "broker": {
            "status": "partially_filled",
            "filled_qty": "2",
            "filled_avg_price": "100",
        },
    }
    fills = [*snap["positions"], {"symbol": "A", "qty": "2", "market_value": "200"}]
    st.validate_orders(p, cfg, dict(snap, positions=fills), {sent}, [receipt])
    fills[-1]["market_value"] = "210"
    with pytest.raises(domain.ResearchError, match="sector limit"):
        st.validate_orders(p, cfg, dict(snap, positions=fills), {sent}, [receipt])


def test_sub_dollar_buy_is_entirely_deferred(staged):
    _, _, cfg = staged
    cfg = dict(cfg, environment="live", funding_policy="live_staging")
    snap = {"equity": "10000", "cash": "10000", "buying_power": "1.90", "positions": []}
    changes = [
        {
            "symbol": "A",
            "side": "buy",
            "sector": "Tech",
            "target_weight": ".05",
            "max_notional": "1.50",
        }
    ]
    orders, deferred = st.instructions("p", cfg, snap, changes, [])
    assert not orders and D(deferred[0]["amount"]) == D("1.50")


def test_split_cost_and_draft_exclusion():
    req = {"client_order_id": "a", "symbol": "A", "side": "buy", "notional": "100"}
    other = dict(req, symbol="B", client_order_id="b")
    p = {
        "id": "p",
        "decision_session": "2026-01-02",
        "execute_session": "2026-01-05",
        "state": "blocked",
        "account": {"cash": "200", "equity": "200", "positions": []},
        "cash_weight": "0",
        "targets": [{"symbol": x, "weight": ".5"} for x in "AB"],
        "changes": [
            {"symbol": x, "side": "buy", "reference_price": "100"} for x in "AB"
        ],
        "staged_orders": [req, other],
    }
    order = {
        "plan_id": "p",
        "client_id": "a",
        "symbol": "A",
        "side": "buy",
        "state": "filled",
        "broker": {"filled_qty": "2", "filled_avg_price": "50"},
    }
    reject = dict(order, client_id="b", symbol="B", state="rejected", broker={})
    pending = reports.execution_report(dict(p, execution_basis=None), [order, reject])
    assert pending["basis_pending"] and "net" not in pending
    report = reports.execution_report(
        dict(p, execution_basis={"factors": {"A": "2", "B": "1"}}), [order, reject]
    )
    weight = next(
        r["weight"] for r in report["allocation"]["holdings"] if r["symbol"] == "A"
    )
    assert D(report["net"]) == 0 and D(weight) == D(".5")
    order["broker"].update(filled_qty="1", filled_avg_price="100")
    executed = dict(p, execution_report=reports.execution_report(p, [order, reject]))
    draft = dict(
        p,
        id="q",
        state="prepared",
        recovery_of="p",
        execute_session="2026-01-06",
        staged_orders=[other],
    )
    assert "execution_report" not in reports.review_reports(draft, [])
    rows = [{"session": d} for d in ["2026-01-02", "2026-01-06"]]
    for plans, expected in [
        ([executed], (100, 1, 1, "Partial")),
        ([executed, draft], (100, 1, 1, "Partial")),
    ]:
        e = monitor.execution(plans, rows)
        result = (e["traded"], e["filled"], e["missed"], e["weeks"][0]["status"])
        assert result == expected


def test_unknown_account_components():
    stamps = [int(datetime(2026, 1, d, 21, tzinfo=UTC).timestamp()) for d in [5, 6, 7]]
    report = account.build(
        {"timestamp": stamps, "equity": [200] * 3}, [], latest=date(2026, 1, 7)
    )
    assert len(report["curve"]) == 3 and all(
        r["cash"] is None and r["receivable"] is None for r in report["curve"]
    )


def test_weekly_archive(monkeypatch):
    from aperture.membership_sources import VERSION

    store = Mock()
    store.membership.return_value = {
        "id": "verified",
        "kind": "historical",
        "history_version": VERSION,
        "verified_through": "2026-10-29",
        "coverage_end": "2026-10-29",
        "rosters": [{"effective": "2026-10-29", "symbols": ["A"]}],
    }
    monkeypatch.setattr(calendar, "latest_complete", lambda *_: date(2026, 10, 30))
    seen = []

    def send(client, request, **kwargs):
        seen.append(str(request.url))
        return httpx.Response(503, request=request)

    monkeypatch.setattr(httpx.Client, "send", send)
    with pytest.raises(domain.ResearchError, match="503"):
        membership.weekly_current(store, date(2026, 10, 30), None)
    assert seen == [membership.CURRENT_URL]

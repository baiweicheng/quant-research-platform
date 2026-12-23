"""Order safety regressions. Fixtures use isolated stores and in-memory brokers."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D

import pytest
from aperture import calendar, worker
from aperture import paper as trading
from aperture import staged as staging
from aperture.broker import funding_activity
from aperture.domain import ResearchError
from aperture.store import Store
from test_live import authorize, pair, paper, prepared, staged, submit  # noqa: F401


@pytest.fixture
def mixed(pair):  # noqa: F811
    store, client, clock, broker = pair
    live = store.live()
    broker.held = {"AAPL": D(290)}
    broker.cash = D(1000)
    broker.buying_power = D(30000)
    cfg = trading.configuration(live)
    p = prepared((live, broker, cfg))
    assert [o["side"] for o in p["staged_orders"]] == ["sell", "buy"]
    authorize(client, cfg)
    return (
        live,
        client,
        clock,
        broker,
        p,
        calendar.open_time(date.fromisoformat(p["execute_session"])),
    )


def test_replacement_chain_stays_unresolved_until_terminal(mixed):
    live, client, sim, broker, p, _ = mixed
    assert submit(client, p["id"]).is_success
    sell, buy = broker.book.values()
    sell.update(
        status="replaced", replaced_by="child", filled_qty="1", filled_avg_price="100"
    )
    child = dict(
        sell,
        id="child",
        client_order_id="other",
        status="accepted",
        replaces=sell["id"],
        replaced_by=None,
    )
    broker.book["other"] = child
    original = broker.cancellation_view
    broker.cancellation_view = lambda: (
        broker.account_key,
        [o for o in original()[1] if o["status"] != "replaced"],
    )
    trading.cancel_pending(live, broker, expected_account=broker.account_key)
    status = live.preference("paper_cancellation")
    assert status["status"] == "attention" and "child" in status["message"]
    assert child["status"] == "accepted" and buy["status"] == "canceled"
    assert not sim.cancellations and not Store(live.path).preference(
        "paper_cancellation"
    )
    child.update(status="replaced", replaced_by="grandchild")
    broker.book["third"] = dict(
        child,
        id="grandchild",
        client_order_id="third",
        replaces="child",
        replaced_by=None,
        status="pending_cancel",
    )
    trading.reconcile(live, broker)
    assert live.preference("paper_cancellation")["status"] == "attention"
    broker.book["third"].update(status="canceled")
    trading.reconcile(live, broker)
    assert live.preference("paper_cancellation")["status"] == "confirmed"
    row = next(o for o in trading.orders(live) if o["side"] == "sell")
    assert row["broker"]["filled_qty"] == "1" and len(row["replacements"]) == 2
    assert len(broker.cancellations) == 1


@pytest.mark.parametrize("count", [0, 1, 2])
def test_restart_after_intent_boundaries(mixed, count):
    live, _client, clock, broker, p, opening = mixed
    scheduled = trading.schedule(live, p["id"])
    for _ in range(count):
        staging.execute(live, scheduled, broker, broker.at)
    clock.at = broker.at = opening + timedelta(hours=7)
    broker.fill_all(D(100))
    reopened = Store(live.path).live()
    assert worker.reconcile_on_startup(reopened, broker)
    saved = trading.public_state(reopened)["plans"][0]
    assert [o["state"] for o in trading.orders(reopened)] == ["filled"] * count
    assert len(broker.submissions) == count
    assert saved["state"] == ("blocked" if count < 2 else "complete")
    assert saved["batch_status"]["unsent"] == 2 - count
    assert (
        len(trading.remaining_instructions(saved, trading.orders(reopened)))
        == 2 - count
    )
    assert not trading.pending_plans(reopened, [saved], broker.at)
    assert not trading.orders(Store(live.path))


@pytest.mark.parametrize("late_clock", ["both", "broker"])
def test_last_minute_batch_sends_nothing(mixed, late_clock):
    live, client, clock, broker, p, opening = mixed
    broker.at = opening - timedelta(seconds=11)
    if late_clock == "both":
        clock.at = broker.at
    assert submit(client, p["id"]).status_code == 422
    assert not broker.submissions and not clock.submissions
    assert trading.plan(live, p["id"])["state"] == "expired"
    assert datetime.fromisoformat(p["stage_before"]) == opening - staging.lead_time(2)
    assert staging.lead_time(40) > timedelta(seconds=95)


def test_delay_mid_batch_reports_partial_and_never_retries(mixed):
    _live, client, clock, broker, p, opening = mixed
    send = broker.submit

    def delay(*args, **kwargs):
        receipt = send(*args, **kwargs)
        clock.at = broker.at = opening - timedelta(seconds=9)
        return receipt

    broker.submit = delay
    assert submit(client, p["id"]).status_code == 422
    assert submit(client, p["id"]).status_code == 422
    assert [o["side"] for o in broker.submissions] == ["sell"]
    status = client.get("/api/live").json()["plans"][0]["batch_status"]
    assert status["accepted"] == status["unsent"] == 1 and not status["unresolved"]


def test_read_only_refresh_is_environment_scoped(mixed):
    _live, client, sim, broker, p, opening = mixed
    assert submit(client, p["id"]).is_success
    prior = client.get("/api/paper").json()["snapshot"]
    broker.at = opening + timedelta(minutes=1)
    broker.fill_all(D(100))
    assert client.post("/api/live/reconcile").is_success
    view = client.get("/api/live").json()
    assert view["plans"][0]["state"] == "complete"
    assert not view["snapshot"]["open_orders"]
    assert client.post("/api/paper/reconcile").status_code in (404, 405)
    assert prior == client.get("/api/paper").json()["snapshot"]
    assert not sim.submissions and len(broker.submissions) == 2


def test_ticker_reuse_or_reassigned_position_blocks_staging(mixed):
    _live, client, _, broker, p, _ = mixed
    assert p["asset_ids"]["AAPL"] == "asset-AAPL"
    broker.asset = lambda symbol: {"id": "another-listing", "symbol": symbol}
    assert submit(client, p["id"]).status_code == 422
    assert not broker.submissions


def test_position_identity_checked_on_reconciliation(mixed):
    live, client, _, broker, p, _ = mixed
    assert submit(client, p["id"]).is_success
    snapshot = broker.snapshot

    def changed():
        snap = snapshot()
        snap["positions"][0]["asset_id"] = "different"
        return snap

    broker.snapshot = changed
    assert any(
        "identity" in issue for issue in trading.reconcile(live, broker)["issues"]
    )


@pytest.mark.parametrize(
    "kind,amount", [("CSD", "200"), ("CSW", "-200"), ("JNLC", "200"), ("JNLC", "-200")]
)
def test_external_flow_requires_confirmation_and_cannot_be_replayed(
    mixed, kind, amount
):
    live, client, _, broker, p, opening = mixed
    assert submit(client, p["id"]).is_success
    broker.at = opening + timedelta(minutes=5)
    broker.fill_all(D(100))
    broker.cash += D(amount)
    rows = [
        {
            "id": "early",
            "activity_type": "CSD",
            "date": "2026-10-30",
            "net_amount": "200",
        }
    ]
    snapshot = broker.snapshot
    broker.snapshot = lambda: {**snapshot(), "broker_activities": rows}
    staging.fill_check(live, broker, performance=False)
    assert "adjustment_review" not in trading.public_state(live)["fill_check"]
    movement = {
        "id": "flow",
        "activity_type": kind,
        "date": "2026-11-02",
        "net_amount": amount,
    }
    rows.extend([movement, movement])
    staging.fill_check(live, broker, performance=False)
    review = trading.public_state(live)["fill_check"]["adjustment_review"]
    assert D(review["cash"]) == D(amount) and len(review["activities"]) == 1
    body = {"acknowledge": True, "reference": review["reference"]}
    assert client.post("/api/live/adjustments/confirm", json=body).is_success
    assert client.post("/api/live/adjustments/confirm", json=body).status_code == 422
    assert trading.plan(live, p["id"])["state"] == "complete"
    assert not Store(live.path).preference("paper_adjustments_" + broker.account_key)


def test_friday_reserve_survives_weekend_and_monday_holiday():
    row = {
        "id": "deposit",
        "activity_type": "CSD",
        "date": "2026-09-04",
        "net_amount": "200",
    }
    opening = calendar.open_time(date(2026, 9, 8))
    for stamp in [datetime(2026, 9, 5, 16, tzinfo=UTC), opening - timedelta(seconds=1)]:
        assert funding_activity([row, row], stamp) == (D(200), [row])
    assert funding_activity([row], opening)[0] == 0
    with pytest.raises(ResearchError):
        funding_activity([row, dict(row, net_amount="500")], opening)
    with pytest.raises(ResearchError):
        funding_activity([dict(row, activity_type="CSW")], opening)


@pytest.mark.parametrize(
    "interruption", ["before_approval", "before_first_intent", "after_first_fill"]
)
def test_same_week_recovery_requires_fresh_approval(pair, monkeypatch, interruption):  # noqa: F811
    store, client, clock, broker = pair
    scoped = store.live()
    cfg = trading.configuration(scoped)
    monkeypatch.setitem(trading.strategy(cfg["strategy_id"]), "frequency", "weekly")
    p = prepared((scoped, broker, cfg))
    authorize(client, cfg)
    if interruption != "before_approval":
        scheduled = trading.schedule(scoped, p["id"])
        if interruption == "after_first_fill":
            staging.execute(scoped, scheduled, broker, broker.at)
    broker.at = clock.at = datetime(2026, 11, 2, 22, tzinfo=UTC)
    broker.fill_all(D(100))
    assert worker.reconcile_on_startup(scoped, broker)
    recovery = client.get("/api/live").json()["weekly_recovery"]
    assert recovery == {"plan_id": p["id"], "execute_session": "2026-11-03"}
    market = next(row for row in store.datasets() if row["id"] == "prices")
    monkeypatch.setattr("aperture.bundles.download", lambda *_: market)
    assert (
        client.post(
            f"/api/live/plans/{p['id']}/recover", json={"acknowledge": True}
        ).status_code
        == 202
    )
    assert worker.process_one(store)
    new = trading.plans(scoped)[0]
    assert new["state"] == "prepared" and new["id"] != p["id"]
    sent = {order["symbol"] for order in broker.submissions}
    assert {o["symbol"] for o in new["staged_orders"]} == {"AAPL", "MSFT"} - sent
    assert (
        client.post(
            f"/api/live/plans/{new['id']}/approve", json={"acknowledge": True}
        ).status_code
        == 422
    )
    assert (
        len(sent) == len(broker.submissions) == int(interruption == "after_first_fill")
    )
    assert not trading.orders(store)


def test_live_rejects_reassigned_buy_before_first_sale(mixed):
    _, client, _, broker, p, _ = mixed
    get = broker.asset
    broker.asset = lambda symbol: (
        get(symbol) if symbol == "AAPL" else {**get(symbol), "id": "different"}
    )
    assert submit(client, p["id"]).status_code == 422
    assert not broker.submissions


def test_unknown_chain_cannot_confirm_or_cancel_another_order(mixed):
    live, client, _, broker, p, _ = mixed
    assert submit(client, p["id"]).is_success
    old, _ = broker.book.values()
    old.update(status="replaced", replaced_by="unowned")
    other = dict(
        old,
        id="unowned",
        client_order_id="external",
        replaces="unrelated",
        replaced_by=None,
        status="accepted",
    )
    broker.book["external"] = other
    trading.cancel_pending(live, broker, expected_account=broker.account_key)
    assert live.preference("paper_cancellation")["status"] == "attention"
    assert other["status"] == "accepted"


@pytest.mark.parametrize("environment", ["paper", "live"])
def test_legacy_replacement_reopens_stale_confirmation(mixed, environment):
    import json

    live, client, sim, broker, p, _ = mixed
    assert submit(client, p["id"]).is_success
    sell, buy = broker.book.values()
    sell.update(status="replaced", replaced_by="child")
    child = dict(
        sell,
        id="child",
        client_order_id="external",
        status="accepted",
        replaces=sell["id"],
        replaced_by=None,
    )
    broker.book["external"] = child
    order = next(o for o in trading.orders(live) if o["side"] == "sell")
    # Simulate the pre-chain database layout in exactly one environment.
    with live.connect() as db:
        if environment == "paper":
            db.execute("INSERT INTO paper_plans SELECT * FROM live_plans")
            db.execute("INSERT INTO paper_orders SELECT * FROM live_orders")
            db.execute("DELETE FROM live_orders")
            db.execute("DELETE FROM live_plans")
        db.execute(
            f"UPDATE {environment}_orders SET state='replaced',body=? WHERE client_id=?",
            (
                json.dumps({"request": order["request"], "broker": sell}),
                order["client_id"],
            ),
        )
    scoped = live if environment == "live" else Store(live.path)
    scoped.set_preference(
        "paper_cancellation",
        {
            "account_key": broker.account_key,
            "status": "confirmed",
            "client_ids": [],
            "message": "confirmed",
        },
    )

    def reopen():
        root = Store(live.path)
        return root.live() if environment == "live" else root

    scoped = reopen()
    assert scoped.preference("paper_cancellation")["status"] == "attention"
    assert worker.reconcile_on_startup(scoped, broker)
    assert "child" in str(scoped.preference("paper_fill_check")["issues"])
    trading.cancel_pending(scoped, broker, expected_account=broker.account_key)
    assert scoped.preference("paper_cancellation")["status"] == "attention"
    assert child["status"] == "accepted" and buy["status"] == "canceled"
    assert len(broker.cancellations) == 1 and not sim.cancellations
    del broker.book["external"]
    trading.reconcile(scoped, broker)
    assert scoped.preference("paper_cancellation")["status"] == "attention"
    del broker.book[sell["client_order_id"]]
    trading.reconcile(scoped, broker)
    assert trading.orders(scoped, outstanding=True)[0]["state"] == "replacement_pending"
    broker.book[sell["client_order_id"]] = sell
    broker.book["external"] = child
    child.update(status="filled", filled_qty="1", filled_avg_price="100")
    trading.reconcile(scoped, broker)
    assert reopen().preference("paper_cancellation")["status"] == "confirmed"
    assert not trading.orders(reopen(), outstanding=True)
    opposite = Store(live.path) if environment == "live" else Store(live.path).live()
    assert not trading.orders(opposite) and not opposite.preference(
        "paper_cancellation"
    )


@pytest.mark.parametrize(
    "code,state", [(422, "rejected"), (409, "unknown"), (500, "unknown")]
)
def test_adapter_error_survives_staging(mixed, code, state):
    from types import SimpleNamespace

    import httpx
    from aperture.broker import Broker

    live, client, _, broker, p, _ = mixed
    calls = []

    def respond(request):
        calls.append(request.method)
        return httpx.Response(code)

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        adapter = SimpleNamespace(
            cfg=SimpleNamespace(headers=dict),
            pace=SimpleNamespace(acquire=lambda: None),
            client=http,
            endpoint="https://fictional.invalid",
        )
        broker.submit = lambda request, **kwargs: Broker.submit(
            adapter, request, **kwargs
        )
        result = submit(client, p["id"])
        assert result.status_code == 422
        assert not submit(client, p["id"]).is_success
    assert calls == ["POST"]
    assert not trading.orders(Store(live.path))
    (row,) = trading.orders(live)
    assert row["state"] == state
    if state == "rejected":
        assert "HTTP 422" in row["broker"]["reason"] and "HTTP 422" in result.text
    else:
        assert row["broker"] is None


@pytest.mark.parametrize("environment", ["paper", "live"])
@pytest.mark.parametrize(
    "evidence", ["prior", "backlink", "both", "after_confirmation"]
)
def test_missing_middle_link_cannot_shorten_replacement_chain(
    mixed, environment, evidence
):
    live, client, sim, broker, p, _ = mixed
    assert submit(client, p["id"]).is_success
    sell, buy = broker.book.values()
    if environment == "paper":
        with live.connect() as db:
            db.execute("INSERT INTO paper_plans SELECT * FROM live_plans")
            db.execute("INSERT INTO paper_orders SELECT * FROM live_orders")
            db.execute("DELETE FROM live_orders")
            db.execute("DELETE FROM live_plans")

    def reopen():
        root = Store(live.path)
        return root.live() if environment == "live" else root

    sell.update(status="replaced", replaced_by="child")
    child = dict(
        sell,
        id="child",
        client_order_id="second",
        replaces=sell["id"],
        replaced_by="grandchild",
    )
    successor = dict(
        child,
        id="grandchild",
        client_order_id="third",
        replaces="child",
        replaced_by=None,
        status="accepted",
    )
    broker.book["second"] = child
    broker.book["third"] = successor
    if evidence in ("backlink", "after_confirmation"):
        child.update(status="canceled", replaced_by=None)
    if evidence == "after_confirmation":
        del broker.book["third"]
    scoped = reopen()
    trading.cancel_pending(scoped, broker, expected_account=broker.account_key)
    if evidence == "after_confirmation":
        assert scoped.preference("paper_cancellation")["status"] == "confirmed"
        broker.book["third"] = successor
    if evidence == "prior":
        del broker.book["third"]
    child.update(status="canceled", replaced_by=None)
    trading.reconcile(scoped, broker)
    assert scoped.preference("paper_cancellation")["status"] == "attention"
    broker.book.pop("third", None)
    scoped = reopen()
    trading.reconcile(scoped, broker)
    assert reopen().preference("paper_cancellation")["status"] == "attention"
    (row,) = trading.orders(scoped, outstanding=True)
    assert row["state"] == "replacement_pending"
    if evidence in ("both", "prior"):
        assert [r["id"] for r in row["replacements"]] == ["child", "grandchild"]
    # A different terminal branch cannot replace the known successor.
    broker.book["fourth"] = dict(
        successor, id="alternate", client_order_id="fourth", status="filled"
    )
    child.update(status="replaced", replaced_by="alternate")
    trading.reconcile(scoped, broker)
    assert scoped.preference("paper_cancellation")["status"] == "attention"
    child.update(replaced_by="grandchild")
    broker.book["third"] = successor
    trading.cancel_pending(scoped, broker, expected_account=broker.account_key)
    assert successor["status"] == "accepted" and broker.cancellations == [buy["id"]]
    successor.update(status="canceled")
    trading.reconcile(scoped, broker)
    assert reopen().preference("paper_cancellation")["status"] == "confirmed"
    assert not trading.orders(reopen(), outstanding=True) and not sim.cancellations
    other = Store(live.path) if environment == "live" else Store(live.path).live()
    assert not trading.orders(other) and not other.preference("paper_cancellation")


@pytest.mark.parametrize("sent", [0, 1])
def test_resume_during_clock_read_cannot_revive_stopped_batch(mixed, sent):
    live, client, _, broker, plan, _ = mixed
    clock = broker.clock

    def delayed_clock():
        if len(broker.submissions) == sent:
            assert client.post("/api/live/actions/stop").is_success
            assert client.post("/api/live/actions/resume").is_success
        return clock()

    broker.clock = delayed_clock
    assert submit(client, plan["id"]).status_code == 422
    assert len(broker.submissions) == sent
    assert trading.plan(live, plan["id"])["state"] == "stopped"
    assert not trading.configuration(live)["paused"]
    assert any(o["state"] == "not_sent" for o in trading.orders(live))


@pytest.mark.parametrize(
    "status", ["pending_cancel", "pending_replace", "suspended", "unrecognized"]
)
def test_unconfirmed_sale_never_funds_next_buy(mixed, status):
    live, client, _, broker, plan, _ = mixed
    snapshot = broker.staging_snapshot

    def pending():
        next(iter(broker.book.values()))["status"] = status
        return snapshot()

    broker.staging_snapshot = pending
    assert D(plan["staged_orders"][1]["notional"]) > broker.cash
    assert submit(client, plan["id"]).status_code == 422
    assert [o["side"] for o in broker.submissions] == ["sell"]
    assert trading.plan(live, plan["id"])["state"] == "blocked"


@pytest.mark.parametrize(
    "outcome", ["accepted", "id_only", "canceled", "missing", "wrong_id", "wrong_asset"]
)
def test_unlisted_accepted_orders_require_verified_cancellation(mixed, outcome):
    live, client, _, broker, plan, _ = mixed
    assert submit(client, plan["id"]).is_success
    trading.stop(live)
    views = iter([[], [], list(broker.book.values())])
    broker.cancellation_view = lambda: (broker.account_key, next(views))
    find = broker.find_order
    first, second = broker.book.values()
    if outcome == "canceled":
        first["status"] = "canceled"

    def lookup(key):
        receipt = find(key)
        if receipt["id"] == first["id"]:
            if outcome in {"missing", "id_only"}:
                return None
            if outcome == "wrong_id":
                receipt["id"] = "other"
            if outcome == "wrong_asset":
                receipt["asset_id"] = "reassigned"
        return receipt

    broker.find_order = lookup
    if outcome == "missing":
        broker.order_by_id = lambda _: None
    if outcome in {"accepted", "id_only", "canceled"}:
        trading.cancel_pending(live, broker, expected_account=broker.account_key)
        assert live.preference("paper_cancellation")["status"] == "confirmed"
        assert not trading.orders(live, outstanding=True)
        assert broker.cancellations == (
            [first["id"]] if outcome != "canceled" else []
        ) + [second["id"]]
    else:
        with pytest.raises(ResearchError):
            trading.cancel_pending(live, broker, expected_account=broker.account_key)
        assert broker.cancellations == [second["id"]]
        assert live.preference("paper_cancellation")["status"] == "attention"


@pytest.mark.parametrize("problem", ["cash", "shares", "partial", "missing_price"])
def test_unreconciled_fills_block_new_reviews_after_stop_and_restart(
    mixed, monkeypatch, problem
):
    from dataclasses import replace

    live, client, clock, broker, plan, opening = mixed
    assert submit(client, plan["id"]).is_success
    broker.at = clock.at = opening
    broker.fill_all(D(100))
    sell, buy = broker.book.values()
    if problem == "cash":
        broker.cash -= D(4)
    elif problem == "missing_price":
        sell["filled_avg_price"] = None
    else:
        if problem == "partial":
            buy.update(status="canceled", filled_qty="1")
            broker.cash += (broker.held["MSFT"] - 1) * 100
            broker.held["MSFT"] = D(1)
        broker.held["MSFT"] += 4
    staging.fill_check(live, broker, performance=False)
    assert live.preference("paper_fill_check")["issues"]
    trading.stop(live)
    live = Store(live.path).live()
    trading.resume(live)
    broker.at = clock.at = opening + timedelta(days=5)
    ds = live.dataset("prices")
    bars = {
        s: rows
        + tuple(
            replace(rows[-1], session=t, available_at=calendar.available_time(t))
            for t in calendar.sessions(date(2026, 11, 3), date(2026, 11, 6))
        )
        for s, rows in ds.bars.items()
    }
    saved = live.save_dataset(
        replace(ds, id="week-two", digest="second-week", bars=bars), b"second-week", []
    )
    monkeypatch.setattr("aperture.bundles.download", lambda *args, **kwargs: saved)
    session = (live, broker, trading.configuration(live))
    with pytest.raises(ResearchError, match="reconcile|positive confirmed"):
        prepared(session)
    assert len(trading.plans(live)) == 1 and len(broker.submissions) == 2
    if problem == "cash":
        broker.cash += D(4)
    elif problem == "missing_price":
        return
    else:
        broker.held["MSFT"] -= 4
    staging.fill_check(live, broker, performance=False)
    assert not live.preference("paper_fill_check")["issues"]
    new = prepared(session)
    assert new["id"] != plan["id"]
    if problem == "partial":
        # A fresh change after preparation must also fail rehearsal and dispatch.
        broker.cash -= D(5)
        checks = client.post(f"/api/live/plans/{new['id']}/rehearse").json()["checks"]
        assert any(
            c["label"] == "Account" and "do not yet reconcile" in c["detail"]
            for c in checks
        )
        response = submit(client, new["id"])
        assert response.status_code == 422 and "do not yet reconcile" in response.text
        assert len(broker.submissions) == 2


@pytest.mark.parametrize("symbol", ["AAPL", None])
def test_adjustments_require_evidence_for_every_changed_listing(mixed, symbol):
    live, client, _, broker, plan, opening = mixed
    assert submit(client, plan["id"]).is_success
    broker.at = opening
    broker.fill_all(D(100))
    broker.held["AAPL"] *= 2
    rows = [
        {"id": "split", "activity_type": "SSP", "date": "2026-11-02", "symbol": symbol}
    ]
    snapshot = broker.snapshot
    broker.snapshot = lambda: {**snapshot(), "broker_activities": rows}
    staging.fill_check(live, broker, performance=False)
    review = live.preference("paper_fill_check").get("adjustment_review")
    assert bool(review) == bool(symbol)
    broker.held["MSFT"] += 4
    staging.fill_check(live, broker, performance=False)
    assert "adjustment_review" not in live.preference("paper_fill_check")
    if review:
        assert (
            client.post(
                "/api/live/adjustments/confirm",
                json={"acknowledge": True, "reference": review["reference"]},
            ).status_code
            == 422
        )
    assert trading.plan(live, plan["id"])["state"] == "waiting_reconciliation"
    if symbol:
        rows.append(
            {**rows[0], "id": "rename", "symbol": "MSFT", "activity_type": "NC"}
        )
        staging.fill_check(live, broker, performance=False)
        assert "adjustment_review" not in live.preference("paper_fill_check")
        broker.held["MSFT"] -= 4
        broker.held["MSFT"] *= 2
        rows.append({**rows[0], "id": "second", "symbol": "MSFT"})
        staging.fill_check(live, broker, performance=False)
        both = live.preference("paper_fill_check")["adjustment_review"]
        assert set(both["positions"]) == {"AAPL", "MSFT"}
        assert client.post(
            "/api/live/adjustments/confirm",
            json={"acknowledge": True, "reference": both["reference"]},
        ).is_success
        assert trading.plan(live, plan["id"])["state"] == "complete"


@pytest.mark.parametrize("status", ["difference", "unavailable", "match"])
def test_advice_never_gates_adjustment_confirmation(mixed, monkeypatch, status):
    from types import SimpleNamespace

    live, client, _, broker, plan, opening = mixed
    assert submit(client, plan["id"]).is_success
    broker.at = opening
    broker.fill_all(D(100))
    broker.held["AAPL"] *= 2
    if status == "difference":
        broker.held["AAPL"] -= 1
    split_day = calendar.next_session(date.fromisoformat(plan["execute_session"]))
    broker.at = calendar.available_time(split_day)
    activities = [
        {
            "id": "split",
            "activity_type": "SSP",
            "date": str(split_day),
            "symbol": "AAPL",
        }
    ]
    activities.extend(
        {
            "activity_type": "FILL",
            "transaction_time": opening.isoformat(),
            "order_id": order["id"],
            "symbol": order["symbol"],
        }
        for order in broker.book.values()
    )
    snapshot = broker.snapshot
    broker.snapshot = lambda: {**snapshot(), "broker_activities": activities}

    def prices(store, rows, assets):
        if status == "unavailable":
            raise ResearchError("Offline")
        return {"AAPL": {row["session"]: SimpleNamespace(split=2) for row in rows}}

    monkeypatch.setattr("aperture.split_advice.verified_prices", prices)
    staging.fill_check(live, broker, performance=False)
    check = live.preference("paper_fill_check")
    reference = check["adjustment_review"]["reference"]
    response = client.post(
        "/api/live/adjustments/split-advice", params={"reference": reference}
    )
    assert response.json()[0]["status"] == status
    assert (
        client.post(
            "/api/paper/adjustments/split-advice", params={"reference": reference}
        ).json()
        == []
    )
    assert live.preference("paper_fill_check") == check
    assert trading.plan(live, plan["id"])["state"] == "waiting_reconciliation"
    assert client.post(
        "/api/live/adjustments/confirm",
        json={"reference": reference, "acknowledge": True},
    ).is_success
    assert trading.plan(live, plan["id"])["state"] == "complete"
    assert len(broker.submissions) == 2

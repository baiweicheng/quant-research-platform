"""Isolated broker simulations. No external access or real Keychain writes."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from unittest.mock import Mock

import httpx
import pytest
from aperture import bundles, live, research_cleanup, workspace_reset
from aperture import paper as trading
from aperture.api import create_app
from aperture.broker import Broker
from aperture.config import Settings
from aperture.domain import ResearchError
from aperture.store import Store
from aperture.trading_data import shared_download
from aperture.worker import process_one
from fastapi.testclient import TestClient
from test_paper import allow, paper, prepared  # noqa: F401
from test_staged import QueuedBroker, staged  # noqa: F401

HEADERS = {"x-aperture-client": "1"}


@pytest.fixture
def pair(staged, monkeypatch):  # noqa: F811
    store, paper_broker, cfg = staged
    store.live().worker_pulse()
    real = QueuedBroker()
    real.account_key = "isolated-live"
    real.cash = Decimal(30000)
    real.at = paper_broker.at
    monkeypatch.setattr(
        live,
        "broker_for",
        lambda s: real if s.is_live else pytest.fail("wrong environment"),
    )
    monkeypatch.setattr(trading, "Broker", lambda: paper_broker)
    monkeypatch.setenv("ALPACA_API_KEY", "fictional")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "fictional")
    monkeypatch.setenv("APERTURE_ENV_FILE", str(store.path.parent / "missing"))
    client = TestClient(create_app(store.path, None), headers=HEADERS)
    store.set_preference("live_connection", {"account_key": real.account_key})
    data = {
        "strategy_id": cfg["strategy_id"],
        "universe": "custom",
        "symbols": cfg["symbols"],
        "data_start": cfg["data_start"],
    }
    assert (
        client.post("/api/live/config", json={**data, "mode": "automatic"}).status_code
        == 422
    )
    assert (
        client.post(
            "/api/live/config", json={**data, "execution": "local_limit"}
        ).status_code
        == 422
    )
    assert client.post("/api/live/config", json=data).status_code == 200
    return store, client, paper_broker, real


def authorize(client, cfg):
    data = {
        "config_hash": cfg["hash"],
        "confirmation": f"APPROVE LIVE {cfg['strategy_id']} {cfg['strategy_version']}",
        "rationale": "Simulated contract only",
        "acknowledge_limits": True,
    }
    assert (
        client.post(
            "/api/live/approval", json={**data, "allow_automatic": True}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/live/approval",
            json={
                **data,
                "confirmation": data["confirmation"].replace("LIVE", "PAPER"),
            },
        ).status_code
        == 422
    )
    response = client.post("/api/live/approval", json=data)
    assert response.status_code == 200, response.text


def submit(client, identifier):
    return client.post(
        f"/api/live/plans/{identifier}/approve",
        json={"acknowledge": True, "confirmation": "STAGE LIVE " + identifier[:8]},
    )


def test_parallel_reviews_approval_isolation_and_order_recovery(pair, monkeypatch):
    store, client, sim, real = pair
    download = Mock(wraps=bundles.download)
    monkeypatch.setattr(bundles, "download", download)
    with ThreadPoolExecutor(4) as pool:
        jobs = list(
            pool.map(
                lambda name: client.post(f"/api/{name}/actions/prepare").json(),
                ["paper", "live"] * 2,
            )
        )
    assert len({j["id"] for j in jobs}) == 2
    assert process_one(store) and process_one(store)
    assert not process_one(store)
    assert download.call_count == 1
    a, b = [client.get("/api/" + name).json() for name in ("paper", "live")]
    assert a["plans"] and b["plans"], store.jobs()
    assert a["config"]["hash"] != b["config"]["hash"]
    assert b["config"]["environment"] == "live" and b["snapshot"]["cash"] == "30000"
    p = b["plans"][0]
    assert p["dataset_id"] == a["plans"][0]["dataset_id"]
    assert Decimal(p["funding"]["reference_cash_after"]) >= 900
    assert p["cash_stress"]["floor"] == "900.00"
    assert (
        p["cash_stress"]["scenarios"][0]["cash"] == p["funding"]["reference_cash_after"]
    )
    assert a["plans"][0]["cash_stress"]["floor"] == "3000.00"
    assert not real.submissions and not sim.submissions
    allow(store)
    assert submit(client, p["id"]).status_code == 422
    authorize(client, b["config"])
    assert submit(client, a["plans"][0]["id"]).status_code == 422
    assert (
        client.post(
            f"/api/live/plans/{p['id']}/approve", json={"acknowledge": True}
        ).status_code
        == 422
    )
    assert not real.submissions
    result = submit(client, p["id"])
    assert result.status_code == 200, result.text
    assert result.json()["state"] == "broker_staged"
    assert len(real.submissions) == 2 and not sim.submissions
    report = client.get("/api/live").json()["plans"][0]["execution_report"]
    assert report["pending"] and report["allocation"]["cash"] == "30000.00"
    assert "execution_report" not in client.get("/api/paper").json()["plans"][0]
    assert all(o["client_order_id"].startswith("al-") for o in real.submissions)
    assert submit(client, p["id"]).status_code == 422 and len(real.submissions) == 2
    assert client.post("/api/paper/actions/stop").is_success
    assert client.post("/api/paper/revoke").is_success
    assert (
        trading.approval(store.live())
        and not trading.configuration(store.live())["paused"]
    )
    assert not trading.orders(store)
    assert client.post("/api/live/actions/cancel").is_success
    assert store.live().pending_cancellation() and not store.pending_cancellation()
    restarted = Store(store.path)
    assert not process_one(restarted, cancellation=True)
    assert process_one(restarted.live(), cancellation=True)
    assert len(real.cancellations) == 2 and not sim.cancellations
    assert len(trading.orders(restarted.live())) == 2


def test_preflight_and_research_reset(pair):
    store, client, sim, real = pair
    scoped = store.live()
    real.held = {"AAPL": Decimal(290)}
    real.cash = Decimal(1000)
    real.buying_power = Decimal(30000)
    cfg = trading.configuration(scoped)
    plan = prepared((scoped, real, cfg))
    assert [o["side"] for o in plan["staged_orders"]] == ["sell", "buy"]
    authorize(client, cfg)
    real.buying_power = Decimal(1)
    assert submit(client, plan["id"]).status_code == 422
    assert not real.submissions and not sim.submissions
    assert research_cleanup.preview(
        store, [{"kind": "dataset", "id": plan["dataset_id"]}]
    )["blockers"]
    preview = workspace_reset.preview(store)
    workspace_reset.reset(store, preview["fingerprint"], workspace_reset.CONFIRMATION)
    assert trading.approval(scoped) and trading.plan(scoped, plan["id"])
    assert store.dataset(plan["dataset_id"])


def test_mixed_batch_and_ambiguous_receipt(pair):
    store, client, sim, real = pair
    scoped = store.live()
    real.held = {"AAPL": Decimal(290)}
    real.cash = Decimal(1000)
    real.buying_power = Decimal(30000)
    cfg = trading.configuration(scoped)
    plan = prepared((scoped, real, cfg))
    assert Decimal(plan["funding"]["debit_if_buys_fill_first"]) > 0
    authorize(client, cfg)
    original = real.submit

    def partial(request, **kwargs):
        if request["side"] == "buy":
            real.mode = "timeout_after"
        return original(request, **kwargs)

    real.submit = partial
    assert submit(client, plan["id"]).status_code == 422
    assert [r["side"] for r in real.submissions] == ["sell", "buy"]
    assert submit(client, plan["id"]).status_code == 422
    assert len(real.submissions) == 2 and not sim.submissions
    assert client.post("/api/live/actions/sync").is_success
    assert process_one(store)
    assert {o["state"] for o in trading.orders(scoped)} == {"accepted"}


def test_keychain_binding_and_fixed_live_destination(tmp_path, monkeypatch):
    store = Store(tmp_path / "example.sqlite")
    client = TestClient(create_app(store.path, None), headers=HEADERS)
    fake = {}

    class Vault:
        def get_password(self, service, slot):
            return fake[(service, slot)]

        def set_password(self, service, slot, value):
            fake[(service, slot)] = value

    monkeypatch.setattr(live, "vault", Vault)
    monkeypatch.setattr(live, "settings", lambda: Settings("paper-key", "paper-secret"))
    account = {"id": "one", "status": "ACTIVE", "currency": "USD"}

    def read(self, path, *args, **kwargs):
        assert self.endpoint == "https://api.alpaca.markets" and path == "/v2/account"
        return account

    monkeypatch.setattr(Broker, "read", read)

    def connect(key):
        return client.post(
            "/api/live/connection", json={"key": key, "secret": "invented-password"}
        )

    assert connect("paper-key").status_code == 422 and not fake
    assert connect("live-key").is_success
    assert live.credentials(store.live()).key == "live-key"
    account["id"] = "two"
    assert connect("new-example").status_code == 422
    assert live.credentials(store.live()).key == "live-key"
    with store.connect() as db:
        assert "invented-password" not in str(list(db.iterdump()))
    assert "invented-password" not in client.get("/api/live").text
    assert not store.preference("paper_snapshot")


def test_request_hosts_and_manual_live_writes():
    seen = []

    def handle(request):
        seen.append((request.url.host, request.method))
        return httpx.Response(200, json={"status": "accepted"})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        real = live.LiveBroker(
            Settings("example", "example"), "identity", client=client
        )
        real.pace = Mock()
        request = {
            "symbol": "AA",
            "side": "buy",
            "type": "market",
            "notional": "10",
            "extended_hours": False,
            "time_in_force": "day",
            "client_order_id": "al-" + "1" * 40,
        }
        with pytest.raises(ResearchError):
            real.submit(request)
        real.submit(request, before_send=lambda: None)
        real.cancel("fixture")
        sim = Broker(client, Settings("other", "example"))
        sim.pace = Mock()
        sim.read("/v2/account")
    assert seen == [
        ("api.alpaca.markets", "POST"),
        ("api.alpaca.markets", "DELETE"),
        ("paper-api.alpaca.markets", "GET"),
    ]


def test_same_data_single_flight_and_distinct_requests(staged, monkeypatch):  # noqa: F811
    store, _, _ = staged
    download = Mock(wraps=bundles.download)
    monkeypatch.setattr(bundles, "download", download)
    payload = {"symbols": ["AA"], "end": "2026-10-30", "start": "2025-01-02"}
    with ThreadPoolExecutor(2) as pool:
        a, b = pool.map(
            lambda s: shared_download(s, payload, lambda *_: None),
            [store, store.live()],
        )
    assert download.call_count == 1 and a["id"] == b["id"]
    for change in ({"symbols": ["BB"]}, {"end": "2026-11-02"}, {"start": "2025-01-01"}):
        shared_download(store.live(), {**payload, **change}, lambda *_: None)
    assert download.call_count == 4
    first = shared_download(store, payload, lambda *_: None)
    retry = shared_download(store, payload, lambda *_: None)
    paired = shared_download(store.live(), payload, lambda *_: None)
    assert download.call_count == 6
    assert first["capture_time"] != retry["capture_time"] == paired["capture_time"]


def test_concurrent_manual_staging_and_negative_cash_alert(pair):
    store, client, sim, real = pair
    scoped = store.live()
    a, b = [
        prepared((s, broker, trading.configuration(s)))
        for s, broker in ((store, sim), (scoped, real))
    ]
    allow(store)
    authorize(client, b["config"])
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(
            client.post,
            f"/api/paper/plans/{a['id']}/approve",
            json={"acknowledge": True},
        )
        second = pool.submit(submit, client, b["id"])
        assert second.result().json()["state"] == "broker_staged"
        assert first.result().json()["state"] == "broker_staged"
    assert len(sim.submissions) == len(real.submissions) == 2
    assert all(o["client_order_id"].startswith("ap-") for o in sim.submissions)
    assert all(o["client_order_id"].startswith("al-") for o in real.submissions)
    assert not (set(sim.book) & set(real.book))
    real.fill_all()
    sim.fill_all()
    for name in ("live", "paper"):
        assert client.post(f"/api/{name}/actions/sync").is_success
        assert process_one(store)
    assert trading.plan(scoped, b["id"])["state"] == "complete"
    assert trading.plan(store, a["id"])["state"] == "complete"
    assert (
        scoped.preference("paper_snapshot")["equity"]
        != store.preference("paper_snapshot")["equity"]
    )
    assert scoped.preference("paper_performance")["account_key"] == real.account_key
    assert store.preference("paper_performance")["account_key"] == sim.account_key
    real.cash = Decimal(-25)
    assert client.post("/api/live/actions/sync").is_success
    assert process_one(store)
    assert client.get("/api/state").json()["live_snapshot"]["cash"] == "-25"
    assert Decimal(client.get("/api/state").json()["account"]["snapshot"]["cash"]) > 0
    with pytest.raises(ResearchError, match="manual"):
        trading.tick(scoped, broker=real)


def test_overnight_capacity_required_and_account_masked():
    raw = {
        "id": "test-live",
        "account_number": "sample1234",
        "equity": "30000",
        "cash": "30000",
        "status": "ACTIVE",
        "currency": "USD",
        "buying_power": "120000",
    }

    def read(request):
        if request.url.path == "/v2/account":
            return httpx.Response(200, json=raw)
        return httpx.Response(200, json=[])

    with httpx.Client(transport=httpx.MockTransport(read)) as client:
        broker = live.LiveBroker(
            Settings("fake", "fake"), Broker.account_key(raw), client=client
        )
        broker.pace = Mock()
        snap = broker.staging_snapshot()
        assert snap["issues"] and snap["buying_power"] == "0"
        assert snap["account_suffix"] == "1234" and "sample1234" not in str(snap)
        raw["regt_buying_power"] = "50000"
        assert broker.staging_snapshot()["buying_power"] == "50000"
        raw["id"] = "different"
        with pytest.raises(ResearchError, match="mismatch"):
            broker.staging_snapshot()


def test_rehearsal_has_no_trading_side_effects(pair, monkeypatch):
    store, client, sim, real = pair
    scoped = store.live()
    cfg = trading.configuration(scoped)
    p = prepared((scoped, real, cfg))
    path = f"/api/live/plans/{p['id']}/rehearse"
    assert client.post(path.replace("live", "paper")).status_code in (404, 405)
    assert client.post(path.replace(p["id"], "missing")).status_code == 422
    before = trading.public_state(scoped)

    def failures():
        response = client.post(path)
        assert response.status_code == 200, response.text
        checks = response.json()["checks"]
        assert len(checks) == 7
        return {c["label"] for c in checks if not c["passed"]}

    assert failures() == {"Strategy approval"}
    after = trading.public_state(scoped)
    for field in ("snapshot", "plans", "approval", "orders", "events", "config"):
        assert before[field] == after[field]
    authorize(client, cfg)
    assert failures() == set()
    real.buying_power = Decimal(1)
    real.cash -= Decimal(5)
    monkeypatch.setattr(real, "asset", lambda s: {"symbol": s, "id": "other"})
    monkeypatch.setattr(real, "clock", lambda: {"is_open": True})
    scoped.set_preference("paper_worker_pulse", {})
    assert failures() == {
        "Funding",
        "Account",
        "Listing eligibility",
        "Market timing",
        "Cancellation worker",
    }
    real.account_key = "different"
    assert client.post(path).status_code == 422
    assert not real.submissions and not real.cancellations and not sim.submissions
    assert (
        not trading.orders(scoped)
        and trading.plan(scoped, p["id"])["state"] == "prepared"
    )
    assert trading.approval(scoped)


def test_model_api_matches_frozen_targets_and_scopes_account(pair, monkeypatch):
    from dataclasses import replace

    from aperture import providers

    store, client, sim, real = pair
    scoped = store.live()
    prepared((scoped, real, trading.configuration(scoped)))
    path = "/api/live/performance/model"
    assert client.post(path).status_code == 422
    report = {
        "account_key": real.account_key,
        "available": True,
        "start": "2026-10-30",
        "end": "2026-11-02",
        "curve": [
            {
                "session": day,
                "equity": eq,
                "benchmark": "100",
                "account_equity": "30000",
                "net_external_flow": "0",
            }
            for day, eq in [("2026-10-30", "100"), ("2026-11-02", "102")]
        ],
    }
    scoped.set_preference("paper_performance", report)
    assert client.post(path.replace("live", "paper")).status_code == 422
    ds = store.dataset("prices")
    securities = [{"symbol": s, "id": "asset-" + s} for s in ds.bars]

    def market(*args, **kwargs):
        assert kwargs["persist"] is False
        return replace(ds, metadata={"securities": securities}), None, None

    monkeypatch.setattr(providers, "download_market", market)
    result = client.post(path)
    assert result.status_code == 200, result.text
    view = result.json()
    assert view["reviews"] == ["2026-11-02"]
    assert view["unsubmitted"] == ["2026-11-02"]
    assert view["windows"]["All"]["model_return"] == 0
    assert view["windows"]["All"]["metrics"]["return"] == pytest.approx(0.02)
    assert view["windows"]["All"].get("without_dividends_return") is None
    securities.clear()
    assert client.post(path).status_code == 422
    scoped.set_preference("paper_performance", {**report, "account_key": "wrong"})
    assert client.post(path).status_code == 422
    assert not real.submissions and not sim.submissions

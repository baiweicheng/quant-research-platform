import json
from datetime import date
from decimal import Decimal as D
from math import sin

import pytest
from aperture import account_performance as account
from aperture import calendar, model_portfolio, paper
from aperture import performance_attribution as attribution
from aperture import performance_monitor as monitor
from aperture.api import create_app
from aperture.domain import Bar, ResearchError
from aperture.staged import market_version
from aperture.store import Store, encode, now
from fastapi.testclient import TestClient


def synthetic(store, version="2.0.0"):
    env = store.environment
    key = "test-" + env
    start = date(2026, 1, 2)
    days = calendar.sessions(start, date(2026, 6, 30))
    initial = 10000 if store.is_live else 20000
    size = 5 if store.is_live else 10
    if store.is_live:
        store.set_preference("live_connection", {"account_key": key})
    opening = {
        "account_key": key,
        "cash": str(initial),
        "equity": str(initial),
        "buying_power": str(initial),
        "checked_at": now(),
        "spendable_cash": str(initial),
        "unsettled_sales": "0",
        "positions": [],
        "open_orders": [],
        "issues": [],
    }
    store.set_preference("paper_snapshot", opening)
    store.set_preference(
        "paper_fill_check",
        {
            "account_key": key,
            "checked_at": now(),
            "issues": [],
            "counts": {},
            "status": "checked",
        },
    )
    price = 101 if store.is_live else 100
    events = [
        {
            "activity_type": "FILL",
            "symbol": "ABC",
            "id": "first",
            "order_id": "broker",
            "qty": str(size),
            "price": str(price),
            "side": "buy",
            "transaction_time": "2026-01-05T14:30:00Z",
        }
    ]
    if store.is_live:
        events.extend(
            [
                {
                    "activity_type": "DIV",
                    "id": "div",
                    "net_amount": "2",
                    "date": "2026-02-20",
                },
                {
                    "activity_type": "FEE",
                    "id": "fee",
                    "net_amount": "-1",
                    "date": "2026-02-20",
                },
            ]
        )
    store.set_preference(
        "paper_equity_archive_" + key,
        {"activities": account.validated_activities(events)},
    )
    stamp = "2026-01-02T23:00:00Z"
    target = {"symbol": "ABC", "sector": "Technology", "weight": "0.05"}
    req = {
        "symbol": "ABC",
        "side": "buy",
        "notional": str(size * price),
        "client_order_id": "first",
        "type": "market",
    }
    plan = {
        "account_key": key,
        "account": opening,
        "strategy": {
            "id": "buffered_yield_faster_rotation",
            "version": version,
            "name": "Faster Rotation",
            "frequency": "weekly",
        },
        "decision_session": "2026-01-02",
        "execute_session": "2026-01-05",
        "config": {
            "environment": env,
            "execution_version": market_version(env),
            "policy": {"cash_reserve": ".03"},
        },
        "targets": [target],
        "asset_ids": {"ABC": "asset"},
        "cash_weight": ".95",
        "changes": [
            dict(
                target,
                reference_price="100",
                side="buy",
                quantity=str(size),
                max_notional=req["notional"],
                before_weight="0",
                target_weight=".05",
                reason="Fixture",
            )
        ],
        "staged_orders": [req],
        "notes": [],
        "signals": [],
        "excluded": [],
        "dataset_name": "Synthetic",
    }
    receipt = {
        "id": "broker",
        "filled_qty": str(size),
        "filled_avg_price": str(price),
        "filled_at": "2026-01-05T14:30:00Z",
    }
    with store.connect() as db:
        db.execute(
            f"INSERT INTO {env}_plans VALUES (?,?,?,?,?,?)",
            ("fixture", stamp, stamp, "complete", "Complete", encode(plan)),
        )
        db.execute(
            f"INSERT INTO {env}_orders VALUES (?,?,?,?,?,?,?)",
            (
                "first",
                "fixture",
                "ABC",
                "buy",
                "filled",
                json.dumps({"request": req, "broker": receipt}),
                stamp,
            ),
        )
    curve = []
    marks = {}
    for i, day in enumerate(days):
        close = D(str(round(100 + i * 0.25 + 12 * sin(i / 8), 2)))
        value = (
            D(initial)
            + ((close - price) * size if i else 0)
            + int(day >= date(2026, 2, 20) and store.is_live)
        )
        marks[str(day)] = Bar(
            "ABC", day, D(100), max(close, D(100)), min(close, D(100)), close, 1000
        )
        curve.append(
            {
                "session": str(day),
                "equity": str(value * 100 / initial),
                "account_equity": str(value),
                "net_external_flow": "0",
                "cash": "0",
                "receivable": "0",
            }
        )
    report = account.with_comparison(
        {
            "available": True,
            "account_key": key,
            "curve": curve,
            "start": str(start),
            "end": str(days[-1]),
            "checked_at": now(),
            "notes": [],
        },
        {str(d): str(100 + i * 0.01) for i, d in enumerate(days)},
    )
    store.set_preference("paper_performance", report)
    from aperture import execution_basis

    execution_basis.capture(
        store, key, dict(plan, id="fixture"), {"ABC": marks}, {"ABC": "asset"}, events
    )
    return {"ABC": marks}


def test_account_scope_calendar_risk_and_execution(tmp_path):
    store = Store(tmp_path / "test.sqlite")
    synthetic(store.live())
    data = monitor.analyze(store.live(), "All")
    assert data["strategy"]["first_fill"] == "2026-01-05"
    assert data["calendar"][0]["complete"] is False
    assert data["calendar"][1]["start"] == "2026-01-30"
    assert data["calendar"][1]["weeks"][0]["start"] == "2026-01-30"
    assert data["risk"]["months"] == 5
    assert data["risk"]["tracking_error"] > 0
    assert data["risk"]["rolling"][0]["day"] == "2026-04-06"
    e = data["execution"]
    assert e["filled"] == 1 and e["difference"] == 5
    assert e["bps"] == 100 and e["turnover"] == 0.0505
    assert e["weeks"][0]["drift"] == pytest.approx(abs(500 / 9995 - 0.05))
    assert e["weeks"][1]["status"] == "Missing review"
    assert monitor.analyze(store.live(), "1W")["risk"]["tracking_error"] is None
    with pytest.raises(ResearchError):
        monitor.analyze(store, "All")
    with pytest.raises(ResearchError):
        monitor.analyze(store.live(), "5Y")


def test_same_version_identical_closes_only(tmp_path):
    store = Store(tmp_path / "test.sqlite")
    synthetic(store)
    synthetic(store.live())
    pair = monitor.compare_accounts(store, "All")
    assert pair["live"]["dates"] == pair["paper"]["dates"]
    assert pair["live"]["path"][0] == pair["paper"]["path"][0] == 0
    assert pair["live"]["execution"]["bps"] == 100
    assert pair["paper"]["execution"]["bps"] == 0
    assert pair["allocation"]["day"] == "2026-01-05"
    assert sum(row["gap"] for row in pair["allocation"]["rows"]) == pytest.approx(0)
    assert all(row["target_gap"] == 0 for row in pair["allocation"]["rows"])
    report = store.preference("paper_performance")
    report["curve"].pop(2)
    store.set_preference("paper_performance", report)
    assert monitor.analyze(store, "All")["risk"] is None
    assert monitor.analyze(store, "All")["calendar"][0]["value"] is None
    with pytest.raises(ResearchError, match="complete daily"):
        monitor.compare_accounts(store, "All")


def test_mismatched_versions_and_account_replacement(tmp_path):
    store = Store(tmp_path / "test.sqlite")
    synthetic(store, "earlier")
    synthetic(store.live())
    with pytest.raises(ResearchError, match="different strategy"):
        monitor.compare_accounts(store, "All")
    store.set_preference("live_connection", {"account_key": "replaced"})
    with pytest.raises(ResearchError, match="Refresh"):
        monitor.analyze(store.live(), "All")


def test_declines_equal_peaks_and_recovery():
    d = monitor.declines(list("abcdef"), [1, 1, 0.7, 0.8, 1, 0.95])
    assert (d["peak"], d["trough"], d["recovered"]) == ("b", "c", "e")
    assert d["below"] == 1 and d["recovery_sessions"] == 2
    assert d["current"] == pytest.approx(-0.05)
    assert monitor.declines(["a", "b"], [1, 1])["trough"] is None


def test_split_sale_and_open_positions():
    days = ["2026-01-02", "2026-01-05", "2026-01-06"]
    rows = [{"session": s, "account_equity": "1000", "benchmark": "100"} for s in days]
    prices = {
        "A": {
            s: Bar("A", date.fromisoformat(s), D(v), D(v), D(v), D(v), 100, D(split))
            for s, v, split in zip(days, [100, 51, 55], [1, 2, 1], strict=True)
        }
    }
    sells = {days[1]: [{"symbol": "A", "side": "sell", "qty": "5", "price": "51"}]}
    result = attribution.replay(rows, days[0], {"A": D(5)}, sells, prices, {}, {})
    stock = result["stocks"][0]
    assert stock["realized"] == 5 and stock["unrealized"] == 25
    assert result["cash_weight"] == pytest.approx((0.5 + 0.745) / 2)
    sells[days[1]][0]["qty"] = "10"
    stock = attribution.replay(rows, days[0], {"A": D(5)}, sells, prices, {}, {})[
        "stocks"
    ][0]
    assert stock["closed"] and stock["gain"] == 10
    with pytest.raises(ResearchError, match="positions"):
        attribution.replay(
            rows, days[0], {"A": D(5)}, sells, prices, {}, {days[2]: {"A": D(1)}}
        )


def test_read_only_routes_with_activities_and_model(tmp_path, monkeypatch):
    app = create_app(tmp_path / "test.sqlite", web_path=None)
    store = app.state.store
    marks = synthetic(store.live())
    synthetic(store)
    for module in (model_portfolio, attribution):
        monkeypatch.setattr(module, "verified_prices", lambda *_: marks)
    client = TestClient(app, headers={"X-Aperture-Client": "1"})
    assert client.get("/api/performance/compare").status_code == 200
    for source in (store, store.live()):
        before = paper.orders(source)
        prefix = "/api/" + source.environment + "/performance/"
        response = client.get(prefix + "monitor?period=3M")
        assert response.status_code == 200
        assert response.json()["start"] == "2026-03-30"
        model = client.post(prefix + "model")
        assert model.status_code == 200
        result = client.post(
            prefix + "attribution?start=2026-01-02&end=2026-06-30"
        ).json()
        assert result["execution"] == {
            "total": 1,
            "covered": 1,
            "to_open": 0,
            "from_open": 5 if source.is_live else 0,
        }
        assert result["stocks"][0]["contribution"] + result[
            "linked_other"
        ] == pytest.approx(result["gain"] / result["opening"])
        assert result["stocks"][0]["sector"] == "Technology"
        assert result["income"]["dividends"] == (2 if source.is_live else 0)
        assert sum(result["income"].values()) + result["stocks"][0][
            "gain"
        ] == pytest.approx(result["gain"])
        assert paper.orders(source) == before
        assert paper.approval(source) is None
    key = "paper_equity_archive_test-paper"
    archive = store.preference(key)
    del archive["activities"]["first"]["price"]
    store.set_preference(key, archive)
    assert (
        "incomplete"
        in attribution.attribute(store, "2026-01-02", "2026-06-30")["issue"]
    )


def test_linking_uses_prior_growth_and_removes_deposit():
    days = ["2026-01-02", "2026-01-05", "2026-01-06"]
    rows = [
        {"session": d, "account_equity": str(x), "net_external_flow": str(f)}
        for d, x, f in zip(days, [100, 210, 231], [100, 100, 0], strict=True)
    ]
    bars = {
        d: Bar("A", date.fromisoformat(d), D(v), D(v), D(v), D(v), 10)
        for d, v in zip(days, [100, 110, 131], strict=True)
    }
    result = attribution.replay(rows, days[0], {"A": D(1)}, {}, {"A": bars}, {}, {})
    assert result["stocks"][0]["contribution"] == pytest.approx(0.21)
    assert result["linked_other"] == pytest.approx(0)
    assert monitor.money_change(rows)["gain"] == 31


def test_execution_handles_recovery_skips_and_uncertainty(tmp_path):
    store = Store(tmp_path / "test.sqlite")
    synthetic(store)
    (plan,) = monitor.account_plans(store, "test-paper")
    rows = store.preference("paper_performance")["curve"][:2]
    draft = {k: v for k, v in plan.items() if k != "execution_report"}
    draft.update(state="prepared", batch_status={})
    assert monitor.execution([draft], rows)["weeks"][0]["status"] == "Skipped"
    assert (
        monitor.execution([dict(draft, state="superseded")], rows)["weeks"][0]["status"]
        == "Missing review"
    )
    assert (
        monitor.execution([dict(draft, staged_orders=[])], rows)["weeks"][0]["status"]
        == "Hold"
    )
    recovered = dict(plan, recovery_of=plan["id"], id="retry")
    first = dict(
        plan, execution_report=dict(plan["execution_report"], partial=1, filled=0)
    )
    e = monitor.execution([first, recovered], rows)
    assert len(e["weeks"]) == 1 and e["partial"] == e["filled"] == 1
    assert e["weeks"][0]["status"] == "Partial"
    for issue in [dict(first, execution_report=None), dict(first, account={})]:
        e = monitor.execution([issue, recovered], rows)
        assert e["unknown"] == 1 and e["traded"] == 0


def test_incomplete_receipt_blocks_attribution_before_price_request(tmp_path):
    store = Store(tmp_path / "test.sqlite")
    synthetic(store)
    key = "paper_equity_archive_test-paper"
    archive = store.preference(key)
    archive["activities"]["first"]["qty"] = "2"
    store.set_preference(key, archive)
    result = attribution.attribute(store, "2026-01-02", "2026-06-30")
    assert "disagree" in result["issue"] and "stocks" not in result


@pytest.mark.parametrize("kind", ["SSP", "SPLIT"])
@pytest.mark.parametrize("factor", [D(2), D("0.5")])
def test_split_activity_uses_market_factor_exactly_once(
    tmp_path, monkeypatch, kind, factor
):
    from dataclasses import replace

    live = Store(tmp_path / "split.sqlite").live()
    marks = synthetic(live)
    key, report = monitor.history(live)
    archive_key = "paper_equity_archive_" + key
    archive = live.preference(archive_key)
    monkeypatch.setattr(attribution, "verified_prices", lambda *args: marks)

    def calculate():
        return attribution.attribute(live, report["start"], report["end"])

    before = calculate()
    split_day = "2026-02-02"
    archive["activities"]["split"] = {
        "id": "split",
        "activity_type": kind,
        "date": split_day,
        "symbol": "ABC",
    }
    live.set_preference(archive_key, archive)
    assert "Cannot verify" in calculate()["issue"]
    for day, b in list(marks["ABC"].items()):
        if day >= split_day:
            marks["ABC"][day] = replace(
                b,
                split=factor if day == split_day else D(1),
                open=b.open / factor,
                high=b.high / factor,
                low=b.low / factor,
                close=b.close / factor,
            )
    assert calculate()["stocks"] == before["stocks"]
    archive["activities"]["split"]["symbol"] = None
    live.set_preference(archive_key, archive)
    assert "Missing stock split symbol" in calculate()["issue"]
    archive["activities"]["split"]["activity_type"] = "SSO"
    live.set_preference(archive_key, archive)
    assert "Verify the SSO" in calculate()["issue"]

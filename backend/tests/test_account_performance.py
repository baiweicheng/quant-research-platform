from datetime import UTC, date, datetime
from decimal import Decimal as D

import httpx
import pytest
from aperture import account_performance, calendar, providers
from aperture.account_performance import build
from aperture.api import create_app
from aperture.broker import Broker
from aperture.config import Settings
from aperture.domain import Bar, Dataset, ResearchError
from aperture.paper import public_state, reconcile
from aperture.store import Store
from fastapi.testclient import TestClient
from test_paper import FakeBroker


def raw(values, days=None):
    days = days or ["2026-10-26", "2026-10-27", "2026-10-28"]
    return {
        "timestamp": [
            int(datetime.fromisoformat(d + "T20:00:00+00:00").timestamp()) for d in days
        ],
        "equity": values,
    }


def test_deposit_and_withdrawal_do_not_become_investment_profit():
    result = build(
        raw([100, 200, 210]),
        [{"activity_type": "CSD", "date": "2026-10-27", "net_amount": "100"}],
        latest=date(2026, 10, 28),
    )
    assert float(result["curve"][1]["equity"]) == 100
    assert result["windows"]["All"]["metrics"]["return"] == pytest.approx(0.05)
    result = build(
        raw([100, 50, 55]),
        [{"activity_type": "CSW", "date": "2026-10-27", "net_amount": "-50"}],
        latest=date(2026, 10, 28),
    )
    assert result["windows"]["All"]["metrics"]["return"] == pytest.approx(0.10)


def test_spy_split_dividend_receivable_and_payment_not_double_counted():
    days = [date(2026, 10, 26), date(2026, 10, 27), date(2026, 10, 28)]
    rows = (
        Bar("SPY", days[0], *([D(100)] * 4), 100),
        Bar("SPY", days[1], *([D(49)] * 4), 100, D(2), D(1), days[2]),
        Bar("SPY", days[2], *([D(49)] * 4), 100),
    )
    ds = Dataset("d", "Spy", "imported", 1, {"SPY": rows}, {}, "independent", "s")
    result = build(raw([100, 100, 100]), [], ds, days[-1])
    assert [D(r["benchmark"]) for r in result["curve"]] == [D(100), D(100), D(100)]
    assert result["windows"]["All"]["metrics"]["difference"] == 0


def test_missing_benchmark_does_not_manufacture_comparison():
    r = build(raw([100, 110, 105]), [], latest=date(2026, 10, 28))
    assert r["windows"]["All"]["metrics"]["benchmark_return"] is None
    assert r["windows"]["All"]["metrics"]["drawdown"] == pytest.approx(105 / 110 - 1)
    assert set(r["windows"]) == {"1W", "1M", "3M", "6M", "YTD", "1Y", "All"}


def test_unsupported_transfer_bad_flow_and_empty_history():
    assert not build(
        raw([100, 110, 105]), [{"activity_type": "JNLT"}], latest=date(2026, 10, 28)
    )["available"]
    with pytest.raises(ResearchError, match="sign"):
        build(
            raw([100, 110, 105]),
            [{"activity_type": "CSW", "date": "2026-10-27", "net_amount": "50"}],
        )
    assert not build({"timestamp": [], "equity": []}, [])["available"]
    with pytest.raises(ResearchError, match="different lengths"):
        build({"timestamp": [1], "equity": []}, [])


def test_current_uncompleted_session_is_excluded():
    r = build(raw([100, 110, 999]), [], latest=date(2026, 10, 27))
    assert r["end"] == "2026-10-27" and len(r["curve"]) == 2


def test_tracking_baseline_excludes_seeded_history_and_initial_funding():
    r = build(
        raw([100000, 100000, 100000]),
        [{"activity_type": "JNLC", "date": "2026-10-27", "net_amount": "100000"}],
        latest=date(2026, 10, 28),
        start=date(2026, 10, 27),
    )
    assert r["start"] == "2026-10-27" and r["windows"]["All"]["metrics"]["return"] == 0


def test_unknown_activity_and_account_reset_cannot_manufacture_returns():
    assert not build(
        raw([100, 110, 120]),
        [{"activity_type": "NEW_TRANSFER_TYPE"}],
        latest=date(2026, 10, 28),
    )["available"]
    with pytest.raises(ResearchError, match="returned to zero"):
        build(raw([100, 0, 100]), [], latest=date(2026, 10, 28))


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        (raw([100, 110]), "different lengths"),
        (raw([110, None, 125]), "no completed valuation for 2026-10-27"),
        (
            raw([100, 110, 125], ["2026-10-26", "2026-10-27", "2026-10-27"]),
            "conflicting values",
        ),
        ({"timestamp": ["bad"], "equity": [100]}, "invalid timestamp"),
        ({"timestamp": [], "equity": None}, "timestamp and equity arrays"),
        ({"timestamp": [], "equity": []}, "empty for a previously funded account"),
        (raw([100, "NaN", 125]), "finite number"),
    ],
)
def test_rejected_history_keeps_saved_report_and_archive(
    tmp_path, monkeypatch, payload, message
):
    store = Store(tmp_path / "returns.sqlite3")
    broker = FakeBroker()
    key = broker.account_key
    monkeypatch.setattr(
        "aperture.calendar.latest_complete", lambda *_: date(2026, 10, 28)
    )
    store.set_preference("paper_tracking_" + key, "2026-10-26")
    monkeypatch.setattr(broker, "read", lambda *_: raw([100, 110, 120]))
    reconcile(store, broker, performance=True)
    prior = public_state(store)["performance"]
    assert prior["end"] == "2026-10-28" and prior["available"]
    archive = store.preference("paper_equity_archive_" + key)
    with store.connect() as db:
        count = db.execute("SELECT count(*) FROM observations").fetchone()[0]

    monkeypatch.setattr(broker, "read", lambda *_: payload)
    reconcile(store, broker, performance=True)
    stale = public_state(store)["performance"]
    assert message in stale.pop("refresh_issue")
    assert stale == prior
    assert store.preference("paper_equity_archive_" + key) == archive
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM observations").fetchone()[0] == count

    monkeypatch.setattr(broker, "read", lambda *_: raw([100, 115, 125]))
    reconcile(store, broker, performance=True)
    recovered = public_state(store)["performance"]
    assert "refresh_issue" not in recovered
    assert [row["account_equity"] for row in recovered["curve"]] == [
        "100",
        "115",
        "125",
    ]


def test_history_distinguishes_funding_lag_and_another_account(tmp_path, monkeypatch):
    store = Store(tmp_path / "returns.sqlite3")
    broker = FakeBroker()
    key = broker.account_key
    monkeypatch.setattr(
        "aperture.calendar.latest_complete", lambda *_: date(2026, 10, 28)
    )
    store.set_preference("paper_tracking_" + key, "2026-10-23")
    days = ["2026-10-23", "2026-10-26", "2026-10-27", "2026-10-29"]
    monkeypatch.setattr(broker, "read", lambda *_: raw([None, 100, 120, None], days))
    reconcile(store, broker, performance=True)
    history = public_state(store)["performance"]
    assert history["available"]
    assert history["start"] == "2026-10-26" and history["end"] == "2026-10-27"
    assert "2026-10-28 is still missing" in history["refresh_issue"]
    assert store.preference("paper_equity_archive_" + key)["rows"].keys() == {
        "2026-10-26",
        "2026-10-27",
    }
    broker.account_key = "other-paper-account"
    monkeypatch.setattr(broker, "read", lambda *_: raw([100, 110]))
    reconcile(store, broker, performance=True)
    result = public_state(store)["performance"]
    assert not result["available"] and not result["curve"]
    assert "different lengths" in result["refresh_issue"]


def test_open_refreshes_only_completed_daily_data_and_reuses_saved_spy(
    tmp_path, monkeypatch
):
    at = datetime(2026, 11, 30, 21, 14, tzinfo=UTC)
    latest_complete = calendar.latest_complete

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return at.astimezone(tz) if tz else at.replace(tzinfo=None)

    monkeypatch.setattr(
        calendar, "latest_complete", lambda now=None: latest_complete(now or at)
    )
    monkeypatch.setattr(account_performance, "datetime", Clock)
    monkeypatch.setattr("aperture.store.datetime", Clock)

    prices = {"2026-11-25": 100, "2026-11-27": 101, "2026-11-30": 104}
    market = []
    trading = []
    market_lag = False

    def respond(request):
        path = request.url.path
        params = request.url.params
        if path == "/v2/account":
            trading.append(path)
            return httpx.Response(
                200, json={"id": "fixture", "currency": "USD", "cash": "5000"}
            )
        if path == "/v2/account/portfolio/history":
            trading.append(path)
            assert params["timeframe"] == "1D"
            return httpx.Response(200, json=raw([100, 103, 105], list(prices)))
        if path == "/v2/account/activities":
            trading.append(path)
            return httpx.Response(200, json=[])
        market.append(path)
        if path == "/v2/assets/SPY":
            return httpx.Response(
                200,
                json={
                    "id": "spy",
                    "symbol": "SPY",
                    "class": "us_equity",
                    "exchange": "ARCA",
                    "status": "active",
                },
            )
        if path == "/v1/corporate-actions":
            assert params["symbols"] == "SPY"
            return httpx.Response(200, json={"corporate_actions": {}})
        assert path == "/v2/stocks/bars"
        assert params["symbols"] == "SPY" and params["timeframe"] == "1Day"
        assert params["feed"] == "sip"
        return httpx.Response(
            200,
            json={
                "bars": {
                    "SPY": [
                        {
                            "t": day + "T05:00:00Z",
                            "o": price,
                            "h": price,
                            "l": price,
                            "c": price,
                            "v": 100,
                        }
                        for day, price in prices.items()
                        if params["start"] <= day <= params["end"][:10]
                        and not (market_lag and day == "2026-11-30")
                    ]
                }
            },
        )

    settings = Settings(key="fixture", secret="fixture")
    http = httpx.Client(transport=httpx.MockTransport(respond))
    real_provider = providers.Provider
    monkeypatch.setattr(
        providers, "Provider", lambda store: real_provider(store, http, settings)
    )
    db = tmp_path / "daily.sqlite3"
    # Construct both route sets before replacing the Paper broker factory.
    app = create_app(db, web_path=None)
    monkeypatch.setattr("aperture.broker.Broker", lambda: Broker(http, settings))
    store = app.state.store
    key = Broker.account_key({"id": "fixture"})
    store.set_preference("paper_snapshot", {"account_key": key})
    store.set_preference("paper_tracking_" + key, "2026-11-25")

    def open_platform(client):
        assert client.post(
            "/api/paper/performance/refresh", headers={"x-aperture-client": "1"}
        ).is_success
        return store.preference("paper_performance")

    with TestClient(app) as client:
        initial = open_platform(client)
        assert initial["end"] == initial["spy_as_of"] == "2026-11-27"
        assert initial["windows"]["All"]["metrics"]["difference"] == pytest.approx(0.02)
        first_calls = (len(market), len(trading))
        assert first_calls == (4, 3)
        assert open_platform(client) == initial
        assert (len(market), len(trading)) == first_calls

        at = datetime(2026, 11, 30, 21, 16, tzinfo=UTC)
        market_lag = True
        delayed = open_platform(client)
        assert delayed["end"] == "2026-11-30"
        assert delayed["spy_as_of"] == "2026-11-27"
        assert delayed["curve"][-1]["benchmark"] is None
        assert delayed["windows"]["All"]["metrics"]["difference"] is None
        failed_calls = (len(market), len(trading))
        assert open_platform(client) == delayed
        assert (len(market), len(trading)) == failed_calls

        at = datetime(2026, 11, 30, 21, 22, tzinfo=UTC)
        market_lag = False
        updated = open_platform(client)
        assert updated["spy_as_of"] == "2026-11-30"
        assert updated["windows"]["All"]["metrics"]["difference"] == pytest.approx(0.01)
        assert len(trading) == failed_calls[1]
        assert not store.datasets() and not store.jobs()
        final_calls = (len(market), len(trading))

    with TestClient(create_app(db, web_path=None)) as client:
        assert open_platform(client) == updated
        assert (len(market), len(trading)) == final_calls
    http.close()


def test_missing_sessions_are_scoped_and_include_flows_on_unmarked_dates():
    start = date(2022, 1, 3)
    end = date(2023, 1, 10)
    days = calendar.sessions(start, end)
    gap = days.pop(7)
    result = build(
        raw([100 if d < gap else 200 for d in days], list(map(str, days))),
        [{"activity_type": "CSD", "date": str(gap), "net_amount": "100"}],
        latest=end,
    )
    result = account_performance.with_comparison(result, {str(d): "100" for d in days})
    full = result["windows"]["All"]
    assert full["missing_sessions"] == [str(gap)]
    assert full["metrics"]["return"] == full["metrics"]["difference"] == 0
    assert all(
        full["metrics"][key] is None
        for key in (
            "volatility",
            "drawdown",
            "relative_drawdown",
            "cagr",
            "benchmark_cagr",
            "annualized_difference",
        )
    )
    assert result["curve"][7]["net_external_flow"] == "100"
    assert not result["windows"]["1M"]["missing_sessions"]
    assert result["windows"]["1M"]["metrics"]["drawdown"] == 0


@pytest.mark.parametrize("live", [True, False])
def test_activity_verification_does_not_publish_or_archive_malformed_funding(
    tmp_path, monkeypatch, live
):
    base = Store(tmp_path / "report.db")
    s = base.live() if live else base
    other = base if live else base.live()
    key = "test"
    broker = FakeBroker()
    monkeypatch.setattr(calendar, "latest_complete", lambda *_: date(2026, 10, 28))
    s.set_preference("paper_tracking_" + key, "2026-10-26")
    s.set_preference("paper_snapshot", {"account_key": key})
    values = [100, 200]
    broker.read = lambda *_: raw(
        values, ["2026-10-26", "2026-10-27", "2026-10-28"][: len(values)]
    )
    flow = {
        "activity_type": "CSD",
        "date": "2026-10-27",
        "net_amount": "100",
        "id": "deposit",
    }
    rows = [flow, flow]
    broker.activities = lambda *_: rows

    def refresh():
        account_performance.refresh_report(s, broker, key)
        return s.preference("paper_performance")

    valid = refresh()
    assert valid["windows"]["All"]["metrics"]["return"] == 0
    archive = s.preference("paper_equity_archive_" + key)
    values.append(300)
    for bad in (
        {"id": ""},
        {"id": None},
        {"date": "broken"},
        {"activity_type": None},
        {"net_amount": "NaN"},
        {"net_amount": "-10"},
        {"net_amount": "2"},
    ):
        rows[:] = [flow, dict(flow, **bad)]
        r = refresh()
        assert "failed" in r["refresh_issue"]
        assert r["curve"] == valid["curve"] and r["end"] == "2026-10-27"
        assert s.preference("paper_equity_archive_" + key) == archive
    rows[:] = [dict(flow, net_amount="200")]
    assert "conflicts" in refresh()["refresh_issue"]
    assert s.preference("paper_equity_archive_" + key) == archive
    rows[:] = [flow, dict(flow, id="second", date="2026-10-28")]
    assert refresh()["windows"]["All"]["metrics"]["return"] == 0
    assert other.preference("paper_performance") is None


@pytest.mark.parametrize(
    "kind", ["MA", "SSO", "REORG", "REO", "SPIN", "SPLIT", "SSP", "SC", "NC"]
)
def test_internal_actions_do_not_duplicate_cash_and_unknown_actions_cut_only_the_affected_interval(
    kind,
):
    event = {"activity_type": kind, "date": "2026-10-27", "net_amount": "33"}
    flow = {"activity_type": "CSW", "date": "2026-10-27", "net_amount": "-10"}
    rows = raw([100, 90, 99])
    report = build(rows, [event, flow], latest=date(2026, 10, 28))
    assert report["windows"]["All"]["metrics"]["return"] == pytest.approx(0.10)
    assert report["actions"] == [{"date": "2026-10-27", "type": kind}]
    blocked = build(
        rows,
        [flow, event, {"activity_type": "ACATS", "date": "2026-10-28"}],
        latest=date(2026, 10, 28),
    )
    assert blocked["available"] and blocked["end"] == "2026-10-27"
    assert "ACATS on 2026-10-28" in blocked["refresh_issue"]
    assert blocked["windows"]["All"]["metrics"]["return"] == 0

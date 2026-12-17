from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D

import pytest
from aperture import calendar
from aperture.backtest import run
from aperture.balance_sheet_stable_liquidity import (
    STRATEGY_ID as BALANCE_SHEET_STABLE_LIQUIDITY,
)
from aperture.domain import Bar, Dataset, Policy, RankedStock, ResearchError
from aperture.earnings_weighted_diversification import (
    STRATEGY_ID as EARNINGS_WEIGHTED_DIVERSIFICATION,
)
from aperture.metrics import calendar_year_returns, summarize, windows
from aperture.portfolio import target_weights
from aperture.signals import rank


@pytest.fixture
def history():
    days = calendar.sessions(date(2023, 1, 3), date(2025, 1, 10))
    bars = tuple(
        Bar(
            "ABC",
            day,
            *([D(100) + D(i) / 10] * 4),
            10000,
            available_at=calendar.available_time(day),
        )
        for i, day in enumerate(days)
    )
    return Dataset(
        "test",
        "Test",
        "imported",
        1,
        {"ABC": bars},
        {"ABC": "Industrials"},
        "fixture",
        "hash",
    )


def test_calendar_holidays_early_close_and_after_close_cutoff():
    assert calendar.next_session(date(2025, 7, 3)) == date(2025, 7, 7)
    assert calendar.close_time(date(2026, 11, 27)).hour == 18
    assert calendar.latest_complete(datetime(2026, 11, 27, 18, 14, tzinfo=UTC)) == date(
        2026, 11, 25
    )
    assert calendar.latest_complete(datetime(2026, 11, 27, 18, 16, tzinfo=UTC)) == date(
        2026, 11, 27
    )


@pytest.mark.parametrize(
    "identifier", [BALANCE_SHEET_STABLE_LIQUIDITY, EARNINGS_WEIGHTED_DIVERSIFICATION]
)
def test_blended_replay_passes_actual_close_weights(history, monkeypatch, identifier):
    class Tracker:
        def decision(self, day, policy, incumbents, *, current_weights):
            target = current_weights.get("ABC", D(".04"))
            ranked = [RankedStock("ABC", 1, "Industrials", {})]
            return ranked, [], {"ABC": target}, [], {}

    monkeypatch.setattr("aperture.backtest.weekly_model", lambda *_: Tracker())
    result = run(
        history,
        identifier,
        date(2024, 8, 26),
        date(2024, 9, 9),
        D(1000),
        Policy(),
    )
    first, later = result["decisions"][:2]
    day = date.fromisoformat(later["session"])
    close = next(bar.close for bar in history.bars["ABC"] if bar.session == day)
    equity = next(
        row["equity"] for row in result["curve"] if row["session"] == str(day)
    )
    quantity = D(result["trades"][0]["quantity"])
    assert D(first["targets"]["ABC"]) == D(".04")
    assert D(later["targets"]["ABC"]) == quantity * close / D(equity)


@pytest.mark.parametrize("identifier", ["momentum", "liquidity_weighted_momentum"])
def test_future_perturbation_cannot_change_historical_signal(history, identifier):
    decision = date(2024, 8, 30)
    original, _ = rank(history, identifier, decision)
    changed = replace(
        history,
        bars={
            "ABC": tuple(
                replace(b, open=D(9999), high=D(9999), low=D(9999), close=D(9999))
                if b.session > decision
                else b
                for b in history.bars["ABC"]
            )
        },
    )
    assert rank(changed, identifier, decision)[0] == original
    assert len(original) == 1


def test_missing_or_late_observation_is_not_forward_filled(history):
    decision = date(2024, 8, 30)
    late = replace(
        history,
        bars={
            "ABC": tuple(
                replace(
                    b,
                    available_at=calendar.available_time(decision)
                    + timedelta(seconds=1),
                )
                if b.session == decision
                else b
                for b in history.bars["ABC"]
            )
        },
    )
    ranked, excluded = rank(late, "momentum", decision)
    assert ranked == [] and len(excluded) == 1
    gap = replace(
        history,
        bars={"ABC": tuple(b for b in history.bars["ABC"] if b.session != decision)},
    )
    assert rank(gap, "low_volatility", decision)[0] == []


def test_signal_needs_warmup_and_fundamental_strategies_blocked(history):
    assert rank(history, "momentum", date(2023, 3, 1))[0] == []
    with pytest.raises(ResearchError, match="Add SEC fundamentals"):
        rank(history, "value_momentum", date(2024, 8, 30))


def test_liquid_momentum_applies_point_in_time_volume_screen_before_ranking(history):
    decision = date(2024, 8, 30)
    rows = [b for b in history.bars["ABC"] if b.session <= decision][-253:]
    bars = {
        f"A{i:03d}": tuple(replace(b, symbol=f"A{i:03d}", volume=100 + i) for b in rows)
        for i in range(102)
    }
    late = bars["A101"][-1]
    bars["A101"] = (
        *bars["A101"][:-1],
        replace(late, available_at=late.available_at + timedelta(seconds=1)),
    )
    ranked, excluded = rank(
        replace(history, bars=bars), "liquidity_weighted_momentum", decision
    )

    assert len(ranked) == 100
    assert {s.symbol for s in ranked} == set(bars) - {"A000", "A101"}
    reasons = {row["symbol"]: row["reason"] for row in excluded}
    assert "highest recent median dollar volume" in reasons["A000"]
    assert "complete sessions" in reasons["A101"]
    assert ranked[0].components["momentum"] > ranked[0].components["six_month_momentum"]


def test_liquidity_allocation_redistributes_at_sector_cap():
    ranked = [
        RankedStock("A", 3, "Technology", {"median_dollar_volume": "100"}),
        RankedStock("B", 2, "Technology", {"median_dollar_volume": "25"}),
        RankedStock("C", 1, "Industrials", {"median_dollar_volume": "36"}),
    ]
    policy = Policy(
        positions=3, max_weight=D(".6"), sector_cap=D(".6"), cash_reserve=D(0)
    )

    equal, _ = target_weights(ranked, policy)
    weighted, _ = target_weights(ranked, policy, weight_by_liquidity=True)

    assert equal == {"A": D(".3"), "B": D(".3"), "C": D(".4")}
    assert weighted == {"A": D(".4"), "B": D(".2"), "C": D(".4")}


def test_engine_uses_following_open_not_decision_close(monkeypatch):
    days = calendar.sessions(date(2025, 1, 6), date(2025, 1, 8))
    bars = (
        Bar("ABC", days[0], *([D(10)] * 4), 1000),
        Bar("ABC", days[1], *([D(20)] * 4), 1000),
        Bar("ABC", days[2], D(20), D(22), D(20), D(22), 1000),
    )
    dataset = Dataset(
        "d", "Gap", "imported", 1, {"ABC": bars}, {"ABC": "A"}, "fixture", "hash"
    )
    monkeypatch.setattr(
        "aperture.backtest.rank", lambda *args: ([RankedStock("ABC", 1, "A")], [])
    )
    result = run(
        dataset,
        "momentum",
        days[0],
        days[-1],
        D(1000),
        Policy(
            positions=1,
            max_weight=D(1),
            sector_cap=D(1),
            cash_reserve=D(0),
            fee_bps=D(0),
            slippage_bps=D(0),
        ),
    )
    assert result["trades"][0]["session"] == str(days[1])
    assert D(result["trades"][0]["price"]) == 20
    assert D(result["curve"][0]["equity"]) == D(result["curve"][1]["equity"]) == 1000
    assert D("1099.99") < D(result["curve"][-1]["equity"]) <= 1100
    assert result["windows"]["All"]["metrics"]["benchmark_return"] is None


def test_backtest_missing_held_price_aborts_not_flatlines(history):
    days = calendar.sessions(date(2024, 8, 1), date(2024, 8, 30))
    broken = replace(
        history,
        bars={"ABC": tuple(b for b in history.bars["ABC"] if b.session != days[-2])},
    )
    with pytest.raises(ResearchError, match="Missing ABC"):
        run(broken, "momentum", days[0], days[-1], D(100000), Policy())


def test_metrics_independent_known_path_and_benchmark_percentage_points():
    curve = [
        {
            "session": str(date(2025, 1, 1) + timedelta(days=i)),
            "equity": str(v),
            "benchmark": str(b),
        }
        for i, (v, b) in enumerate([(100, 100), (120, 110), (90, 105), (110, 108)])
    ]
    metrics = summarize(curve)
    assert metrics["return"] == pytest.approx(0.1)
    assert metrics["drawdown"] == pytest.approx(-0.25)
    assert metrics["relative_drawdown"] == pytest.approx((90 / 105) / (120 / 110) - 1)
    assert (
        summarize([{**row, "benchmark": None} for row in curve])["relative_drawdown"]
        is None
    )
    assert metrics["difference"] == pytest.approx(0.02)
    assert metrics["volatility"] is None and metrics["cagr"] is None
    assert (
        metrics["benchmark_cagr"] is None and metrics["annualized_difference"] is None
    )
    periods = windows(curve)
    assert set(periods) == {"1W", "1M", "3M", "6M", "YTD", "1Y", "All"}
    assert periods["1Y"]["limited"] is True
    assert periods["1Y"]["metrics"] == metrics


def test_metrics_annualized_benchmark_lead_requires_full_year_and_benchmark():
    start = date(2024, 1, 2)
    end = date(2026, 12, 4)
    curve = [
        {"session": str(start), "equity": "100000", "benchmark": "100000"},
        {"session": "2025-12-04", "equity": "150000", "benchmark": "130000"},
        {
            "session": str(end),
            "equity": "192548.57675837435",
            "benchmark": "159570.05844433125",
        },
    ]
    metrics = summarize(curve)
    elapsed = (end - start).days
    expected_cagr = (1.9254857675837435) ** (365.25 / elapsed) - 1
    expected_spy_cagr = (1.5957005844433125) ** (365.25 / elapsed) - 1
    assert metrics["cagr"] == pytest.approx(expected_cagr)
    assert metrics["benchmark_cagr"] == pytest.approx(expected_spy_cagr)
    assert metrics["annualized_difference"] == pytest.approx(
        expected_cagr - expected_spy_cagr
    )
    assert metrics["annualized_difference"] == pytest.approx(0.077944467, abs=1e-6)

    missing_spy = summarize([{**row, "benchmark": None} for row in curve])
    assert missing_spy["cagr"] == pytest.approx(expected_cagr)
    assert missing_spy["benchmark_cagr"] is None
    assert missing_spy["annualized_difference"] is None

    too_short = summarize(
        [
            {"session": "2025-01-01", "equity": "100", "benchmark": "100"},
            {"session": "2025-12-31", "equity": "120", "benchmark": "110"},
        ]
    )
    assert too_short["cagr"] is None
    assert too_short["benchmark_cagr"] is None
    assert too_short["annualized_difference"] is None


def test_requested_end_beyond_dataset_rejected(history):
    with pytest.raises(ResearchError, match="coverage"):
        run(
            history, "momentum", date(2024, 8, 1), date(2025, 2, 3), D(100000), Policy()
        )


def test_exact_momentum_horizon_excludes_latest_21_returns():
    days = calendar.sessions(date(2023, 1, 3), date(2024, 6, 28))[-253:]
    rows = tuple(
        Bar("ABC", day, *([D(100) * D("1.001") ** index] * 4), 10000)
        for index, day in enumerate(days)
    )
    dataset = Dataset(
        "d",
        "Known compounding",
        "imported",
        1,
        {"ABC": rows},
        {"ABC": "A"},
        "fixture",
        "hash",
    )
    ranked, excluded = rank(dataset, "momentum", days[-1])
    assert excluded == []
    assert ranked[0].score == pytest.approx(float(D("1.001") ** 231 - 1), abs=1e-12)
    low_vol, _ = rank(dataset, "low_volatility", days[-1])
    assert abs(low_vol[0].score) < 1e-14


def test_full_engine_split_dividend_and_pay_date_preserve_economic_value(monkeypatch):
    days = calendar.sessions(date(2025, 1, 13), date(2025, 1, 17))
    rows = [Bar("ABC", day, *([D(100)] * 4), 1000) for day in days[:2]]
    rows += [
        Bar("ABC", days[2], *([D(49)] * 4), 1000, D(2), D(1), days[3]),
        Bar("ABC", days[3], *([D(49)] * 4), 1000),
        Bar("ABC", days[4], *([D(49)] * 4), 1000),
    ]
    dataset = Dataset(
        "d",
        "Corporate actions",
        "imported",
        1,
        {"ABC": tuple(rows)},
        {"ABC": "A"},
        "fixture",
        "hash",
    )
    monkeypatch.setattr(
        "aperture.backtest.rank", lambda *args: ([RankedStock("ABC", 1, "A")], [])
    )
    result = run(
        dataset,
        "momentum",
        days[0],
        days[-1],
        D(1000),
        Policy(
            positions=1,
            max_weight=D(1),
            sector_cap=D(1),
            cash_reserve=D(0),
            fee_bps=D(0),
            slippage_bps=D(0),
        ),
    )
    assert all(D(row["equity"]) == 1000 for row in result["curve"])
    assert D(result["curve"][2]["receivable"]) > 0
    assert D(result["curve"][3]["receivable"]) == 0
    assert D(result["curve"][3]["cash"]) > D(result["curve"][2]["cash"])


def test_profitable_liquidity_leaders_require_both_signals_and_one_class(history):
    day = date(2024, 8, 30)

    def bar_series(symbol, volume, rising=True):
        rows = []
        for place, bar in enumerate(history.bars["ABC"]):
            value = bar.close if rising else D(200) - D(place) / 10
            rows.append(
                replace(
                    bar,
                    symbol=symbol,
                    volume=volume,
                    open=value,
                    high=value,
                    low=value,
                    close=value,
                )
            )
        return tuple(rows)

    def income(cik, amount):
        return [
            {
                "cik": cik,
                "accession": cik + "-24-000001",
                "net_income": str(amount),
                "end": "2023-12-31",
                "filed": "2024-02-01",
                "available_at": calendar.available_time(date(2024, 2, 2)).isoformat(),
            }
        ]

    data = replace(
        history,
        bars={
            "A": bar_series("A", 200),
            "B": bar_series("B", 300),
            "C": bar_series("C", 500),
            "D": bar_series("D", 800, rising=False),
        },
        annual_income={
            "A": income("0000000001", 100),
            "B": income("0000000001", 100),
            "C": income("0000000002", -1),
            "D": income("0000000003", 200),
        },
    )
    audit = {}
    ranked, excluded = rank(
        data, "profitable_liquidity_leaders", day, factor_audit=audit
    )
    assert [stock.symbol for stock in ranked] == ["B"]
    assert {row["symbol"] for row in excluded} == {"A", "C", "D"}
    assert audit["factors"]["annual_net_income"] == {
        "positive": 3,
        "nonpositive": 1,
        "unavailable": 0,
    }


def test_calendar_year_returns_carry_prior_close_into_partial_year():
    curve = [
        {"session": "2024-03-01", "equity": "100", "benchmark": "100"},
        {"session": "2024-12-31", "equity": "125", "benchmark": "120"},
        {"session": "2025-01-02", "equity": "110", "benchmark": "105"},
        {"session": "2025-03-01", "equity": "150", "benchmark": "132"},
    ]
    first, second = calendar_year_returns(curve)
    assert first["difference"] == 0.05
    assert (second["start"], second["end"]) == ("2024-12-31", "2025-03-01")
    assert second["return"] == 0.2
    assert second["benchmark_return"] == 0.1
    assert second["difference"] == 0.1


@pytest.mark.parametrize(
    "identifier", ["session_strength_liquidity", "earnings_market_regime"]
)
def test_annual_research_requires_spy_inputs_at_decision(history, identifier):
    day = date(2024, 8, 30)
    market = tuple(
        replace(bar, symbol="SPY", available_at=bar.available_at + timedelta(days=1))
        if bar.session == day
        else replace(bar, symbol="SPY")
        for bar in history.bars["ABC"]
    )
    data = replace(
        history, bars={**history.bars, "SPY": market}, annual_income={"ABC": []}
    )
    with pytest.raises(ResearchError, match="complete SPY sessions"):
        rank(data, identifier, day)


@pytest.mark.parametrize(
    "start,first,entry,second,spy",
    [
        ("2024-03-26", "2024-03-28", "2024-04-01", "2024-04-05", "2024-03-27"),
        ("2024-08-27", "2024-08-30", "2024-09-03", "2024-09-06", "2024-08-28"),
        ("2024-08-30", "2024-08-30", "2024-09-03", "2024-09-06", "2024-09-03"),
    ],
)
def test_weekly_earnings_initialization_retains_only_week_end_decisions(
    history, monkeypatch, start, first, entry, second, spy
):
    seen = []

    class Tracker:
        def decision(self, day, policy, incumbents, *, current_weights):
            seen.append((str(day), set(incumbents), set(current_weights)))
            return (
                [RankedStock("ABC", 1, "Industrials", {})],
                [],
                {"ABC": D(".04")},
                [],
                {},
            )

    monkeypatch.setattr("aperture.backtest.weekly_model", lambda *_: Tracker())
    ds = replace(
        history,
        bars={
            **history.bars,
            "SPY": tuple(replace(b, symbol="SPY") for b in history.bars["ABC"]),
        },
    )
    result = run(
        ds,
        EARNINGS_WEIGHTED_DIVERSIFICATION,
        date.fromisoformat(start),
        calendar.next_session(date.fromisoformat(second)),
        D(10000),
        Policy(),
    )
    assert seen == [(first, set(), set()), (second, {"ABC"}, {"ABC"})]
    assert result["entry"]["strategy"] == entry and result["entry"]["spy"] == spy
    assert result["entry"]["initial_cash_sessions"] == len(
        calendar.sessions(date.fromisoformat(start), date.fromisoformat(first))
    )

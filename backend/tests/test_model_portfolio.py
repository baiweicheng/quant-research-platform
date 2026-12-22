from datetime import date
from decimal import Decimal as D

import pytest
from aperture.domain import Bar, ResearchError
from aperture.model_portfolio import simulate


def test_same_start_split_open_rebalance_flows_and_dividend():
    days = ["2026-10-30", "2026-11-02", "2026-11-03", "2026-11-04"]
    rows = [
        {"session": day, "account_equity": "1000", "net_external_flow": flow}
        for day, flow in zip(days, ["0", "100", "-10", "0"], strict=True)
    ]

    def bar(i, price, close, split=1, dividend=0):
        return Bar(
            "A",
            date.fromisoformat(days[i]),
            D(price),
            D(max(price, close)),
            D(min(price, close)),
            D(close),
            1000,
            D(split),
            D(dividend),
            date.fromisoformat(days[i]) if dividend else None,
        )

    prices = {
        "A": dict(
            zip(
                days,
                [
                    bar(0, 100, 100),
                    bar(1, 50, 60, 2),
                    bar(2, 59, 59, 1, 1),
                    bar(3, 59, 55),
                ],
                strict=True,
            )
        )
    }
    held = {"A": D(2)}
    targets = {days[1]: {"A": D(".5")}, days[3]: {}}
    result = simulate(rows, held, targets, prices, dividends=True)
    assert result == [1, D("1.1"), D("1.1"), D("1.1")]
    assert (
        simulate(rows, held, targets, prices, dividends=False)[-1]
        == D("1.1") * 1190 / 1200
    )
    assert held == {"A": D(2)}
    rows[2]["net_external_flow"] = "-800"
    with pytest.raises(ResearchError, match="withdrawal"):
        simulate(rows, held, targets, prices, dividends=True)
    with pytest.raises(ResearchError, match="Missing A"):
        simulate(rows, held, targets, {}, dividends=True)


def test_latest_strategy_skips_recovery_and_holds_gaps(tmp_path, monkeypatch):
    from aperture import calendar, model_portfolio, paper
    from aperture.staged import VERSION
    from aperture.store import Store

    store = Store(tmp_path / "comparison.sqlite")
    days = [str(d) for d in calendar.sessions(date(2026, 10, 23), date(2026, 11, 9))]
    report = {
        "start": days[0],
        "end": days[-1],
        "available": True,
        "account_key": "only",
        "curve": [
            {
                "session": d,
                "equity": "100",
                "benchmark": "100",
                "account_equity": "100",
                "net_external_flow": "0",
            }
            for d in days
        ],
    }
    store.set_preference("paper_snapshot", {"account_key": "only"})
    store.set_preference("paper_performance", report)

    def review(index, version, **kwargs):
        return {
            "account_key": "only",
            "id": f"review-{index}-{version}-{len(kwargs)}",
            "strategy": {"id": "test", "name": "Test", "version": version},
            "decision_session": days[index],
            "execute_session": days[index + 1],
            "config": {"execution_version": VERSION},
            "targets": [],
            "account": {"positions": []},
            **kwargs,
        }

    history = [
        review(10, "3", account_key="other"),
        review(5, "2", recovery_of="first"),
        review(5, "2"),
        review(5, "1"),
        review(0, "1"),
    ]
    monkeypatch.setattr(paper, "plans", lambda _: history)
    result = model_portfolio.compare(store)
    assert result["version"] == "2"
    assert result["windows"]["All"]["start"] == "2026-10-30"
    assert result["windows"]["All"]["without_dividends_return"] == 0
    assert result["reviews"] == ["2026-11-02"]
    assert result["missing"] == ["2026-11-09"]
    history.insert(0, review(10, "2", factor_coverage={"hold": True}))
    # Hold week weights are for reference. A fictitious listing is not traded.
    history[0]["targets"] = [{"symbol": "XYZ", "weight": ".04"}]
    history[0]["asset_ids"] = {"XYZ": "asset-XYZ"}
    result = model_portfolio.compare(store)
    assert not result["missing"] and len(result["reviews"]) == 2
    report["curve"].pop(-2)
    store.set_preference("paper_performance", report)
    with pytest.raises(ResearchError, match="missing"):
        model_portfolio.compare(store)

from decimal import Decimal as D

import pytest
from aperture import model_gap, model_portfolio
from aperture.store import Store
from test_performance_monitor import synthetic


@pytest.mark.parametrize("live", [False, True])
def test_gap_periods(tmp_path, monkeypatch, live):
    store = Store(tmp_path / "test.sqlite")
    if live:
        store = store.live()
    prices = synthetic(store)
    monkeypatch.setattr(model_portfolio, "verified_prices", lambda *_: prices)
    report = model_portfolio.compare(store)
    assert not report["gap_issue"]
    for w in report["windows"].values():
        if "model_return" in w:
            assert sum(w["gap"].values()) == pytest.approx(
                w["metrics"]["return"] - w["model_return"]
            )
            assert w["gap"]["residual"] == pytest.approx(0, abs=1e-12)
    g = report["windows"]["All"]["gap"]
    assert (
        (g["fees"] < 0 and g["fills"] < 0 and g["dividends"] > 0)
        if live
        else all(abs(v) < 1e-12 for v in g.values())
    )
    name = "paper_equity_archive_" + report["account_key"]
    archive = store.preference(name)
    del archive["activities"]["first"]["price"]
    store.set_preference(name, archive)
    incomplete = model_portfolio.compare(store)
    assert incomplete["gap_issue"] and "gap" not in incomplete["windows"]["All"]


def test_linking_flow_and_incomplete():
    rows = [
        {"equity": "100", "model": "1"},
        {"equity": "110", "model": "1.2"},
        {"equity": "121", "model": "1.26"},
    ]
    linked = model_gap.link(rows, [{"incomplete": D("-.1")}, {"fees": D(".05")}], 0)
    assert linked == pytest.approx({"incomplete": -0.105, "fees": 0.055, "residual": 0})
    assert model_gap.link(rows, [{}, {"fees": D(".05")}], 1)["fees"] == pytest.approx(
        0.05
    )


@pytest.mark.parametrize(
    "size, attributed", [(0, "incomplete"), (2, "incomplete"), (4, "cash")]
)
def test_incomplete_exposure_is_not_counted_again_as_cash(size, attributed):
    from types import SimpleNamespace

    rows = [{"session": "before", "account_equity": "100"}, {"session": "after"}]
    trace = {"after": {"prior": D(100), "before": {}, "after": {"X": D(5)}}}
    prices = {"X": {"after": SimpleNamespace(open=D(10), close=D(12))}}
    orders = (
        [{"symbol": "X", "qty": str(size), "price": "10.25", "side": "buy"}]
        if size
        else []
    )
    changes = {"after": {"X"} if size < 4 else set()}
    (effect,) = model_gap.daily(rows, {}, {"after": orders}, prices, trace, {}, changes)
    assert effect[attributed] == D((size - 5) * 2) / 100
    assert effect["fills"] == -D(size) / 400
    assert sum(effect.values()) == effect[attributed] + effect["fills"]

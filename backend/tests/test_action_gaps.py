"""Incomplete terms and missing ex-date quotes in fictional provider histories."""

from datetime import date
from decimal import Decimal as D

import numpy as np
import pytest
from aperture import anchor_strategies as anchors
from aperture.domain import COMBINED_YIELD, Portfolio, ResearchError
from aperture.lifecycles import complete_consideration
from aperture.reference_signals import ordinary_cash
from aperture.research_data import blocked_inputs, download, security_events
from test_dated_research import payload, vendor  # noqa: F401

DAY = date(2017, 1, 12)


def capture(fixture, kind, events, end=None, base=None):
    store, provider, state = fixture
    state["events"] = {kind: events}
    if end:
        state["latest"] = end
    result = download(
        store, payload(str(state["latest"])), lambda *_: None, provider, base=base
    )
    return store.dataset(result["id"])


@pytest.mark.parametrize("kind", ["stock_mergers", "stock_and_cash_mergers"])
@pytest.mark.parametrize("field", ["acquirer_rate", "acquiree_rate"])
@pytest.mark.parametrize("value", [None, "0", "-1", "NaN", "bogus"])
def test_incomplete_native_stock_terms(vendor, kind, field, value):  # noqa: F811
    terms = {
        "id": "swap",
        "acquirer_symbol": "NEW",
        "acquiree_symbol": "ABC",
        "acquirer_rate": "0.5",
        "acquiree_rate": "2",
        "effective_date": str(DAY),
        "process_date": str(DAY),
        "payable_date": "2017-01-24",
    }
    if kind == "stock_and_cash_mergers":
        terms["cash_rate"] = "2.5"
    if value is None:
        del terms[field]
    else:
        terms[field] = value
    ds = capture(vendor, kind, [terms])
    event = next(e for e in ds.metadata["corporate_actions"] if e["id"] == "swap")
    assert any(field in issue["reason"] for issue in ds.metadata["input_issues"])
    assert event["source_record"].get(field) == value
    for mode in ("ex_date", "pay_date"):
        assert blocked_inputs(ds, {"ABC"}, DAY, DAY, mode) == {"ABC"}
        for original in [
            event,
            dict(event, ratio="0.5"),
            dict(event, ratio="0.5", reviewed_market_timing={"ratio": "0.5"}),
        ]:
            assert not complete_consideration(original)
            portfolio = Portfolio(D(0), {"ABC": D(10)})
            with pytest.raises(ResearchError, match="incomplete"):
                security_events(
                    portfolio, DAY, [original], {"NEW": ds.bars["NEW"][-1]}, mode
                )
            assert portfolio.positions == {"ABC": D(10)} and not portfolio.receivables


@pytest.mark.parametrize("kind", ["stock_mergers", "stock_and_cash_mergers"])
def test_ratio_must_equal_source(kind):
    event = {
        "kind": kind,
        "source": "ABC",
        "target": "NEW",
        "ratio": "0.25",
        "effective": str(DAY),
        "pay_date": "2017-01-24",
        "cash": "3" if kind.startswith("stock_and") else "0",
        "source_record": {
            "acquirer_rate": ".5",
            "acquiree_rate": "2",
            "cash_rate": "3",
        },
    }
    assert complete_consideration(event)
    for mode in ("pay_date", "ex_date"):
        portfolio = Portfolio(D(0), {"ABC": D(10)})
        security_events(portfolio, DAY, [event], {"NEW": object()}, mode)
        assert portfolio.positions == {"NEW": D("2.5")}
        assert portfolio.receivables == (
            [(date(2017, 1, 24), D(30))] if kind.startswith("stock_and") else []
        )
    assert not complete_consideration(dict(event, ratio=".5"))
    assert not complete_consideration(dict(event, ratio="NaN"))
    assert not complete_consideration(dict(event, source_record=None))
    assert not complete_consideration(
        dict(event, source_record={}, reviewed_evidence={"ratio": ".25"})
    )


@pytest.mark.parametrize(
    "flags,ordinary",
    [
        ((False, True), None),
        ((True, False), None),
        ((False, False), 20),
        ((True, True), 0),
        ((None, False), None),
    ],
)
def test_duplicate_entitlement(vendor, monkeypatch, flags, ordinary):  # noqa: F811
    terms = {
        "symbol": "ABC",
        "ex_date": str(DAY),
        "process_date": str(DAY),
        "record_date": "2017-01-16",
        "payable_date": "2017-01-24",
        "currency": "USD",
        "rate": "20",
    }
    rows = [
        dict(terms, id=str(i), cusip=str(i) * 9, special=flag)
        for i, flag in enumerate(flags, 1)
    ]
    ds = capture(vendor, "cash_dividends", rows)
    for snapshot in (
        ds,
        capture(vendor, "cash_dividends", rows[::-1]),
        capture(vendor, "cash_dividends", rows, date(2017, 2, 10), ds),
    ):
        b = next(b for b in snapshot.bars["ABC"] if b.session == DAY)
        assert b.research_dividend == b.dividend == 20
        assert b.ordinary_dividend == ordinary
        monkeypatch.setattr(
            anchors, "dated_labels", lambda *_: {"ABC": ("Energy", "0000001234")}
        )
        m = anchors.AnchorStrategy(snapshot, COMBINED_YIELD)
        u = anchors.Universe(m, DAY)
        m.filings = {
            u.ids["ABC"]: [
                {
                    "end": "2015-12-31",
                    "filed": "2016-02-12",
                    "available_at": "2016-02-12T21:00:00+00:00",
                    "accession": "one",
                    "net_income": 400,
                    "eps": 4,
                    "assets": 100,
                    "beginning_assets": 100,
                }
            ]
        }
        size, yields = u.scores(DAY, True)
        assert ("ABC" in size and "ABC" in yields) == (ordinary is not None)
        assert u.audit["complete_filings"] == int(ordinary is not None)
        if ordinary is None:
            assert np.isnan(ordinary_cash(b, 1))
            assert snapshot.metadata["dividend_conflicts"][0]["ids"] == ["1", "2"]


@pytest.mark.parametrize(
    "process,adjusted,expected",
    [("2016-03-01", "50", 2), ("2017-04-10", "50", None), ("2016-03-01", "100", None)],
)
def test_missing_split_day(vendor, monkeypatch, process, adjusted, expected):  # noqa: F811
    _, v, x = vendor
    d = "2016-03-01"
    end = date(2017, 4, 13)
    x["missing"] = ("ABC", d)
    orig = v.pages

    def pages(path, query, key):
        out = orig(path, query, key)
        for page in out:
            for row in page.get("bars", {}).get("ABC", []):
                price = (
                    "50"
                    if row["t"][:10] >= d
                    else (adjusted if query.get("adjustment") == "split" else "100")
                )
                row.update(o=price, c=price, h=price, l=price)
        return out

    v.pages = pages
    event = {
        "id": "split",
        "symbol": "ABC",
        "ex_date": d,
        "process_date": process,
        "new_rate": 2,
        "old_rate": 1,
    }
    ds = capture(vendor, "forward_splits", [event], end)
    row = {
        "start": "2015-01-01",
        "end": "2015-12-31",
        "filed": "2016-02-12",
        "available_at": "2016-02-12T21:00:00+00:00",
        "accession": "a",
        "net_income": 400,
        "eps": 4,
        "assets": 100,
        "beginning_assets": 100,
    }
    monkeypatch.setattr(
        anchors, "dated_labels", lambda *_: {"ABC": ("Energy", "0000001234")}
    )
    for snapshot in (
        ds,
        capture(vendor, "forward_splits", [event], date(2017, 4, 21), ds),
    ):
        assert all(str(b.session) != d for b in snapshot.bars["ABC"])
        m = anchors.AnchorStrategy(snapshot, COMBINED_YIELD)
        for decision, eps in [
            (date(2017, 4, 7), expected),
            (date(2017, 4, 13), 2 if adjusted == "50" else None),
        ]:
            assert not blocked_inputs(
                snapshot, {"ABC"}, m.days[m.index[decision] - 252], decision, "signals"
            )
            u = anchors.Universe(m, decision)
            m.filings = {u.ids["ABC"]: [row]}
            size, _ = u.scores(decision, True)
            if eps is None:
                assert "ABC" not in size and u.audit["complete_filings"] == 0
                with pytest.raises(ResearchError, match="No complete"):
                    m.sleeves(anchors.Universe(m, decision), decision)
            else:
                col = m.columns["ABC"]
                basis = m.split_close[u.t, col] / m.close[u.t, col]
                assert 4 * m.split_basis[m.index[date(2016, 2, 12)], col] / basis == eps
                assert "ABC" in size and u.audit["complete_filings"] == 1


def test_old_payout_history_requires_revalidation(monkeypatch):
    from aperture import reference_signals as signals
    from aperture.research_data import VERSION

    monkeypatch.setattr(signals, "require_market_coverage", lambda *_: None)
    monkeypatch.setattr(signals.annual_signal_data, "require_coverage", lambda *_: None)
    for legacy in (
        "dated-research-inputs-v9-reviewed-security-events",
        "dated-research-inputs-v10-ordinary-dividends",
    ):
        with pytest.raises(ResearchError, match="Update the dataset"):
            signals.require_coverage(
                "imported", {"normalizer_version": legacy}, DAY, COMBINED_YIELD
            )
    signals.require_coverage(
        "imported", {"normalizer_version": VERSION}, DAY, COMBINED_YIELD
    )

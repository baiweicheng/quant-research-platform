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
                    "share_pair": {
                        "prior": "100",
                        "current": "100",
                        "tag": "CommonStockSharesOutstanding",
                    },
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
                    else (
                        adjusted
                        if query.get("adjustment") == "split"
                        and x["events"].get("forward_splits")
                        else "100"
                    )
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
    old = capture(vendor, "forward_splits", [], date(2017, 4, 7))
    updated = capture(vendor, "forward_splits", [event], end, old)
    ds = capture(vendor, "forward_splits", [event], end)
    assert updated.metadata["share_actions"] == ds.metadata["share_actions"]
    assert updated.bars == ds.bars
    assert not vendor[0].dataset(old.id).metadata["share_actions"]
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
        "share_pair": {
            "prior": "100",
            "current": "100",
            "tag": "CommonStockSharesOutstanding",
        },
    }
    monkeypatch.setattr(
        anchors, "dated_labels", lambda *_: {"ABC": ("Energy", "0000001234")}
    )
    for snapshot in (
        ds,
        updated,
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
    for legacy in (
        "dated-research-inputs-v9-reviewed-security-events",
        "dated-research-inputs-v10-ordinary-dividends",
        "dated-research-inputs-v11-verified-actions",
    ):
        with pytest.raises(ResearchError, match="Update the dataset"):
            signals.require_coverage(
                "imported", {"normalizer_version": legacy}, DAY, COMBINED_YIELD
            )
    signals.require_coverage(
        "imported",
        {
            "normalizer_version": VERSION,
            signals.annual_signal_data.PROVIDER: {
                "through": str(DAY),
                "version": signals.annual_signal_data.VERSION,
            },
        },
        DAY,
        COMBINED_YIELD,
    )


@pytest.mark.parametrize("kind", ["stock_mergers", "stock_and_cash_mergers"])
@pytest.mark.parametrize("denominator", ["2", None])
def test_refresh_rechecks_old_merger_terms(vendor, kind, denominator):  # noqa: F811
    terms = {
        "id": "swap",
        "acquirer_symbol": "NEW",
        "acquiree_symbol": "ABC",
        "acquirer_rate": ".5",
        "acquiree_rate": "1",
        "effective_date": str(DAY),
        "process_date": str(DAY),
        "payable_date": "2017-01-24",
    }
    if kind == "stock_and_cash_mergers":
        terms["cash_rate"] = "3"
    base = capture(vendor, kind, [terms])
    if denominator:
        terms["acquiree_rate"] = denominator
    else:
        del terms["acquiree_rate"]
    updated = capture(vendor, kind, [terms], date(2017, 2, 10), base)
    clean = capture(vendor, kind, [terms])
    assert updated.metadata["corporate_actions"] == clean.metadata["corporate_actions"]
    assert updated.metadata["input_issues"] == clean.metadata["input_issues"]
    original = vendor[0].dataset(base.id).metadata["corporate_actions"]
    for events, qty in [
        (original, 5),
        (updated.metadata["corporate_actions"], 2.5 if denominator else None),
    ]:
        p = Portfolio(D(0), {"ABC": D(10)})
        security_events(p, date(2017, 1, 11), events, {}, "ex_date")
        assert p.positions == {"ABC": D(10)}
        if qty:
            security_events(p, DAY, events, {"NEW": object()}, "ex_date")
            assert p.positions == {"NEW": D(qty)}
        else:
            with pytest.raises(ResearchError, match="incomplete"):
                security_events(p, DAY, events, {"NEW": object()}, "ex_date")
            assert p.positions == {"ABC": D(10)}


def test_refresh_conflict_then_withdrawal_and_reordered_evidence(vendor):  # noqa: F811
    a = {
        "symbol": "ABC",
        "ex_date": str(DAY),
        "process_date": str(DAY),
        "payable_date": "2017-01-24",
        "id": "a",
        "cusip": "111111111",
        "special": False,
        "rate": "20",
    }
    b = dict(a, id="b", cusip="222222222", special=True)
    base = capture(vendor, "cash_dividends", [a])
    conflict = capture(vendor, "cash_dividends", [a, b], date(2017, 2, 10), base)
    clean = capture(vendor, "cash_dividends", [a, b])
    assert conflict.bars == clean.bars
    assert conflict.metadata["update"]["action_history_rebuilt"]
    assert conflict.metadata["update"]["parent_dataset_id"] == base.id
    assert conflict.metadata["series_id"] == base.metadata["series_id"]
    assert conflict.revision == base.revision + 1
    assert (
        conflict.metadata["dividend_conflicts"] == clean.metadata["dividend_conflicts"]
    )
    reordered = capture(vendor, "cash_dividends", [b, a], date(2017, 2, 17), conflict)
    assert reordered.metadata["update"]["overlap_start"] == "2017-01-31"
    restored = capture(vendor, "cash_dividends", [a], date(2017, 2, 24), reordered)
    for ds, ordinary in (
        (base, 20),
        (conflict, None),
        (reordered, None),
        (restored, 20),
    ):
        bar = next(b for b in vendor[0].dataset(ds.id).bars["ABC"] if b.session == DAY)
        assert (
            bar.dividend == bar.research_dividend == 20
            and bar.ordinary_dividend == ordinary
        )


def test_late_disagreement_respects_publication_and_next_update(vendor):  # noqa: F811
    from aperture.reference_signals import WeeklyMarket

    a = {
        "symbol": "ABC",
        "ex_date": str(DAY),
        "process_date": str(DAY),
        "payable_date": "2017-01-24",
        "id": "a",
        "cusip": "111111111",
        "special": False,
        "rate": "20",
    }
    b = dict(
        a,
        id="b",
        cusip="222222222",
        special=True,
        process_date="2017-02-06",
        available_at="2017-02-07T21:16:00+00:00",
    )
    base = capture(vendor, "cash_dividends", [a])
    changed = capture(vendor, "cash_dividends", [b, a], date(2017, 2, 10), base)
    next_update = capture(vendor, "cash_dividends", [a, b], date(2017, 2, 17), changed)
    for ds in (base, changed, next_update):
        m = WeeklyMarket(ds)
        col = m.columns["ABC"]

        def payouts(d, m=m, col=col):
            return m.payouts_at(m.index[d], [col]).sum()

        assert payouts(date(2017, 2, 3)) == 20
        if ds is not base:
            assert payouts(date(2017, 2, 7)) == 20
            assert np.isnan(payouts(date(2017, 2, 8)))


def test_reviewed_special_dividend_process_dates_are_one_payment():
    from aperture.research_data import distributions

    row = {
        "id": "one",
        "symbol": "RKT",
        "kind": "cash_dividends",
        "cusip": "77311W101",
        "special": True,
        "rate": "0.8",
        "process_date": "2025-03-20",
    }
    second = dict(row, id="two", process_date="2025-04-03")
    signature = ("RKT", date(2025, 3, 20), D(".80"), "2025-03-20", "2025-04-03")
    for group in ([row, second], [second, row], [row], [second]):
        aside = {}
        ((_, _, payment),) = distributions({signature: group}, aside, [])
        assert payment["special"] and D(payment["rate"]) == D(".80")
        if len(group) > 1:
            assert (
                aside["two"]["duplicate_of"] == "one"
                and "sec.gov" in aside["two"]["basis"]
            )
    different = (signature[0], signature[1], D(".81"), *signature[3:])
    with pytest.raises(ResearchError, match="ambiguous duplicate"):
        list(distributions({different: [row, second]}, {}, []))


def test_changed_evidence_keeps_identity_guard_and_is_atomic(vendor):  # noqa: F811
    store, api, state = vendor
    base = capture(vendor, "cash_dividends", [])
    n = len(store.datasets())
    terms = [
        {
            "symbol": "ABC",
            "rate": "20",
            "ex_date": str(DAY),
            "id": "new",
            "special": False,
        }
    ]
    state["identity"] = "new-listing"
    with pytest.raises(ResearchError, match="identity changed"):
        capture(vendor, "cash_dividends", terms, date(2017, 2, 10), base)
    state["identity"] = "ABC-v1"
    original = api.pages

    def interrupt(path, query, key):
        if (
            key == "bars"
            and query["start"].startswith("2016-01-04")
            and query.get("adjustment") == "split"
        ):
            raise ResearchError("historical adjusted prices unavailable")
        return original(path, query, key)

    api.pages = interrupt
    with pytest.raises(ResearchError, match="historical adjusted"):
        capture(vendor, "cash_dividends", terms, base=base)
    assert len(store.datasets()) == n and store.dataset(base.id).bars == base.bars


@pytest.mark.parametrize("cusip", ["123456789", None])
def test_equal_dividend_terms_with_distinct_ids_block_ambiguous_income(vendor, cusip):  # noqa: F811
    original = {
        "id": "one",
        "symbol": "ABC",
        "ex_date": str(DAY),
        "record_date": "2017-01-16",
        "payable_date": "2017-01-24",
        "process_date": str(DAY),
        "rate": "0.80",
        "cusip": cusip,
        "special": False,
    }
    for group, blocked, amount in [
        ([original, original], False, ".80"),
        ([original, dict(original, id="two", process_date="2017-01-24")], True, "0"),
        ([original, dict(original, id="two", rate=".40")], False, "1.20"),
    ]:
        ds = capture(vendor, "cash_dividends", group)
        bar = next(b for b in ds.bars["ABC"] if b.session == DAY)
        assert bar.dividend == bar.research_dividend == D(amount)
        for mode in ("signals", "ex_date", "pay_date"):
            assert bool(blocked_inputs(ds, {"ABC"}, DAY, DAY, mode)) == blocked
        if blocked:
            assert "ambiguous duplicate" in ds.metadata["unavailable_symbols"]["ABC"]


def test_recipient_dividend_history_is_queried_and_revalidated(vendor, monkeypatch):  # noqa: F811
    store, api, state = vendor
    original = api.pages
    dividend = {
        "id": "income",
        "symbol": "NEW",
        "ex_date": "2017-01-17",
        "process_date": "2017-01-17",
        "payable_date": "2017-01-24",
        "rate": ".80",
        "special": False,
    }

    def pages(path, query, key):
        if key == "corporate_actions":
            symbols = query["symbols"].split(",")
            state["events"] = {}
            if "ABC" in symbols and not state.get("withdrawn"):
                state["events"]["stock_mergers"] = [
                    {
                        "id": "swap",
                        "acquirer_symbol": "NEW",
                        "acquiree_symbol": "ABC",
                        "acquirer_rate": "1",
                        "acquiree_rate": "1",
                        "effective_date": str(DAY),
                        "process_date": str(DAY),
                    }
                ]
            if "NEW" in symbols:
                state["events"]["cash_dividends"] = [dividend]
        return original(path, query, key)

    monkeypatch.setattr(api, "pages", pages)

    def read(base=None):
        result = download(
            store, payload(str(state["latest"])), lambda *_: None, api, base=base
        )
        ds = store.dataset(result["id"])
        assert "NEW" in ds.metadata["action_symbols"] and ds.metadata[
            "dependency_symbols"
        ] == ["NEW"]
        b = next(b for b in ds.bars["NEW"] if str(b.session) == "2017-01-17")
        assert b.dividend == b.research_dividend == D(dividend["rate"])
        return ds

    ds = read()
    state["latest"] = date(2017, 2, 17)
    dividend["rate"] = "1.25"
    updated = read(ds)
    assert updated.metadata["update"]["action_history_rebuilt"]
    assert updated.bars == read().bars

    # Even if the conversion is withdrawn, retained quotes remain covered
    # and cannot widen the primary universe.
    state["withdrawn"] = True
    dividend["rate"] = "1.50"
    carried = read(updated)
    assert carried.metadata["update"]["action_history_rebuilt"]
    assert "NEW" not in carried.metadata["custom_symbols"]


def test_ford_regular_and_supplemental_payments_require_reviewed_terms():
    from aperture.research_data import (
        distributions,
        dividend_signature,
        ordinary_amount,
    )
    from test_dated_research import bar

    day = date(2025, 2, 18)
    normal = {
        "symbol": "F",
        "kind": "cash_dividends",
        "id": "regular",
        "rate": "0.15",
        "cusip": "345370860",
        "special": False,
        "foreign": False,
        "record_date": str(day),
        "ex_date": str(day),
        "payable_date": "2025-03-03",
        "process_date": "2025-03-03",
    }
    extra = {**normal, "id": "supplemental", "special": True}
    signature = dividend_signature("F", day, normal)
    for group in ([normal, extra], [extra, normal]):
        aside, conflicts = {}, []
        rows = list(distributions({signature: group}, aside, conflicts))
        assert sum(D(r["rate"]) for _, _, r in rows) == D("0.30")
        assert sum(ordinary_amount(bar(day), r, D(r["rate"])) for _, _, r in rows) == D(
            "0.15"
        )
        assert not aside and not conflicts
    for other in (
        {**extra, "special": False},
        {**extra, "special": None},
        {**extra, "foreign": True},
        {**extra, "sub_type": "interest"},
        {**extra, "id": "regular"},
        {**extra, "process_date": "2025-03-04"},
        {**extra, "cusip": ""},
    ):
        with pytest.raises(ResearchError, match="ambiguous duplicate"):
            list(distributions({signature: [normal, other]}, {}, []))
    for key in (("X", *signature[1:]), ("F", day, D("0.16"), *signature[3:])):
        with pytest.raises(ResearchError, match="ambiguous duplicate"):
            list(distributions({key: [normal, extra]}, {}, []))

"""Fictional boundary tests for decisions and next-open accounting."""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D

import numpy as np
import pytest
from aperture import calendar, periodic_income
from aperture.anchor_strategies import AnchorStrategy
from aperture.domain import (
    COMBINED_YIELD,
    Bar,
    Dataset,
    Policy,
    Portfolio,
    ResearchError,
)
from aperture.earnings_weighted_diversification import EarningsWeightedDiversification
from aperture.ledger import apply_actions, rebalance
from aperture.lifecycles import complete_consideration
from aperture.reference_signals import ordinary_cash
from aperture.research_data import download, security_events
from test_anchor_strategies import prepared  # noqa: F401
from test_dated_research import payload, vendor  # noqa: F401
from test_price_volume_strategies import END


@pytest.mark.parametrize("special,expected", [(True, 1), (False, 21), (None, None)])
def test_ordinary_and_economic_cash_roundtrip(vendor, special, expected):  # noqa: F811
    s, p, state = vendor
    day = date(2017, 1, 12)
    terms = {
        "symbol": "ABC",
        "ex_date": str(day),
        "process_date": str(day),
        "payable_date": "2017-01-24",
        "currency": "USD",
    }
    event = dict(terms, id="b", rate=20)
    if special is not None:
        event["special"] = special
    state["events"] = {
        "cash_dividends": [dict(terms, id="a", rate=1, special=False), event]
    }
    saved = download(s, payload(), lambda *_: None, p)
    b = next(b for b in s.dataset(saved["id"]).bars["ABC"] if b.session == day)
    assert b.research_dividend == b.dividend == 21
    assert b.ordinary_dividend == expected
    if expected is None:
        assert np.isnan(ordinary_cash(b, 2))
    else:
        assert ordinary_cash(b, 2) == expected * 2
    assert (
        apply_actions(Portfolio(D(0), {"ABC": D(10)}), day, {"ABC": b}, "ex_date")
        == 210
    )
    assert np.isnan(ordinary_cash(replace(b, ordinary_dividend=None), 1))


@pytest.mark.parametrize("cash", [None, "0", "2.5"])
def test_mixed_merger_requires_both_legs_on_import(vendor, cash):  # noqa: F811
    s, p, state = vendor
    day = date(2017, 1, 12)
    event = {
        "id": "conversion",
        "acquiree_symbol": "ABC",
        "acquirer_symbol": "NEW",
        "acquirer_rate": ".5",
        "acquiree_rate": "1",
        "effective_date": str(day),
        "process_date": str(day),
        "payable_date": "2017-01-24",
    }
    if cash is not None:
        event["cash_rate"] = cash
    state["events"] = {"stock_and_cash_mergers": [event]}
    saved = download(s, payload(), lambda *_: None, p)
    ds = s.dataset(saved["id"])
    conversion = next(
        e for e in ds.metadata["corporate_actions"] if e["id"] == "conversion"
    )
    assert ("cash" in conversion) == (cash is not None)
    for model in ("ex_date", "pay_date"):
        portfolio = Portfolio(D(0), {"ABC": D(10)})
        bars = {"NEW": ds.bars["NEW"][-1]}
        if cash == "2.5":
            security_events(portfolio, day, [conversion], bars, model)
            assert portfolio.positions == {"NEW": D(5)}
            assert portfolio.receivables == [(date(2017, 1, 24), D(25))]
        else:
            assert not complete_consideration({**conversion, "cash": "0"})
            with pytest.raises(ResearchError, match="incomplete"):
                security_events(portfolio, day, [conversion], bars, model)
            assert portfolio.positions == {"ABC": D(10)}


@pytest.mark.parametrize("halted", ["ABC", "NEW"])
def test_zero_volume_cannot_fund_or_consume_a_basket(halted):
    day = date(2017, 1, 12)
    bars = {
        s: Bar(s, day, *([D(100)] * 4), 0 if s == halted else 10)
        for s in ("ABC", "NEW")
    }
    portfolio = Portfolio(D(500), {"ABC": D(10)})
    with pytest.raises(ResearchError, match="zero-volume"):
        rebalance(portfolio, {"NEW": D(".06")}, bars, Policy(), day)
    assert portfolio.cash == 500 and portfolio.positions == {"ABC": D(10)}


def test_joint_coverage_full_denominator_and_exact_boundary(prepared):  # noqa: F811
    from aperture.domain import strategy

    store, _, ready = prepared
    ds = periodic_income.research_dataset(
        store, ready["id"], strategy(COMBINED_YIELD), end=END
    )
    market = AnchorStrategy(ds, COMBINED_YIELD)
    day = END
    from aperture.anchor_strategies import dated_labels

    original = dated_labels(market, market.index[day])
    sources = sorted(set(ds.bars) - {"SPY"})
    symbols = [f"TEST{i}" for i in range(100)]
    labels = {}
    for i, symbol in enumerate(symbols):
        name = sources[i % len(sources)]
        market.columns[symbol] = market.columns[name]
        labels[symbol] = original[name]
    members = [{"symbol": s} for s in symbols]
    market.dataset = replace(
        ds, metadata={"custom_symbols": symbols, "research_exclusions": symbols[:5]}
    )
    from unittest.mock import patch

    with patch("aperture.anchor_strategies.dated_labels", return_value=labels):
        ranked, excluded, targets, _, audit = market.decision(day, Policy(), {})
        assert (audit["roster"], audit["covered"], audit["complete_filings"]) == (
            100,
            95,
            95,
        )
        assert audit["ranked_issuers"] == len(sources)
        assert len({r.components["cik"] for r in ranked}) == len(targets) == 20
        assert len(excluded) == 100 - len(sources)
        assert {
            e["symbol"] for e in excluded if "Same issuer" not in e["reason"]
        } == set(symbols[:5])
        for s in symbols[5:9]:
            labels[s] = (labels[s][0], "unknown")
        with pytest.raises(ResearchError, match="91/100"):
            market.decision(day, Policy(), {})
        market.dataset = replace(
            ds,
            metadata={
                "membership": {
                    "kind": "current",
                    "members": members,
                    "additional_symbols": [],
                    "coverage_start": str(day),
                    "captured_at": calendar.available_time(day).isoformat(),
                },
                "research_exclusions": symbols[:5],
            },
        )
        with pytest.raises(ResearchError, match="91/100"):
            market.decision(day, Policy(), {}, paper_labels=labels)


def income_market(reports):
    days = calendar.sessions(date(2022, 10, 3), date(2023, 12, 29))
    names = [f"T{i}" for i in range(50)]
    bars = {
        s: tuple(
            Bar(
                s, d, *([D(100 + i)] * 4), 1000, available_at=calendar.available_time(d)
            )
            for i, d in enumerate(days)
        )
        for s in [*names, "SPY"]
    }
    report = periodic_income.IncomeReport(
        days[-1] - timedelta(days=60),
        "old",
        "10-Q",
        date(2023, 9, 30),
        date(2023, 7, 1),
        date(2022, 7, 1),
        date(2022, 9, 30),
        "NetIncomeLoss",
        110,
        100,
    )
    annual = {
        s: [
            {
                "end": "2022-12-31",
                "available_at": "2023-02-01",
                "accession": "annual",
                "cik": str(i + 1),
            }
        ]
        for i, s in enumerate(names)
    }
    return Dataset(
        "id",
        "test",
        "imported",
        1,
        bars,
        {s: f"Sector{i % 8}" for i, s in enumerate(names)},
        "test",
        "digest",
        annual_income=annual,
        periodic_income={str(i + 1): [report] for i in range(reports)},
    ), days[-1]


@pytest.mark.parametrize("reports", [30, 49, 50])
def test_ewd_depletion_and_genuine_nondistribution(reports):
    ds, day = income_market(reports)
    model = EarningsWeightedDiversification(ds)
    if reports != 50:
        with pytest.raises(ResearchError, match="95%"):
            model.decision(day, Policy())
        assert not any(model.previous.values())
    else:
        _, _, targets, notes, audit = model.decision(day, Policy())
        assert len(targets) == 20
        assert audit["sleeves"]["payout"]["complete"] == 50
        assert not model.previous["payout"] and any("cash" in note for note in notes)
        assert 0 < sum(targets.values()) <= D(".97") * D(".675")


def test_joint_sleeve_coverage_counts_disjoint_gaps_and_deduplicates_shared_gaps():
    from aperture.earnings_weighted_diversification import check_sleeves

    def sleeve(missing):
        return (
            [],
            [],
            {"ok": D(".05")},
            [],
            {
                "factors": {"periodic_net_income": {"positive": 100, "nonpositive": 0}},
                "pool": 100,
                "usable": 100 - len(missing),
                "pool_unavailable": list(missing),
            },
        )

    results = {
        "earnings_size": sleeve("ABC"),
        "liquidity": sleeve(""),
        "payout": sleeve("DEF"),
    }
    with pytest.raises(ResearchError, match="94/100"):
        check_sleeves(results, 100)
    results["payout"] = sleeve("CDE")
    assert check_sleeves(results, 100) == ([], 95)

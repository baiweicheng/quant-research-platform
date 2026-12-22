from copy import deepcopy
from decimal import Decimal

import pytest
from aperture.trading_reports import review_reports


def batch():
    return {
        "id": "this",
        "state": "prepared",
        "account": {
            "cash": "1000",
            "equity": "10000",
            "positions": [
                {"symbol": "A", "qty": "10", "market_value": "1000"},
                {"symbol": "B", "qty": "20", "market_value": "400"},
                {"symbol": "D", "qty": "76", "market_value": "7600"},
            ],
        },
        "config": {"policy": {"cash_reserve": ".03"}},
        "changes": [
            {"symbol": "A", "side": "sell", "reference_price": "100"},
            {"symbol": "B", "side": "sell", "reference_price": "20"},
            {"symbol": "C", "side": "buy", "reference_price": "50"},
        ],
        "targets": [{"symbol": "C", "weight": ".21"}, {"symbol": "D", "weight": ".76"}],
        "staged_orders": [
            {"client_order_id": "a", "symbol": "A", "side": "sell", "qty": "10"},
            {"client_order_id": "b", "symbol": "B", "side": "sell", "qty": "20"},
            {"client_order_id": "c", "symbol": "C", "side": "buy", "notional": "2100"},
        ],
    }


def receipt(symbol, state, qty, price):
    return {
        "plan_id": "this",
        "client_id": symbol.lower(),
        "symbol": symbol,
        "side": "buy" if symbol == "C" else "sell",
        "state": state,
        "broker": {"filled_qty": qty, "filled_avg_price": price},
    }


def test_reference_gap_partial_largest_sale_and_prefunding():
    p = batch()
    original = deepcopy(p)
    result = review_reports(p, [])
    assert result.keys() == {"cash_stress"}
    stress = result["cash_stress"]
    assert stress["floor"] == "300.00" and stress["largest"] == "A"
    assert stress["cushion"] == "0.00"
    assert {r["kind"]: (r["cash"], r["status"]) for r in stress["scenarios"]} == {
        "reference": ("300.00", "covered"),
        "buy_gap": ("300.00", "covered"),
        "gap": ("230.00", "below"),
        "partial": ("-400.00", "debit"),
        "failed": ("-700.00", "debit"),
        "no_sales": ("-1100.00", "debit"),
    }
    assert stress["buy_gap_cost"] == "100.00"
    assert p == original


def test_only_budgeted_buys_and_reserved_funds_count():
    p = batch()
    p["staged_orders"] = [dict(p["staged_orders"][-1], notional="600")]
    p["deferred_buys"] = [{"symbol": "C", "amount": "1500"}]
    p["account"]["recent_funding_reserve"] = "101"
    stress = review_reports(p, [])["cash_stress"]
    assert stress["cushion"] == "-1.00"
    assert len(stress["scenarios"]) == 2
    assert stress["scenarios"][0] == {
        "kind": "reference",
        "cash": "400.00",
        "status": "below",
    }
    p["staged_orders"] = []
    assert review_reports(p, []) == {}


def test_closed_partial_fills_exits_missed_and_unchanged_holdings():
    p = dict(batch(), state="blocked")
    saved = [
        receipt("A", "filled", "10", "98"),
        receipt("B", "canceled", "5", "21"),
        receipt("C", "filled", "40", "52.5"),
    ]
    original = deepcopy(saved)
    r = review_reports(p, [*saved, dict(saved[0], plan_id="other")])["execution_report"]
    assert not r["pending"] and not r["unknown"]
    assert (r["filled"], r["partial"], r["missed"]) == (2, 1, 0)
    assert (r["buy"], r["sell"], r["net"]) == ("100.00", "15.00", "115.00")
    a = r["allocation"]
    assert a["cash"] == "-15.00"
    assert Decimal(a["weight"]) == Decimal(-15) / 9885
    assert {h["symbol"]: Decimal(h["qty"]) for h in a["holdings"]} == {
        "A": 0,
        "B": 15,
        "C": 40,
        "D": 76,
    }
    assert a["holdings"][0]["symbol"] == "B"
    assert a["holdings"][0]["target"] == "0"
    assert original == saved


def test_open_partial_and_missing_instruction_do_not_count_as_full_fills():
    p = dict(batch(), state="blocked")
    saved = [
        receipt("A", "partially_filled", "2.5", "101"),
        receipt("B", "expired", "0", None),
    ]
    r = review_reports(p, saved)["execution_report"]
    assert r["pending"] and r["partial"] == 1 and r["missed"] == 2
    assert r["net"] == "-2.50"
    assert [row["outcome"] for row in r["rows"]] == ["partial", "missed", "unsent"]
    assert r["allocation"]["cash"] == "1252.50"


@pytest.mark.parametrize(
    "state",
    ["unknown", "replaced", "replacement_pending", "closed_unconfirmed", "submitting"],
)
def test_unverified_receipts_withhold_totals(state):
    r = review_reports(batch(), [receipt("A", state, "3", "100")])["execution_report"]
    assert r["unknown"] and "net" not in r and "allocation" not in r


def test_missing_average_never_implies_a_free_fill_or_breaks_preview():
    r = review_reports(batch(), [receipt("C", "filled", "40", None)])
    assert r["execution_report"] is None and r["cash_stress"]


def test_round_once_on_aggregate_and_keep_favorable_signs():
    r = review_reports(
        batch(),
        [
            receipt("A", "filled", "10", "100.0004"),
            receipt("B", "filled", "20", "20.0002"),
            receipt("C", "filled", "42", "50"),
        ],
    )["execution_report"]
    assert r["net"] == "-0.01" and r["sell"] == "-0.01"


def test_hold_week_reports_existing_weights_and_incomplete_history_stays_unavailable():
    p = dict(batch(), state="complete", staged_orders=[], changes=[])
    result = review_reports(p, [])
    assert "cash_stress" not in result
    assert result["execution_report"]["rows"] == []
    assert result["execution_report"]["allocation"]["weight"] == "0.1"
    assert (
        review_reports(dict(batch(), state="complete"), [])["execution_report"] is None
    )

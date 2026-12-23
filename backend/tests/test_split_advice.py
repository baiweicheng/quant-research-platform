"""Fictional broker activity. Advisory output never updates the adjustment."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from aperture import split_advice as advice
from aperture.domain import ResearchError, decimal


@pytest.fixture
def evidence(monkeypatch):
    activity = {
        "activity_type": "SSP",
        "date": "2026-11-04",
        "symbol": "AAA",
        "id": "split",
    }
    snapshot = {
        "account_key": "one",
        "checked_at": "2026-11-05T22:00:00Z",
        "broker_activities": [activity],
        "positions": [{"symbol": "AAA", "asset_id": "a", "qty": "200"}],
    }
    review = {
        "reference": "test",
        "account_key": "one",
        "activities": [activity],
        "observed_positions": {"AAA": "2E+2"},
    }
    check = {"account_key": "one", "adjustment_review": review}
    store = SimpleNamespace(
        preference={"paper_snapshot": snapshot, "paper_fill_check": check}.get
    )
    origin = {
        "id": "origin",
        "account_key": "one",
        "asset_ids": {"AAA": "a"},
        "account": {
            "checked_at": "2026-10-30T22:00:00Z",
            "positions": [{"symbol": "AAA", "asset_id": "a", "qty": "100"}],
        },
    }
    orders = []
    monkeypatch.setattr(advice.paper, "plans", lambda _: [origin])
    monkeypatch.setattr(advice.paper, "account_orders", lambda *a, **kw: orders)
    bar = SimpleNamespace(split="2")

    def market(_, rows, assets):
        assert assets == {"AAA": "a"}
        assert rows == [{"session": "2026-11-03"}, {"session": "2026-11-04"}]
        return {"AAA": {"2026-11-03": None, "2026-11-04": bar}}

    monkeypatch.setattr(advice, "verified_prices", market)
    return store, snapshot, check, origin, orders, bar


@pytest.mark.parametrize(
    ("factor", "shares", "status"),
    [
        ("2", "200", "match"),
        ("0.25", "25", "match"),
        ("2", "190", "difference"),
        ("0.125", "12", "difference"),
    ],
)
def test_split_comparison_is_read_only(evidence, factor, shares, status):
    store, snapshot, check, _, _, bar = evidence
    bar.split = factor
    snapshot["positions"][0]["qty"] = shares
    review = check["adjustment_review"]
    review["observed_positions"]["AAA"] = str(decimal(shares).normalize())
    review["activities"] *= 2
    original = deepcopy((snapshot, check))
    (row,) = advice.split_advice(store, "test")
    assert row["status"] == status
    assert row["actual"] == shares
    assert decimal(row["expected"]) == 100 * decimal(factor)
    assert (snapshot, check) == original


def test_trades_on_split_day_are_in_new_units(evidence):
    store, snapshot, _, _, orders, _ = evidence
    for day, qty, side in [(2, "5", "buy"), (4, "10", "sell")]:
        stamp = f"2026-11-0{day}T15:00:00Z"
        fill = {
            "activity_type": "FILL",
            "symbol": "AAA",
            "order_id": side,
            "transaction_time": stamp,
        }
        snapshot["broker_activities"].extend([fill, fill])
        orders.append(
            {
                "plan_id": "origin",
                "symbol": "AAA",
                "side": side,
                "broker": {"id": side, "filled_at": stamp, "filled_qty": qty},
            }
        )
    (row,) = advice.split_advice(store, "test")
    assert (row["before"], row["after"], row["expected"], row["status"]) == (
        "105",
        "-10",
        "200",
        "match",
    )


@pytest.mark.parametrize(
    "reason",
    [
        "old",
        "listing",
        "missing",
        "one",
        "offline",
        "unknown_fill",
        "overlap",
        "today",
        "account",
        "stale",
    ],
)
def test_incomplete_evidence_never_claims_a_match(evidence, monkeypatch, reason):
    store, snapshot, check, origin, _, bar = evidence
    if reason == "old":
        origin["account"]["checked_at"] = "2026-10-01T21:00:00Z"
    if reason == "listing":
        origin["asset_ids"]["AAA"] = "different"
    if reason == "missing":
        snapshot["broker_activities"] = []
    if reason == "one":
        bar.split = 1
    if reason == "today":
        snapshot["checked_at"] = "2026-11-04T15:00:00Z"
    if reason == "offline":

        def offline(*_):
            raise ResearchError("Offline")

        monkeypatch.setattr(advice, "verified_prices", offline)
    if reason == "unknown_fill":
        snapshot["broker_activities"].append(
            {
                "activity_type": "FILL",
                "symbol": "AAA",
                "order_id": "outside",
                "transaction_time": "2026-11-03T15:00:00Z",
            }
        )
    if reason == "overlap":
        snapshot["broker_activities"].append(
            {"activity_type": "MA", "symbol": "AAA", "date": "2026-11-02"}
        )
    if reason == "account":
        snapshot["account_key"] = "other"
    original = deepcopy((snapshot, check))
    rows = advice.split_advice(store, "old" if reason == "stale" else "test")
    assert [r["status"] for r in rows] == (
        [] if reason in ("account", "stale") else ["unavailable"]
    )
    assert (snapshot, check) == original


def test_repeating_reverse_ratio_does_not_create_false_difference(evidence):
    store, _, _, origin, _, bar = evidence
    origin["account"]["positions"][0]["qty"] = "600"
    bar.split = decimal("1") / 3
    (row,) = advice.split_advice(store, "test")
    assert row["status"] == "match" and row["expected"] == "200"

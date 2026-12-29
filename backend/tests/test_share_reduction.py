"""Issuer selection and same-filing net share reduction for version 2."""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import numpy as np
import pytest
from aperture import annual_signal_data as annual
from aperture import share_reduction as shares
from aperture.anchor_strategies import Universe, shareholder_yield
from aperture.domain import (
    ANCHOR_FILING_IDS,
    OLS_TRACKER,
    ResearchError,
    runnable_strategy,
)
from aperture.reference_signals import original_pair
from lxml import etree

START, END, PRIOR = "2025-01-01", "2025-12-31", "2024-12-31"
ACC = "0009700000-26-000111"


def get_pair(facts):
    return shares.share_pair(facts, START, END, ACC)


def annual_pair(tag, before, after):
    return {(tag, "2024-01-01", PRIOR): {before}, (tag, START, END): {after}}


def instant_pair(tag, before, after):
    return {(tag, "", PRIOR): {before}, (tag, "", END): {after}}


def test_net_change_and_aligned_share_units():
    base = instant_pair(shares.OUTSTANDING, 343, 347)
    avg = annual_pair(shares.BASIC, 200, 180)
    assert shares.reduction(get_pair(base | avg)) == pytest.approx(-4 / 343)
    assert (
        shares.reduction(
            get_pair(
                instant_pair(shares.ISSUED, 110, 110)
                | instant_pair(shares.TREASURY[0], 10, 15)
            )
        )
        == 0.05
    )
    assert get_pair(instant_pair(shares.ISSUED, 110, 110)) is None
    assert (
        get_pair(instant_pair(shares.OUTSTANDING, 200, 100) | avg)["tag"]
        == shares.BASIC
    )
    assert get_pair(annual_pair(shares.DILUTED, 120, 122))["tag"] == shares.DILUTED
    assert (
        get_pair(
            {
                (shares.OUTSTANDING, "", END): {107},
                (shares.BASIC, "2024-01-01", PRIOR): {100},
            }
        )
        is None
    )
    for bad in (0, -1, 200, 100000):
        assert get_pair(instant_pair(shares.OUTSTANDING, 100, bad)) is None
    base[shares.OUTSTANDING, "", END].add(100)
    assert get_pair(base) is None
    avg[shares.BASIC, "2024-01-02", PRIOR] = {204}
    assert get_pair(avg) is None


def test_original_accession_only_and_correct_units():
    row = {"form": "10-K", "filed": "2026-02-13", "accn": ACC}
    prior = dict(row, end=PRIOR, val=100)
    current = dict(row, end=END, val=90)

    def extract(extra):
        raw = {
            "facts": {
                "us-gaap": {
                    shares.OUTSTANDING: {
                        "units": {"shares": [current, extra], "USD": [prior]}
                    }
                }
            }
        }
        by_acc = annual.group_companyfacts(raw, "2026-01-01", "2026-02-13")
        return get_pair(annual.amounts(by_acc[ACC], row["filed"]))

    assert shares.reduction(extract(prior)) == 0.1
    for change in (
        {"accn": "0009700000-26-000112"},
        {"form": "10-K/A"},
        {"filed": "2026-02-12"},
        {"end": "2024-12-30"},
    ):
        assert extract(prior | change) is None
    available = "2026-02-17T21:15:00+00:00"
    first = {
        "accession": ACC,
        "available_at": available,
        "start": START,
        "end": END,
        "share_pair": extract(prior),
    }
    day = date(2026, 2, 17)
    assert (
        original_pair([first], day, "2026-02-17T21:14:59+00:00")[2]
        == "not_yet_available"
    )
    assert (
        "share_pair"
        not in original_pair([first, first | {"share_pair": None}], day, available)[0]
    )


def test_only_dividend_is_capped_and_dilution_is_signed():
    inputs = (
        np.array([4, 0, 2, 1, 0]),
        np.full(5, 100),
        np.array([1, 1, 1, 1, -1]),
        np.array([1, 1, 3, -1, -1]),
        np.array([0.03, 0.07, -0.06, 0.02, 0]),
    )
    np.testing.assert_allclose(
        shareholder_yield(*inputs, True), [0.04, 0.07, -0.04, 0.02, np.nan]
    )
    np.testing.assert_allclose(
        shareholder_yield(*inputs, False), [0.07, 0.07, -0.04, 0.03, np.nan]
    )


@pytest.mark.parametrize(
    "held,winner", [(set(), "AC"), ({"AA"}, "AA"), ({"AA", "AC"}, "AC")]
)
def test_single_listing_before_both_rankings_and_substitutions(held, winner):
    names = ["AA", "AC", "BA", "BB", "CC"]
    u = SimpleNamespace(
        names=names,
        liquidity=[1, 2, 4, 4, 7],
        ids=dict(zip(names, "11223", strict=True)),
        eligible=names,
        exclusions=[],
        audit={"complete_filings": 5},
    )
    Universe.one_class_per_issuer(u, held)
    assert u.eligible == [winner, "BA", "CC"]
    assert len(u.exclusions) == 2
    assert u.audit == {"complete_filings": 5, "ranked_issuers": 3}


@pytest.mark.parametrize("version", [annual.EPS_VERSION, annual.SHARES_VERSION])
def test_share_snapshot_required_even_before_seed_end(version, expose_archived):
    expose_archived("drawdown_state_buffer")
    for identifier in ANCHOR_FILING_IDS:
        assert runnable_strategy(identifier)["version"] == "2.0.0"
    assert runnable_strategy(OLS_TRACKER)["version"] == "1.0.0"
    for end in (date(2019, 1, 1), date(2026, 1, 1)):
        meta = {annual.PROVIDER: {"version": version, "through": str(end)}}
        annual.require_coverage(meta, end)
        with pytest.raises(ResearchError, match="share counts"):
            annual.require_coverage(meta, end, shares=True)


def test_class_group_needs_complete_matching_members_and_share_units():
    def context(class_):
        return f"""<context id="{class_}"><entity><identifier scheme="http://www.sec.gov/CIK">16918</identifier><segment><d:explicitMember dimension="g:StatementClassOfStockAxis">g:CommonClass{class_}Member</d:explicitMember></segment></entity><period><startDate>2017-03-01</startDate><endDate>2018-02-28</endDate></period></context>"""

    def fact(member, value):
        return f'<g:{shares.BASIC} contextRef="{member}" unitRef="s">{value}</g:{shares.BASIC}>'

    def extract(xml):
        return shares.class_totals(etree.fromstring(xml), "16918", "2018-02-28")

    xml = f"""<xbrl xmlns="http://www.xbrl.org/2003/instance" xmlns:d="http://xbrl.org/2006/xbrldi" xmlns:g="http://fasb.org/us-gaap/2017">{context("A")}{context("B")}<unit id="s"><measure>shares</measure></unit>{fact("A", 100)}{fact("B", 15)}</xbrl>"""
    assert extract(xml) == {
        (shares.CLASS_TOTAL, "2017-03-01", "2018-02-28"): {Decimal(115)}
    }
    for bad in (
        xml.replace(fact("B", 15), ""),
        xml.replace("shares", "USD"),
        xml.replace("</xbrl>", fact("A", 200) + "</xbrl>"),
        xml.replace("16918", "99999"),
    ):
        assert not extract(bad)


@pytest.mark.parametrize(
    "prior,current,valid", [(5, 10, True), (-5, 10, False), (5, -10, False)]
)
def test_diluted_fallback_rejects_anti_dilution(prior, current, valid):
    report = ("2026-02-13", END, "", "test.htm")
    facts = annual_pair("NetIncomeLoss", prior, current) | annual_pair(
        shares.DILUTED, 120, 110
    )
    row = annual.normalize_filing("9700000", ACC, report, facts)
    assert ("share_pair" in row) == valid


def test_baker_hughes_combined_denominator_without_listing_eps():
    from pathlib import Path

    xml = (Path(__file__).parent / "fixtures/annual-shares-bkr-2021.xml").read_bytes()

    def extract(raw):
        facts, listings = annual.read_instance(
            raw, "1701605", "2021-12-31", listing_research=True
        )
        assert not listings
        return shares.share_pair(
            facts, "2021-01-01", "2021-12-31", "0001701605-22-000050"
        )

    pair = extract(xml)
    assert (pair["tag"], pair["prior"], pair["current"]) == (
        shares.CLASS_TOTAL,
        "1034000000",
        "1039000000",
    )
    assert shares.reduction(pair) == pytest.approx(-5 / 1034)
    # The issuer's class A counts are not the combined A+B denominator.
    assert extract(xml.replace(b"CommonClassAAndBMember", b"OtherMember")) is None
    assert extract(xml.replace(b"www.bakerhughes.com", b"other.example")) is None
    conflict = next(line for line in xml.splitlines() if b">1039000000<" in line)
    assert (
        extract(xml.replace(conflict, conflict + conflict.replace(b"1039", b"1040")))
        is None
    )


def test_both_fox_classes_follow_the_dated_separation_and_share_one_slot():
    from aperture import calendar, dated_sectors

    day = date(2020, 9, 25)
    cutoff = calendar.available_time(day)
    labels = dated_sectors.SectorTimeline(dated_sectors.development_archive()).at(
        cutoff
    )
    names = ["FOX", "FOXA"]
    ids = {}
    for symbol in names:
        raw = labels[symbol][1]
        assert annual.issuer_at(symbol, raw, date(2019, 3, 18)) == "1308161"
        assert annual.issuer_at(symbol, raw, date(2019, 3, 19)) == "1754301"
        assert annual.issuer_at(symbol + ".OLD", raw, day) == "1308161"
        ids[symbol] = annual.issuer_at(symbol, raw, day)
        assert ids[symbol] == "1754301"
        row, _, reason = original_pair(
            annual.seed()[ids[symbol]], day, cutoff.isoformat()
        )
        assert not reason and row["accession"] == "0001564590-20-038975"
    assert (
        original_pair(annual.seed()["1308161"], day, cutoff.isoformat())[2]
        == "stale_filing"
    )
    u = SimpleNamespace(
        names=names,
        ids=ids,
        eligible=names,
        liquidity=[1, 2],
        audit={"roster": 2, "complete_filings": 2},
        exclusions=[],
    )
    Universe.one_class_per_issuer(u, set())
    assert u.eligible == ["FOXA"]
    assert u.audit == {"roster": 2, "complete_filings": 2, "ranked_issuers": 1}

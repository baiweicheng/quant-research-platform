"""Separate class facts from other listed shares, other periods and other units."""

from copy import deepcopy
from pathlib import Path

import pytest
from aperture.annual_class_eps import EXPLICIT, NIL, XBRL, extract, supports
from lxml import etree

VISA = Path(__file__).parent / "fixtures" / "annual-eps-visa-2016.xml"
GAAP = "http://fasb.org/us-gaap/2025"
ISO = "http://www.xbrl.org/2003/iso4217"
DIM = "http://xbrl.org/2006/xbrldi"
NET = "EarningsPerShareDiluted"
COMBINED = "EarningsPerShareBasicAndDiluted"


def annual(
    *,
    cik="1403161",
    dates=("2025-01-01", "2025-12-31"),
    member="g:CommonClassAMember",
    extension="http://www.example.com/20251231",
    value="2.48",
    tag=NET,
):
    nsmap = {"x": XBRL[1:-1], "d": DIM, "g": GAAP, "e": extension, "iso": ISO}
    root = etree.Element(XBRL + "xbrl", nsmap=nsmap)
    add = etree.SubElement
    ctx = add(root, XBRL + "context", id="period")
    entity = add(ctx, XBRL + "entity")
    add(entity, XBRL + "identifier", scheme="http://www.sec.gov/CIK").text = cik.zfill(
        10
    )
    seg = add(entity, XBRL + "segment")
    add(seg, EXPLICIT, dimension="g:StatementClassOfStockAxis").text = member
    period = add(ctx, XBRL + "period")
    add(period, XBRL + "startDate").text = dates[0]
    add(period, XBRL + "endDate").text = dates[1]
    unit = add(root, XBRL + "unit", id="perShare")
    div = add(unit, XBRL + "divide")
    num = add(div, XBRL + "unitNumerator")
    add(num, XBRL + "measure").text = "iso:USD"
    den = add(div, XBRL + "unitDenominator")
    add(den, XBRL + "measure").text = "x:shares"
    add(root, f"{{{GAAP}}}{tag}", contextRef="period", unitRef="perShare").text = value
    return root


def extract_synthetic(root, cik="1403161", end="2025-12-31"):
    return extract(root, cik, end, {"perShare"})


def test_original_visa_filing_lists_only_class_a():
    # Genuine, minimized excerpt of original filing 0001403161-16-000058.
    # Full original and its digest are identified in the fixture itself.
    root = etree.parse(str(VISA)).getroot()
    assert extract(root, "1403161", "2016-09-30", {"usdPerShare"}) == {
        "2015-10-01": {
            "V": {
                "value": "2.48",
                "tag": NET,
                "member": "us-gaap:CommonClassAMember",
                "member_namespace": "http://fasb.org/us-gaap/2016-01-31",
            }
        }
    }
    assert not extract(root, "1403161", "2015-09-30", {"usdPerShare"})
    assert not extract(root, "47111", "2016-09-30", {"usdPerShare"})
    assert not extract(root, "1403161", "2016-09-30", {"usd"})


@pytest.mark.parametrize(
    ("cik", "member", "extension", "symbols"),
    [
        (
            "47111",
            "e:HersheyCommonStockMember",
            "http://www.hersheys.com/20161231",
            ["HSY"],
        ),
        ("47111", "g:CommonStockMember", "", ["HSY"]),
        ("16918", "g:CommonClassAMember", "", ["STZ"]),
        (
            "1437107",
            "e:SeriesABandCCommonStockMember",
            "http://corporate.discovery.com/20161231",
            ["DISCA", "DISCK"],
        ),
        ("1652044", "g:CommonClassAMember", "", ["GOOGL"]),
        (
            "1652044",
            "e:CapitalClassCMember",
            "http://www.google.com/20161231",
            ["GOOG"],
        ),
        (
            "1336917",
            "e:ClassACommonStockAndClassBConvertibleCommonStockMember",
            "http://www.underarmour.com/20161231",
            ["UAA"],
        ),
        ("1336917", "g:CommonClassCMember", "", ["UA"]),
        ("922621", "g:CommonClassAMember", "", ["ERIE"]),
        ("1701605", "g:CommonClassAMember", "", ["BKR"]),
        ("1404912", "g:CommonStockMember", "", ["KKR"]),
    ],
)
def test_exact_issuer_and_member(cik, member, extension, symbols):
    dates = (
        ("2016-01-01", "2016-12-31")
        if cik not in {"1701605", "1404912"}
        else ("2025-01-01", "2025-12-31")
    )
    root = annual(
        cik=cik,
        dates=dates,
        member=member,
        extension=extension or "urn:test",
        tag=COMBINED,
    )
    recovered = extract_synthetic(root, cik.zfill(10), dates[1])[dates[0]]
    assert list(recovered) == symbols
    assert all(
        row["tag"] == COMBINED and row["member"] == member for row in recovered.values()
    )


def test_classes_cannot_collide_by_cik():
    cik, dates = "1652044", ("2015-01-01", "2015-12-31")
    a = annual(
        cik=cik, dates=dates, value="22.84", extension="http://www.google.com/20151231"
    )
    c = annual(
        cik=cik,
        dates=dates,
        member="e:CapitalClassCMember",
        extension="http://www.google.com/20151231",
        value="24.34",
    )
    context = c.find(XBRL + "context")
    context.set("id", "classC")
    c[-1].set("contextRef", "classC")
    a.extend([context, c[-1]])
    facts = extract_synthetic(a, cik, dates[1])[dates[0]]
    assert {symbol: row["value"] for symbol, row in facts.items()} == {
        "GOOG": "24.34",
        "GOOGL": "22.84",
    }


@pytest.mark.parametrize(
    ("cik", "dates", "member", "issuer_ns"),
    [
        ("1701605", ("2019-01-01", "2019-12-31"), "g:CommonClassAMember", "urn:test"),
        ("1404912", ("2022-01-01", "2022-12-31"), "g:CommonStockMember", "urn:test"),
        ("1336917", ("2015-01-01", "2015-12-31"), "g:CommonClassCMember", "urn:test"),
        (
            "1437107",
            ("2022-01-01", "2022-12-31"),
            "e:SeriesABandCCommonStockMember",
            "http://corporate.discovery.com/20221231",
        ),
        ("1652044", ("2015-01-01", "2015-12-31"), "g:CommonClassBMember", "urn:test"),
        (
            "1437107",
            ("2016-01-01", "2016-12-31"),
            "g:SeriesCPreferredStockMember",
            "urn:test",
        ),
        (
            "47111",
            ("2016-01-01", "2016-12-31"),
            "e:HersheyCommonStockMember",
            "http://other.example/20161231",
        ),
    ],
)
def test_unmapped_classes_and_corporate_boundaries(cik, dates, member, issuer_ns):
    root = annual(cik=cik, dates=dates, member=member, extension=issuer_ns)
    assert not extract_synthetic(root, cik, dates[1])


@pytest.mark.parametrize(
    "cik", ["1067983", "0001067983", "1176948", "920760", "", "NaN"]
)
def test_unknown_classes_do_not_fall_back(cik):
    assert not supports(cik)
    root = annual(cik=cik, member="g:CommonClassAMember")
    assert not extract_synthetic(root, cik)


@pytest.mark.parametrize(
    "tag",
    [
        "EarningsPerShareBasic",
        "IncomeLossFromContinuingOperationsPerDilutedShare",
        "AdjustedDilutedEPS",
    ],
)
def test_only_net_diluted_or_explicit_combined(tag):
    root = annual(tag=tag)
    assert not extract_synthetic(root)


@pytest.mark.parametrize(
    "value", ["4.09", "NaN", "Infinity", "10000", "-10000", "1,234.50", "", "1E3"]
)
def test_disagreeing_or_unusable_value_blocks_listing(value):
    root = annual()
    second = deepcopy(root[-1])
    second.tag = f"{{{GAAP}}}{COMBINED}"
    second.text = value
    root.append(second)
    assert not extract_synthetic(root)


@pytest.mark.parametrize("value", ["-0.45", "0", "0.00"])
def test_equal_duplicates_and_losses_are_valid(value):
    root = annual(value=value)
    root.append(deepcopy(root[-1]))
    second = deepcopy(root[-1])
    second.tag = f"{{{GAAP}}}{COMBINED}"
    root.append(second)
    row = extract_synthetic(root)["2025-01-01"]["V"]
    assert row["tag"] == NET and row["value"] == value


@pytest.mark.parametrize(
    "change",
    [
        "two_dimensions",
        "scenario",
        "bad_axis",
        "foreign_axis",
        "foreign_member",
        "bad_identifier",
        "quarter",
        "comparison",
        "duplicated_context",
        "duplicated_unit",
        "typed",
        "nil",
        "foreign_fact",
        "wrong_unit",
    ],
)
def test_ambiguous_or_nonoriginal_inputs_remain_missing(change):
    root = annual()
    ctx = root[0]
    entity, period = ctx
    seg = entity.find(XBRL + "segment")
    dim = seg[0]
    if change == "two_dimensions":
        seg.append(deepcopy(dim))
    elif change == "scenario":
        etree.SubElement(ctx, XBRL + "scenario")
    elif change == "bad_axis":
        dim.set("dimension", "g:ProductOrServiceAxis")
    elif change == "foreign_axis":
        dim.set("dimension", "e:StatementClassOfStockAxis")
    elif change == "foreign_member":
        dim.text = "e:CommonClassAMember"
    elif change == "typed":
        dim.tag = f"{{{DIM}}}typedMember"
    elif change == "bad_identifier":
        entity[0].set("scheme", "urn:unverified")
    elif change == "quarter":
        period[0].text = "2025-10-01"
    elif change == "comparison":
        period[0].text, period[1].text = "2024-01-01", "2024-12-31"
    elif change == "duplicated_context":
        root.append(deepcopy(ctx))
    elif change == "duplicated_unit":
        root.append(deepcopy(root.find(XBRL + "unit")))
    elif change == "nil":
        root[-1].set(NIL, "true")
    elif change == "foreign_fact":
        root[-1].tag = "{https://other.example/2025}" + NET
    elif change == "wrong_unit":
        root[-1].set("unitRef", "EURperShare")
    assert not extract_synthetic(root)


@pytest.mark.parametrize("leaf", ["identifier", "dimension", "date", "amount"])
def test_split_lexical_value_never_truncated(leaf):
    root = annual()
    entity, period = root[0]
    node = {
        "identifier": entity[0],
        "dimension": entity[1][0],
        "date": period[1],
        "amount": root[-1],
    }[leaf]
    node.append(etree.Comment(" split text "))
    node[-1].tail = "2"
    assert not extract_synthetic(root)

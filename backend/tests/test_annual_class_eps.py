"""Entry-point coverage, evidence retention and trading parity for listing EPS."""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

import pytest
from aperture import annual_signal_data as annual
from aperture import calendar, dated_sectors, paper
from aperture.anchor_strategies import Universe
from aperture.api import create_app
from aperture.domain import ANCHOR_FILING_IDS, Bar, Dataset
from aperture.reference_signals import WeeklyMarket, original_pair
from aperture.store import Store
from aperture.worker import process_one
from fastapi.testclient import TestClient

CIK = "1403161"
ACC = "0001403161-16-000058"
FILED = "2016-11-15"
START, END = "2015-10-01", "2016-09-30"
INSTANCE = f"{annual.ARCHIVES}/{CIK}/{ACC.replace('-', '')}/v-20160930.xml"
EXCERPT = Path(__file__).parent / "fixtures" / "annual-eps-visa-2016.xml"
LAST = date(2016, 12, 16)
CONTROL = "9700001"
LABELS = {
    "V": ("Financials", CIK),
    "VSIBLING": ("Financials", CIK),  # Invented sibling: no reviewed mapping.
    "CTRL": ("Industrials", CONTROL),
}


CONTROL_XML = b"""<xbrl xmlns="http://www.xbrl.org/2003/instance"
    xmlns:dei="http://xbrl.sec.gov/dei/2016" xmlns:g="http://fasb.org/us-gaap/2016">
    <context id="opening"><entity><identifier scheme="http://www.sec.gov/CIK">9700001</identifier></entity>
    <period><instant>2015-09-30</instant></period></context>
    <context id="closing"><entity><identifier scheme="http://www.sec.gov/CIK">9700001</identifier></entity>
    <period><instant>2016-09-30</instant></period></context>
    <context id="annual"><entity><identifier scheme="http://www.sec.gov/CIK">9700001</identifier></entity>
    <period><startDate>2015-10-01</startDate><endDate>2016-09-30</endDate></period></context>
    <dei:DocumentType contextRef="annual">10-K</dei:DocumentType>
    <dei:DocumentPeriodEndDate contextRef="annual">2016-09-30</dei:DocumentPeriodEndDate>
    <unit id="s"><measure>shares</measure></unit>
    <g:CommonStockSharesOutstanding contextRef="opening" unitRef="s">100</g:CommonStockSharesOutstanding>
    <g:CommonStockSharesOutstanding contextRef="closing" unitRef="s">96</g:CommonStockSharesOutstanding>
</xbrl>"""


class OriginalProvider:
    """No network: real Visa instance excerpt; a separate invented control issuer."""

    def __init__(self, aggregate=None, xml=None):
        self.aggregate = aggregate
        self.xml = xml if xml is not None else EXCERPT.read_bytes()

    def get(self, provider, url, ttl=0):
        assert provider == "sec"
        cik = str(int(url.split("CIK")[-1].split(".")[0]))
        assert cik in {CIK, CONTROL}
        accession = ACC if cik == CIK else "0009700001-16-000001"
        if "/submissions/" in url:
            return {
                "cik": cik,
                "entityType": "operating",
                "filings": {
                    "recent": {
                        "accessionNumber": [accession],
                        "form": ["10-K"],
                        "filingDate": [FILED],
                        "reportDate": [END],
                        "primaryDocument": [
                            "v093016.htm" if cik == CIK else "test.htm"
                        ],
                    }
                },
            }
        # A class-only original fact is NOT in SEC Company Facts.
        meta = {"accn": accession, "form": "10-K", "filed": FILED}

        def flow(value, start=START, end=END):
            return dict(meta, start=start, end=end, val=value)

        facts = {}
        if cik == CONTROL:
            facts = {
                "NetIncomeLoss": {
                    "units": {"USD": [flow(80), flow(70, "2014-10-01", "2015-09-30")]}
                },
                "Assets": {
                    "units": {
                        "USD": [
                            dict(meta, end=END, val=250),
                            dict(meta, end="2015-09-30", val=230),
                        ]
                    }
                },
            }
        # CONTROL has complete scalars, but only its original has share counts.
        if cik != CONTROL:
            facts["CommonStockSharesOutstanding"] = {
                "units": {
                    "shares": [
                        dict(meta, end=END, val=100),
                        dict(meta, end="2015-09-30", val=110),
                    ]
                }
            }
        eps = self.aggregate if cik == CIK else 4.11
        if eps is not None:
            facts["EarningsPerShareDiluted"] = {"units": {"USD/shares": [flow(eps)]}}
        return {"cik": cik, "facts": {"us-gaap": facts}}

    def document(self, url):
        if "/9700001/000970000116000001/" in url:
            if url.endswith("FilingSummary.xml"):
                return (
                    b'<FilingSummary><Report instance="control.xml"/></FilingSummary>'
                )
            assert url.endswith("control.xml")
            return CONTROL_XML
        if url == INSTANCE.rsplit("/", 1)[0] + "/FilingSummary.xml":
            return b'<FilingSummary><Report instance="v-20160930.xml"/></FilingSummary>'
        assert url == INSTANCE
        return self.xml

    def close(self):
        pass


def snapshot(store):
    days = calendar.sessions(date(2015, 10, 1), LAST)
    bars = {}
    for i, symbol in enumerate([*LABELS, "SPY"]):
        price = Decimal(33 + i)
        bars[symbol] = tuple(
            Bar(
                symbol,
                day,
                price,
                price + 1,
                price - 1,
                price,
                1200000,
                available_at=calendar.available_time(day),
            )
            for day in days
        )
    ds = Dataset(
        "source-market",
        "Invented market around an original filing",
        "imported",
        1,
        bars,
        {s: label[0] for s, label in LABELS.items()},
        "test",
        "source-market",
        {
            "provider": "alpaca",
            "membership": {
                "kind": "historical",
                "coverage_start": str(days[0]),
                "coverage_end": str(LAST),
                "additional_symbols": [],
                "rosters": [{"effective": str(days[0]), "symbols": list(LABELS)}],
            },
        },
    )
    store.save_dataset(ds, b"fictional prices", [])
    return store.dataset(ds.id)


def arrange(monkeypatch):
    monkeypatch.setattr(
        dated_sectors,
        "development_archive",
        lambda: ({"timestamp": "2015-10-01T18:00:00+00:00", "rows": LABELS},),
    )
    monkeypatch.setattr(annual, "Provider", lambda store: OriginalProvider())


@pytest.mark.parametrize(
    "seeded", [True, False], ids=["bundled-accession", "extension-accession"]
)
def test_refresh_creates_auditable_listing_specific_coverage(
    tmp_path, monkeypatch, seeded
):
    arrange(monkeypatch)
    old = annual.read_issuer(OriginalProvider(), CIK, "2014-01-01", str(LAST))
    assert len(old) == 1 and "eps" not in old[0] and "listing_eps" not in old[0]
    monkeypatch.setattr(annual, "seed", lambda: {CIK: old} if seeded else {})
    store = Store(tmp_path / "research.sqlite3")
    parent = snapshot(store)
    with TestClient(
        create_app(store.path, None), headers={"X-Aperture-Client": "1"}
    ) as client:
        job = client.post(f"/api/datasets/{parent.id}/annual-filing-signals", json={})
        assert job.status_code == 202, job.text
        assert process_one(store)
        done = store.jobs()[0]
        assert done["state"] == "complete", done["message"]
        refreshed = store.dataset(store.result(done["result_id"])["dataset_id"])
        evidence = client.get(f"/api/datasets/{refreshed.id}/annual-filing-audit")
        assert evidence.is_success, evidence.text
        audit = evidence.json()
    assert refreshed.id != parent.id and refreshed.bars == parent.bars
    assert store.dataset(parent.id) == parent
    assert refreshed.metadata[annual.PROVIDER]["version"] == annual.VERSION
    assert annual.VERSION != annual.LEGACY_VERSION == "original-annual-signal-facts-v2"
    rows = annual.load(store, refreshed.metadata, LAST)[CIK]
    assert len(rows) == 1 and "eps" not in rows[0]
    cut = calendar.available_time(date(2016, 11, 16))
    assert (
        original_pair(rows, cut.date(), (cut - timedelta(seconds=1)).isoformat())[2]
        == "not_yet_available"
    )
    got, _, reason = original_pair(rows, cut.date(), cut.isoformat())
    assert not reason and set(got["listing_eps"]) == {"V"}
    (counts,) = [pair for pair in audit["share_pairs"] if pair["cik"] == CONTROL]
    assert (counts["prior"], counts["current"]) == ("100", "96")
    assert counts["instance"]["sha256"] == sha256(CONTROL_XML).hexdigest()
    assert counts["available_at"] == cut.isoformat()
    (proof,) = audit["listing_eps_recoveries"]
    assert (
        proof["cik"],
        proof["accession"],
        proof["filed"],
        proof["available_at"],
    ) == (CIK, ACC, FILED, cut.isoformat())
    assert (proof["start"], proof["end"], proof["symbol"], proof["value"]) == (
        START,
        END,
        "V",
        "2.48",
    )
    assert proof["tag"].endswith("EarningsPerShareDiluted") and proof[
        "member"
    ].endswith("CommonClassAMember")
    assert proof["member_namespace"] == "http://fasb.org/us-gaap/2016-01-31"
    assert (
        proof["url"] == INSTANCE
        and proof["sha256"] == sha256(EXCERPT.read_bytes()).hexdigest()
    )
    assert len(ANCHOR_FILING_IDS) == 5
    for strategy in ANCHOR_FILING_IDS:
        dates = audit["decisions"][strategy]
        before, after = (r for r in dates if r["date"] in {"2016-11-11", "2016-11-18"})
        assert (before["before_covered"], before["covered"]) == (0, 0)
        assert (after["before_covered"], after["covered"]) == (1, 2)
        assert all(r["before_eligible"] == r["eligible"] == len(LABELS) for r in dates)
        assert ACC not in before["revised"] and ACC in after["revised"]


@pytest.mark.parametrize("environment", ["paper", "live"])
def test_weekly_capture_and_listing_scores_match_research(
    tmp_path, monkeypatch, environment
):
    arrange(monkeypatch)
    store = Store(tmp_path / "planning.sqlite3")
    root = snapshot(store)
    store = store.live() if environment == "live" else store
    current = replace(
        root,
        metadata={
            "membership": {
                "kind": "current",
                "coverage_start": str(LAST),
                "captured_at": calendar.available_time(LAST).isoformat(),
                "additional_symbols": [],
                "members": [
                    {"symbol": s, "cik": cik} for s, (_, cik) in LABELS.items()
                ],
            }
        },
    )
    captured, labels, info = paper.anchor_inputs(
        store, current, LAST, lambda *_: None, capture_time="same-session"
    )
    assert info["version"] == annual.VERSION == "original-annual-signal-facts-v5"
    assert set(captured.annual_signal_history[CIK][0]["listing_eps"]) == {"V"}
    monkeypatch.setattr(annual, "capture_annual", lambda *_: pytest.fail("cache miss"))
    cached, _, proof = paper.anchor_inputs(
        store, current, LAST, lambda *_: None, capture_time="same-session"
    )
    assert (
        proof == info and cached.annual_signal_history == captured.annual_signal_history
    )
    research = replace(root, annual_signal_history=captured.annual_signal_history)
    for adjusted in (False, True):
        weekly = Universe(WeeklyMarket(cached), LAST, paper_labels=labels)
        historical = Universe(WeeklyMarket(research), LAST)
        result = weekly.scores(LAST, adjusted)
        assert result == historical.scores(LAST, adjusted)
        assert annual.share_reduction.reduction(weekly.share_pairs["CTRL"]) == 0.04
        assert weekly.audit["roster"] == 3 and weekly.audit["complete_filings"] == 2
        assert set(result[0]) == {"CTRL", "V"}
        assert weekly.audit == historical.audit


def test_valid_issuer_eps_is_not_replaced_by_a_class_fact():
    # An aggregate dollar/share fact can be explicitly different from Class A.
    source = OriginalProvider(aggregate=3.33)
    (row,) = annual.read_issuer(source, CIK, START, str(LAST), listing_research=True)
    assert row["eps"] == "3.33" and not row.get("listing_eps")


def test_original_xml_issuer_amount_precedes_real_alphabet_class_facts():
    # The original reports GOOGL 10.82, GOOG 10.80 and consolidated 10.81.
    # Company Facts is deliberately unavailable: the instance contains them all.
    from aperture.providers import ResourceMissing

    raw = EXCERPT.with_name("annual-eps-alphabet-2025.xml").read_bytes()
    assert b"<measure>shares</measure>" in raw
    acc, cik, end = "0001652044-26-000018", "1652044", "2025-12-31"
    folder = f"{annual.ARCHIVES}/{cik}/{acc.replace('-', '')}/"

    class FilingOnly:
        def get(self, provider, url, ttl=0):
            if "companyfacts" in url:
                raise ResourceMissing("No Company Facts in this fixture.")
            assert url == annual.SUBMISSION + "CIK0001652044.json"
            return {
                "cik": cik,
                "filings": {
                    "recent": {
                        "accessionNumber": [acc],
                        "form": ["10-K"],
                        "filingDate": ["2026-02-05"],
                        "reportDate": [end],
                        "primaryDocument": ["goog-20251231.htm"],
                    }
                },
            }

        def document(self, url):
            if url == folder + "FilingSummary.xml":
                return b'<FilingSummary><Report instance="goog-20251231_htm.xml"/></FilingSummary>'
            assert url == folder + "goog-20251231_htm.xml"
            return raw

    (row,) = annual.read_issuer(
        FilingOnly(), cik, "2025-01-01", "2026-03-01", listing_research=True
    )
    assert row["eps"] == "10.81" and not row.get("listing_eps")
    facts, classes = annual.read_instance(raw, cik, end, listing_research=True)
    assert facts[("EarningsPerShareDiluted", "2025-01-01", end)] == {Decimal("10.81")}
    assert {s: Decimal(x["value"]) for s, x in classes["2025-01-01"].items()} == {
        "GOOG": Decimal("10.80"),
        "GOOGL": Decimal("10.82"),
    }


def test_ambiguous_issuer_eps_does_not_authorize_listing_fallback():
    class Conflicting(OriginalProvider):
        def get(self, provider, url, ttl=0):
            result = super().get(provider, url, ttl)
            if "companyfacts" in url:
                values = result["facts"]["us-gaap"]["EarningsPerShareDiluted"]["units"][
                    "USD/shares"
                ]
                values.append({**values[0], "val": 3.44})
            return result

    (row,) = annual.read_issuer(
        Conflicting(aggregate=3.33), CIK, START, str(LAST), listing_research=True
    )
    assert "eps" not in row and not row.get("listing_eps")


@pytest.mark.parametrize("conflict", ["rejected-scalar", "old-flag", "new-flag"])
def test_rejected_or_conflicting_bundled_evidence_cannot_become_eligible(
    monkeypatch, conflict
):
    (old,) = annual.read_issuer(OriginalProvider(), CIK, START, str(LAST))
    (fresh,) = annual.read_issuer(
        OriginalProvider(), CIK, START, str(LAST), listing_research=True
    )
    assert set(fresh["listing_eps"]) == {"V"} and "listing_eps" not in old
    if conflict == "rejected-scalar":
        # The same accession now has conflicting net income instead of the
        # frozen amount: adding EPS must not mix an accepted and a rejected row.
        fresh.pop("net_income")
        fresh["income_conflict"] = True
    else:
        # Even when a scalar field is uniformly unavailable, an explicit
        # contradiction in either original is not just an unreported value.
        for row in (old, fresh):
            row.pop("previous_net_income")
            row.pop("previous_start")
            row.pop("previous_end")
        (old if conflict == "old-flag" else fresh)["comparative_conflict"] = True
    monkeypatch.setattr(annual, "seed", lambda: {CIK: [old]})
    log = []
    (result,) = annual.combine({CIK: [fresh]}, corrections=log)[CIK]
    assert result == old and "listing_eps" not in result
    if conflict == "rejected-scalar":
        assert len(log) == 1 and log[0]["skipped"]


@pytest.mark.parametrize(
    "change,expected",
    [
        ((b">96<", b">104<"), -0.04),
        ((b">96<", b">200<"), None),
        ((b">9700001<", b">9700999<"), None),
        ((b">10-K<", b">10-K/A<"), None),
        ((b">2015-09-30<", b">2015-09-29<"), None),
        ((b">shares<", b">USD<"), None),
        ((b'<unit id="s">', b'<unit id="s"/><unit id="s">'), None),
        ((b'contextRef="closing"', b'contextRef="annual"'), None),
        (None, None),
    ],
)
def test_share_only_recovery_requires_a_verified_original(change, expected):
    class Provider(OriginalProvider):
        def document(self, url):
            if url.endswith("control.xml"):
                if change is None:
                    raise annual.ResourceMissing("No instance")
                return CONTROL_XML.replace(*change)
            return super().document(url)

    source = Provider()
    assert annual.read_issuer(source, CONTROL, START, "2016-11-14") == []
    (row,) = annual.read_issuer(source, CONTROL, START, str(LAST))
    assert all(k in row for k in annual.FACTS)
    if expected is None:
        assert "share_pair" not in row
    else:
        assert annual.share_reduction.reduction(row["share_pair"]) == expected


def test_recovering_missing_scalar_preserves_existing_share_pair():
    class Provider(OriginalProvider):
        def get(self, provider, url, ttl=0):
            result = super().get(provider, url, ttl)
            if "companyfacts" in url:
                facts = result["facts"]["us-gaap"]
                del facts["EarningsPerShareDiluted"]
                facts["CommonStockSharesOutstanding"] = {
                    "units": {"shares": facts["Assets"]["units"]["USD"]}
                }
            return result

    (row,) = annual.read_issuer(Provider(), CONTROL, START, str(LAST))
    pair = row["share_pair"]
    assert (pair["prior"], pair["current"]) == ("230", "250")
    assert "instance" not in pair


def test_counts_alone_cannot_establish_a_fiscal_year():
    class Provider(OriginalProvider):
        def get(self, provider, url, ttl=0):
            if "companyfacts" in url:
                return {"cik": CONTROL, "facts": {}}
            return super().get(provider, url, ttl)

    (row,) = annual.read_issuer(Provider(), CONTROL, START, str(LAST))
    assert row["fact_reason"] == "unverified_current_duration"
    assert "share_pair" not in row and "recovered_from" not in row

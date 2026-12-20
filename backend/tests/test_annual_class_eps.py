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
    assert len(ANCHOR_FILING_IDS) == 4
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
    assert info["version"] == annual.VERSION == "original-annual-signal-facts-v4"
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

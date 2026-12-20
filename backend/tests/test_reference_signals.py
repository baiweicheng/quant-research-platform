"""Research-only filing and payout strategies with wholly fictional post-2023 data."""

from datetime import date, timedelta
from decimal import Decimal

import numpy as np
import pytest
from aperture import annual_signal_data as data
from aperture import calendar
from aperture.api import create_app
from aperture.domain import REFERENCE_FILING_SIGNAL_IDS, REFERENCE_SIGNAL_RECIPES
from aperture.periodic_income import research_dataset
from aperture.providers import ResourceMissing
from aperture.reference_signals import (
    earnings_change,
    filing_session,
    loss_recovery,
    original_pair,
    profit,
    quality_pair,
    quiet_event,
)
from aperture.store import Store
from aperture.worker import process_one
from fastapi.testclient import TestClient
from test_price_volume_strategies import END, START, save_price_volume_fixture

IDS = [row[0] for row in REFERENCE_SIGNAL_RECIPES]
Q2 = "two_year_quality_fragility"


def accession(cik, year):
    return f"{int(cik):010d}-{str(year + 1)[2:]}-000001"


def fictional_filings(cik):
    reports = {
        accession(cik, year): (
            f"{year + 1}-02-20",
            f"{year}-12-31",
            f"{year + 1}-02-20T22:00:00Z",
            "form10-k.htm",
        )
        for year in range(2021, 2025)
    }
    columns = {
        name: []
        for name in (
            "accessionNumber",
            "form",
            "filingDate",
            "reportDate",
            "acceptanceDateTime",
            "primaryDocument",
        )
    }
    tags = {"NetIncomeLoss": [], "Assets": []}
    eps = []
    for year, (acc, report) in zip(range(2021, 2025), reports.items(), strict=True):
        for col, value in zip(columns.values(), (acc, "10-K", *report), strict=True):
            col.append(value)
        filed, _, *_ = report
        row = {"accn": acc, "filed": filed, "form": "10-K"}
        for fiscal in (year, year - 1):
            # The last current figure for the first issuer requires original XBRL.
            if cik == "9700000" and year == fiscal == 2024:
                continue
            tags["NetIncomeLoss"].append(
                {
                    **row,
                    "start": f"{fiscal}-01-01",
                    "end": f"{fiscal}-12-31",
                    "val": fictional_income(cik, fiscal),
                }
            )
        eps.append(
            {
                **row,
                "start": f"{year}-01-01",
                "end": f"{year}-12-31",
                "val": 1 + int(cik) % 7,
            }
        )
        tags["Assets"].append(
            {**row, "end": f"{year}-12-31", "val": 710 + int(cik) % 11}
        )
        tags["Assets"].append(
            {**row, "end": f"{year - 1}-12-31", "val": 700 + int(cik) % 17}
        )
    return (
        {
            "cik": cik,
            "entityType": "operating",
            "filings": {"recent": columns, "files": []},
        },
        {
            "cik": int(cik),
            "facts": {
                "us-gaap": {k: {"units": {"USD": v}} for k, v in tags.items()}
                | {
                    "EarningsPerShareDiluted": {"units": {"USD/shares": eps}},
                    "CommonStockSharesOutstanding": {
                        "units": {
                            "shares": [
                                {**r, "val": 1000 - int(r["end"][:4]) % 100}
                                for r in tags["Assets"]
                            ]
                        }
                    },
                }
            },
        },
    )


def fictional_income(cik, year):
    return ((int(cik) - 9700000) % 7 + 1) * 9 + (year - 2021) * 8


def original_xml(cik="9700000", year=2024):
    def context(name, label, segment=""):
        return f"""<context id="{name}"><entity><identifier scheme="http://www.sec.gov/CIK">{cik.zfill(10)}</identifier>{segment}</entity><period>{label}</period></context>"""

    current = f"<startDate>{year}-01-01</startDate><endDate>{year}-12-31</endDate>"
    prior = (
        f"<startDate>{year - 1}-01-01</startDate><endDate>{year - 1}-12-31</endDate>"
    )
    return f"""<xbrl xmlns="http://www.xbrl.org/2003/instance" xmlns:usd="http://www.xbrl.org/2003/iso4217"
          xmlns:dei="http://xbrl.sec.gov/dei/2024" xmlns:g="http://fasb.org/us-gaap/2024">
       {context("now", current)}
       {context("previous", prior)}
       {context("assets", f"<instant>{year - 1}-12-31</instant>")}
       {context("segment", current, "<segment><division/></segment>")}
       <unit id="currency"><measure>usd:USD</measure></unit>
       <dei:DocumentPeriodEndDate contextRef="now">{year}-12-31</dei:DocumentPeriodEndDate>
       <dei:DocumentType contextRef="now">10-K</dei:DocumentType>
       <g:NetIncomeLoss contextRef="now" unitRef="currency">{fictional_income(cik, year)}</g:NetIncomeLoss>
       <g:NetIncomeLoss contextRef="previous" unitRef="currency">{fictional_income(cik, year - 1)}</g:NetIncomeLoss>
       <g:NetIncomeLoss contextRef="segment" unitRef="currency">999999</g:NetIncomeLoss>
       <g:Assets contextRef="assets" unitRef="currency">{700 + int(cik) % 17}</g:Assets>
    </xbrl>""".encode()


class FictionalProvider:
    def get(self, provider, url, ttl=0):
        assert provider == "sec"
        cik = str(int(url.split("CIK")[-1].split(".")[0]))
        if not 9700000 <= int(cik) < 9700036:
            raise ResourceMissing("No fictional SEC filing.")
        return fictional_filings(cik)[0 if "submissions" in url else 1]

    def document(self, url):
        if accession("9700000", 2024).replace("-", "") not in url:
            raise ResourceMissing("Unexpected fictional accession.")
        if url.endswith("FilingSummary.xml"):
            return b'<FilingSummary><Report instance="extracted.xml"/></FilingSummary>'
        assert url.endswith("extracted.xml")
        return original_xml()

    def close(self):
        pass


def test_original_fact_repair_is_consolidated_usd_same_accession():
    cik = "9700000"
    facts = data.instance_facts(original_xml(), cik, "2024-12-31")
    assert facts[("NetIncomeLoss", "2024-01-01", "2024-12-31")] == {Decimal(33)}
    assert not data.instance_facts(original_xml(), "9700001", "2024-12-31")
    assert not data.instance_facts(original_xml(), cik, "2023-12-31")
    rows = data.read_issuer(FictionalProvider(), cik, "2021-01-01", "2025-06-27")
    recovered = next(row for row in rows if row["accession"] == accession(cik, 2024))
    assert recovered["net_income"] == "33"
    assert recovered["previous_net_income"] == "25"
    assert recovered["recovered_from"][0]["url"].endswith("extracted.xml")
    assert (
        recovered["available_at"]
        == calendar.available_time(date(2025, 2, 21)).isoformat()
    )
    latest, prior, reason = original_pair(
        rows, date(2025, 6, 27), calendar.available_time(END).isoformat()
    )
    assert profit(latest)[1] == ""
    assert quality_pair(latest, prior, reason)[0] > 0
    assert quality_pair(latest, {}, reason)[1] == "absent_prior_original"
    assert earnings_change(latest, *profit(latest))[0] > 0


def test_missing_archived_shard_keeps_recent_10ks():
    cik = "9700010"
    source, _ = fictional_filings(cik)
    source["filings"]["files"] = [
        {
            "name": "CIK0009700010-submissions-001.json",
            "filingFrom": "2021-01-01",
            "filingTo": "2022-12-31",
        }
    ]

    class MissingHistoricalShard(FictionalProvider):
        def get(self, provider, url, ttl=0):
            if "-submissions-" in url:
                raise ResourceMissing("The fictional archived shard is missing.")
            if "/submissions/" in url:
                return source
            return super().get(provider, url, ttl=ttl)

    rows = data.read_issuer(MissingHistoricalShard(), cik, "2021-01-01", "2025-06-27")
    assert [row["accession"] for row in rows] == list(
        source["filings"]["recent"]["accessionNumber"]
    )


def test_current_year_conflict_cannot_backfill_from_an_older_row():
    cik = "9700010"
    rows = data.read_issuer(FictionalProvider(), cik, "2021-01-01", "2025-06-27")
    newest = rows[-1]
    duplicate = newest | {"net_income": "-1"}
    chosen, prior, reason = original_pair(
        [*rows, duplicate], END, calendar.available_time(END).isoformat()
    )
    assert not reason and prior and chosen["end"] == newest["end"]
    assert profit(chosen)[1] == "conflicting_facts"


def test_early_close_and_partial_event_timing():
    day = date(2024, 11, 29)
    cutoff = calendar.available_time(day)
    assert filing_session(cutoff.isoformat()) == day
    assert filing_session(
        (cutoff + timedelta(microseconds=1)).isoformat()
    ) == calendar.next_session(day)
    volumes = np.ones(38)
    volumes[20] = 1e10
    volumes[21:36] = 2
    volumes[36:] = 1e20
    assert quiet_event(volumes, 20, 20, 20, 15) == 0
    assert quiet_event(volumes, 37, 20, 20, 15) == pytest.approx(-np.log(2))
    volumes[22] = np.nan
    assert np.isnan(quiet_event(volumes, 23, 20, 20, 15))
    relative = np.arange(126, dtype=float)[:, None]
    relative[-2] = -1
    assert (
        loss_recovery(relative, 0.1)[0]
        > loss_recovery(np.arange(126, dtype=float)[:, None], 0.1)[0]
    )


def test_filing_action_and_research_entry_points(
    tmp_path, monkeypatch, expose_archived
):
    expose_archived(*IDS)
    store = Store(tmp_path / "filing-signals.sqlite3")
    base = save_price_volume_fixture(store)
    monkeypatch.setattr(data, "Provider", lambda _: FictionalProvider())
    monkeypatch.setattr(calendar, "latest_complete", lambda: END)
    with TestClient(
        create_app(store.path, None), headers={"X-Aperture-Client": "1"}
    ) as client:
        catalog = {
            row["id"]: row for row in client.get("/api/state").json()["strategies"]
        }
        assert all(catalog[id_]["research_only"] for id_ in IDS)
        assert {
            id_ for id_ in IDS if catalog[id_]["category"] == "Technical + fundamental"
        } == REFERENCE_FILING_SIGNAL_IDS
        payload = {
            "dataset_id": base["id"],
            "strategy_id": Q2,
            "start": str(START),
            "end": "2024-03-28",
        }
        response = client.post("/api/tasks/backtest", json=payload)
        assert (
            response.status_code == 422
            and "prepare annual filing signals" in response.text
        )
        job = client.post(f"/api/datasets/{base['id']}/annual-filing-signals", json={})
        assert job.status_code == 202
        assert process_one(store)
        newest = store.datasets()[0]
        assert newest["id"] != base["id"]
        assert newest["metadata"][data.PROVIDER]["coverage"][Q2]["below_95"] == 0
        assert not store.dataset(base["id"]).metadata.get(data.PROVIDER)
        assert store.dataset(newest["id"]).bars == store.dataset(base["id"]).bars
        dataset = research_dataset(store, newest["id"], catalog[Q2], end=END)
        assert {row["filed"] for row in dataset.annual_signal_history["9700000"]} >= {
            "2024-02-20",
            "2025-02-20",
        }
        review = client.post(
            "/api/tasks/review", json={"strategy_id": Q2, "dataset_id": newest["id"]}
        )
        assert review.status_code == 202, review.text
        assert process_one(store)
        batch = client.post(
            "/api/tasks/backtests",
            json={
                "dataset_id": newest["id"],
                "strategy_ids": IDS,
                "start": str(START),
                "end": "2024-03-28",
            },
        )
        assert batch.status_code == 202 and batch.json()["count"] == 6, batch.text
        for _ in IDS:
            assert process_one(store)
        for saved in store.jobs():
            assert saved["state"] == "complete", saved["message"]
            if saved["kind"] == "backtest":
                book = store.result(saved["result_id"])
                decision = book["decisions"][0]
                assert len(decision["targets"]) == 20
                assert all(
                    not s["components"]["incumbent"] for s in decision["signals"]
                )
                assert decision["factor_coverage"]["covered"] == 36
        for id_ in IDS:
            blocked = client.post(
                "/api/paper/config",
                json={
                    "strategy_id": id_,
                    "universe": "custom",
                    "symbols": ["ZZAA", "SPY"],
                    "data_start": "2023-01-03",
                },
            )
            assert blocked.status_code == 422 and "research only" in blocked.text


def test_through_2023_repairs_are_pinned_and_audited_by_accession(
    tmp_path, monkeypatch
):
    from dataclasses import replace

    from aperture import dated_sectors
    from aperture.domain import COMBINED_YIELD, runnable_strategy

    store = Store(tmp_path / "historical.db")
    base = store.dataset(save_price_volume_fixture(store)["id"])
    days = calendar.sessions(date(2022, 1, 3), date(2023, 12, 29))
    bars = {
        s: tuple(
            replace(bar, session=d, available_at=calendar.available_time(d))
            for d, bar in zip(days, series)
        )
        for s, series in base.bars.items()
    }
    labels = {
        s: [sector, str(9700000 + i)]
        for i, (s, sector) in enumerate(sorted(base.sectors.items()))
    }
    monkeypatch.setattr(
        dated_sectors,
        "development_archive",
        lambda: ({"timestamp": "2022-01-03T16:00:00+00:00", "rows": labels},),
    )
    membership = dict(
        base.metadata["membership"],
        coverage_start=str(days[0]),
        coverage_end=str(days[-1]),
        rosters=[{"effective": str(days[0]), "symbols": list(labels)}],
    )
    historical = replace(
        base,
        id="past",
        digest="past",
        bars=bars,
        metadata={"provider": "alpaca", "membership": membership},
    )
    store.save_dataset(historical, b"historical", [])
    api = FictionalProvider()
    cik = "9700000"
    rows = data.read_issuer(api, cik, "2020-01-01", "2023-12-29")
    current = rows[-1]
    missing = {k: v for k, v in current.items() if k != "eps"}
    monkeypatch.setattr(data, "seed", lambda: {cik: [rows[0], missing]})
    prior = store.dataset("past")
    saved = data.attach(store, "past", lambda *_: None, provider=api)
    assert saved["metadata"][data.PROVIDER]["corrections"] == 1
    assert store.dataset("past") == prior
    ds = research_dataset(
        store, saved["id"], runnable_strategy(COMBINED_YIELD), end=days[-1]
    )
    assert ds.annual_signal_history[cik][-1]["eps"] == current["eps"]
    assert "eps" not in data.load(store, prior.metadata, days[-1])[cik][-1]
    with TestClient(create_app(store.path, None)) as client:
        result = client.get(f"/api/datasets/{saved['id']}/annual-filing-audit")
        assert result.is_success
        audit = result.json()
    correction = audit["corrections"][0]
    assert (
        correction["accession"] == current["accession"]
        and correction["source"] == current["source"]
    )
    assert correction["before"] == {"eps": None} and correction["after"] == {
        "eps": current["eps"]
    }
    dates = audit["decisions"][COMBINED_YIELD]
    assert len(dates) > 45 and dates[-1]["date"] == "2023-12-29"
    assert not any(
        r["revised"] for r in dates if r["date"] < current["available_at"][:10]
    )
    assert dates[-1]["revised"] == [current["accession"]]
    assert (dates[-1]["before_covered"], dates[-1]["covered"]) == (35, 36)
    assert dates[-1]["before_eligible"] == dates[-1]["eligible"] == 36
    for bad in (dict(current, end="2022-11-30"), dict(current, income_conflict=True)):
        log = []
        assert data.combine({cik: [bad]}, corrections=log)[cik][-1] == missing
        assert log[0]["skipped"]

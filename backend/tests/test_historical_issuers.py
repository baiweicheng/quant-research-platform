import hashlib
from dataclasses import replace
from datetime import date
from types import SimpleNamespace

import pytest

from aperture.domain import ResearchError
from aperture.historical_issuers import ISSUERS, VERSION, verify, mapping_evidence
from aperture.providers import ResourceMissing
from test_dated_research import vendor, payload  # noqa: F401
from test_fundamentals import dataset, FixtureProvider  # noqa: F401


@pytest.mark.parametrize("symbol", list(ISSUERS))
def test_exact_dated_filing_and_quote_vintage_are_required(symbol, monkeypatch):
    proof = ISSUERS[symbol]
    raw = b"Independent historical ticker and issuer cover fixture"
    monkeypatch.setitem(proof, "sha256", hashlib.sha256(raw).hexdigest())
    calls = []
    api = SimpleNamespace(document=lambda url: calls.append(url) or raw)
    listings = proof.get("listing_ids")
    result = verify(symbol, proof["quote_asof"], api, listings)
    assert result == {"symbol": symbol, "version": VERSION, **proof}
    assert calls == [proof["url"]]
    assert verify(symbol, "2026-11-06", api, listings) is None
    assert verify("UNREVIEWED", proof["quote_asof"], api, listings) is None
    assert calls == [proof["url"]]
    api.document = lambda url: b"Changed issuer evidence"
    with pytest.raises(ResearchError, match="fingerprint changed"):
        verify(symbol, proof["quote_asof"], api, listings)


def test_still_listed_issuer_follows_later_vintages_only_with_the_reviewed_listings(
    monkeypatch,
):
    proof = ISSUERS["SOLS"]
    raw = b"Still-listed issuer fixture"
    monkeypatch.setitem(proof, "sha256", hashlib.sha256(raw).hexdigest())
    api = SimpleNamespace(document=lambda url: raw)
    listings = proof["listing_ids"]
    # A later Update moves the latest quote vintage forward.
    assert (
        verify("SOLS", "2026-12-31", api, list(reversed(listings)))["cik"]
        == proof["cik"]
    )
    assert verify("SOLS", "2026-11-06", api, listings) is None
    # A new or missing directory record under the ticker fails closed.
    assert verify("SOLS", "2026-12-31", api, [*listings, "another-listing"]) is None
    assert verify("SOLS", "2026-12-31", api, listings[:1]) is None
    supplied = {"symbol": "SOLS", "version": VERSION, **proof}
    metadata = {
        "historical_issuer_evidence": {"SOLS": supplied},
        "identity_resolution": {
            "SOLS": {"asof": "2026-12-31", "candidate_ids": sorted(listings)}
        },
    }
    assert mapping_evidence(metadata, "SOLS") == supplied
    metadata["identity_resolution"]["SOLS"]["candidate_ids"] = listings[:1]
    assert mapping_evidence(metadata, "SOLS") is None


def test_imported_or_stale_evidence_cannot_override_current_issuer():
    proof = {"symbol": "TMK", "version": VERSION, **ISSUERS["TMK"]}
    metadata = {
        "historical_issuer_evidence": {"TMK": proof},
        "identity_resolution": {"TMK": {"asof": proof["quote_asof"]}},
    }
    assert mapping_evidence(metadata, "TMK") == proof
    assert mapping_evidence({**metadata, "identity_resolution": {}}, "TMK") is None
    metadata["historical_issuer_evidence"]["TMK"] = {**proof, "cik": "0000000002"}
    assert mapping_evidence(metadata, "TMK") is None


@pytest.mark.parametrize("symbol", ["ARNC", "DWDP"])
def test_separation_issuer_mapping_requires_the_repaired_price_contract(symbol):
    proof = {"symbol": symbol, "version": VERSION, **ISSUERS[symbol]}
    metadata = {
        "historical_issuer_evidence": {symbol: proof},
        "identity_resolution": {symbol: {"asof": proof["quote_asof"]}},
        "normalizer_version": "dated-research-inputs-v7-native-date-reconciliation",
    }
    assert mapping_evidence(metadata, symbol) is None
    for contract in proof["required_price_contracts"]:
        metadata["normalizer_version"] = contract
        assert mapping_evidence(metadata, symbol) == proof
    contracts = proof["required_price_contracts"]
    old = {**proof, "required_price_contracts": contracts[:-1]}
    metadata["historical_issuer_evidence"][symbol] = old
    assert mapping_evidence(metadata, symbol) is None
    metadata["normalizer_version"] = contracts[-2]
    assert mapping_evidence(metadata, symbol) == old
    old["required_price_contracts"] = [contracts[-2]]
    assert mapping_evidence(metadata, symbol) is None


def test_primary_issuer_revalidation_preserves_old_quotes_and_other_blocks(
    vendor,  # noqa: F811
    monkeypatch,
):
    from aperture import membership
    from aperture.research_data import download, MISSING_DIRECTORY

    store, api, state = vendor
    audit = {
        "kind": "historical",
        "coverage_start": "2016-01-04",
        "coverage_end": "2017-02-10",
        "additional_symbols": [],
        "rosters": [
            {"effective": "2016-01-04", "symbols": ["ABC", "NEW"]},
            {"effective": "2017-02-04", "symbols": ["NEW"]},
        ],
    }
    monkeypatch.setattr(
        membership, "resolve", lambda *a: (["ABC", "NEW", "SPY"], audit, {})
    )
    get = api.get

    def directory(provider, url, params=None, ttl=300):
        if url.endswith("/assets/ABC"):
            raise ResourceMissing("No current listing")
        return [r for r in get(provider, url, params, ttl) if r["symbol"] != "ABC"]

    api.get = directory
    old = store.dataset(download(store, payload(), lambda *a: None, api)["id"])
    assert any(i["reason"] == MISSING_DIRECTORY for i in old.metadata["input_issues"])
    raw = b"ABC common listing, independently dated"
    proof = {
        **ISSUERS["TMK"],
        "cik": "0000000001",
        "quote_asof": "2017-02-03",
        "sha256": hashlib.sha256(raw).hexdigest(),
    }
    monkeypatch.setitem(ISSUERS, "ABC", proof)
    api.document = lambda url: raw
    other = {
        "symbol": "ABC",
        "kind": "identity",
        "start": "2016-01-04",
        "end": "2017-02-03",
        "reason": "Separate unresolved action identity",
    }
    changed = replace(
        old,
        metadata={
            **old.metadata,
            "input_issues": [*old.metadata["input_issues"], other],
        },
    )
    state["latest"] = date(2017, 2, 10)
    new = store.dataset(
        download(store, payload("2017-02-10"), lambda *a: None, api, base=changed)["id"]
    )
    assert not any(
        i["reason"] == MISSING_DIRECTORY for i in new.metadata["input_issues"]
    )
    assert any(i["reason"] == other["reason"] for i in new.metadata["input_issues"])
    assert mapping_evidence(new.metadata, "ABC")["cik"] == "0000000001"
    assert (
        new.metadata["historical_identity_revalidation"][0]["issuer_evidence"]["url"]
        == proof["url"]
    )
    assert tuple(b for b in new.bars["ABC"] if b.session < date(2017, 1, 24)) == tuple(
        b for b in old.bars["ABC"] if b.session < date(2017, 1, 24)
    )
    assert any(
        i["reason"] == MISSING_DIRECTORY
        for i in store.dataset(old.id).metadata["input_issues"]
    )


def test_dated_issuer_loads_historical_financials_without_current_ticker_guess(
    dataset,  # noqa: F811
    tmp_path,
    monkeypatch,
):
    from aperture.store import Store
    from aperture.fundamentals import attach, as_of

    store = Store(tmp_path / "issuer.sqlite3")
    proof = {**ISSUERS["TMK"], "cik": "0000000001", "quote_asof": "2024-08-30"}
    monkeypatch.setitem(ISSUERS, "ABC", proof)
    evidence = {"symbol": "ABC", "version": VERSION, **proof}
    base = replace(
        dataset,
        fundamentals={},
        metadata={
            "historical_issuer_evidence": {"ABC": evidence},
            "identity_resolution": {"ABC": {"asof": proof["quote_asof"]}},
        },
    )
    store.save_dataset(base, b"Independent prices", [])

    class HistoricalProvider(FixtureProvider):
        def get(self, provider, url, **kwargs):
            if "tickers_exchange" in url:
                # The current ticker belongs to someone else; only the exact
                # reviewed historical quote context can select old issuer 1.
                return {"fields": ["cik", "ticker"], "data": [[2, "ABC"]]}
            assert "CIK0000000001" in url
            return super().get(provider, url, **kwargs)

    result = store.dataset(
        attach(store, base.id, lambda *a: None, HistoricalProvider())["id"]
    )
    assert result.fundamentals["ABC"] and all(
        r.cik == "0000000001" for r in result.fundamentals["ABC"]
    )
    assert as_of(result.fundamentals["ABC"], date(2023, 2, 10)) is None
    assert as_of(result.fundamentals["ABC"], date(2023, 2, 13)).eps == 4
    assert (
        result.metadata["fundamentals"]["coverage"][0]["historical_issuer_evidence"]
        == evidence
    )


def test_original_arnc_metadata_remains_valid_after_cosmetic_source_recheck():
    proof = {
        "symbol": "ARNC",
        "version": VERSION,
        **ISSUERS["ARNC"],
        "content_sha256": "d6c40d8f10e6440ceda0b5139e551b903ed5e4174415a7063b386beca651ed99",
    }
    metadata = {
        "historical_issuer_evidence": {"ARNC": proof},
        "identity_resolution": {"ARNC": {"asof": proof["quote_asof"]}},
        "normalizer_version": proof["required_price_contracts"][-1],
    }
    assert mapping_evidence(metadata, "ARNC") == proof
    proof["cik"] = "0001790982"  # The separated child remains a different issuer.
    assert mapping_evidence(metadata, "ARNC") is None


def test_cxo_supports_previously_verified_and_new_source_receipts():
    current = {"symbol": "CXO", "version": VERSION, **ISSUERS["CXO"]}
    assert current["url"].endswith("/cxo-20200930.htm")
    original = {
        **current,
        "url": "https://www.sec.gov/Archives/edgar/data/1358071/000135807120000059/R1.htm",
        "sha256": "948c1428d2b71f65e0805dd211d87c5544a26ab5bcf3baa890c6f7e5efaf1433",
        "content_sha256": "c7e2d0344e6a301dd984f610aa32efa8338f16fa0bafc4361cc167c68e12a03c",
    }
    metadata = {"identity_resolution": {"CXO": {"asof": "2021-01-20"}}}
    for proof in (current, original):
        metadata["historical_issuer_evidence"] = {"CXO": proof}
        assert mapping_evidence(metadata, "CXO") == proof
    metadata["historical_issuer_evidence"]["CXO"] = {
        **original,
        "sha256": current["sha256"],
    }
    assert mapping_evidence(metadata, "CXO") is None

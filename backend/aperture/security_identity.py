"""Small reviewed identity conflicts; no guessed cross-issuer accounting."""

from datetime import date


def ticker_reuse(renames, last_membership, selected):
    """Separate later users of a terminated historical member's symbol.

    A constant CUSIP across a rename proves continuity of the incoming
    security only. Index removal alone does not establish a termination.
    Leave current, explicit and overlapping cohorts to the usual checks.
    """
    from .historical_mergers import MERGERS
    from .historical_timing import TIMING
    from .reviewed_events import TERMINALS

    closures = {
        **MERGERS,
        **TIMING,
        **TERMINALS,
        "PARA": {
            "effective": "2025-08-07",
            "url": "https://www.nasdaqtrader.com/TraderNews.aspx?id=ECA2025-414",
        },
    }
    rejected = {}
    for link in renames:
        old, new = link["old_symbol"], link["new_symbol"]
        closure = closures.get(new)
        if (
            closure
            and new in last_membership
            and old not in last_membership
            and new not in selected
            and old not in selected
            and str(last_membership[new]) <= closure["effective"] < link["process_date"]
        ):
            rejected[link["id"]] = {
                "status": "rejected",
                "symbol": new,
                "raw_symbol": old,
                "kind": "name_changes",
                "date": link["process_date"],
                "basis": (
                    f"{old} adopted {new} on {link['process_date']} after the indexed "
                    f"security terminated on {closure['effective']}. {closure['url']}"
                ),
            }
    return rejected


def reconcile_current_listings(api, candidates, members, first_membership):
    """Resolve duplicate provider IDs only in a supported current-index cohort.

    Match every descriptive listing field, the unique active record and an
    individual lookup. The first eligible date must be no earlier than the
    current constituent's recorded admission. Old/reused tickers and different
    classes/names remain unresolved; all original IDs remain in the audit.
    """
    from urllib.parse import quote

    from .config import PAPER_URL
    from .domain import ResearchError

    audit = {}
    for symbol, observed in members.items():
        rows = list(candidates.get(symbol, {}).values())
        if (
            len(rows) < 2
            or not observed.get("date_added")
            or symbol not in first_membership
        ):
            continue
        if first_membership[symbol] < date.fromisoformat(observed["date_added"]):
            continue
        fields = ("symbol", "name", "exchange", "class")
        if (
            any(not r.get(k) for r in rows for k in fields)
            or len({tuple(r[k] for k in fields) for r in rows}) != 1
        ):
            continue
        active = [r for r in rows if r.get("status") == "active"]
        if len(active) != 1:
            continue
        asset = api.get(
            "alpaca", PAPER_URL + "/v2/assets/" + quote(symbol, safe=""), ttl=86400
        )
        if (
            not isinstance(asset, dict)
            or asset.get("id") != active[0]["id"]
            or asset.get("status") != "active"
            or any(asset.get(k) != active[0][k] for k in fields)
        ):
            raise ResearchError(
                f"{symbol}: individual and bulk listing identities disagree."
            )
        audit[symbol] = {
            "basis": "Matching provider lookup and identical listing descriptors, within the current constituent admission cohort",
            "all_candidate_ids": sorted(candidates[symbol]),
            "selected_id": asset["id"],
            "date_added": observed["date_added"],
            "first_eligible": str(first_membership[symbol]),
        }
        candidates[symbol] = {asset["id"]: asset}
    return audit


def supplement_listing_directory(api, candidates, names):
    """Resolve omissions in bulk assets without overriding a listed collision.

    The individual endpoint can retain inactive listings omitted by both bulk
    directories. This supplies the same provider metadata, not certification of
    an issuer's entire history. Existing corporate-action/identity gates apply.
    """
    from urllib.parse import quote

    from .config import PAPER_URL
    from .domain import ResearchError
    from .providers import ResourceMissing

    lookups = {}
    for symbol in sorted(set(names)):
        if candidates.get(symbol):
            continue
        try:
            asset = api.get(
                "alpaca", PAPER_URL + "/v2/assets/" + quote(symbol, safe=""), ttl=86400
            )
        except ResourceMissing:
            lookups[symbol] = {"status": "not_found"}
            continue
        if (
            not isinstance(asset, dict)
            or asset.get("symbol") != symbol
            or not isinstance(asset.get("id"), str)
            or not asset["id"]
            or not asset.get("name")
        ):
            raise ResearchError(
                f"{symbol}: individual asset lookup returned inconsistent listing metadata."
            )
        candidates[symbol][asset["id"]] = asset
        lookups[symbol] = {"status": "found", "listing_id": asset["id"]}
    return lookups


BNY_GAP = (
    "BNY bank prices are paired with unrelated former BNY municipal-fund actions "
    "in the provider capture. The bank/fund action identities are not reconciled; "
    "this security is excluded rather than applying the fund's merger or income. "
    "https://www.bny.com/corporate/global/en/about-us/newsroom/press-release/bny-announces-planned-change-of-stock-ticker-symbol-to-bny-130465.html "
    "https://www.sec.gov/Archives/edgar/data/882150/000119312526043113/d104966d425.htm"
)


DOW_GAP = (
    "DOW history before April 2, 2019 mixes the old Dow Chemical listing, its "
    "2017 DowDuPont conversion and the new Dow Inc. listing. The provider "
    "returns zero-volume flat quotes through the intervening period without "
    "the old merger terms. This historical identity path is not reconciled. "
    "https://investors.dow.com/en/news/news-details/2019/Dow-completes-separation-from-DowDuPont/default.aspx "
    "https://www.sec.gov/Archives/edgar/data/1666700/000166670017000026/dowdupont3q17093017.htm"
)


def known_gaps(names, first, last):
    """Unreconciled identity paths that still require exclusion.

    BNY's fund records are now rejected by their raw-symbol epoch and DOW's
    pre-separation quotes are outside its reviewed listing lifetime
    (``reviewed_events``), so neither needs a blanket gap. The constants stay
    to remove the superseded issues from earlier snapshots.
    """
    return []


def freeze_historical_quotes(base, symbol, asof, begin):
    """Do not ask an expired/ambiguous vintage for today's unrelated quotes.

    Preserve its complete saved history, including prior scheduled exits. A
    new/current cohort is still refreshed normally; full Download revalidates.
    """
    return bool(
        base
        and symbol in base.bars
        and asof < begin
        and (not base.bars[symbol] or max(b.session for b in base.bars[symbol]) < begin)
    )

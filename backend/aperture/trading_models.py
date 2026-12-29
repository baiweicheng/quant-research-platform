"""Current index inputs and review-to-review state for the Paper trackers."""

import json
from dataclasses import replace
from datetime import date, timedelta

import httpx

from . import filed_shares, insider_data
from .annual_signal_data import issuer_at
from .domain import ResearchError, decimal
from .recent_insider_investment import PURCHASE_LOOKBACK, RecentInsiderInvestment
from .sectors import normalize


def current_labels(dataset, decision):
    roster = dataset.metadata.get("membership") or {}
    if roster.get("kind") != "current" or roster.get("coverage_start") != str(decision):
        raise ResearchError(
            "Refresh the current S&P 500 roster for this weekly review."
        )
    labels = {}
    for row in roster["members"]:
        symbol = row["symbol"]
        cik = issuer_at(symbol, row.get("cik"), decision)
        sector = normalize(dataset.sectors.get(symbol))
        if cik.isdecimal() and int(cik) and sector != "Unknown":
            labels[symbol] = (sector, cik)
    if not labels:
        raise ResearchError(
            "Refresh S&P 500 sectors and issuer identifiers for this review."
        )
    return labels


def sampling_inputs(store, dataset, decision, labels, insider, progress):
    """Use only the companyfacts captures pinned to this trading download."""
    issuers = {cik for _, cik in labels.values()}
    observations = dataset.metadata.get("fundamentals", {}).get("observation_ids")
    if not observations:
        raise ResearchError("Missing SEC share captures. Retry weekly preparation.")
    shares, _ = filed_shares.filed_extension(
        store, set(observations), issuers, decision
    )
    if not insider:
        return replace(dataset, filed_share_history=shares), {}

    # A disclosure first becomes available on the following trading session.
    cutoff = decision - timedelta(days=1)
    with httpx.Client(timeout=45, follow_redirects=True) as client:
        purchases, through, source = insider_data.mirror_purchases(
            client,
            issuers,
            cutoff,
            lambda n, msg: progress(62 + n // 4, msg),
            start=decision - timedelta(days=PURCHASE_LOOKBACK),
        )
    if through < cutoff:
        raise ResearchError(
            f"Form 4 disclosures cover through {through}. Retry when the archive covers {cutoff}."
        )
    raw = json.dumps(purchases, sort_keys=True, separators=(",", ":")).encode()
    checksum = filed_shares.digest(raw)
    evidence = {
        "version": insider_data.VERSION,
        "through": str(through),
        "sha256": checksum,
        "observation_id": store.observe(
            insider_data.PROVIDER, f"trading:{checksum}", raw
        ),
        "source": source,
    }
    return replace(
        dataset, insider_research={"shares": shares, "purchases": purchases}
    ), {"form4": evidence}


def sampling_decision(model, decision, policy, held, prior, labels, evidence):
    """A weekly eligibility check may leave the monthly portfolio untouched."""
    excluded = set(model.dataset.metadata.get("research_exclusions", ()))
    market = model.candidates(
        decision, paper_labels={s: v for s, v in labels.items() if s not in excluded}
    )
    roster = model.dataset.metadata["membership"]["members"]
    # Models collapse dual listings. Count an issuer once, including in the denominator.
    total = len({cik for _, cik in labels.values()}) + len(roster) - len(labels)
    if len(market) * 100 < total * 95:
        raise ResearchError(
            "Fewer than 95% of index issuers have current market and SEC size inputs. Retry weekly preparation."
        )
    insider = isinstance(model, RecentInsiderInvestment)
    # A class can legitimately lose to a more liquid share class. Check
    # each held listing separately before treating a missing candidate as an exit.
    members = {row["symbol"] for row in roster}
    measured = {r.symbol for r in market}
    for symbol in sorted((held & members) - measured):
        if (
            symbol in excluded
            or symbol not in labels
            or not model.candidates(decision, paper_labels={symbol: labels[symbol]})
        ):
            raise ResearchError(
                f"{symbol} lacks verified market, issuer or filing inputs. Refresh before preparing a sale."
            )
    previous = {}
    if prior:
        identities = prior["factor_coverage"]["selected_identities"]
        previous = {s: tuple(label) for s, label in identities.items() if s in held}
        if insider:
            model.prior_sectors = previous
        else:
            model.incumbents = previous
        if held == identities.keys() and all(
            prior["asset_ids"].get(s)
            == model.dataset.metadata.get("identity_resolution", {})
            .get(s, {})
            .get("listing_id")
            for s in held
        ):
            day = date.fromisoformat(prior["decision_session"])
            model.month = day.year, day.month
    result = model.decision(decision, policy, previous, market=market)
    audit = {**evidence, "measured_issuers": len(market), "index_issuers": total}
    if result is None:
        # Keep the original targets as a reference. Do not trade away drift.
        audit.update(selected_identities=previous, hold=True)
        targets = {r["symbol"]: decimal(r["weight"]) for r in prior["targets"]}
        return (
            [],
            [],
            targets,
            [
                "All holdings remain eligible. Keep the existing portfolio until the next monthly decision or eligibility change."
            ],
            audit,
        )
    ranked, exclusions, targets, notes, counts = result
    audit.update(
        counts, selected_identities=model.prior_sectors if insider else model.incumbents
    )
    if insider:
        notes.append(insider_data.NOTE)
    notes.append(
        "Rebalance at the first review each month or when holdings or eligibility change."
    )
    return ranked, exclusions, targets, notes, audit

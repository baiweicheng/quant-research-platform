"""Incremental acquisition, immutable research vintages and explicit lineage."""

import hashlib
import json
from dataclasses import replace
from datetime import date, timedelta
from functools import partial

from . import (
    annual_signal_data,
    calendar,
    dated_sectors,
    insider_data,
    macro_factors_data,
    membership,
    patient_holders_data,
)
from .domain import ARCHIVED_STRATEGIES, STRATEGIES, ResearchError
from .providers import Provider, download_market
from .snapshots import family
from .store import now

OVERLAP_DAYS = 10
NOTE = "Incremental update: existing symbols refresh the last 10 calendar days plus new sessions; new symbols receive full backfill. Earlier prices/actions stay frozen. Use a full download to revalidate older history."
RESEARCH_INPUTS = (
    ("Dated sectors", "requires_dated_sectors", dated_sectors),
    ("Annual filing signals", "requires_filing_signals", annual_signal_data),
    ("Insider research inputs", "requires_insider_research", insider_data),
    ("Patient-holder 13F inputs", "requires_patient_holders", patient_holders_data),
    ("Macro and factor inputs", "requires_macro_factors", macro_factors_data),
)


def _historical_base(store, metadata):
    from .membership_sources import VERSION as HISTORY_VERSION

    audit = metadata.get("membership") or {}
    hist = (
        audit.get("historical")
        if audit.get("kind") == "combined"
        else (audit if audit.get("kind") == "historical" else None)
    )
    if not hist:
        return None
    original_id = (
        (hist.get("identity_basis") or {}).get("original_membership_id")
        or (audit.get("historical_source") or {}).get("id")
        or hist.get("id")
    )
    if not original_id:
        return None
    saved = store.membership("historical", original_id)
    if (
        saved
        and saved.get("rosters")
        and saved.get("history_version") == HISTORY_VERSION
    ):
        return saved
    return None


def refresh_roster(store, mode, *, historical_base=None):
    if mode == "sp500_current":
        return {"current": membership.refresh(store, "current")}
    if mode == "sp500":
        return (
            membership.refresh_all(store, historical_base=historical_base)
            if historical_base is not None
            else membership.refresh_all(store)
        )
    return {}


def update(store, identifier, progress, provider=None, *, complete=False):
    snapshots = store.datasets()
    requested = next((d for d in snapshots if d["id"] == identifier), None)
    if requested is None:
        raise ResearchError("That dataset was not found. Choose one from Data.")
    base = store.dataset(
        requested.get("metadata", {}).get("price_dataset_id", identifier)
    )
    stages = []
    if dated_sectors.historical_market(base.metadata):
        series = family(requested)
        installed = {
            source.PROVIDER
            for _, _, source in RESEARCH_INPUTS
            if any(
                summary.get("metadata", {}).get(source.PROVIDER)
                and family(summary) == series
                for summary in snapshots
            )
        }
        stages = [
            (label, source)
            for label, flag, source in RESEARCH_INPUTS
            if source.PROVIDER in installed
            or (
                complete
                and any(
                    recipe["implemented"]
                    and recipe["id"] not in ARCHIVED_STRATEGIES
                    and recipe.get(flag)
                    for recipe in STRATEGIES
                )
            )
        ]
        if (
            stages
            and stages[0][1] is not dated_sectors
            and any(source is not macro_factors_data for _, source in stages)
        ):
            # Annual filing, insider, and 13F inputs depend on the dated archive.
            stages.insert(0, (RESEARCH_INPUTS[0][0], dated_sectors))

    market_share = 65 if stages else 100
    saved = _update_market(
        store,
        requested,
        base,
        lambda n, message: progress(n * market_share // 100, message),
        provider,
        complete=complete or bool(stages),
    )
    if saved["end"] <= str(dated_sectors.SEED_END):
        stages = [
            (label, source) for label, source in stages if source is annual_signal_data
        ]
    if not stages:
        return saved

    failures = []
    for index, (label, source) in enumerate(stages):
        start = market_share + (99 - market_share) * index // len(stages)
        stop = market_share + (99 - market_share) * (index + 1) // len(stages)
        progress(start, f"Checking {label.lower()}")
        attach = source.attach
        if source is annual_signal_data:
            attach = partial(attach, provider=provider)
        try:
            saved = attach(
                store,
                saved["id"],
                lambda n, message, start=start, stop=stop: progress(
                    start + n * (stop - start) // 100, message
                ),
            )
        except ResearchError as error:
            failures.append(f"{label}: {error}")
            if source is dated_sectors:
                # Independent market-wide macro/factor feeds can still refresh if dated sectors fail.
                if any(s is macro_factors_data for _, s in stages[index + 1 :]):
                    continue
                break
    if failures:
        raise ResearchError(
            f"Updated prices and SEC financial data were saved through {saved['end']}. "
            "Some Research inputs could not be refreshed. Retry Update dataset or use More refresh options. "
            + " ".join(failures)
        )
    return saved


def research_coverage(saved):
    metadata = saved.get("metadata", {})
    dates = [
        (label, through)
        for label, _, source in RESEARCH_INPUTS
        if (through := metadata.get(source.PROVIDER, {}).get("through"))
    ]
    coverage = [f"{label} through {through}." for label, through in dates]
    if any(through < saved["end"] for _, through in dates):
        coverage.append("Some Research inputs are behind the latest market date.")
    return " ".join(coverage)


def _update_market(store, requested, base, progress, provider, *, complete):
    from .research_data import VERSION as RESEARCH_VERSION

    audit = base.metadata.get("membership")
    mode = "custom"
    if audit:
        mode = "sp500_current" if audit.get("kind") == "current" else "sp500"
    normalizer = base.metadata.get("normalizer_version")
    if normalizer in {
        "dated-research-inputs-v1",
        "dated-research-inputs-v2-reviewed-actions",
        "dated-research-inputs-v3-holding-lifetimes",
        "dated-research-inputs-v4-identity-guards",
        "dated-research-inputs-v5-listing-and-market-timing",
        "dated-research-inputs-v6-dated-issuers",
        "dated-research-inputs-v7-native-date-reconciliation",
        "dated-research-inputs-v8-reviewed-separations",
        "dated-research-inputs-v9-reviewed-security-events",
        "dated-research-inputs-v10-ordinary-dividends",
        "dated-research-inputs-v11-verified-actions",
        "dated-research-inputs-v12-action-refresh",
        "dated-research-inputs-v13-dependency-actions",
        RESEARCH_VERSION,
    }:
        from .bundles import download

        historical_id = None
        if audit:
            progress(2, "Refreshing membership before the incremental update")
            hist_base = (
                _historical_base(store, base.metadata) if mode == "sp500" else None
            )
            refreshed = refresh_roster(store, mode, historical_base=hist_base) or {}
            if hist_base is not None and refreshed.get("historical"):
                historical_id = refreshed["historical"]["id"]
        # Earlier input contracts froze vendor actions that reviewed records
        # now correct (duplicate dividends, distributions recorded as splits,
        # other securities' actions). Their first update revalidates the full
        # history once; later updates of the current contract are incremental.
        # The earlier snapshot and its saved results are never modified.
        incremental = base if normalizer == RESEARCH_VERSION else None
        if incremental is None:
            progress(3, "Input corrections changed; revalidating the full history once")
        return download(
            store,
            {
                "name": base.name,
                "universe": mode,
                "symbols": audit.get("additional_symbols", [])
                if audit
                else base.metadata.get("custom_symbols", list(base.bars)),
                "start": base.metadata["download"]["start"],
                "end": str(calendar.latest_complete()),
            },
            progress,
            provider,
            base=incremental,
            refresh=True,
            **({"historical_id": historical_id} if historical_id else {}),
        )
    if normalizer and normalizer.startswith("dated-research-inputs-"):
        raise ResearchError(
            "This dataset uses an unsupported research input version. Update Aperture before refreshing it."
        )
    if base.kind == "synthetic" or base.metadata.get("provider") != "alpaca":
        raise ResearchError(
            "Update dataset supports downloaded Alpaca snapshots. Import a new CSV for other sources."
        )
    latest = calendar.latest_complete()
    start = date.fromisoformat(base.metadata["download"]["start"])
    old_end = max(b.session for rows in base.bars.values() for b in rows)
    if latest < old_end:
        raise ResearchError(
            "The saved dataset is ahead of the latest completed session; check the clock."
        )
    extras = audit.get("additional_symbols", []) if audit else sorted(base.bars)
    progress(2, "Refreshing membership evidence and planning the incremental update")
    refresh_roster(store, mode)
    names, new_audit, sectors = membership.resolve(
        store, {"universe": mode, "symbols": extras}, start, latest
    )
    # Retain departed names and every existing series. No universe refresh can
    # silently remove an input or a held/departed security's prices.
    names = membership.symbols(set(names) | set(base.bars))
    if len(calendar.sessions(start, latest)) * len(names) > membership.MAX_BARS:
        raise ResearchError("Updated snapshot exceeds 4,000,000 daily bars.")
    overlap = max(start, old_end - timedelta(days=OVERLAP_DAYS))
    existing, newcomers = sorted(set(base.bars)), sorted(set(names) - set(base.bars))
    api = provider or Provider(store)
    pieces = []
    try:
        for stocks, first, label in [
            (existing, overlap, "Refreshing recent prices/actions"),
            (newcomers, start, "Backfilling new members"),
        ]:
            if not stocks:
                continue
            progress(8 if not pieces else 48, label)
            piece, raw, _ = download_market(
                store,
                {
                    "name": "Update inputs",
                    "universe": mode,
                    "symbols": extras,
                    "start": str(first),
                    "end": str(latest),
                    "capture_available": True,
                },
                lambda n, t: progress((8 if not pieces else 48) + round(n * 0.35), t),
                api,
                persist=False,
                resolved=(stocks, new_audit, sectors),
            )
            pieces.append((piece, raw, first))
        bars = {s: {b.session: b for b in rows} for s, rows in base.bars.items()}
        unavailable = dict(base.metadata.get("unavailable_symbols", {}))
        securities = {s["symbol"]: s for s in base.metadata.get("securities", [])}
        observations = list(base.metadata.get("observation_ids", []))
        for piece, _, first in pieces:
            for security in piece.metadata["securities"]:
                old = securities.get(security["symbol"])
                if old and old.get("id") != security.get("id"):
                    raise ResearchError(
                        f"{security['symbol']}: provider identity changed. Incremental prices cannot be spliced across securities; run a full identity review/download."
                    )
                securities[security["symbol"]] = security
            for symbol, rows in piece.bars.items():
                # Replace the complete overlap, including deleted/corrected
                # bars and removed actions. Retaining missing old rows would
                # conceal a provider correction or acquisition failure.
                bars[symbol] = {
                    d: b for d, b in bars.get(symbol, {}).items() if d < first
                }
                bars[symbol].update((b.session, b) for b in rows)
            for symbol, reason in piece.metadata.get("unavailable_symbols", {}).items():
                prior = unavailable.get(symbol)
                unavailable[symbol] = (
                    prior + "; " + reason
                    if prior and reason not in prior
                    else (prior or reason)
                )
            observations.extend(piece.metadata.get("observation_ids", []))
        expected = set(calendar.sessions(start, latest))
        health = [
            {
                "symbol": s,
                "rows": len(rows),
                "expected": len(expected),
                "missing_count": len(expected - rows.keys()),
                "missing_examples": [
                    str(d) for d in sorted(expected - rows.keys())[:10]
                ],
                "start": str(min(rows)) if rows else None,
                "end": str(max(rows)) if rows else None,
                "reason": unavailable.get(s),
            }
            for s, rows in sorted(bars.items())
        ]
        lineage = {
            "contract": "incremental-snapshot-v1",
            "parent_dataset_id": base.id,
            "parent_digest": base.digest,
            "membership": new_audit,
            "overlap_start": str(overlap),
            "end": str(latest),
            "pieces": [store.capture_source(raw) for _, raw, _ in pieces],
        }
        raw = json.dumps(lineage, sort_keys=True).encode()
        digest = hashlib.sha256(raw).hexdigest()
        metadata = {
            **{
                key: value
                for key, value in base.metadata.items()
                if key not in {source.PROVIDER for _, _, source in RESEARCH_INPUTS}
            },
            "membership": new_audit,
            "securities": list(securities.values()),
            "unavailable_symbols": unavailable,
            "coverage": health,
            "observation_ids": sorted(set(observations)),
            "download": {"symbols": names, "start": str(start), "end": str(latest)},
            "universe": new_audit["mode"]
            if new_audit
            else base.metadata.get("universe"),
            "sector_basis": "Unknown historical sectors; no current classification backfill"
            if new_audit
            else base.metadata.get("sector_basis"),
            "retrieved_at": now(),
            "identity_asof": str(latest),
            "identity_resolution": {
                **base.metadata.get("identity_resolution", {}),
                **{
                    s: evidence
                    for p, _, _ in pieces
                    for s, evidence in p.metadata.get("identity_resolution", {}).items()
                },
            },
            "action_count": sum(
                (b.split != 1) + (b.dividend > 0)
                for rows in bars.values()
                for b in rows.values()
            ),
            "action_count_basis": "Normalized split/dividend days, including frozen earlier history",
            "update": {**lineage, "membership": None},
            "validation_issues": [
                reason
                for reason in base.metadata.get("validation_issues", [])
                if not reason.startswith(
                    (
                        "Historical S&P 500",
                        "This price snapshot has no supported historical",
                    )
                )
            ],
        }
        candidate = replace(
            base,
            id=digest[:24],
            digest=digest,
            name=base.name,
            revision=base.revision + 1,
            bars={
                s: tuple(rows[d] for d in sorted(rows))
                for s, rows in sorted(bars.items())
            },
            metadata=metadata,
            sectors={
                s: "Unknown" if new_audit else base.sectors.get(s, "Unknown")
                for s in names
            },
            fundamentals={},
            annual_income={},
        )
        if new_audit and new_audit.get("historical"):
            history = new_audit["historical"]
            try:
                membership.validate_coverage(
                    candidate,
                    date.fromisoformat(history["coverage_start"]),
                    date.fromisoformat(history["coverage_end"]),
                )
            except ResearchError as error:
                metadata["validation_issues"].append(str(error))
        original = next(s for s in store.datasets() if s["id"] == base.id)
        warnings = [
            w
            for w in original["warnings"]
            if not w.startswith(
                (
                    "Combined current and historical",
                    "Combined S&P 500 download",
                    "Incremental update:",
                )
            )
        ]
        warnings.append(NOTE)
        if new_audit and new_audit.get("historical"):
            h = new_audit["historical"]
            warnings.append(
                f"Supported backtest membership: {h['coverage_start']} through {h['coverage_end']}. Required-member prices/actions must also be verified."
            )
        progress(78, "Saving shared price blocks and immutable lineage")
        store.share_dataset_storage(base.id)
        saved = store.save_dataset(candidate, raw, warnings)
        from .sectors import attach as attach_sectors

        saved = attach_sectors(
            store,
            saved["id"],
            lambda n, t: progress(78 + round(n * 0.02), t),
            refresh=True,
        )
        if complete or requested.get("metadata", {}).get("fundamentals"):
            from .fundamentals import attach

            progress(80, "Refreshing filing-versioned SEC data")
            try:
                saved = attach(
                    store,
                    saved["id"],
                    lambda n, t: progress(80 + round(n * 0.18), t),
                    api,
                    refresh=True,
                    allow_empty=complete,
                )
            except ResearchError as error:
                raise ResearchError(
                    f"Updated prices were saved as {saved['name']} ({saved['id']}), but SEC refresh failed. Add SEC fundamentals to that new price snapshot to retry. {error}"
                ) from None
        return saved
    finally:
        if provider is None:
            api.close()

"""Bound screen payloads without changing persisted research or full exports."""

from .domain import COMBINED_YIELD, ResearchError, strategy
from .metrics import windows_with_attribution


def dataset_view(dataset: dict) -> dict:
    meta = {
        k: v
        for k, v in (dataset.get("metadata") or {}).items()
        if k not in {"input_issues", "observation_ids", "research_open_income"}
    }
    if isinstance(meta.get("membership"), dict):
        membership = meta["membership"]
        meta["membership"] = {
            k: v for k, v in membership.items() if k not in {"historical", "current"}
        }
        if membership.get("kind") == "combined" and membership.get("historical"):
            meta["membership"]["historical"] = True
    if isinstance(meta.get("identity_resolution"), dict):
        meta["identity_resolution"] = {
            symbol: {
                k: v
                for k, v in evidence.items()
                if k in {"reviewed_alias", "original_actions_reconciled"}
            }
            for symbol, evidence in meta["identity_resolution"].items()
            if isinstance(evidence, dict) and "reviewed_alias" in evidence
        }
    if isinstance(meta.get("sector_classification"), dict):
        meta["sector_classification"] = {
            k: v for k, v in meta["sector_classification"].items() if k != "records"
        }
    if isinstance(meta.get("fundamentals"), dict):
        meta["fundamentals"] = {
            **{
                k: v
                for k, v in meta["fundamentals"].items()
                if k not in {"observation_ids", "source_hashes"}
            },
            "has_periodic_captures": bool(
                meta["fundamentals"].get("observation_ids")
                and meta["fundamentals"].get("annual_income_count")
            ),
            "coverage": [
                {k: v for k, v in row.items() if k != "filed_share_classes"}
                for row in meta["fundamentals"].get("coverage", [])
            ],
        }
    return {**dataset, "metadata": meta}


def result_label(result: dict) -> dict:
    """Display the renamed strategy without changing frozen results or exports."""
    saved = result.get("strategy") or {}
    if saved.get("id") != COMBINED_YIELD:
        return result
    return {**result, "strategy": {**saved, "name": strategy(COMBINED_YIELD)["name"]}}


def result_view(result: dict, path: str) -> dict:
    result = result_label(result)
    if "curve" not in result:
        return result
    from .exposure import summarize

    return {
        **{k: v for k, v in result.items() if k != "input_audit"},
        **(
            {"windows": windows_with_attribution(result)}
            if result.get("windows")
            else {}
        ),
        "exposure": result.get("exposure") or summarize(result),
        "audit_path": path,
        "trades": result["trades"][-50:],
        "decisions": [
            {k: v for k, v in d.items() if k not in {"signals", "exclusions"}}
            for d in result.get("decisions", [])
        ],
    }


def decision_view(result: dict, session: str) -> dict:
    for decision in result.get("decisions", []):
        if decision["session"] == session:
            return decision
    raise ResearchError("That decision was not found in the saved research audit.")

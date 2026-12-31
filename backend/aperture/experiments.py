"""Frozen research protocols, chronological evaluation and visible trial history."""

import hashlib
import json
from bisect import bisect_left
from dataclasses import replace
from datetime import date
from uuid import uuid4

from . import __version__, annual_income, calendar, robustness
from .backtest import run
from .domain import (
    ANCHOR_IDS,
    ARCHIVED_STRATEGIES,
    ENHANCED_INDEX_IDS,
    HIDDEN_STRATEGIES,
    LOW_ACCRUAL,
    PRICE_VOLUME_STRATEGY_IDS,
    REFERENCE_SIGNAL_IDS,
    ResearchError,
    backtest_policy,
    decimal,
    runnable_strategy,
)
from .periodic_income import research_dataset
from .store import Store, decode, encode, now

STANDARD_DEVELOPMENT_START = date(2017, 1, 3)
STANDARD_DEVELOPMENT_END = date(2023, 12, 29)
STANDARD_SCORING_START = date(2019, 1, 2)


def protocols(store: Store) -> list[dict]:
    with store.connect() as db:
        return [
            {**json.loads(r["body"]), "holdout_state": r["holdout_state"]}
            for r in db.execute("SELECT * FROM protocols ORDER BY created_at DESC")
        ]


def protocol(store: Store, identifier: str) -> dict:
    match = next((p for p in protocols(store) if p["id"] == identifier), None)
    if not match:
        raise ResearchError("Choose an existing research protocol.")
    return match


def guard(db, start: str, end: str):
    """Calendar-wide protection also covers another snapshot or another strategy."""
    for row in db.execute("SELECT body FROM protocols WHERE holdout_state='locked'"):
        p = json.loads(row[0])
        if start <= p["end"] and end >= p["holdout_start"]:
            if p["strategy_id"] in ARCHIVED_STRATEGIES:
                name = (
                    "a hidden strategy protocol"
                    if p["strategy_id"] in HIDDEN_STRATEGIES
                    else p["name"]
                )
                raise ResearchError(
                    f"This period overlaps the locked holdout for {name}. Use its development dates or retire the archived protocol to lift the reservation."
                )
            raise ResearchError(
                f"This period overlaps the locked holdout for {p['name']}. Use its development dates or release its final test once."
            )


# Hold the scored windows together until the complete development suite is saved.
# A failed attempt stays in the audit trail, without revealing partial scores.
_VISIBLE_TRIAL = """
    NOT EXISTS (
        SELECT 1 FROM protocols p JOIN jobs j ON j.id=t.job_id
        WHERE p.id=t.protocol_id AND json_extract(p.body,'$.robustness')=1
          AND t.phase='development' AND t.state!='failed' AND j.state!='complete'
    )
"""


def history(store: Store, identifier: str | None = None) -> list[dict]:
    with store.connect() as db:
        rows = db.execute(
            f"SELECT * FROM trials t WHERE {_VISIBLE_TRIAL} ORDER BY created_at,id"
        ).fetchall()
    return [
        {
            **json.loads(r["summary"]),
            **{
                k: r[k]
                for k in (
                    "id",
                    "protocol_id",
                    "job_id",
                    "label",
                    "phase",
                    "state",
                    "created_at",
                )
            },
        }
        for r in rows
        if identifier is None or r["protocol_id"] == identifier
    ]


def trial(store: Store, identifier: str) -> dict:
    with store.connect() as db:
        row = db.execute(
            f"SELECT body FROM trials t WHERE id=? AND {_VISIBLE_TRIAL}", (identifier,)
        ).fetchone()
    if not row or row[0] is None:
        raise ResearchError(
            "This trial has no completed result. Inspect its failure in the registry."
        )
    return decode(row[0])


def validation_period(owner, phase):
    if phase == "holdout":
        return owner["holdout_start"], owner["end"]
    return owner["start"], owner["development_end"]


def create(store: Store, data: dict) -> dict:
    if len(data["hypothesis"].strip()) < 10 or not data["name"].strip():
        raise ResearchError(
            "Give the protocol a name and a meaningful hypothesis of at least ten characters."
        )
    recipe = runnable_strategy(data["strategy_id"])
    if not recipe.get("validation_available", True):
        raise ResearchError(
            f"{recipe['name']} is available for exploratory backtests. The final validation slot belongs to Payout Stability."
        )
    pinned = recipe.get("validation_inputs", {})
    if any(data.get(key, value) != value for key, value in pinned.items()):
        raise ResearchError(
            f"Validation for {recipe['name']} requires Strict coverage, ex-date accounting and Higher costs."
        )
    data = {**data, **pinned}
    cost_profile = data.get("cost_profile", "standard")
    start, split, end = (
        date.fromisoformat(data[k]) for k in ("start", "holdout_start", "end")
    )
    stress = data.get("robustness", False)
    if stress and not recipe.get("robustness_available", True):
        raise ResearchError(
            "Choose custom dates and standard trials for this strategy."
        )
    if stress and (
        cost_profile != "higher"
        or data.get("coverage_mode") != "strict"
        or data.get("dividend_model") != "ex_date"
        or start != date(2017, 1, 1)
        or split != date(2024, 1, 1)
    ):
        raise ResearchError(
            "Use the standard dates, Strict coverage, Higher costs and ex-date accounting for robustness."
        )
    ds = research_dataset(
        store,
        data["dataset_id"],
        recipe,
        end=STANDARD_DEVELOPMENT_END if stress else end,
    )
    days = calendar.sessions(start, end)
    dev = [d for d in days if d < split]
    final = [d for d in days if d >= split]
    available = sorted({b.session for rows in ds.bars.values() for b in rows})
    if (
        not days
        or days[0] < available[0]
        or days[-1] > available[-1]
        or len(dev) < 252
        or len(final) < 63
    ):
        raise ResearchError(
            "Use dataset coverage with at least 252 development sessions and 63 final-test sessions. Keep earlier warm-up data in the snapshot."
        )
    if stress:
        if final[-1] != available[-1]:
            raise ResearchError(
                "Use the latest available closing date for the robustness protocol."
            )
        data = {**data, "stress": robustness.registration(recipe["id"])}
    if recipe.get("requires_insider_research"):
        from .insider_data import require_inputs

        require_inputs(ds, dev[-1] if stress else days[-1])
    elif recipe["id"] in ENHANCED_INDEX_IDS:
        from .enhanced_index import require_inputs

        require_inputs(ds, days[-1], recipe["id"], start=days[0])
    elif recipe.get("requires_share_discipline"):
        from .share_discipline import require_inputs

        require_inputs(ds, days[-1])
    elif recipe["id"] == LOW_ACCRUAL:
        from .low_accrual import require_inputs

        require_inputs(ds, dev[-1] if stress else days[-1])
    elif recipe.get("requires_filed_shares"):
        from .sector_balanced_index_sampling import require_inputs

        require_inputs(ds, dev[-1] if stress else days[-1])
    elif recipe.get("requires_cashflow_facts"):
        from .fundamental_momentum_quality import require_inputs

        require_inputs(ds, dev[-1] if stress else days[-1])
    elif recipe["id"] in REFERENCE_SIGNAL_IDS | ANCHOR_IDS:
        from .reference_signals import require_inputs

        require_inputs(ds, dev[-1] if stress else days[-1], recipe["id"])
    elif recipe["id"] in PRICE_VOLUME_STRATEGY_IDS:
        from .price_volume_strategies import require_inputs

        require_inputs(ds, dev[-1] if stress else days[-1])
    elif recipe.get("requires_dated_sectors"):
        from .dated_sectors import require_inputs

        require_inputs(ds, dev[-1] if stress else days[-1])
    from .fundamentals import FUNDAMENTAL_STRATEGIES

    if recipe["id"] in FUNDAMENTAL_STRATEGIES and not ds.fundamentals:
        raise ResearchError("Add SEC fundamentals to this dataset first.")
    if recipe.get("requires_annual_income") and not ds.annual_income:
        raise ResearchError(annual_income.MISSING_INPUTS)
    capital = decimal(data.get("capital", "100000"))
    if not 100 <= capital <= 1_000_000_000:
        raise ResearchError("Starting capital must be between $100 and $1 billion.")
    score_start = len(dev) // 2
    if dev[0] == STANDARD_DEVELOPMENT_START and dev[-1] == STANDARD_DEVELOPMENT_END:
        score_start = bisect_left(dev, STANDARD_SCORING_START)
    scored_sessions = len(dev) - score_start
    # Fixed recipe, three disjoint forward evaluation windows. No optimizer.
    folds = []
    for i in range(3):
        a = score_start + scored_sessions * i // 3
        b = score_start + scored_sessions * (i + 1) // 3
        folds.append(
            {
                "train_start": str(dev[0]),
                "train_end": str(dev[a - 1]),
                "start": str(dev[a]),
                "end": str(dev[b - 1]),
            }
        )
    body = {
        **data,
        "cost_profile": cost_profile,
        "id": str(uuid4()),
        "created_at": now(),
        "start": str(dev[0]),
        "development_end": str(dev[-1]),
        "holdout_start": str(final[0]),
        "end": str(final[-1]),
        "capital": str(capital),
        "strategy": recipe,
        "dataset_name": ds.name,
        "source_digest": ds.digest,
        "engine_version": __version__,
        "policy": {
            key: str(value)
            for key, value in vars(backtest_policy(cost_profile)).items()
        },
        "folds": folds,
        "protocol_version": "chronological-v1",
        "hypothesis": data["hypothesis"].strip(),
    }
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute(
            """SELECT 1 FROM datasets WHERE id=? AND digest=?
               AND id NOT IN (SELECT id FROM retained_paper_datasets)""",
            (ds.id, ds.digest),
        ).fetchone():
            raise ResearchError(
                "The selected dataset was deleted. Choose an available snapshot."
            )
        guard(db, body["start"], body["end"])
        exposed = set()
        for j in db.execute(
            """SELECT j.id,j.kind,j.payload,j.state,p.body AS owner
               FROM jobs j LEFT JOIN protocols p
               ON j.kind='validation' AND p.id=json_extract(j.payload,'$.protocol_id')
               WHERE j.kind IN ('backtest','validation')"""
        ):
            payload = json.loads(j["payload"])
            if j["kind"] == "validation":
                if not j["owner"]:
                    continue  # Deleted protocols retain their exposure separately.
                first, last = validation_period(
                    json.loads(j["owner"]), payload["phase"]
                )
            else:
                first, last = payload.get("start", "9999"), payload.get("end", "")
            if first > body["end"] or last < body["holdout_start"]:
                continue
            if j["kind"] == "validation" and j["state"] in {"queued", "running"}:
                raise ResearchError(
                    "A queued or running validation overlaps this final test. Wait for it to finish or choose different dates."
                )
            exposed.add(j["id"])
        # A validation job is a fallback until there are matching trial records.
        # Count each attempted trial once, including failures and interruptions.
        for t in db.execute("SELECT id,job_id,summary FROM trials"):
            s = json.loads(t["summary"])
            if (
                s.get("start", "9999") <= body["end"]
                and s.get("end", "") >= body["holdout_start"]
            ):
                exposed.discard(t["job_id"])
                exposed.add(t["id"])
        for previous in db.execute(
            """SELECT id FROM research_exposures WHERE start<=? AND end>=?
               AND kind != 'validation_with_trials'""",
            (body["end"], body["holdout_start"]),
        ):
            exposed.add(previous["id"])
        body["prior_exposures"] = sorted(exposed)
        body["holdout_label"] = (
            "Previously explored period"
            if exposed
            else "Reserved final test; outside-workspace exposure unknown"
        )
        body["fingerprint"] = hashlib.sha256(
            json.dumps(body, sort_keys=True).encode()
        ).hexdigest()
        db.execute(
            "INSERT INTO protocols (id,created_at,body) VALUES (?,?,?)",
            (body["id"], body["created_at"], json.dumps(body)),
        )
    return {**body, "holdout_state": "locked"}


def _frozen_recipe(p: dict) -> dict:
    recipe = runnable_strategy(p["strategy_id"])
    display_and_access = {
        "category",
        "research_only",
        "paper_sp500_only",
        "paper_enabled",
        "live_enabled",
    }
    saved = {
        key: value
        for key, value in p["strategy"].items()
        if key not in display_and_access
    }
    current = {
        key: value for key, value in recipe.items() if key not in display_and_access
    }
    if saved != current or p["engine_version"] != __version__:
        raise ResearchError(
            "The frozen recipe or engine changed. Create a new protocol; saved results remain available."
        )
    return recipe


def enqueue(
    store: Store, identifier: str, phase: str, acknowledge: bool = False
) -> dict:
    if phase == "holdout" and not acknowledge:
        raise ResearchError(
            "Acknowledge that releasing the final test consumes it, even if the task fails."
        )
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        current = db.execute(
            "SELECT body,holdout_state FROM protocols WHERE id=?", (identifier,)
        ).fetchone()
        if current is None:
            raise ResearchError(
                "That protocol was deleted. Choose an available protocol."
            )
        p = {**json.loads(current["body"]), "holdout_state": current["holdout_state"]}
        _frozen_recipe(p)
        busy = db.execute(
            "SELECT id FROM jobs WHERE kind='validation' AND state IN ('running','queued') AND json_extract(payload,'$.protocol_id')=?",
            (identifier,),
        ).fetchone()
        if busy:
            raise ResearchError(
                "This protocol already has a queued or running evaluation."
            )
        completed = db.execute(
            "SELECT 1 FROM jobs WHERE kind='validation' AND state='complete' AND json_extract(payload,'$.protocol_id')=? AND json_extract(payload,'$.phase')='development'",
            (identifier,),
        ).fetchone()
        if phase == "development":
            if p.get("stress") and completed:
                raise ResearchError(
                    "Development is complete. Inspect the saved robustness scorecard."
                )
            if p["holdout_state"] != "locked":
                raise ResearchError(
                    "The final test has been released. Further tuning requires a new protocol and new unseen data."
                )
            guard(db, p["start"], p["development_end"])
        else:
            if not completed:
                raise ResearchError(
                    "Complete development validation before releasing the final test."
                )
            changed = db.execute(
                "UPDATE protocols SET holdout_state='released' WHERE id=? AND holdout_state='locked'",
                (identifier,),
            ).rowcount
            if changed != 1:
                raise ResearchError(
                    "This final test has already been released. Reopen the saved result; do not tune on it."
                )
        job_id, timestamp = str(uuid4()), now()
        payload = {"protocol_id": identifier, "phase": phase}
        db.execute(
            "INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?)",
            (
                job_id,
                "validation",
                json.dumps(payload, sort_keys=True),
                "queued",
                0,
                "Waiting for research validation",
                timestamp,
                timestamp,
                None,
            ),
        )
    return {"id": job_id}


def retire(store: Store, identifier: str) -> dict:
    protocol(store, identifier)
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        busy = db.execute(
            "SELECT 1 FROM jobs WHERE kind='validation' AND state IN ('queued','running') AND json_extract(payload,'$.protocol_id')=?",
            (identifier,),
        ).fetchone()
        if busy:
            raise ResearchError(
                "Wait for the queued evaluation before retiring its protocol."
            )
        db.execute(
            "UPDATE protocols SET holdout_state='retired' WHERE id=? AND holdout_state='locked'",
            (identifier,),
        )
    return protocol(store, identifier)


def execute(store: Store, job: dict, progress) -> dict:
    p = protocol(store, job["payload"]["protocol_id"])
    recipe = _frozen_recipe(p)
    phase = job["payload"]["phase"]
    first, data_end = validation_period(p, phase)
    # Older workspaces may already have an overlapping job and reservation.
    with store.connect() as db:
        guard(db, first, data_end)
    ds = research_dataset(
        store, p["dataset_id"], recipe, end=date.fromisoformat(data_end)
    )
    if ds.digest != p["source_digest"]:
        raise ResearchError(
            "The frozen dataset changed. Create a new protocol; saved results remain available."
        )
    policy = replace(
        backtest_policy(
            p.get("cost_profile", "standard"),
            positions=int(p["policy"]["positions"]),
        ),
        max_weight=decimal(p["policy"]["max_weight"]),
        sector_cap=decimal(p["policy"]["sector_cap"]),
        cash_reserve=decimal(p["policy"]["cash_reserve"]),
    )
    regular = recipe.get("frequency", "weekly")
    alternative = "weekly" if regular == "monthly" else "monthly"
    if phase == "holdout":
        specs = [("Final test", p["holdout_start"], p["end"], policy, regular)]
    else:
        specs = [
            ("Development baseline", p["start"], p["development_end"], policy, regular)
        ]
        specs += [
            (f"Forward window {i + 1}", f["start"], f["end"], policy, regular)
            for i, f in enumerate(p["folds"])
        ]
        specs.append(
            (
                f"Higher costs: {policy.slippage_bps + 10} + 1 bps plus size adjustment",
                p["start"],
                p["development_end"],
                replace(policy, slippage_bps=policy.slippage_bps + 10),
                regular,
            )
        )
        if not recipe.get("fixed_construction"):
            specs += [
                (
                    "Lower stock cap: 3%",
                    p["start"],
                    p["development_end"],
                    replace(policy, max_weight=decimal(".03")),
                    regular,
                ),
                (
                    "Fewer positions: 15",
                    p["start"],
                    p["development_end"],
                    replace(policy, positions=15),
                    regular,
                ),
                (
                    f"{alternative.capitalize()} rebalance",
                    p["start"],
                    p["development_end"],
                    policy,
                    alternative,
                ),
            ]
    stress = p.get("stress")
    groups = {}
    options = {}
    contributions = None
    leaders = []
    if stress and phase == "development":
        contributions = robustness.Contributions()
        options = {
            "Base": {},
            "Double costs": {},
            "One session later": {"delay": True},
            "Exclude top two": {},
        }
        for variant in stress["variants"]:
            key, value = next(iter(variant.items()))
            options[f"Sensitivity · {key.replace('_', ' ')} {value}"] = {
                "variation": variant
            }
        doubled = replace(
            policy,
            slippage_bps=policy.slippage_bps * 2,
            fee_bps=policy.fee_bps * 2,
            cost_model="liquidity-2x",
        )
        specs = [specs[0], specs[4]]
        for group in options:
            for index, fold in enumerate(p["folds"], 1):
                specs.append(
                    (
                        f"{group} · {index}",
                        fold["start"],
                        fold["end"],
                        doubled if group == "Double costs" else policy,
                        regular,
                    )
                )
    saved = []
    for i, (label, start, end, limits, frequency) in enumerate(specs):
        group = label.rsplit(" · ", 1)[0] if options and i >= 2 else None
        scenario = options.get(group, {})
        if group == "Exclude top two":
            scenario = {"omit": [item["issuer"] for item in leaders]}
        if group == "Base":
            contributions.previous = {}
            contributions.labels = {}
            opening_gain = sum(contributions.totals.values(), decimal("0"))
        identifier = str(uuid4())
        summary = {
            "start": start,
            "end": end,
            "frequency": frequency,
            "policy": {k: str(v) for k, v in vars(limits).items()},
        }
        if group:
            summary.update(scenario=scenario, group=group)
        with store.connect() as db:
            db.execute(
                "INSERT INTO trials VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    identifier,
                    p["id"],
                    job["id"],
                    label,
                    phase,
                    "running",
                    now(),
                    json.dumps(summary),
                    None,
                ),
            )
        try:
            output = run(
                ds,
                p["strategy_id"],
                date.fromisoformat(start),
                date.fromisoformat(end),
                decimal(p["capital"]),
                limits,
                frequency,
                lambda n, text, i=i, label=label: progress(
                    round((i + n / 100) / len(specs) * 95), f"{label}: {text}"
                ),
                dividend_model=p.get("dividend_model"),
                coverage_mode=p.get("coverage_mode", "strict"),
                **scenario,
                **({"contributions": contributions} if group == "Base" else {}),
            )
            if group:
                groups.setdefault(group, []).append(output["curve"])
                output["scenario"] = scenario
                if group == "Base":
                    gain = (
                        sum(contributions.totals.values(), decimal("0")) - opening_gain
                    )
                    net = decimal(output["curve"][-1]["equity"]) - decimal(p["capital"])
                    if abs(net - gain) > decimal("0.01"):
                        raise ResearchError(
                            "Issuer gains do not reconcile to the forward window."
                        )
                    if len(groups[group]) == 3:
                        leaders = contributions.leaders()
                if i == len(specs) - 1:
                    summary["scorecard"] = robustness.score(groups, leaders)
            if stress and phase == "holdout":
                summary["confirmation"] = robustness.confirmation(output["curve"])
            output.update(
                id=identifier, created_at=now(), protocol_id=p["id"], trial_label=label
            )
            summary.update(
                metrics=output["windows"]["All"]["metrics"],
                trade_count=output["trade_count"],
                entry=output.get("entry"),
                no_trade_decisions=sum(not d["targets"] for d in output["decisions"]),
            )
            with store.connect() as db:
                db.execute(
                    "UPDATE trials SET state='complete',summary=?,body=? WHERE id=?",
                    (json.dumps(summary), encode(output), identifier),
                )
        except Exception as error:
            summary["error"] = (
                str(error)
                if isinstance(error, ResearchError)
                else "Calculation failed; inspect worker log."
            )
            with store.connect() as db:
                db.execute(
                    "UPDATE trials SET state='failed',summary=? WHERE id=?",
                    (json.dumps(summary), identifier),
                )
            raise
        saved.append(identifier)
    return {
        "protocol_id": p["id"],
        "phase": phase,
        "trial_ids": saved,
        "completion_message": f"{len(saved)} research trials saved. Inspect validation and limitations before any strategy approval.",
    }

"""One persistent compute worker; navigation never runs a simulation."""

import argparse
import fcntl
import logging
import sqlite3
import time
from datetime import date
from pathlib import Path
from threading import Thread

from . import __version__, calendar
from .backtest import run, weekly_model
from .domain import (
    TECHNICAL_BASELINE_WARMUPS,
    Policy,
    ResearchError,
    TemporaryReadFailure,
    backtest_policy,
    decimal,
    runnable_strategy,
    validate_targets,
)
from .ingest import practice_dataset
from .periodic_income import research_dataset
from .portfolio import target_weights, uses_liquidity_weights
from .signals import rank
from .store import Store
from .technical_baselines import TechnicalBaseline

LOG = logging.getLogger(__name__)


def execute(store: Store, job: dict):
    payload = job["payload"]
    update = lambda value, message: store.progress(job["id"], value, message)
    if job["kind"] == "membership":
        from .membership import refresh, refresh_all, summary

        update(10, "Refreshing dated S&P 500 membership")
        if payload["kind"] == "all":
            saved = refresh_all(store)
            store.finish(
                job,
                {
                    "completion_message": "Current and historical S&P 500 membership refreshed. Dates and source details are available in Data.",
                    "membership": {
                        kind: summary(value) for kind, value in saved.items()
                    },
                },
            )
            return
        saved = refresh(store, payload["kind"])
        store.finish(
            job,
            {
                "completion_message": f"Saved {saved['member_count']} S&P 500 securities. Membership details and coverage are available in Data.",
                "membership": summary(saved),
            },
        )
        return
    if job["kind"].startswith("live_"):
        from contextlib import nullcontext

        from .live import exclusive

        if payload.get("automatic"):
            raise ResearchError("Automatic Live execution is disabled.")
        scoped = store.live()
        with exclusive(scoped) if job["kind"] != "live_cancel" else nullcontext():
            return trading_job(scoped, job, update)
    if job["kind"].startswith("paper_"):
        return trading_job(store, job, update)

    if job["kind"] == "validation":
        from .experiments import execute as evaluate

        store.finish(job, evaluate(store, job, update))
        return
    if job["kind"] == "sector_update":
        from .sectors import attach as attach_sectors

        saved = attach_sectors(store, payload["dataset_id"], update, refresh=True)
        audit = saved["metadata"]["sector_classification"]
        store.finish(
            job,
            {
                "dataset_id": saved["id"],
                "dataset_name": saved["name"],
                "completion_message": f"Sector snapshot ready: {audit['classified_count']} classified, {audit['unresolved_count']} unresolved, {audit['not_applicable_count']} funds/benchmarks. Select the newest snapshot for new research; saved results remain unchanged.",
            },
        )
        return
    if job["kind"] == "dated_sector_update":
        from .dated_sectors import attach

        saved = attach(store, payload["dataset_id"], update, refresh=True)
        store.finish(
            job,
            {
                "dataset_id": saved["id"],
                "dataset_name": saved["name"],
                "completion_message": f"Dated sectors ready through {saved['end']}.",
            },
        )
        return
    if job["kind"] == "annual_signal_update":
        from .annual_signal_data import PROVIDER, attach

        saved = attach(store, payload["dataset_id"], update)
        info = saved["metadata"].get(PROVIDER, {})
        q2 = info.get("coverage", {}).get("two_year_quality_fragility", {})
        worst = q2.get("worst")
        coverage = (
            f" Two-year quality coverage reached a minimum of {worst['fraction']:.1%} "
            f"across {q2['decisions']} audited decisions in the saved history."
            if worst
            else " See Data for coverage."
        )
        store.finish(
            job,
            {
                "dataset_id": saved["id"],
                "dataset_name": saved["name"],
                "completion_message": f"Prepared annual filing signals through {saved['end']}."
                + coverage,
            },
        )
        return
    if job["kind"] == "insider_research_update":
        from .insider_data import PROVIDER, SEED_END, attach

        saved = attach(store, payload["dataset_id"], update, refresh=True)
        through = (
            saved.get("metadata", {}).get(PROVIDER, {}).get("through", str(SEED_END))
        )
        store.finish(
            job,
            {
                "dataset_id": saved["id"],
                "dataset_name": saved["name"],
                "completion_message": f"Insider research inputs ready through {min(through, saved['end'])}. Select this snapshot for Recent Insider Investment.",
            },
        )
        return
    if job["kind"] == "patient_holders_update":
        from .patient_holders_data import PROVIDER, SEED_END, attach

        saved = attach(store, payload["dataset_id"], update, refresh=True)
        through = (
            saved.get("metadata", {}).get(PROVIDER, {}).get("through", str(SEED_END))
        )
        store.finish(
            job,
            {
                "dataset_id": saved["id"],
                "dataset_name": saved["name"],
                "completion_message": f"Patient-holder 13F inputs ready through {min(through, saved['end'])}. Select this snapshot for Patient Institutional Holders Enhanced Index.",
            },
        )
        return
    if job["kind"] == "macro_factors_update":
        from .macro_factors_data import PROVIDER, SEED_END, attach

        saved = attach(store, payload["dataset_id"], update, refresh=True)
        info = saved.get("metadata", {}).get(PROVIDER, {})
        through = info.get("through", str(SEED_END))
        store.finish(
            job,
            {
                "dataset_id": saved["id"],
                "dataset_name": saved["name"],
                "completion_message": f"Macro and factor inputs ready through {min(through, saved['end'])} (FRED {info.get('fred_through', '?')}, FF5 {info.get('ff5_through', '?')}).",
            },
        )
        return
    if job["kind"] == "fundamentals":
        from .fundamentals import attach
        from .sectors import attach as attach_sectors

        requested = next(
            d for d in store.datasets() if d["id"] == payload["dataset_id"]
        )
        price_id = requested.get("metadata", {}).get(
            "price_dataset_id", payload["dataset_id"]
        )
        sector_snapshot = attach_sectors(store, price_id, update)
        saved = attach(
            store,
            sector_snapshot["id"],
            update,
            allow_empty=True,
            refresh=True,
            force_facts=True,
        )
        if payload.get("refresh_annual_signal_history"):
            from .annual_signal_data import attach as attach_annual_signals

            saved = attach_annual_signals(store, saved["id"], update)
        store.finish(
            job,
            {
                "dataset_id": saved["id"],
                "dataset_name": saved["name"],
                "completion_message": f"Saved SEC annual fundamentals alongside prices. {saved['metadata']['fundamentals']['record_count']:,} filing-period records; view coverage and exclusions in Data.",
            },
        )
        return
    if job["kind"] == "download":
        from .providers import download_market

        if payload.get("include_fundamentals"):
            from .bundles import download

            saved = download(store, payload, update)
        else:
            saved = download_market(store, payload, update)
        unavailable = len(saved.get("metadata", {}).get("unavailable_symbols", {}))
        store.finish(
            job,
            {
                "dataset_id": saved["id"],
                "dataset_name": saved["name"],
                "dataset_kind": saved["kind"],
                "completion_message": f"Saved {saved['row_count']:,} daily bars for {saved['symbol_count']} requested symbols. "
                + (
                    f"{unavailable} securities have dated input limitations. Coverage-limited research discloses exclusions; strict simulations require complete inputs. "
                    if unavailable
                    else ""
                )
                + "Coverage details are available in Data.",
                "coverage": saved.get("metadata", {}).get("coverage", []),
            },
        )
        return
    if job["kind"] == "dataset_update":
        from .dataset_updates import research_coverage
        from .dataset_updates import update as update_dataset

        saved = update_dataset(store, payload["dataset_id"], update, complete=True)
        coverage = research_coverage(saved)
        store.finish(
            job,
            {
                "dataset_id": saved["id"],
                "dataset_name": saved["name"],
                "completion_message": (
                    f"Updated {saved['name']} through {saved['end']} in a new snapshot. "
                    + (f"{coverage} " if coverage else "")
                    + "See Data for coverage and any remaining gaps."
                ),
            },
        )
        return
    if job["kind"] == "connection":
        from .config import DATA_URL, PAPER_URL
        from .providers import Provider

        api = Provider(store)
        try:
            update(10, "Checking paper-account access")
            account = api.get("alpaca", PAPER_URL + "/v2/account", ttl=0)
            if account.get("status") != "ACTIVE" or account.get("currency") != "USD":
                raise ResearchError(
                    "The paper account must be active and denominated in USD."
                )
            latest = calendar.latest_complete()
            sample = api.get(
                "alpaca",
                DATA_URL + "/v2/stocks/bars",
                {
                    "symbols": "SPY",
                    "timeframe": "1Day",
                    "start": str(latest),
                    "end": calendar.close_time(latest).isoformat(),
                    "feed": "sip",
                    "adjustment": "raw",
                    "limit": 10,
                },
            )
            if not sample.get("bars", {}).get("SPY"):
                raise ResearchError(
                    "The consolidated SPY sample was unavailable. Check market-data access before downloading."
                )
            store.finish(
                job,
                {
                    "paper_access": True,
                    "completion_message": "Read-only paper-account and consolidated historical-data checks passed.",
                    "historical_sip_access": True,
                    "checked_at": str(latest),
                },
            )
        finally:
            api.close()
        return
    if job["kind"] == "practice":
        update(15, "Building the fictional practice universe")
        dataset, raw, warnings = practice_dataset()
        saved = store.save_dataset(dataset, raw, warnings)
        store.finish(
            job,
            {
                "dataset_id": saved["id"],
                "dataset_name": saved["name"],
                "dataset_kind": "synthetic",
            },
        )
        return
    identifier = payload["strategy_id"]
    recipe = runnable_strategy(identifier)
    end = date.fromisoformat(payload["end"]) if job["kind"] == "backtest" else None
    dataset = research_dataset(store, payload["dataset_id"], recipe, end=end)
    update(5, "Validating immutable inputs")
    if job["kind"] == "backtest":
        body = run(
            dataset,
            identifier,
            date.fromisoformat(payload["start"]),
            date.fromisoformat(payload["end"]),
            decimal(payload["capital"]),
            backtest_policy(payload.get("cost_profile", "standard")),
            progress=update,
            dividend_model=payload.get("dividend_model"),
            coverage_mode=payload.get("coverage_mode", "strict"),
        )
    elif job["kind"] == "review":
        policy = Policy()
        latest = calendar.latest_complete()
        end = max(bar.session for rows in dataset.bars.values() for bar in rows)
        if end != latest:
            raise ResearchError(
                f"Dataset ends {end}; the latest completed session is {latest}. Import updated data before preparing a current review."
            )
        factor_coverage = None
        model = weekly_model(dataset, recipe)
        if identifier in TECHNICAL_BASELINE_WARMUPS:
            ranked, excluded, targets, notes = TechnicalBaseline(
                dataset, identifier, latest
            ).decision(latest, policy)
        elif model is not None:
            latest, (ranked, excluded, targets, notes, factor_coverage) = (
                model.weekly_review(latest, policy)
            )
            notes.append(
                "Incumbents follow the weekly model selections from the snapshot's default start through its latest completed exchange week."
            )
        else:
            ranked, excluded = rank(dataset, identifier, latest)
            targets, notes = target_weights(
                ranked,
                policy,
                weight_by_liquidity=uses_liquidity_weights(recipe, ranked),
            )
        validate_targets(targets, {s.symbol: s.sector for s in ranked}, policy)
        ranked_by_symbol = {stock.symbol: stock for stock in ranked}
        if identifier in {"quality_value", "value_momentum"} and dataset.metadata.get(
            "fundamentals", {}
        ).get("eps_policy"):
            notes.append(dataset.metadata["fundamentals"]["share_basis"])
        if not targets:
            notes.append("No stocks currently qualify. The allocation is 100% cash.")
        body = {
            "engine_version": __version__,
            "input_contract": "as-traded-v1",
            "dataset_id": dataset.id,
            "dataset_name": dataset.name,
            "dataset_kind": dataset.kind,
            "source_digest": dataset.digest,
            "strategy": recipe,
            "decision_session": str(latest),
            "execute_session": str(calendar.next_session(latest)),
            "capital": "100000",
            "cash_weight": str(1 - sum(targets.values())),
            "targets": [
                {
                    "symbol": symbol,
                    "weight": str(weight),
                    "sector": ranked_by_symbol[symbol].sector,
                    "components": ranked_by_symbol[symbol].components,
                }
                for symbol, weight in targets.items()
            ],
            "excluded": excluded,
            "eligible": len(ranked),
            **(
                {"factor_coverage": factor_coverage}
                if factor_coverage is not None
                else {}
            ),
            "signals": [
                {
                    "symbol": stock.symbol,
                    "score": stock.score,
                    "components": stock.components,
                }
                for stock in ranked
            ],
            "notes": notes,
            "status": "research_only",
            "policy": {key: str(value) for key, value in vars(policy).items()},
            "input_audit": dataset.metadata,
        }
    else:
        raise ResearchError("Unknown background task.")
    store.finish(job, body)


def trading_job(store, job, update):
    from .live import broker_for, wording

    payload = job["payload"]
    action = job["kind"].split("_", 1)[1]
    if store.is_live:
        report = update

        def update(value, message):
            report(value, wording(message))

    from .paper import (
        Broker,
        approval,
        cancel_pending,
        configuration,
        configured_strategy,
        plan,
        preparation_window,
        prepare,
        schedule,
    )

    if action == "prepare" and (cfg := configuration(store)):
        if payload.get("automatic") and payload.get("approval_id"):
            from .paper_automation import check_permission

            check_permission(store, cfg, payload)
        recipe = configured_strategy(store, cfg)
        if not payload.get("recover_from") and (
            "decision_session" in payload
            or recipe.get("frequency")
            or payload.get("catch_up")
        ):
            preparation_window(recipe, payload)
    broker = broker_for(store) if store.is_live else Broker()
    try:
        if action == "sync":
            from .staged import fill_check

            fill_check(
                store, broker, performance=True, recover_interrupted=store.is_live
            )
            performance = store.preference("paper_performance") or {}
            performance_message = performance.get("refresh_issue")
            body = {
                "completion_message": (
                    f"Paper account and orders refreshed. {performance_message} No orders submitted."
                    if performance_message
                    else "Paper account, orders and daily performance refreshed. No orders submitted."
                )
            }
        elif action == "cancel":
            body = {
                "completion_message": cancel_pending(
                    store, broker, expected_account=payload.get("account_key")
                )
            }
        elif action == "prepare":
            body = prepare(store, job, update, broker)
            if job["payload"].get("automatic") and "plan_id" in body:
                cfg = configuration(store)
                allowed = approval(store)
                if (
                    cfg
                    and cfg["mode"] == "automatic"
                    and not cfg["paused"]
                    and allowed
                    and allowed["allow_automatic"]
                    and payload.get("approval_id", allowed["id"]) == allowed["id"]
                    and plan(store, body["plan_id"])["state"] == "prepared"
                ):
                    schedule(store, body["plan_id"])
        else:
            raise ResearchError("Unknown paper task.")
        if store.is_live:
            body["completion_message"] = wording(body["completion_message"])
        store.finish(job, body)
    finally:
        broker.close()


def process_one(store: Store, *, cancellation=False) -> bool:
    job = store.claim(cancellation=cancellation)
    if job is None:
        return False
    try:
        execute(store, job)
    except ResearchError as error:
        if job["kind"].startswith("paper_"):
            store.set_preference("paper_error", str(error))
        if job["kind"].startswith("live_"):
            from .live import wording

            error = wording(str(error))
            store.live().set_preference("paper_error", error)
        store.fail(
            job["id"],
            str(error),
            temporary_read=isinstance(error, TemporaryReadFailure),
        )
    except Exception:
        LOG.exception("Task %s failed", job["id"])
        store.fail(
            job["id"],
            "An unexpected calculation error occurred. No partial result was saved. See the local worker log.",
        )
    return True


def reconcile_on_startup(store, broker=None):
    """Read broker-held fills before work, even if approval is paused/revoked."""
    from .paper import Broker, orders, plans
    from .staged import fill_check

    if not orders(store) and not (
        store.is_live
        and any(
            p["state"] in {"prepared", "scheduled", "staging", "waiting_reconciliation"}
            for p in plans(store)
        )
    ):
        return False
    owned = broker is None
    try:
        from .live import broker_for

        broker = broker or (broker_for(store) if store.is_live else Broker())
        store.set_preference(
            "paper_fill_check",
            {"status": "checking", "checked_at": None, "counts": {}, "issues": []},
        )
        if store.is_live:
            from .live import exclusive

            with exclusive(store):
                fill_check(store, broker, recover_interrupted=True)
        else:
            fill_check(store, broker)
        return True
    except Exception as error:  # noqa: BLE001 - startup reconciliation must fail closed
        LOG.warning(
            "Startup order reconciliation needs attention: %s", type(error).__name__
        )
        store.set_preference(
            "paper_fill_check",
            {
                "status": "attention",
                "checked_at": None,
                "counts": {},
                "issues": [
                    "Startup fill check could not complete. Refresh the paper account before preparing another rebalance."
                ],
            },
        )
        return False
    finally:
        if owned and broker is not None:
            broker.close()


def service_cancellations(store):
    next_pulse = 0
    while True:
        try:
            if time.monotonic() >= next_pulse:
                store.worker_pulse()
                next_pulse = time.monotonic() + 4
            if process_one(store, cancellation=True):
                continue
        except Exception:
            LOG.exception("Cancellation worker could not claim a task")
        time.sleep(0.5)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="var/aperture.sqlite3")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    lock_path = Path(args.db).with_suffix(".worker.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("A worker is already running for this database.")
        store = Store(args.db)
        store.recover()
        for account in (store, store.live()):
            Thread(
                target=service_cancellations,
                args=(account,),
                name=account.environment + "-cancellation",
                daemon=True,
            ).start()
        reconcile_on_startup(store)
        reconcile_on_startup(store.live())
        from .trading_history import collect_closes

        Thread(
            target=collect_closes,
            args=(store,),
            name="daily-account-observations",
            daemon=True,
        ).start()
        last_tick = 0.0
        while True:
            if time.monotonic() - last_tick >= 5:
                from .paper import tick

                try:
                    tick(store)
                except Exception:
                    LOG.exception("Paper reconciliation failed")
                    from .paper import stop

                    stop(store)
                    store.set_preference(
                        "paper_error",
                        "The paper worker encountered an unexpected error. Stop execution and inspect the local log before resuming.",
                    )
                last_tick = time.monotonic()
            try:
                if not process_one(store):
                    time.sleep(0.5)
            except sqlite3.OperationalError:
                LOG.exception(
                    "Worker database unavailable during claim or status update"
                )
                time.sleep(1)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass  # A deliberate terminal stop is not an application error.

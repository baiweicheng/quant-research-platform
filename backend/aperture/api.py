"""Local API: bounded inputs, persisted research and account-scoped brokerage operations."""

from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import __version__, annual_income, membership
from .config import settings
from .domain import (
    ANCHOR_IDS,
    ARCHIVED_STRATEGIES,
    DEFAULT_CASH_RESERVE,
    DEFAULT_SECTOR_WEIGHT_CAP,
    DEFAULT_STOCK_WEIGHT_CAP,
    HIDDEN_STRATEGIES,
    MAX_PORTFOLIO_POSITIONS,
    ML_ENHANCED_IDS,
    PRICE_VOLUME_STRATEGY_IDS,
    REFERENCE_SIGNAL_IDS,
    VOLUME_FORECAST_IDS,
    ResearchError,
    allocation_limits,
    available_strategies,
    decimal,
    runnable_strategy,
    strategy,
)
from .ingest import MAX_BYTES, TEMPLATE, parse_csv
from .presentation import dataset_view, decision_view, result_label, result_view
from .store import Store


class ImportRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    source: str = Field(min_length=1, max_length=500)
    price_basis: Literal["as_traded"]
    csv: str = Field(max_length=MAX_BYTES)


class TaskInputs(BaseModel):
    dataset_id: str = Field(max_length=40)
    start: date | None = None
    end: date | None = None
    capital: str = Field(default="100000", max_length=20)
    dividend_model: Literal["ex_date", "pay_date"] = "ex_date"
    coverage_mode: Literal["strict", "coverage_limited"] = "coverage_limited"
    cost_profile: Literal["standard", "higher"] = "standard"


class TaskRequest(TaskInputs):
    strategy_id: str = Field(max_length=40)


class BacktestBatchRequest(TaskInputs):
    strategy_ids: list[str] = Field(min_length=1, max_length=100)


class DownloadRequest(BaseModel):
    name: str = Field(default="S&P 500", min_length=1, max_length=100)
    universe: Literal["sp500", "sp500_current", "sp500_historical", "custom"] = "sp500"
    symbols: list[str] = Field(default_factory=list, max_length=1500)
    start: date
    end: date
    include_fundamentals: Literal[True] = True


class ProtocolRequest(TaskRequest):
    robustness: bool = False
    name: str = Field(min_length=1, max_length=100)
    hypothesis: str = Field(min_length=10, max_length=2000)
    start: date
    end: date
    holdout_start: date


class EvaluationRequest(BaseModel):
    phase: Literal["development", "holdout"]
    acknowledge: bool = False


class CleanupTarget(BaseModel):
    kind: Literal["dataset", "result", "protocol", "job"]
    id: str = Field(min_length=1, max_length=64)


class CleanupRequest(BaseModel):
    targets: list[CleanupTarget] = Field(min_length=1, max_length=1000)
    fingerprint: str | None = Field(default=None, max_length=64)


class WorkspaceResetRequest(BaseModel):
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirmation: str = Field(max_length=40)


class PaperConfigRequest(BaseModel):
    strategy_id: str = Field(max_length=40)
    mode: Literal["manual", "automatic"] = "manual"
    execution: Literal["broker_market", "local_limit"] = "broker_market"
    funding_policy: Literal["cash_only", "paper_margin", "live_staging"] = (
        "paper_margin"
    )
    universe: Literal["sp500", "custom"] = "sp500"
    symbols: list[str] = Field(default_factory=list, max_length=1500)
    data_start: date
    positions: int = Field(
        default=MAX_PORTFOLIO_POSITIONS, ge=1, le=MAX_PORTFOLIO_POSITIONS
    )
    max_weight: str = Field(default=str(DEFAULT_STOCK_WEIGHT_CAP), max_length=20)
    sector_cap: str = Field(default=str(DEFAULT_SECTOR_WEIGHT_CAP), max_length=20)
    cash_reserve: str = Field(default=str(DEFAULT_CASH_RESERVE), max_length=20)
    max_drift: str = Field(default="0.03", max_length=20)


class PaperApprovalRequest(BaseModel):
    config_hash: str = Field(max_length=64)
    confirmation: str = Field(max_length=100)
    rationale: str = Field(min_length=10, max_length=2000)
    acknowledge_limits: bool
    allow_automatic: bool = False


class RebalanceApprovalRequest(BaseModel):
    confirmation: str = Field(default="", max_length=100)
    acknowledge: bool = False


class RosterReviewRequest(BaseModel):
    reference: str = Field(min_length=64, max_length=64)


class PaperAdjustmentRequest(RebalanceApprovalRequest):
    reference: str = Field(min_length=64, max_length=64)


def create_app(
    db_path: str | Path = "var/aperture.sqlite3",
    web_path: str | Path | None = "web/dist",
) -> FastAPI:
    store = Store(db_path)

    @asynccontextmanager
    async def lifespan(app):
        yield

    app = FastAPI(
        title="Aperture local research", version=__version__, lifespan=lifespan
    )
    app.state.store = store
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"]
    )

    @app.middleware("http")
    async def local_boundary(request: Request, call_next):
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            if request.headers.get("x-aperture-client") != "1":
                return JSONResponse(
                    {"detail": "Use the local Aperture interface to make changes."},
                    status_code=403,
                )
            length = request.headers.get("content-length")
            if length and (
                not length.isdigit() or int(length) > MAX_BYTES + 1024 * 1024
            ):
                return JSONResponse(
                    {"detail": "Request exceeds the local import limit."},
                    status_code=413,
                )
            # Enforce a streamed limit too; a missing Content-Length cannot bypass it.
            body = bytearray()
            async for chunk in request.stream():
                body.extend(chunk)
                if len(body) > MAX_BYTES + 1024 * 1024:
                    return JSONResponse(
                        {"detail": "Request exceeds the local import limit."},
                        status_code=413,
                    )
            request._body = bytes(body)
        response = await call_next(request)
        if request.url.path.startswith("/api/live") or request.url.path == "/api/state":
            response.headers["Cache-Control"] = "no-store"
            if (
                request.url.path == "/api/live/connection"
                and response.status_code == 422
            ):
                return JSONResponse(
                    {
                        "detail": "Could not verify Live credentials. Check the active USD account, key pair and macOS Keychain access."
                    },
                    status_code=422,
                    headers={"Cache-Control": "no-store"},
                )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        return response

    @app.exception_handler(ResearchError)
    async def domain_error(request: Request, error: ResearchError):
        from .live import wording

        message = (
            wording(str(error))
            if request.url.path.startswith("/api/live")
            else str(error)
        )
        return JSONResponse({"detail": message}, status_code=422)

    @app.get("/api/state")
    def state():
        snapshot = store.preference("paper_snapshot")
        return {
            "live_snapshot": store.preference("live_snapshot"),
            "version": __version__,
            "datasets": [dataset_view(d) for d in store.datasets()],
            "strategies": available_strategies(ARCHIVED_STRATEGIES),
            "allocation_policy": allocation_limits(),
            "jobs": store.jobs(exclude_strategies=HIDDEN_STRATEGIES),
            "runs": [
                result_label(row)
                for row in store.results(
                    "backtest", exclude_strategies=HIDDEN_STRATEGIES
                )
            ],
            "reviews": [
                result_label(row)
                for row in store.results("review", exclude_strategies=HIDDEN_STRATEGIES)
            ],
            "account": {
                "connected": bool(snapshot),
                "planning_capital": "100000",
                "mode": "paper" if snapshot else "research",
                "snapshot": snapshot,
            },
        }

    @app.get("/api/research/library")
    def research_library():
        from .research_cleanup import inventory

        return inventory(store)

    @app.post("/api/research/deletion-preview")
    def deletion_preview(payload: CleanupRequest):
        from .research_cleanup import preview

        return preview(store, [t.model_dump() for t in payload.targets])

    @app.post("/api/research/delete")
    def delete_research(payload: CleanupRequest):
        from .research_cleanup import delete

        if not payload.fingerprint:
            raise ResearchError("Review the deletion preview before confirming.")
        return delete(
            store, [t.model_dump() for t in payload.targets], payload.fingerprint
        )

    @app.get("/api/workspace/reset-preview")
    def workspace_reset_preview():
        from .workspace_reset import preview

        return preview(store)

    @app.post("/api/workspace/reset")
    def reset_workspace(payload: WorkspaceResetRequest):
        from .workspace_reset import reset

        return reset(store, payload.fingerprint, payload.confirmation)

    @app.get("/api/results/{identifier}")
    def result(identifier: str, view: bool = False, download: bool = False):
        body = store.result(identifier)
        if not view and isinstance(body.get("input_audit"), dict):
            from .filing_classes import expand_metadata

            body = {**body, "input_audit": expand_metadata(store, body["input_audit"])}
        if download:
            return JSONResponse(
                body,
                headers={
                    "Content-Disposition": f'attachment; filename="aperture-{identifier}.json"'
                },
            )
        return result_view(body, f"/results/{identifier}") if view else body

    @app.get("/api/results/{identifier}/decisions/{session}")
    def result_decision(identifier: str, session: date):
        return decision_view(store.result(identifier), session.isoformat())

    @app.get("/api/datasets/{identifier}/metadata")
    def dataset_metadata(identifier: str):
        body = next((d for d in store.datasets() if d["id"] == identifier), None)
        if body is None:
            raise ResearchError("That dataset was not found. Choose one from Data.")
        from .filing_classes import expand_metadata

        body = {**body, "metadata": expand_metadata(store, body.get("metadata", {}))}
        return JSONResponse(
            body,
            headers={
                "Content-Disposition": f'attachment; filename="aperture-dataset-{identifier}.json"'
            },
        )

    @app.get("/api/datasets/{identifier}/sectors")
    def sector_audit(identifier: str):
        body = next((d for d in store.datasets() if d["id"] == identifier), None)
        if body is None:
            raise ResearchError("That dataset was not found.")
        return body.get("metadata", {}).get("sector_classification", {})

    @app.post("/api/datasets/{identifier}/sectors", status_code=202)
    def refresh_sectors(identifier: str):
        body = next((d for d in store.datasets() if d["id"] == identifier), None)
        if body is None or body["kind"] == "synthetic":
            raise ResearchError("Choose actual saved market data for sector refresh.")
        return store.enqueue("sector_update", {"dataset_id": identifier})

    @app.post("/api/datasets/{identifier}/dated-sectors", status_code=202)
    def add_dated_sectors(identifier: str):
        from .dated_sectors import historical_market

        body = next((d for d in store.datasets() if d["id"] == identifier), None)
        if (
            body is None
            or body["kind"] != "imported"
            or not historical_market(body.get("metadata", {}))
        ):
            raise ResearchError("Choose an available S&P 500 Research snapshot.")
        return store.enqueue("dated_sector_update", {"dataset_id": identifier})

    @app.get("/api/datasets/{identifier}/annual-filing-audit")
    def annual_filing_audit(identifier: str):
        from .annual_signal_data import audit

        return audit(store, identifier)

    @app.post("/api/datasets/{identifier}/annual-filing-signals", status_code=202)
    def add_annual_filing_signals(identifier: str):
        from .dated_sectors import historical_market

        body = next((d for d in store.datasets() if d["id"] == identifier), None)
        if (
            body is None
            or body["kind"] != "imported"
            or not historical_market(body.get("metadata", {}))
        ):
            raise ResearchError(
                "Choose an available historical S&P 500 Research snapshot."
            )
        return store.enqueue("annual_signal_update", {"dataset_id": identifier})

    @app.post("/api/datasets/{identifier}/insider-research", status_code=202)
    def add_insider_research(identifier: str):
        from .dated_sectors import historical_market

        body = next((d for d in store.datasets() if d["id"] == identifier), None)
        if (
            body is None
            or body["kind"] != "imported"
            or not historical_market(body.get("metadata", {}))
        ):
            raise ResearchError(
                "Choose an available historical S&P 500 Research snapshot."
            )
        return store.enqueue("insider_research_update", {"dataset_id": identifier})

    @app.post("/api/datasets/{identifier}/patient-holders", status_code=202)
    def add_patient_holders(identifier: str):
        from .dated_sectors import historical_market

        body = next((d for d in store.datasets() if d["id"] == identifier), None)
        if (
            body is None
            or body["kind"] != "imported"
            or not historical_market(body.get("metadata", {}))
        ):
            raise ResearchError(
                "Choose an available historical S&P 500 Research snapshot."
            )
        return store.enqueue("patient_holders_update", {"dataset_id": identifier})

    @app.post("/api/datasets/{identifier}/macro-factors", status_code=202)
    def add_macro_factors(identifier: str):
        from .dated_sectors import historical_market

        summary = next((r for r in store.datasets() if r["id"] == identifier), None)
        if (
            not summary
            or summary["kind"] != "imported"
            or not historical_market(summary.get("metadata", {}))
        ):
            raise ResearchError(
                "Choose an available historical S&P 500 Research snapshot."
            )
        return store.enqueue("macro_factors_update", {"dataset_id": identifier})

    @app.get("/api/research/protocols")
    def research_protocols():
        from .experiments import history, protocols

        saved = protocols(store)
        hidden = {p["id"] for p in saved if p["strategy_id"] in HIDDEN_STRATEGIES}
        with store.connect() as db:
            attempts = db.execute(
                """SELECT count(*) FROM (
                       SELECT id FROM jobs WHERE kind IN ('backtest','validation')
                       UNION SELECT id FROM research_exposures
                       WHERE kind IN ('backtest','validation','validation_with_trials')
                   )"""
            ).fetchone()[0]
        return {
            "protocols": [p for p in saved if p["id"] not in hidden],
            "hidden_holdouts": [
                {k: p[k] for k in ("id", "holdout_start", "end")}
                for p in saved
                if p["id"] in hidden and p["holdout_state"] == "locked"
            ],
            "trials": [t for t in history(store) if t["protocol_id"] not in hidden],
            "workspace_attempts": attempts,
        }

    @app.post("/api/research/protocols", status_code=201)
    def create_protocol(payload: ProtocolRequest):
        from .experiments import create

        data = payload.model_dump(mode="json")
        pinned = strategy(payload.strategy_id).get("validation_inputs", {})
        for field in pinned.keys() - payload.model_fields_set:
            data.pop(field, None)
        return create(store, data)

    @app.post("/api/research/protocols/{identifier}/evaluate", status_code=202)
    def evaluate_protocol(identifier: str, payload: EvaluationRequest):
        from .experiments import enqueue

        return enqueue(store, identifier, payload.phase, payload.acknowledge)

    @app.get("/api/research/trials/{identifier}")
    def research_trial(identifier: str, view: bool = False, download: bool = False):
        from .experiments import trial

        body = trial(store, identifier)
        if not view and isinstance(body.get("input_audit"), dict):
            from .filing_classes import expand_metadata

            body = {**body, "input_audit": expand_metadata(store, body["input_audit"])}
        if download:
            return JSONResponse(
                body,
                headers={
                    "Content-Disposition": f'attachment; filename="aperture-trial-{identifier}.json"'
                },
            )
        return result_view(body, f"/research/trials/{identifier}") if view else body

    @app.get("/api/research/trials/{identifier}/decisions/{session}")
    def trial_decision(identifier: str, session: date):
        from .experiments import trial

        return decision_view(trial(store, identifier), session.isoformat())

    @app.post("/api/research/protocols/{identifier}/retire")
    def retire_protocol(identifier: str):
        from .experiments import retire

        return retire(store, identifier)

    @app.get("/api/performance/compare")
    def compare_accounts(period: str = "All"):
        from .performance_monitor import compare_accounts

        return compare_accounts(store, period)

    trading_routes(app, store)
    trading_routes(app, store.live())

    @app.post("/api/live/connection")
    def live_connection(payload: dict):
        from .live import connect

        result = connect(store.live(), payload.get("key"), payload.get("secret"))
        store.enqueue("live_sync", {})
        return result

    @app.get("/api/providers")
    def providers():
        from .calendar import latest_complete

        cfg = settings()
        current = store.membership("current")
        watchlist = store.preference("watchlist", {})
        return {
            "alpaca_configured": cfg.configured,
            "sec_configured": "@" in cfg.sec_agent,
            "latest_session": str(latest_complete()),
            "first_session": "2016-01-04",
            "membership": {
                "current": membership.summary(current),
                "historical": membership.summary(store.membership("historical")),
            },
            "watchlist": {
                "name": watchlist.get("name", "S&P 500"),
                "universe": watchlist.get("universe", "sp500"),
                "symbols": watchlist.get("symbols", []),
                "start": watchlist.get("start", "2016-01-04"),
            },
            "paper_default_symbols": sorted(
                {m["symbol"] for m in current["members"]}
                | set(watchlist.get("symbols", []))
                | {"SPY"}
            )
            if current
            else [],
        }

    @app.post("/api/membership/{kind}/refresh", status_code=202)
    def refresh_membership(kind: Literal["all", "current", "historical"]):
        return store.enqueue("membership", {"kind": kind})

    @app.post("/api/providers/check", status_code=202)
    def check_provider():
        settings().headers()
        return store.enqueue("connection", {})

    @app.post("/api/downloads", status_code=202)
    def queue_download(payload: DownloadRequest):
        settings().headers()
        if payload.include_fundamentals and "@" not in settings().sec_agent:
            raise ResearchError(
                "Configure SEC_USER_AGENT once in the private .env file. Downloads include market data and SEC filings together."
            )
        data = payload.model_dump(mode="json")
        data["symbols"] = membership.symbols(
            data["symbols"], allow_empty=payload.universe != "custom"
        )
        from .calendar import latest_complete

        if (
            payload.start < date(2016, 1, 4)
            or payload.end > latest_complete()
            or payload.start >= payload.end
        ):
            raise ResearchError(
                "Choose a valid completed-session period from 2016 onward, with the end after the start."
            )
        store.set_preference(
            "watchlist",
            {
                "name": data["name"],
                "symbols": data["symbols"],
                "start": data["start"],
                "universe": data["universe"],
            },
        )
        return store.enqueue("download", data)

    @app.get("/api/template.csv")
    def template():
        return Response(
            TEMPLATE,
            media_type="text/csv",
            headers={
                "Content-Disposition": 'attachment; filename="aperture-template.csv"'
            },
        )

    @app.post("/api/datasets", status_code=201)
    def import_dataset(payload: ImportRequest):
        dataset, raw, warnings = parse_csv(payload.csv, payload.name, payload.source)
        return store.save_dataset(dataset, raw, warnings)

    @app.post("/api/practice", status_code=202)
    def practice():
        return store.enqueue("practice", {})

    @app.post("/api/fundamentals/{dataset_id}", status_code=202)
    def queue_fundamentals(dataset_id: str):
        if "@" not in settings().sec_agent:
            raise ResearchError(
                "Configure SEC_USER_AGENT with your name and contact email in the private .env file first."
            )
        dataset = next(
            (row for row in store.datasets() if row["id"] == dataset_id), None
        )
        if dataset is None:
            raise ResearchError("That dataset was not found. Choose one from Data.")
        if dataset["kind"] == "synthetic":
            raise ResearchError(
                "Choose actual market data, not fictional practice symbols."
            )
        metadata = dataset.get("metadata", {})
        payload = {"dataset_id": metadata.get("price_dataset_id", dataset["id"])}
        if metadata.get("annual_signal_history"):
            payload["refresh_annual_signal_history"] = True
        return store.enqueue("fundamentals", payload)

    @app.post("/api/datasets/{dataset_id}/update", status_code=202)
    def update_dataset(dataset_id: str):
        dataset = next((d for d in store.datasets() if d["id"] == dataset_id), None)
        if dataset is None:
            raise ResearchError("That dataset was not found. Choose one from Data.")
        if (
            dataset["kind"] == "synthetic"
            or dataset.get("metadata", {}).get("provider") != "alpaca"
        ):
            raise ResearchError(
                "Choose a downloaded Alpaca dataset to update. Import a new CSV for other sources."
            )
        settings().headers()
        if "@" not in settings().sec_agent:
            raise ResearchError(
                "Configure SEC_USER_AGENT before updating a dataset with SEC fundamentals."
            )
        from .snapshots import latest

        source = latest(store, dataset_id)
        return store.enqueue("dataset_update", {"dataset_id": source["id"]})

    def validated_task(kind: str, payload: TaskRequest):
        recipe = runnable_strategy(payload.strategy_id)
        if kind == "backtest" and (pinned := recipe.get("backtest_inputs")):
            if any(
                field in payload.model_fields_set and getattr(payload, field) != value
                for field, value in pinned.items()
            ):
                raise ResearchError(
                    "This strategy uses Strict coverage, ex-date total-return accounting and Higher costs."
                )
            payload = payload.model_copy(update=pinned)
        summary = next(
            (row for row in store.datasets() if row["id"] == payload.dataset_id), None
        )
        if summary is None:
            raise ResearchError("Choose an available dataset from Data first.")
        if summary.get("metadata", {}).get("bundle_role") == "prices":
            raise ResearchError(
                "This download's SEC stage is unfinished. In Data, use Complete SEC download before running research."
            )
        from .fundamentals import FUNDAMENTAL_STRATEGIES

        if payload.strategy_id in FUNDAMENTAL_STRATEGIES and not summary.get(
            "metadata", {}
        ).get("fundamentals", {}).get("record_count"):
            raise ResearchError(
                "Add SEC fundamentals to this market dataset in Data first. Price-only inputs cannot run this strategy."
            )
        if recipe.get("requires_annual_income") and not summary.get("metadata", {}).get(
            "fundamentals", {}
        ).get("annual_income_count"):
            raise ResearchError(annual_income.MISSING_INPUTS)
        if recipe.get("requires_periodic_income") and not summary.get(
            "metadata", {}
        ).get("fundamentals", {}).get("observation_ids"):
            from .periodic_income import MISSING

            raise ResearchError(MISSING)
        if kind == "backtest":
            if (summary.get("metadata", {}).get("membership") or {}).get(
                "kind"
            ) == "current":
                raise ResearchError(
                    "Current S&P 500 membership captures are for current reviews only. Choose an S&P 500 historical snapshot for historical backtests."
                )
            if (
                payload.start is None
                or payload.end is None
                or payload.start >= payload.end
            ):
                raise ResearchError(
                    "Choose a start and end date, with the end after the start."
                )
            if payload.start < date.fromisoformat(
                summary["start"]
            ) or payload.end > date.fromisoformat(summary["end"]):
                raise ResearchError(
                    f"Choose dates within dataset coverage: {summary['start']} to {summary['end']}."
                )
            if not 100 <= decimal(payload.capital) <= 1_000_000_000:
                raise ResearchError(
                    "Starting capital must be between $100 and $1 billion."
                )
        if recipe.get("requires_dated_sectors"):
            from . import (
                calendar,
                dated_sectors,
                fundamental_momentum_quality,
                insider_data,
                macro_factors_data,
                ml_enhanced,
                patient_holders_data,
                price_volume_strategies,
                reference_signals,
                sector_balanced_index_sampling,
                volume_forecasts,
            )

            end = date.fromisoformat(summary["end"])
            if kind == "backtest":
                sessions = calendar.sessions(payload.start, payload.end)
                if sessions:
                    if payload.strategy_id in VOLUME_FORECAST_IDS:
                        volume_forecasts.quarter_start(sessions[0])
                    elif payload.strategy_id in ML_ENHANCED_IDS:
                        ml_enhanced.quarter_start(sessions[0])
                    end = sessions[-1]
            source = dated_sectors
            if payload.strategy_id in REFERENCE_SIGNAL_IDS | ANCHOR_IDS:
                reference_signals.require_coverage(
                    summary["kind"],
                    summary.get("metadata", {}),
                    end,
                    payload.strategy_id,
                )
                return payload.model_dump(mode="json")
            if payload.strategy_id in PRICE_VOLUME_STRATEGY_IDS:
                source = price_volume_strategies
            elif recipe.get("requires_insider_research"):
                source = insider_data
            elif recipe.get("requires_patient_holders"):
                source = patient_holders_data
            elif recipe.get("requires_macro_factors"):
                dated_sectors.require_coverage(
                    summary["kind"], summary.get("metadata", {}), end
                )
                source = macro_factors_data
            elif (
                recipe.get("requires_filed_shares")
                or recipe.get("requires_accruals")
                or recipe.get("requires_share_discipline")
            ):
                source = sector_balanced_index_sampling
            elif recipe.get("requires_cashflow_facts"):
                source = fundamental_momentum_quality
            source.require_coverage(summary["kind"], summary.get("metadata", {}), end)
        return payload.model_dump(mode="json")

    @app.post("/api/tasks/backtests", status_code=202)
    def backtests(payload: BacktestBatchRequest):
        common = payload.model_dump(exclude={"strategy_ids"}, exclude_unset=True)
        requests = [
            validated_task("backtest", TaskRequest(**common, strategy_id=identifier))
            for identifier in dict.fromkeys(payload.strategy_ids)
        ]
        jobs = store.enqueue_many("backtest", requests)
        return {"jobs": jobs, "count": len(jobs)}

    @app.post("/api/tasks/{kind}", status_code=202)
    def task(kind: Literal["backtest", "review"], payload: TaskRequest):
        return store.enqueue(kind, validated_task(kind, payload))

    @app.post("/api/paper/plans/{identifier}/retry-quote")
    def retry_paper_quote(identifier: str, payload: RebalanceApprovalRequest):
        from .paper import retry_quote

        if not payload.acknowledge:
            raise ResearchError(
                "Acknowledge the same frozen plan before retrying its quote check."
            )
        return retry_quote(store, identifier)

    if web_path and Path(web_path).is_dir():
        app.mount("/", StaticFiles(directory=web_path, html=True), name="web")
    return app


def trading_routes(app, store):
    from . import live

    router = APIRouter(prefix="/api/" + store.environment)

    def require_connection():
        if store.is_live:
            if not store.preference("live_connection"):
                raise ResearchError("Connect Alpaca Live first.")
        else:
            settings().headers()

    @router.get("")
    def paper_state():
        from .paper import public_state

        state = public_state(store)
        if store.is_live:
            from .live import display_state

            return display_state(store, state)
        return state

    @router.post("/adjustments/split-advice")
    def adjustment_advice(reference: str):
        from .split_advice import split_advice

        return split_advice(store, reference)

    @router.get("/performance/evidence")
    def performance_evidence(response: Response):
        from .trading_history import export

        response.headers["Cache-Control"] = "no-store"
        return export(store)

    @router.get("/performance/monitor")
    def performance_monitor(period: str = "All"):
        from .performance_monitor import analyze

        return analyze(store, period)

    @router.post("/performance/attribution")
    def attribution(start: date, end: date):
        from .performance_attribution import attribute

        return attribute(store, str(start), str(end))

    @router.post("/performance/model")
    def compare_model():
        from .model_portfolio import compare

        return compare(store)

    @router.post("/performance/refresh")
    def paper_performance_refresh():
        from .account_performance import refresh_report
        from .broker import Broker

        snapshot = store.preference("paper_snapshot") or {}
        if account_key := snapshot.get("account_key"):
            broker = live.broker_for(store) if store.is_live else Broker()
            try:
                refresh_report(store, broker, account_key, on_open=True)
                from . import calendar, execution_basis

                execution_basis.refresh(store, account_key, calendar.latest_complete())
            finally:
                broker.close()
        return {}

    if store.is_live:

        @router.post("/plans/{identifier}/rehearse")
        def live_rehearsal(identifier: str):
            from .rehearsal import rehearse

            require_connection()
            return rehearse(store, identifier)

        @router.post("/reconcile")
        def reconcile_live():
            """Refresh unresolved orders without dispatching a worker or staging."""
            from .staged import fill_check

            require_connection()
            with live.exclusive(store):
                previous = store.preference("paper_snapshot") or {}
                if (
                    previous.get("checked_at")
                    and (
                        datetime.now(UTC)
                        - datetime.fromisoformat(previous["checked_at"])
                    ).total_seconds()
                    < 20
                ):
                    return {"checked_at": previous["checked_at"]}
                broker = live.broker_for(store)
                try:
                    snap = fill_check(
                        store, broker, performance=False, recover_interrupted=True
                    )
                    return {"checked_at": snap["checked_at"]}
                finally:
                    broker.close()

    @router.post("/cash")
    def paper_cash(response: Response):
        from .broker import Broker

        snapshot = store.preference("paper_snapshot") or {}
        if not (account_key := snapshot.get("account_key")):
            raise ResearchError("Refresh the paper account to connect it first.")
        broker = live.broker_for(store) if store.is_live else Broker()
        try:
            response.headers["Cache-Control"] = "no-store"
            return broker.cash_balance(account_key)
        finally:
            broker.close()

    @router.post("/config")
    def paper_config(payload: PaperConfigRequest):
        from .paper import save_configuration

        data = payload.model_dump(mode="json")
        if store.is_live and "funding_policy" not in payload.model_fields_set:
            data["funding_policy"] = "live_staging"
        return save_configuration(store, data)

    @router.post("/approval")
    def paper_approval(payload: PaperApprovalRequest):
        from .paper import approve_strategy

        return approve_strategy(store, payload.model_dump())

    @router.post("/revoke")
    def paper_revoke():
        from .paper import revoke

        revoke(store)
        return {"revoked": True}

    @router.post("/membership/apply")
    def apply_membership(review: RosterReviewRequest):
        from .paper import apply_membership_update

        return apply_membership_update(store, review.reference)

    @router.post("/actions/{kind}", status_code=202)
    def paper_action(
        kind: Literal["sync", "prepare", "catch-up", "cancel", "stop", "resume"],
    ):
        from .paper import (
            configuration,
            configured_strategy,
            preparation_window,
            resume,
            stop,
        )

        if kind == "stop":
            stop(store)
            return {"stopped": True}
        if kind == "resume":
            return resume(store)
        cfg = configuration(store)
        payload = {"config_hash": cfg["hash"] if cfg else None}
        if kind in {"prepare", "catch-up"}:
            if not cfg:
                raise ResearchError(
                    "Save your paper strategy, universe and risk settings first."
                )
            recipe = configured_strategy(store, cfg)
            if kind == "catch-up":
                payload["catch_up"] = True
            if recipe.get("frequency") or payload.get("catch_up"):
                window = preparation_window(recipe, payload)
                payload["decision_session"] = str(window.decision)
                if window.original_execution:
                    payload["reference_session"] = str(window.reference)
        if kind == "cancel":
            stop(store)
            snapshot = store.preference("paper_snapshot") or {}
            payload = {"account_key": snapshot.get("account_key")}
        else:
            require_connection()
        return store.enqueue(
            store.environment + ("_prepare" if kind == "catch-up" else "_" + kind),
            payload,
        )

    @router.post("/plans/{identifier}/approve")
    def approve_rebalance(identifier: str, payload: RebalanceApprovalRequest):
        from .staged import approve_and_stage

        if not payload.acknowledge:
            raise ResearchError(
                "Acknowledge the specific paper orders and execution bounds before approving this rebalance."
            )
        if store.is_live:
            if payload.confirmation != "STAGE LIVE " + identifier[:8]:
                raise ResearchError(
                    "Type the displayed Live confirmation for this specific plan."
                )
            from .paper import plan, require_runnable_plan

            with live.exclusive(store):
                require_runnable_plan(store, plan(store, identifier))
                broker = live.broker_for(store)
                try:
                    return approve_and_stage(store, identifier, broker)
                finally:
                    broker.close()
        return approve_and_stage(store, identifier)

    @router.post("/plans/{identifier}/recover", status_code=202)
    def recover_paper_plan(identifier: str, payload: RebalanceApprovalRequest):
        from .paper import UTC, configuration, datetime, orders, plans, weekly_recovery

        cfg = configuration(store)
        recovery = weekly_recovery(
            store,
            cfg,
            store.preference("paper_snapshot"),
            plans(store),
            orders(store),
            datetime.now(UTC),
        )
        if not payload.acknowledge or not recovery or recovery[0]["id"] != identifier:
            raise ResearchError(
                "A weekly recovery review is unavailable. Refresh broker orders and check the next preparation window."
            )
        require_connection()
        return store.enqueue(
            store.environment + "_prepare",
            {
                "config_hash": cfg["hash"],
                "recover_from": identifier,
                "reference_session": str(recovery[1].reference),
            },
        )

    @router.post("/orders/{client_id}/close-uncertain")
    def review_uncertain_order(client_id: str, payload: RebalanceApprovalRequest):
        from .paper import Broker, close_uncertain_order

        if not payload.acknowledge:
            raise ResearchError(
                "Confirm that you reviewed this client reference and the account directly at Alpaca."
            )
        broker = live.broker_for(store) if store.is_live else Broker()
        try:
            return close_uncertain_order(store, broker, client_id)
        finally:
            broker.close()

    @router.post("/adjustments/confirm")
    def confirm_paper_adjustment(payload: PaperAdjustmentRequest):
        from .broker import Broker
        from .paper_adjustments import confirm_adjustment

        if not payload.acknowledge:
            raise ResearchError(
                "Confirm the broker activity and account changes first."
            )
        broker = live.broker_for(store) if store.is_live else Broker()
        try:
            return confirm_adjustment(store, broker, payload.reference)
        finally:
            broker.close()

    app.include_router(router)

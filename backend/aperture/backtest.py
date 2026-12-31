"""A daily accounting loop with after-close decisions and next-session fills."""

from collections.abc import Callable
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

from . import (
    __version__,
    calendar,
    dated_sectors,
    enhanced_index,
    fundamental_momentum_quality,
    insider_data,
    low_accrual,
    macro_factors_data,
    patient_holders_data,
    price_volume_strategies,
    reference_signals,
    sector_balanced_index_sampling,
    share_discipline,
)
from .balance_sheet_stable_liquidity import (
    STRATEGY_ID as BALANCE_SHEET_STABLE_LIQUIDITY,
)
from .balance_sheet_stable_liquidity import BalanceSheetStableLiquidity
from .cash_backed_sector_leaders import STRATEGY_ID as CASH_BACKED_SECTOR_LEADERS
from .cash_backed_sector_leaders import CashBackedSectorLeaders
from .domain import (
    ANCHOR_IDS,
    DOWNSIDE_BETA_FILTERED,
    ENHANCED_INDEX_IDS,
    LOW_ACCRUAL,
    ONE,
    PRICE_VOLUME_STRATEGY_IDS,
    REFERENCE_SIGNAL_IDS,
    SHARE_DISCIPLINE,
    TECHNICAL_BASELINE_WARMUPS,
    ZERO,
    Dataset,
    Policy,
    Portfolio,
    ResearchError,
    decimal,
    strategy,
    validate_targets,
)
from .earnings_weighted_diversification import (
    STRATEGY_ID as EARNINGS_WEIGHTED_DIVERSIFICATION,
)
from .earnings_weighted_diversification import EarningsWeightedDiversification
from .ledger import apply_actions, buy, rebalance, reinvest_research_income
from .lifecycles import recipients
from .liquidity_breadth import STRATEGY_ID as LIQUIDITY_BREADTH
from .liquidity_breadth import LiquidityBreadth
from .liquidity_payout_balance import STRATEGY_ID as LIQUIDITY_PAYOUT_BALANCE
from .liquidity_payout_balance import LiquidityPayoutBalance
from .liquidity_volatility import (
    STRATEGY_ID as LIQUIDITY_VOLATILITY,
)
from .liquidity_volatility import (
    LiquidityVolatilityRotation,
)
from .market_capture import weekly_income_model
from .membership import HISTORY_NOTE, eligible, validate_coverage
from .metrics import calendar_year_returns, windows
from .operating_efficiency import (
    STRATEGY_ID as OPERATING_EFFICIENCY,
)
from .operating_efficiency import (
    OperatingEfficiencyVolatility,
)
from .payout_stability import PRICE_STRATEGY_ID as PAYOUT_STABILITY_PRICE
from .payout_stability import STRATEGY_ID as PAYOUT_STABILITY
from .payout_stability import PayoutStability
from .portfolio import target_weights, uses_liquidity_weights
from .recent_insider_investment import (
    STRATEGY_ID as RECENT_INSIDER_INVESTMENT,
)
from .recent_insider_investment import (
    RecentInsiderInvestment,
)
from .research_data import blocked_inputs, indexed_issues, security_events
from .sector_balanced_index_sampling import (
    STRATEGY_ID as SECTOR_BALANCED_INDEX_SAMPLING,
)
from .sector_evidence import GICS_SCHEDULE
from .sector_peer_catchup import STRATEGY_ID as SECTOR_PEER_CATCHUP
from .sector_peer_catchup import SectorPeerCatchup
from .sectors import HISTORICAL_NOTE, has_sector_history
from .signals import median_dollar_volume, rank
from .technical_baselines import TechnicalBaseline


def weekly_model(dataset, recipe):
    if recipe["id"] in ANCHOR_IDS:
        from .anchor_strategies import AnchorStrategy

        return AnchorStrategy(dataset, recipe["id"])
    if recipe["id"] in REFERENCE_SIGNAL_IDS:
        return reference_signals.FilingSignalStrategy(dataset, recipe["id"])
    if recipe["id"] in PRICE_VOLUME_STRATEGY_IDS:
        return price_volume_strategies.PriceVolumeStrategy(dataset, recipe["id"])
    if recipe["id"] == fundamental_momentum_quality.STRATEGY_ID:
        return fundamental_momentum_quality.FundamentalMomentumQuality(dataset)
    if recipe["id"] in ENHANCED_INDEX_IDS or recipe["id"] == DOWNSIDE_BETA_FILTERED:
        return enhanced_index.FilteredIndex(dataset, recipe["id"])
    if recipe["id"] == SHARE_DISCIPLINE:
        return share_discipline.ShareDiscipline(dataset)
    if recipe["id"] == LOW_ACCRUAL:
        return low_accrual.LowAccrualSampler(dataset)
    if recipe["id"] == SECTOR_BALANCED_INDEX_SAMPLING:
        return sector_balanced_index_sampling.SectorBalancedIndexSampling(dataset)
    if recipe["id"] == RECENT_INSIDER_INVESTMENT:
        return RecentInsiderInvestment(dataset)
    if recipe["id"] == SECTOR_PEER_CATCHUP:
        return SectorPeerCatchup(dataset)
    if recipe["id"] == EARNINGS_WEIGHTED_DIVERSIFICATION:
        return EarningsWeightedDiversification(dataset)
    if recipe["id"] == BALANCE_SHEET_STABLE_LIQUIDITY:
        return BalanceSheetStableLiquidity(dataset)
    if recipe["id"] == CASH_BACKED_SECTOR_LEADERS:
        return CashBackedSectorLeaders(dataset)
    if recipe["id"] == LIQUIDITY_BREADTH:
        return LiquidityBreadth(dataset)
    if recipe["id"] == LIQUIDITY_VOLATILITY:
        return LiquidityVolatilityRotation(dataset)
    if recipe["id"] == LIQUIDITY_PAYOUT_BALANCE:
        return LiquidityPayoutBalance(dataset)
    if recipe["id"] == OPERATING_EFFICIENCY:
        return OperatingEfficiencyVolatility(dataset)
    if recipe["id"] in (PAYOUT_STABILITY, PAYOUT_STABILITY_PRICE):
        return PayoutStability(
            dataset, price_confirmation=recipe["id"] == PAYOUT_STABILITY_PRICE
        )
    if recipe.get("requires_periodic_income"):
        return weekly_income_model(dataset, recipe["id"])
    return None


def trailing_dollar_volume(rows, sessions, cutoff):
    return median_dollar_volume(
        bar
        for session in sessions
        if (bar := rows.get(session)) is not None
        and (bar.available_at is None or bar.available_at <= cutoff)
    )


def cost_totals(trades):
    fees = slippage = traded = ZERO
    missing_volume = large_orders = 0
    for fill in trades:
        mark = decimal(fill["quantity"]) * decimal(fill["reference_open"])
        volume = decimal(fill["trailing_dollar_volume"] or 0)
        traded += mark
        fees += decimal(fill["fee"])
        slippage += decimal(fill["slippage_cost"])
        missing_volume += not volume
        large_orders += 0 < volume < 100 * mark
    return {
        "total": str(fees + slippage),
        "fees": str(fees),
        "slippage": str(slippage),
        "traded_at_open": str(traded),
        "average_bps": float(10000 * (fees + slippage) / traded) if traded else None,
        "without_liquidity_data": missing_volume,
        "above_one_percent_daily_volume": large_orders,
    }


def run(
    dataset: Dataset,
    identifier: str,
    start: date,
    end: date,
    capital: Decimal,
    policy: Policy,
    frequency: str | None = None,
    progress: Callable[[int, str], None] | None = None,
    dividend_model: str | None = None,
    coverage_mode: str = "strict",
    *,
    delay=False,
    variation=None,
    omit=(),
    contributions=None,
) -> dict:
    dividend_model = dividend_model or dataset.metadata.get(
        "default_dividend_model", "pay_date"
    )
    if dividend_model not in ("ex_date", "pay_date"):
        raise ResearchError(
            "Choose total-return research or payment-date cash simulation."
        )
    recipe = strategy(identifier)
    if frequency is None:
        frequency = recipe.get("frequency", "weekly")
    if not capital.is_finite() or capital < Decimal(100):
        raise ResearchError("Starting capital must be at least $100.")
    if frequency not in ("weekly", "monthly", "daily"):
        raise ResearchError("Choose weekly, monthly, or daily rebalancing.")
    if start >= end:
        raise ResearchError("Choose an end date after the start date.")
    days = calendar.sessions(start, end)
    if len(days) < 2:
        raise ResearchError("Choose a period containing at least two trading sessions.")
    if identifier in PRICE_VOLUME_STRATEGY_IDS | REFERENCE_SIGNAL_IDS | ANCHOR_IDS:
        if coverage_mode != "strict" or dividend_model != "ex_date":
            raise ResearchError(
                "Use Strict coverage and ex-date total-return accounting for this strategy."
            )
        if frequency != "weekly":
            raise ResearchError("This strategy uses weekly decisions.")
        if identifier in REFERENCE_SIGNAL_IDS | ANCHOR_IDS:
            reference_signals.require_inputs(dataset, days[-1], identifier)
        else:
            price_volume_strategies.require_inputs(dataset, days[-1])
    elif recipe.get("requires_insider_research"):
        insider_data.require_inputs(dataset, days[-1])
    elif identifier == DOWNSIDE_BETA_FILTERED or identifier in ENHANCED_INDEX_IDS:
        if (
            frequency != "weekly"
            or coverage_mode != "strict"
            or dividend_model != "ex_date"
        ):
            raise ResearchError(
                f"Use weekly decisions, Strict coverage and ex-date accounting for {recipe['name']}."
            )
        enhanced_index.require_inputs(dataset, days[-1], identifier, start=days[0])
    elif identifier == SHARE_DISCIPLINE:
        if (
            frequency != "weekly"
            or coverage_mode != "strict"
            or dividend_model != "ex_date"
        ):
            raise ResearchError(
                "Use weekly decisions, Strict coverage and ex-date accounting for Share-Count Discipline."
            )
        share_discipline.require_inputs(dataset, days[-1])
    elif identifier == LOW_ACCRUAL:
        if (
            frequency != "weekly"
            or coverage_mode != "strict"
            or dividend_model != "ex_date"
        ):
            raise ResearchError(
                "Use weekly decisions, Strict coverage and ex-date accounting for Low Accrual."
            )
        low_accrual.require_inputs(dataset, days[-1])
    elif recipe.get("requires_filed_shares"):
        sector_balanced_index_sampling.require_inputs(dataset, days[-1])
    elif recipe.get("requires_cashflow_facts"):
        fundamental_momentum_quality.require_inputs(dataset, days[-1])
    elif recipe.get("requires_dated_sectors"):
        dated_sectors.require_inputs(dataset, days[-1])
    all_by_day = {
        symbol: {bar.session: bar for bar in bars}
        for symbol, bars in dataset.bars.items()
    }
    investible = {
        symbol: rows for symbol, rows in all_by_day.items() if symbol != "SPY"
    }
    if not investible:
        raise ResearchError(
            "Import at least one stock in addition to the optional SPY benchmark."
        )
    last_available = max(day for rows in investible.values() for day in rows)
    first_available = min(day for rows in investible.values() for day in rows)
    if days[-1] > last_available or days[0] < first_available:
        raise ResearchError(
            f"Choose dates within the stock data coverage: {first_available} to {last_available}."
        )
    from .coverage import plan as coverage_plan
    from .lifecycles import prepared

    dataset = prepared(dataset)
    coverage_audit = coverage_plan(
        dataset, days[0], days[-1], identifier, dividend_model, coverage_mode, frequency
    )
    excluded_names = {row["symbol"] for row in coverage_audit["excluded"]}
    if excluded_names:
        dataset = replace(
            dataset,
            metadata={
                **dataset.metadata,
                "research_exclusions": sorted(excluded_names),
            },
        )
    if dividend_model == "pay_date" and "input_issues" in dataset.metadata:
        cash_blocked = {
            i["symbol"]
            for i in dataset.metadata["input_issues"]
            if i["kind"] == "cash_payment"
            and i["start"] <= str(days[-1])
            and i["end"] >= str(days[0])
            and i["symbol"] not in excluded_names
            and i["symbol"] != "SPY"
        }
        if cash_blocked:
            raise ResearchError(
                "Payment-date cash simulation requires verified settlement/share-delivery inputs for "
                + ", ".join(sorted(cash_blocked)[:12])
                + ". Choose total-return research or coverage-limited research, or supply the verified dates."
            )
    validate_coverage(dataset, days[0], days[-1], dividend_model, excluded_names)
    portfolio = Portfolio(capital)
    benchmark = Portfolio(capital)
    benchmark_ready = (
        not blocked_inputs(dataset, {"SPY"}, days[0], days[-1], dividend_model)
        and "SPY" in all_by_day
        and all(day in all_by_day["SPY"] for day in days)
    )
    if not benchmark_ready and identifier in (
        *ANCHOR_IDS,
        *PRICE_VOLUME_STRATEGY_IDS,
        *REFERENCE_SIGNAL_IDS,
        SECTOR_PEER_CATCHUP,
        RECENT_INSIDER_INVESTMENT,
        SECTOR_BALANCED_INDEX_SAMPLING,
        DOWNSIDE_BETA_FILTERED,
        *ENHANCED_INDEX_IDS,
        LOW_ACCRUAL,
        fundamental_momentum_quality.STRATEGY_ID,
    ):
        raise ResearchError(
            f"{recipe['name']} requires complete SPY prices and actions for the selected period."
        )
    reference_policy = Policy(
        positions=1,
        max_weight=ONE,
        sector_cap=ONE,
        cash_reserve=ZERO,
        fee_bps=policy.fee_bps,
        slippage_bps=policy.slippage_bps,
        cost_model=policy.cost_model,
    )
    from .lifecycles import event_session

    decisions = calendar.decision_sessions(days, frequency)
    if (
        identifier in ANCHOR_IDS
        or identifier
        in (LOW_ACCRUAL, SHARE_DISCIPLINE, DOWNSIDE_BETA_FILTERED, *ENHANCED_INDEX_IDS)
        or (identifier == EARNINGS_WEIGHTED_DIVERSIFICATION and frequency == "weekly")
    ):
        # A partial first week must not create an extra rebalance or refit.
        decisions = {day for day in decisions if calendar.is_week_end(day)}
        if not decisions - {days[-1]}:
            raise ResearchError(
                "Include a completed trading week and its next session."
            )
    pending: tuple[date, dict[str, Decimal]] | None = None
    curve, trades, decision_log, benchmark_trades = [], [], [], []
    dividend_income_by_session = {}
    liquidity_costs = policy.cost_model in ("liquidity-v1", "liquidity-2x")
    cash_targets = []
    notes = {
        HISTORY_NOTE
        if dataset.metadata.get("membership")
        else "Exploratory fixed-list research: historical membership, delisted-stock coverage, and sector classifications have not been independently verified. Results must not be described as survivorship-safe."
    }
    if recipe.get("calendar_year_comparison"):
        notes.add(recipe["risk"])
    if recipe.get("requires_dated_sectors") and dataset.kind != "synthetic":
        notes.add(dated_sectors.NOTE)
    if (
        identifier in {"quality_value", "value_momentum"}
        and dataset.metadata.get("fundamentals", {}).get("normalizer")
        == "annual-us-gaap-v1"
    ):
        notes.add(
            "Legacy snapshot: EPS eligibility uses the former current-ticker screen. In Data, refresh SEC financial data and select the new snapshot to use the current EPS policy. Saved historical inputs are not rewritten."
        )
    if recipe.get("requires_insider_research"):
        notes.add(insider_data.NOTE)
    if recipe.get("requires_patient_holders"):
        notes.add(patient_holders_data.NOTE)
    if recipe.get("requires_macro_factors"):
        notes.add(macro_factors_data.NOTE)
    notes.add(coverage_audit["price_window_policy"])
    if identifier in {"quality_value", "value_momentum"}:
        from .eps_policy import VERSION as current_eps_policy

        eps_policy = dataset.metadata.get("fundamentals", {}).get("eps_policy")
        if eps_policy:
            notes.add(dataset.metadata["fundamentals"]["share_basis"])
            if eps_policy != current_eps_policy:
                notes.add(
                    "Update this dataset in Data to load the latest SEC share-class evidence. "
                    "New runs already apply the reviewed Halliburton corrections."
                )
    if coverage_mode == "coverage_limited":
        notes.add(coverage_audit["warning"])
        notes.add(
            f"Excluded {coverage_audit['excluded_count']} of {coverage_audit['universe_count']} in-period stocks. Every exclusion and reason is retained in the coverage audit."
        )
    sector_audit = dataset.metadata.get("sector_classification")
    sector_history = has_sector_history(dataset)
    if sector_audit:
        notes.add(HISTORICAL_NOTE if sector_history else sector_audit["warning"])
        if sector_audit["unresolved_count"]:
            notes.add(
                f"{sector_audit['unresolved_count']} snapshot sector labels are unresolved. Stocks still unclassified at the decision share one capped bucket."
            )
    if dataset.kind == "synthetic":
        notes.add(
            "Synthetic practice data. These returns are not evidence of strategy effectiveness."
        )
    if dividend_model == "ex_date":
        notes.add(
            "Total-return research: overnight holders' dividends and spin-off market value are reinvested at the ex-date close when the stock remains held, otherwise retained as cash. This is a research convention, not actual payment-date cash availability. Corporate merger consideration follows captured terms; absent cash-settlement dates use the effective date only in this research mode."
        )
    if not benchmark_ready:
        notes.add(
            "SPY is missing complete coverage for this period. Benchmark metrics are unavailable."
        )
    first_fill_day = days[1]
    issue_index = indexed_issues(dataset)

    def pretrade_volumes(day, symbols):
        if not liquidity_costs:
            return {}
        previous = calendar.sessions(day - timedelta(days=60), day - timedelta(days=1))[
            -20:
        ]
        cutoff = calendar.open_time(day)
        return {
            symbol: trailing_dollar_volume(all_by_day[symbol], previous, cutoff)
            for symbol in symbols
        }

    baseline = (
        TechnicalBaseline(dataset, identifier, days[-1])
        if identifier in TECHNICAL_BASELINE_WARMUPS
        else None
    )
    tracker = weekly_model(dataset, recipe)
    if variation or omit:
        tracker.variation = variation or {}
        tracker.omit = omit
    previous_targets = {}
    roster = dataset.metadata.get("membership")
    decision_scope = set()
    decision_exclusions = {}
    if coverage_mode == "strict":
        decision_scope = set(
            roster["additional_symbols"]
            if roster
            else dataset.metadata.get("custom_symbols", dataset.bars)
        ) - {"SPY"}
        coverage_audit["warning"] = (
            "Strict validates in-period prices and actions for dated S&P 500 members. "
            "Supplemental stocks are screened at each decision."
            if roster
            else "This run uses a fixed list. Stocks are screened at each decision."
        )
    for index, day in enumerate(days):
        today = {
            symbol: rows[day] for symbol, rows in investible.items() if day in rows
        }
        corporate = dataset.metadata.get("corporate_actions", [])
        current_mergers = [
            e
            for e in corporate
            if e["kind"] in ("cash_mergers", "stock_mergers", "stock_and_cash_mergers")
            and event_session(e) == day
        ]
        ceased = {e["source"] for e in current_mergers}
        incoming = {
            target
            for e in current_mergers
            if portfolio.positions.get(e["source"], ZERO)
            for target, _ in recipients(e)
        }
        if pending and pending[0] == day:
            incoming.update(set(pending[1]) - ceased)
        blocked = blocked_inputs(
            dataset,
            set(portfolio.positions) | incoming,
            day,
            day,
            dividend_model,
            issue_index=issue_index,
        )
        if blocked:
            raise ResearchError(
                "Held or incoming research positions have unverified inputs: "
                + ", ".join(sorted(blocked)[:12])
                + f" on {day}."
            )
        if contributions is not None:
            prior = portfolio.positions.copy()
            before = len(trades)
        if delay and pending and pending[0] > day:
            pending = (
                pending[0],
                {s: w for s, w in pending[1].items() if s not in ceased},
            )
        fresh = security_events(portfolio, day, corporate, today, dividend_model)
        opening_income = {
            s: decimal(v)
            for s, v in dataset.metadata.get("research_open_income", {})
            .get(str(day), {})
            .items()
        }
        dividends = apply_actions(
            portfolio, day, today, dividend_model, opening_income, fresh=fresh
        )
        if dividends:
            dividend_income_by_session[str(day)] = str(dividends)
        if pending and pending[0] == day:
            targets = {s: w for s, w in pending[1].items() if s not in ceased}
            if ceased & pending[1].keys():
                notes.add(
                    "A merger became effective between decision and execution; instructions to buy the ceased security were canceled."
                )
            volumes = pretrade_volumes(day, targets.keys() | portfolio.positions.keys())
            trades.extend(rebalance(portfolio, targets, today, policy, day, volumes))
            pending = None
        if benchmark_ready:
            spy = all_by_day["SPY"][day]
            apply_actions(benchmark, day, {"SPY": spy}, dividend_model)
            if day >= first_fill_day and benchmark.cash >= ONE:
                if spy.volume <= 0:
                    raise ResearchError(
                        f"SPY: zero-volume session on {day}. No executable benchmark opening price."
                    )
                volumes = pretrade_volumes(day, {"SPY"})
                fill = buy(
                    benchmark,
                    "SPY",
                    spy.open,
                    benchmark.cash,
                    reference_policy,
                    day,
                    volumes.get("SPY"),
                )
                if fill is not None:
                    benchmark_trades.append(fill)
        if dividend_model == "ex_date":
            if contributions is not None:
                contributions.close(
                    today, portfolio, trades[before:], current_mergers, prior
                )
            reinvest_research_income(portfolio, day, today)
            if contributions is not None:
                contributions.mark(portfolio, today)
            if benchmark_ready:
                reinvest_research_income(
                    benchmark, day, {"SPY": all_by_day["SPY"][day]}
                )
        closes = {symbol: bar.close for symbol, bar in today.items()}
        value = portfolio.value(closes)
        reference = (
            benchmark.value({"SPY": all_by_day["SPY"][day].close})
            if benchmark_ready
            else None
        )
        curve.append(
            {
                "session": str(day),
                "equity": str(value),
                "cash": str(portfolio.cash),
                "receivable": str(
                    sum((amount for _, amount in portfolio.receivables), ZERO)
                ),
                "benchmark": None if reference is None else str(reference),
            }
        )
        if progress and (index % 10 == 0 or index == len(days) - 1):
            progress(
                10 + round(index / len(days) * 85),
                f"Simulating {day}; {len(trades)} fills recorded",
            )
        if day in decisions and day != days[-1]:
            if baseline is not None:
                factor_audit = {}
                ranked, excluded, targets, allocation_notes = baseline.decision(
                    day, policy
                )
                # Keep the basket between signal changes. Merger consideration
                # can still leave positions outside an otherwise unchanged target.
                if (
                    decision_log
                    and targets == previous_targets
                    and not portfolio.positions.keys() - targets.keys()
                ):
                    continue
                previous_targets = targets
            elif tracker is not None:
                options = {}
                if identifier in (
                    OPERATING_EFFICIENCY,
                    LIQUIDITY_PAYOUT_BALANCE,
                    CASH_BACKED_SECTOR_LEADERS,
                    BALANCE_SHEET_STABLE_LIQUIDITY,
                    EARNINGS_WEIGHTED_DIVERSIFICATION,
                ):
                    options["current_weights"] = {
                        symbol: quantity * closes[symbol] / value
                        for symbol, quantity in portfolio.positions.items()
                    }
                if identifier in ENHANCED_INDEX_IDS:
                    options["held"] = portfolio.positions.keys()
                allocation = tracker.decision(day, policy, previous_targets, **options)
                if allocation is None:
                    continue
                ranked, excluded, targets, allocation_notes, factor_audit = allocation
                previous_targets = targets
            else:
                factor_audit = {}
                ranked, excluded = (
                    rank(dataset, identifier, day, factor_audit=factor_audit)
                    if identifier in {"quality", "quality_value", "value_momentum"}
                    or recipe.get("requires_annual_income")
                    else rank(dataset, identifier, day)
                )
                targets, allocation_notes = target_weights(
                    ranked,
                    policy,
                    weight_by_liquidity=uses_liquidity_weights(recipe, ranked),
                )
            validate_targets(targets, {s.symbol: s.sector for s in ranked}, policy)
            if decision_scope:
                active = eligible(dataset, day) & decision_scope
                for entry in excluded:
                    symbol, reason = entry["symbol"], entry["reason"]
                    if symbol in active:
                        summary = decision_exclusions.setdefault(symbol, {})
                        stats = summary.setdefault(
                            reason, {"decisions": 0, "first": str(day)}
                        )
                        stats["decisions"] += 1
                        stats["last"] = str(day)
            notes.update(
                note for note in allocation_notes if "stays in cash because" not in note
            )
            cash_targets.append(ONE - sum(targets.values(), ZERO))
            if contributions is not None:
                contributions.decision(ranked, targets)
            if delay and pending:
                raise ResearchError(
                    "Delayed weekly baskets overlap. Review the decision calendar."
                )
            execution = calendar.next_session(day)
            pending = (
                calendar.next_session(execution) if delay else execution,
                targets,
            )
            decision_log.append(
                {
                    "session": str(day),
                    "execute_session": str(pending[0]),
                    "eligible": len(ranked),
                    **({"factor_coverage": factor_audit} if factor_audit else {}),
                    "excluded": len(excluded),
                    "targets": {
                        symbol: str(weight) for symbol, weight in targets.items()
                    },
                    "target_sectors": {
                        stock.symbol: stock.sector
                        for stock in ranked
                        if stock.symbol in targets
                    },
                    "signals": [
                        {
                            "symbol": stock.symbol,
                            "score": stock.score,
                            "sector": stock.sector,
                            "components": stock.components,
                        }
                        for stock in ranked
                    ],
                    "exclusions": excluded,
                }
            )
    if coverage_mode == "strict":
        coverage_audit["decision_scope"] = "supplemental" if roster else "fixed_list"
        coverage_audit["decision_exclusions"] = [
            {"symbol": symbol, "reason": reason, **stats}
            for symbol, reasons in sorted(decision_exclusions.items())
            for reason, stats in sorted(reasons.items())
        ]
    if not trades:
        notes.add(
            "No trades occurred. Check the warm-up history, missing sessions, and eligible-stock count."
        )
    if cash_targets and max(cash_targets) > policy.cash_reserve + Decimal("0.00001"):
        notes.add(
            f"Target cash ranged from {min(cash_targets):.1%} to {max(cash_targets):.1%} as eligible stocks and allocation limits changed. Limits were never relaxed."
        )
    final_prices = {
        symbol: rows[days[-1]].close
        for symbol, rows in investible.items()
        if days[-1] in rows
    }
    holdings = [
        {
            "symbol": symbol,
            "quantity": str(quantity),
            "price": str(final_prices[symbol]),
            "value": str(quantity * final_prices[symbol]),
            "weight": float(
                quantity * final_prices[symbol] / Decimal(curve[-1]["equity"])
            ),
        }
        for symbol, quantity in sorted(portfolio.positions.items())
    ]
    costs = {}
    if liquidity_costs:
        costs = {
            "strategy": cost_totals(trades),
            "benchmark": cost_totals(benchmark_trades),
        }
        if any(summary["above_one_percent_daily_volume"] for summary in costs.values()):
            notes.add(
                "Some orders exceed 1% of recent daily dollar volume. "
                "Daily bars cannot establish opening liquidity or fill capacity for these orders."
            )
    strategy_entry = next((x["session"] for x in trades if x["side"] == "Buy"), None)
    spy_entry = benchmark_trades[0]["session"] if benchmark_trades else None
    cash_sessions = next(
        (i for i, day in enumerate(days) if str(day) == strategy_entry), len(days)
    )
    entry = {
        "strategy": strategy_entry,
        "spy": spy_entry,
        "initial_cash_sessions": cash_sessions,
    }
    comparison = (
        f"SPY opportunity-cost benchmark bought at the open on {spy_entry} (second session). "
        "The comparison includes the strategy’s initial cash period. Both use the same costs. "
        + (
            "Dividends reinvest at the ex-date close."
            if dividend_model == "ex_date"
            else "Dividends reinvest after payment."
        )
        if spy_entry
        else "No SPY purchase in this interval."
    )
    result = {
        "entry": entry,
        "engine_version": __version__,
        "input_contract": "dated-research-v1"
        if dataset.metadata.get("normalizer_version")
        else "as-traded-v1",
        "strategy": recipe,
        "dataset_id": dataset.id,
        "dataset_name": dataset.name,
        "dataset_kind": dataset.kind,
        "dataset_revision": dataset.revision,
        "source_digest": dataset.digest,
        "input_audit": {
            k: v
            for k, v in dataset.metadata.items()
            if k != "_research_terminal_events"
        },
        "start": str(days[0]),
        "end": str(days[-1]),
        "capital": str(capital),
        "frequency": frequency,
        "dividend_model": dividend_model,
        "coverage": coverage_audit,
        "policy": {
            key: str(value) if isinstance(value, Decimal) else value
            for key, value in vars(policy).items()
        },
        "sector_classification": {
            **{
                k: sector_audit[k]
                for k in (
                    "version",
                    "policy",
                    "classified_count",
                    "unresolved_count",
                    "classification_digest",
                )
            },
            "warning": HISTORICAL_NOTE if sector_history else sector_audit["warning"],
        }
        if sector_audit
        else None,
        **({"historical_sector_revisions": GICS_SCHEDULE} if sector_history else {}),
        "curve": curve,
        "dividend_income_by_session": dividend_income_by_session,
        "windows": windows(curve),
        "trades": trades,
        "trade_count": len(trades),
        **({"trading_costs": costs} if costs else {}),
        **({"benchmark_trades": benchmark_trades} if costs else {}),
        "holdings": holdings,
        "decisions": decision_log,
        "notes": sorted(notes),
        "benchmark_model": comparison,
        "execution_model": (
            "Targets decided after close; simulated fills use the next session’s opening price. "
            "Each side pays a fee allowance and adverse slippage, with an order-size charge estimated "
            "from preceding daily dollar volume. Missing liquidity data adds 10 bps instead. "
            "Daily bars cannot measure the opening spread, participation or actual fills."
            if liquidity_costs
            else "Targets decided after close; simulated fills at the next actual session open with explicit slippage, fees, fractional shares and cash checks. No opening-auction execution guarantee."
        ),
    }
    from .exposure import summarize as summarize_exposure

    if delay:
        result["execution_model"] = (
            "Weekly targets fill one extra session later at the second open. SPY timing stays fixed. Beyond-window orders remain unfilled."
        )
    if policy.cost_model == "liquidity-2x":
        result["execution_model"] = result["execution_model"].replace(
            "10 bps", "20 bps"
        )
    result["exposure"] = summarize_exposure(result)
    if recipe.get("calendar_year_comparison"):
        result["calendar_year_returns"] = calendar_year_returns(curve)
    return result

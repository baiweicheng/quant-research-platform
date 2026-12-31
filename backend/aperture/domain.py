"""Small immutable financial contracts; monetary accounting uses Decimal."""

from collections.abc import Sized
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from .periodic_income import IncomeReport

ZERO = Decimal(0)
ONE = Decimal(1)
CENT = Decimal("0.01")
SHARE = Decimal("0.000001")
MAX_PORTFOLIO_POSITIONS = 20
DEFAULT_STOCK_WEIGHT_CAP = Decimal("0.06")
DEFAULT_SECTOR_WEIGHT_CAP = Decimal("0.25")
DEFAULT_CASH_RESERVE = Decimal("0.03")
TECHNICAL_BASELINE_WARMUPS = {
    "sma_crossover": 200,
    "rsi_reversal": 15,
    "macd_crossover": 34,
}


class ResearchError(ValueError):
    """An actionable domain failure safe to display in the interface."""


class TemporaryReadFailure(ResearchError):
    """Exhausted retries on an idempotent provider read."""


def decimal(value: object, label: str = "Value") -> Decimal:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ResearchError(f"{label} must be a finite number.") from None
    if not number.is_finite():
        raise ResearchError(f"{label} must be a finite number.")
    return number


@dataclass(frozen=True)
class Bar:
    symbol: str
    session: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int
    split: Decimal = ONE
    dividend: Decimal = ZERO
    pay_date: date | None = None
    available_at: datetime | None = None
    research_dividend: Decimal = ZERO
    research_distribution: Decimal = ZERO
    # None on a paid bar means its ordinary portion was never classified.
    ordinary_dividend: Decimal | None = None

    def __post_init__(self):
        prices = (self.open, self.high, self.low, self.close)
        if any(not value.is_finite() or value <= ZERO for value in prices):
            raise ResearchError(
                f"{self.symbol} {self.session}: prices must be positive and finite."
            )
        if (
            self.low > min(self.open, self.close)
            or self.high < max(self.open, self.close)
            or self.low > self.high
        ):
            raise ResearchError(
                f"{self.symbol} {self.session}: OHLC prices are inconsistent."
            )
        if self.volume < 0 or not self.split.is_finite() or self.split <= ZERO:
            raise ResearchError(
                f"{self.symbol} {self.session}: invalid volume or split ratio."
            )
        if not self.dividend.is_finite() or self.dividend < ZERO:
            raise ResearchError(
                f"{self.symbol} {self.session}: dividends cannot be negative."
            )
        if any(
            not v.is_finite() or v < ZERO
            for v in (self.research_dividend, self.research_distribution)
        ):
            raise ResearchError(
                "Research distributions must be finite and nonnegative."
            )
        if self.ordinary_dividend is not None and (
            not self.ordinary_dividend.is_finite()
            or not ZERO
            <= self.ordinary_dividend
            <= (self.research_dividend or self.dividend)
        ):
            raise ResearchError("Invalid ordinary dividend amount.")
        if self.dividend > ZERO and (
            self.pay_date is None or self.pay_date < self.session
        ):
            raise ResearchError(
                f"{self.symbol} {self.session}: a dividend needs a pay date on or after its ex-date."
            )
        if self.available_at is not None and self.available_at.tzinfo is None:
            raise ResearchError(
                "Price availability timestamps must include a timezone."
            )


@dataclass(frozen=True)
class AnnualStatement:
    symbol: str
    cik: str
    start: date
    end: date
    filed: date
    available_at: datetime
    accession: str
    form: str
    assets: Decimal | None
    gross_profit: Decimal | None
    eps: Decimal | None
    eps_compatible: bool
    sources: dict[str, str] = field(default_factory=dict)
    issues: tuple[str, ...] = ()


@dataclass(frozen=True)
class Dataset:
    id: str
    name: str
    kind: Literal["imported", "synthetic"]
    revision: int
    bars: dict[str, tuple[Bar, ...]]
    sectors: dict[str, str]
    source: str
    digest: str
    metadata: dict = field(default_factory=dict)
    fundamentals: dict[str, tuple[AnnualStatement, ...]] = field(default_factory=dict)
    annual_income: dict[str, list[dict]] = field(default_factory=dict)
    periodic_income: dict[str, list["IncomeReport"]] = field(
        default_factory=dict, repr=False
    )
    dated_sector_history: tuple[dict, ...] | None = field(default=None, repr=False)
    insider_research: dict | None = field(default=None, repr=False)
    patient_holders: dict | None = field(default=None, repr=False)
    macro_factors: dict | None = field(default=None, repr=False)
    discipline_history: dict | None = field(default=None, repr=False)
    accrual_history: dict | None = field(default=None, repr=False)
    filed_share_history: dict | None = field(default=None, repr=False)
    sec_cashflow_facts: dict | None = field(default=None, repr=False)
    annual_signal_history: dict[str, list[dict]] | None = field(
        default=None, repr=False
    )


@dataclass(frozen=True)
class Policy:
    positions: int = MAX_PORTFOLIO_POSITIONS
    max_weight: Decimal = DEFAULT_STOCK_WEIGHT_CAP
    sector_cap: Decimal = DEFAULT_SECTOR_WEIGHT_CAP
    cash_reserve: Decimal = DEFAULT_CASH_RESERVE
    slippage_bps: Decimal = Decimal(5)
    fee_bps: Decimal = Decimal(1)
    cost_model: Literal["fixed", "liquidity-v1", "liquidity-2x"] = "fixed"

    def __post_init__(self):
        if self.cost_model not in ("fixed", "liquidity-v1", "liquidity-2x"):
            raise ResearchError("Unknown trading cost model.")
        for name in (
            "max_weight",
            "sector_cap",
            "cash_reserve",
            "slippage_bps",
            "fee_bps",
        ):
            if not getattr(self, name).is_finite():
                raise ResearchError("Risk limits and costs must be finite numbers.")
        if not 1 <= self.positions <= 100:
            raise ResearchError("Choose between 1 and 100 positions.")
        if not ZERO < self.max_weight <= ONE or not ZERO < self.sector_cap <= ONE:
            raise ResearchError(
                "Position and sector limits must be above zero and at most 100%."
            )
        if not ZERO <= self.cash_reserve < ONE:
            raise ResearchError("The cash reserve must be between 0% and 99%.")
        if not ZERO <= self.slippage_bps <= Decimal(
            500
        ) or not ZERO <= self.fee_bps <= Decimal(500):
            raise ResearchError(
                "Trading cost assumptions must be between 0 and 500 basis points."
            )


def backtest_policy(
    profile: Literal["standard", "higher"] = "standard",
    *,
    positions: int = MAX_PORTFOLIO_POSITIONS,
) -> Policy:
    return Policy(
        positions=positions,
        slippage_bps=Decimal(15) if profile == "higher" else Decimal(5),
        cost_model="liquidity-v1",
    )


DEFAULT_ALLOCATION_POLICY = Policy()


def allocation_limits(policy: Policy | None = None) -> dict[str, str]:
    policy = policy if policy is not None else DEFAULT_ALLOCATION_POLICY
    return {
        "positions": str(policy.positions),
        "max_weight": str(policy.max_weight.normalize()),
        "sector_cap": str(policy.sector_cap.normalize()),
        "cash_reserve": str(policy.cash_reserve.normalize()),
    }


def check_target_count(targets: Sized, policy: Policy) -> None:
    if len(targets) > policy.positions:
        raise ResearchError(
            f"The strategy proposed more than {policy.positions} stocks. No allocation was saved."
        )


def validate_targets(targets, sectors, policy):
    """Last independent check on the combined portfolio, after all sleeves."""
    check_target_count(targets, policy)
    totals = {}
    for symbol, raw in targets.items():
        weight = decimal(raw, "Target weight")
        if not symbol or symbol == "SPY" or not ZERO < weight <= policy.max_weight:
            raise ResearchError(
                f"Invalid stock target or position limit exceeded for {symbol}."
            )
        sector = sectors.get(symbol) or "Unknown"
        totals[sector] = totals.get(sector, ZERO) + weight
        if totals[sector] > policy.sector_cap:
            raise ResearchError(f"Target sector limit exceeded for {sector}.")
    if sum(totals.values(), ZERO) > ONE - policy.cash_reserve:
        raise ResearchError("Target allocation breaches the cash reserve.")


@dataclass(frozen=True)
class RankedStock:
    symbol: str
    score: float
    sector: str
    components: dict = field(default_factory=dict)


@dataclass
class Portfolio:
    cash: Decimal
    positions: dict[str, Decimal] = field(default_factory=dict)
    receivables: list[tuple[date, Decimal]] = field(default_factory=list)
    research_income: list[tuple[str, Decimal]] = field(default_factory=list)
    research_income_value: Decimal = ZERO

    def value(self, prices: dict[str, Decimal]) -> Decimal:
        missing = [
            symbol
            for symbol, quantity in self.positions.items()
            if quantity > ZERO and symbol not in prices
        ]
        if missing:
            raise ResearchError(
                "Cannot value held stocks without a price: "
                + ", ".join(sorted(missing))
            )
        return (
            self.cash
            + sum(
                (
                    quantity * prices[symbol]
                    for symbol, quantity in self.positions.items()
                ),
                ZERO,
            )
            + sum((amount for _, amount in self.receivables), ZERO)
            + self.research_income_value
        )


PRICE_VOLUME_RECIPES = (
    (
        "stress_specific_liquidity",
        "Stress-Specific Liquidity",
        "Prefer liquid stocks in normal markets and stocks with lower downside price impact when SPY is under stress.",
        "Use the sign of SPY’s trailing 21-session sum of clipped log total returns to choose the signal. In stress, rank the negative mean downside return per million dollars traded over 63 sessions. Otherwise rank 20-session median dollar volume.",
        "A regime switch can trigger trades and favor defensive stocks during rebounds.",
    ),
    (
        "failed_gap_exhaustion",
        "Failed Gap Exhaustion",
        "Favor stocks that tend to close high in their daily range after a negative overnight gap.",
        "Average the closing location weighted by the absolute negative overnight log gap over 63 sessions. Retain paired nonnegative gaps as zero. Exclude split and distribution dates.",
        "Daily bars can miss opening-auction conditions, and a weak market can extend overnight losses.",
    ),
    (
        "narrow_leadership_catchup",
        "Narrow Leadership Catch-up",
        "Favor stocks that lag their sector’s three most liquid other issuers after adjusting for SPY exposure.",
        "Use the current sector cohort. Fit each issuer’s SPY beta over 126 sessions and compare its 21-session average residual return with the three other issuers with the highest 20-session median dollar volume.",
        "High turnover makes results sensitive to execution costs. Large relative declines occurred over the continuous development replay.",
    ),
    (
        "illiquidity_quiet_tape",
        "Illiquidity During Quiet Tape",
        "Favor stocks that move less relative to SPY per dollar traded on quiet market days.",
        "From the trailing 126 sessions, select the 42 smallest absolute SPY log total returns. Rank the negative median absolute stock-versus-SPY log return per million dollars traded on those dates.",
        "The historical net lead fell just short of the development return hurdle. A quiet-market signal can behave differently when volatility rises.",
    ),
    (
        "open_close_range_efficiency",
        "Open-Close Range Efficiency",
        "Favor stocks with repeated positive open-to-close moves, emphasizing larger daily ranges.",
        "Average the signed open-to-close move divided by the daily range over 63 sessions. Weight each observation by its normalized range relative to the window median, capped between 0.5 and 2.",
        "The historical lead disappeared when Nvidia and Apple were excluded.",
    ),
)
PRICE_VOLUME_STRATEGY_IDS = frozenset(recipe[0] for recipe in PRICE_VOLUME_RECIPES)
PRICE_VOLUME_REPLAY_INPUTS = {
    "cost_profile": "higher",
    "coverage_mode": "strict",
    "dividend_model": "ex_date",
}


DOWNSIDE_BETA_FILTERED = "downside_beta_filtered_index"
LOW_ACCRUAL = "low_accrual_sector_sampler"
VOLATILITY_FILTERED = "volatility_filtered_index"
ACCRUAL_FILTERED = "low_accrual_enhanced_index"
EXPECTED_SHORTFALL = "expected_shortfall_filtered_index"
DOWNSIDE_SEMICOV = "downside_semicov_index"
PATIENT_HOLDERS = "patient_holders_index"
VOLUME_SPIKE = "volume_spike_index"
TRADING_DEPTH = "trading_depth_index"
QUARTERLY_SPIKE = "volume_spike_index_quarterly"
QUARTERLY_DEPTH = "trading_depth_index_quarterly"
EXTRATREES_VOLUME_SPIKE = "extra_trees_volume_spike_index"
SHARE_DISCIPLINE = "share_discipline_index"
PINBALL_GBDT_TAIL = "pinball_gbdt_tail_index"
QUARTERLY_VOLUME_IDS = frozenset({QUARTERLY_SPIKE, QUARTERLY_DEPTH})
VOLUME_FORECAST_IDS = frozenset({VOLUME_SPIKE, TRADING_DEPTH, *QUARTERLY_VOLUME_IDS})
ML_ENHANCED_IDS = frozenset({EXTRATREES_VOLUME_SPIKE, PINBALL_GBDT_TAIL})
ENHANCED_INDEX_IDS = frozenset(
    {
        VOLATILITY_FILTERED,
        ACCRUAL_FILTERED,
        EXPECTED_SHORTFALL,
        DOWNSIDE_SEMICOV,
        PATIENT_HOLDERS,
        *VOLUME_FORECAST_IDS,
        *ML_ENHANCED_IDS,
    }
)

OLS_TRACKER = "backward_elimination_ols"
COMBINED_YIELD = "drawdown_buffer_coverage_capped_yield"
FASTER_ROTATION = "buffered_yield_faster_rotation"
ANCHOR_RECIPES = (
    (
        "drawdown_state_buffer",
        "Drawdown-State Buffer Widening",
        "Keep more incumbent stocks during deep SPY drawdowns to reduce turnover.",
        "Select 8 anchors and 12 satellites. Retain anchors in the top 14 and satellites in the top 36 of their pool. Widen to 20 and 54 while SPY is more than 10% below its 252-session closing high.",
        "Wider buffers can retain deteriorating holdings.",
    ),
    (
        "anchor_satellite_buffer",
        "Anchor 10 + Satellite 10 with Buffer",
        "Pair ten large liquid stocks with ten high shareholder-yield stocks and buffer both rankings.",
        "Keep incumbent anchors in the top 16 and satellites in the top 40 of their pool. Fill each sleeve to 10 from the current ranking.",
        "Persistent holdings may react slowly to changes in company fundamentals.",
    ),
    (
        "coverage_capped_shareholder_yield",
        "Coverage-Capped Shareholder Yield Satellite",
        "Reduce the score of companies whose dividends exceed diluted earnings.",
        "Reselect 8 anchors and 12 satellites each week. Cap only the dividend component at nonnegative diluted earnings yield.",
        "Reported earnings may be stale. Weekly selection can increase turnover.",
    ),
    (
        COMBINED_YIELD,
        "Buffered Shareholder Yield",
        "Reduce the score of stocks with uncovered dividends and keep more incumbents during deep SPY drawdowns.",
        "Select 8 anchors and 12 satellites. Cap only the dividend component at nonnegative diluted earnings yield for both selection and retention. Keep anchors through size rank 14 and satellites through adjusted yield rank 36 in their pool. Widen to 20 and 54 when SPY closes more than 10% below its 252-session high.",
        "Earnings can be stale. A stock can stay in the portfolio after its dividend exceeds reported earnings.",
    ),
    (
        FASTER_ROTATION,
        "Buffered Shareholder Yield - Faster Rotation",
        "Keep the original anchors and replace lower-ranked satellites sooner to reduce dependence on starting holdings.",
        "Select 8 anchors and 12 satellites. Cap only the dividend component at nonnegative diluted earnings yield for both selection and retention. Keep anchors through size rank 14 and satellites through adjusted yield rank 18 in their pool. Widen to 20 and 23 when SPY closes more than 10% below its 252-session high.",
        "Faster satellite replacement can increase trading costs. In the 2019-2023 development study, relative drawdown reached 9.31%, above the usual 8% limit. This strategy received a one-time exception to that research limit.",
    ),
    (
        OLS_TRACKER,
        "Backward-Elimination OLS Index Tracker",
        "Track SPY with 20 liquid stocks selected by regression each quarter.",
        "On the first weekly decision each quarter, fit SPY total returns to the 150 most liquid members over 504 sessions. Use 252 if fewer than 40 histories are complete. Refit after dropping the smallest volatility-scaled absolute coefficient until 20 remain. Clip, normalize and rebalance the cached weights weekly.",
        "Tracking error can rise between refits. Quarterly changes may require many trades.",
    ),
)
ANCHOR_IDS = frozenset(r[0] for r in ANCHOR_RECIPES)
ANCHOR_FILING_IDS = ANCHOR_IDS - {OLS_TRACKER}
DRAWDOWN_BUFFER_IDS = frozenset(
    {"drawdown_state_buffer", COMBINED_YIELD, FASTER_ROTATION}
)
# Trading eligibility is explicit for each version and environment. Account
# approval and permission to stage a particular batch remain separate.
PAPER_VERSIONS = {
    FASTER_ROTATION: "2.0.0",
    OLS_TRACKER: "1.0.0",
    "sector_balanced_index_sampling": "1.0.0",
    "recent_insider_investment": "1.0.0",
}
LIVE_VERSIONS = {FASTER_ROTATION: "2.0.0"}

REFERENCE_SIGNAL_RECIPES = (
    (
        "undigested_earnings_improvement",
        "r9_06",
        "Undigested Earnings Improvement",
        "Favor improvement in annual earnings with a weak early filing response.",
        "Multiply the within-sector rank of the same-filing change in annual net income divided by beginning assets by one minus the rank of the clipped stock-minus-SPY filing response. Use at most five subsequent sessions.",
        "The historical lead exceeded two percentage points and the relative drawdown exceeded 8%.",
    ),
    (
        "two_year_quality_fragility",
        "r9_25",
        "Two-Year Quality With Fragility Penalty",
        "Favor consistently profitable issuers with lower downside movement per dollar traded.",
        "Multiply the rank of the lower of two original annual net-income-to-beginning-assets ratios by the rank of negative 63-session downside fragility.",
        "Both years require original filings by the same issuer. Historical relative drawdown rose above 8% after removing the top two contributors.",
    ),
    (
        "first_session_after_holiday_quality",
        "r10_71",
        "First Session After Holiday Quality",
        "Combine original annual profitability with relative strength after long exchange closures.",
        "Multiply the annual net-income-to-beginning-assets rank by the rank of average clipped stock-minus-SPY log returns on sessions following a gap of at least four calendar days in the last 126 sessions.",
        "The portfolio trades on its usual weekly schedule. Historical relative drawdown rose above 8% after removing the top two contributors.",
    ),
    (
        "fresh_earnings_uncrowded_response",
        "r11_41",
        "Fresh Earnings and Uncrowded Early Response",
        "Favor improving annual earnings with relatively quiet dollar volume shortly after a filing.",
        "Multiply the rank of comparable annual earnings change by exp(−filing age / 120 days) and the rank of pre-filing log dollar volume minus observed log dollar volume over the first 15 subsequent sessions.",
        "This uses filing dates, which can lag earnings announcements. It missed the historical return and relative-drawdown gates.",
    ),
    (
        "earnings_recovery_uncrowded_flow",
        "r11_39",
        "Earnings Recovery Without Crowded Dollar Flow",
        "Favor moves from nonpositive to positive net income among stocks with less concentrated dollar volume.",
        "Multiply the same-filing earnings recovery flag by the rank of the negative share of dollar volume on the five heaviest of the last 126 trading sessions. Nonrecovering issuers with valid inputs contribute a zero.",
        "Earnings recovery signals are sparse. The historical lead fell short of the return hurdle.",
    ),
    (
        "yield_stability_left_tail_repair",
        "r12_45",
        "Yield Stability After Left-Tail Repair",
        "Favor consistent observed cash distributions and stronger next-session recovery from large relative losses.",
        "Multiply the ranks of cash-payout stability over four 63-session blocks and average next-session clipped relative return after the lowest decile of relative returns in the prior 125 observations.",
        "The historical lead did not survive the top-two exclusion. The parameter sensitivity check also missed its threshold.",
    ),
)
REFERENCE_SIGNAL_IDS = frozenset(item[0] for item in REFERENCE_SIGNAL_RECIPES)
REFERENCE_SIGNAL_KEYS = {item[0]: item[1] for item in REFERENCE_SIGNAL_RECIPES}
REFERENCE_FILING_SIGNAL_IDS = REFERENCE_SIGNAL_IDS - {
    "yield_stability_left_tail_repair"
}


STRATEGIES = [
    *[
        {
            **baseline,
            "version": "1.0.0",
            "category": "Technical baseline",
            "implemented": True,
            "research_only": True,
            "frequency": "daily",
            "price_warmup_sessions": TECHNICAL_BASELINE_WARMUPS[baseline["id"]],
            "calendar_year_comparison": True,
            "inputs": f"Split-adjusted daily closing prices and at least {TECHNICAL_BASELINE_WARMUPS[baseline['id']]} consecutive sessions per stock. SPY prices enable the standard benchmark comparison.",
            "definition": baseline["definition"]
            + " Check signals at each session close and fill at the next session’s open when the target allocation changes. Eligible long signals share equal weights subject to Research limits. Ties use ticker order and unused capital stays in cash.",
        }
        for baseline in (
            {
                "id": "sma_crossover",
                "name": "SMA Crossover (50/200)",
                "description": "Follow the golden cross and death cross using the 50-day and 200-day simple moving averages.",
                "definition": "Hold long when the 50-day simple moving average moves above the 200-day average. Exit when it moves below.",
                "risk": "Slow averages can react late to reversals and produce repeated losses in sideways markets.",
            },
            {
                "id": "rsi_reversal",
                "name": "RSI Reversal (14, 30/70)",
                "description": "Buy on a recovery from oversold RSI and exit on a retreat from overbought RSI.",
                "definition": "Use Wilder’s 14-day Relative Strength Index. Enter when RSI crosses back above 30 and exit when it crosses back below 70.",
                "risk": "Oversold stocks can continue to fall, and an exit may take time if RSI never reaches 70.",
            },
            {
                "id": "macd_crossover",
                "name": "MACD Crossover (12/26/9)",
                "description": "Follow crosses between the MACD line and its signal line.",
                "definition": "Subtract the 26-day exponential moving average from the 12-day average. Enter when MACD moves above its 9-day exponential signal line and exit when it moves below.",
                "risk": "Frequent reversals can increase turnover and trading costs.",
            },
        )
    ],
    {
        "id": "momentum",
        "version": "1.2.0",
        "name": "12–1 Momentum",
        "category": "Technical",
        "description": "Rank persistent price winners over 12 months, excluding the latest month.",
        "risk": "Sharp reversals can unwind recent winners quickly.",
        "inputs": "253 complete trading sessions, split and dividend events.",
        "implemented": True,
        "research_only": True,
    },
    {
        "id": "low_volatility",
        "version": "1.0.0",
        "name": "Defensive Low Volatility",
        "category": "Technical",
        "description": "Favor stocks with steadier daily total returns over the past year.",
        "risk": "Can lag strongly rising markets and still lose money.",
        "inputs": "253 complete trading sessions, split and dividend events.",
        "implemented": True,
    },
    {
        "id": "quality",
        "version": "1.0.0",
        "name": "Profitability / Quality",
        "category": "Fundamental",
        "description": "Favor businesses that turn their resources into profits.",
        "risk": "Strong businesses can be expensive; accounting differs by industry.",
        "inputs": "SEC annual gross profit / year-end assets, positive only; 20 complete price sessions. US-GAAP 10-K filings, available conservatively after filing.",
        "definition": "Rank positive annual gross profit divided by fiscal year-end assets, highest first. Revenue minus cost of revenue is used only when matched to the same filing and annual period. This is a profitability signal, not the full academic Quality Minus Junk portfolio.",
        "implemented": True,
    },
    {
        "id": "quality_value",
        "version": "1.0.0",
        "name": "Quality Value",
        "category": "Fundamental",
        "description": "Combine inexpensive valuation with business profitability.",
        "risk": "Cheap companies can stay cheap or deteriorate further.",
        "inputs": "SEC annual gross profit / assets and split-aware diluted EPS / decision close; 20 complete price sessions. Both factors must be positive.",
        "definition": "Equal blend of cross-sectional profitability and earnings-yield percentile ranks among stocks that qualify for both. Earnings yield is reported annual diluted EPS, adjusted for subsequent known splits, divided by the decision-session raw close. Missing factors never fall back to a single-factor strategy.",
        "implemented": True,
    },
    {
        "id": "value_momentum",
        "version": "1.2.0",
        "name": "Value + Momentum",
        "category": "Technical + fundamental",
        "description": "Combine what a business costs with how its stock is behaving.",
        "risk": "Value underperformance and momentum reversals can coincide.",
        "inputs": "SEC annual diluted EPS / decision close and 12–1 total-return momentum; 253 complete price sessions. Both factors must be positive.",
        "definition": "Equal blend of cross-sectional earnings-yield and 12–1 momentum percentile ranks among stocks that qualify for both. Uses annual reported diluted EPS with explicit split adjustments, not current vendor ratios. Missing or nonpositive components exclude a stock; no single-factor fallback.",
        "implemented": True,
        "research_only": True,
    },
    {
        "id": "liquidity_weighted_momentum",
        "version": "1.0.0",
        "name": "Liquidity-Weighted Momentum",
        "category": "Technical",
        "description": "Favor liquid stocks with strong six- and twelve-month trends relative to their daily volatility.",
        "risk": "Momentum can reverse quickly. The liquidity screen can concentrate exposure in heavily traded stocks.",
        "inputs": "253 complete daily closes, split and cash distribution events, and recent daily share volume.",
        "definition": "Screen for the 100 stocks with highest median dollar volume over the latest 20 sessions, using at least 10 positive-volume sessions. Rank by the average of six- and twelve-month total returns divided by their respective annualized daily volatilities. Both windows end 21 sessions before the decision. Select the top 25 positive scores and size each position in proportion to the square root of median dollar volume, subject to the usual stock, sector and cash limits.",
        "implemented": True,
        "weight_by_liquidity": True,
    },
    {
        "id": "profitable_liquidity_leaders",
        "version": "1.0.0",
        "name": "Profitable Liquidity Leaders",
        "category": "Technical + fundamental",
        "description": "Own actively traded stocks that have positive annual net income and are in an uptrend.",
        "risk": "An established uptrend can reverse between month-end rebalances. Reported net income can include one-time gains.",
        "inputs": "Comparable annual SEC net income, 253 complete daily bars, volume and corporate actions.",
        "definition": "At month end, require positive net income in the latest comparable annual report and a total-return level above its 200-session average. Rank eligible stocks by median dollar volume over 20 sessions. Use the most liquid eligible share class per issuer. Weight up to 25 names by the square root of median dollar volume, subject to the stock, sector and cash limits.",
        "implemented": True,
        "weight_by_liquidity": True,
        "requires_annual_income": True,
        "frequency": "monthly",
    },
    {
        "id": "session_strength_liquidity",
        "version": "1.0.0",
        "name": "Session Strength and Liquidity",
        "category": "Technical + fundamental",
        "description": "Combine filed earnings, liquidity, regular-session strength and overnight follow-through.",
        "risk": "The rule was selected on the historical study period. Forward performance is untested.",
        "inputs": "Comparable annual SEC net income, 253 complete daily bars for stocks and SPY, volume and corporate actions.",
        "definition": "Start with the 100 most liquid stocks and require positive filed annual net income. Score median dollar volume (55%), 84-session regular-session strength versus SPY (35%), and 63-session overnight follow-through (10%). Follow-through counts days when both relative returns were positive. Select one listing per issuer and up to five stocks per sector. Rebalance at the next open after month end using square-root dollar-volume weights and the shared portfolio limits.",
        "implemented": True,
        "requires_annual_income": True,
        "weight_by_liquidity": True,
        "frequency": "monthly",
        "calendar_year_comparison": True,
    },
    {
        "id": "earnings_market_regime",
        "version": "1.0.0",
        "name": "Earnings and Market Regime Rotation",
        "category": "Technical + fundamental",
        "description": "Switch stock-selection rules as SPY’s short and medium trends change.",
        "risk": "The rule was selected on the historical study period. Its yearly record is sensitive to the short market lookback. Forward performance is untested.",
        "inputs": "Comparable annual SEC net income and prior-year net income, 253 complete daily bars for stocks and SPY, volume and corporate actions.",
        "definition": "Test whether SPY is above its 100-session average and whether its 21-session return is positive. With neither condition, rank earnings improvement relative to beginning assets among 100 liquid stocks and weight equally. With one condition, blend liquidity and 63-session strength for stocks above their 200-session average. With both, blend liquidity and 252-session strength for profitable stocks. The mixed and strong rules use square-root dollar-volume weights. Rebalance at the next open after month end.",
        "implemented": True,
        "requires_annual_income": True,
        "weight_by_liquidity": True,
        "frequency": "monthly",
        "calendar_year_comparison": True,
    },
    {
        "id": "earnings_reaction_tracker",
        "name": "Weekly Earnings Reaction Tracker",
        "version": "1.0.0",
        "category": "Technical + fundamental",
        "description": "Select profitable companies using earnings growth, the share-price reaction to their filing and tracking risk relative to SPY.",
        "definition": "Each week, screen the 50 listings with the largest positive annualized income from comparable original 10-Q or 10-K filings. Rank earnings growth and the three-session return relative to SPY around filing. Select up to 25 stocks using six months of daily tracking risk and a preference for incumbents. Size positions using one year of tracking risk and the earnings and price signals. Decisions execute at the following open.",
        "inputs": "Captured SEC companyfacts, dated issuer evidence and 253 complete stock and SPY sessions. Filing signals become available after the first exchange close following filing.",
        "risk": "Selected on the historical default period. Small annual leads are sensitive to costs and portfolio construction. A periodic filing can follow the original earnings announcement.",
        "implemented": True,
        "requires_periodic_income": True,
        "frequency": "weekly",
        "calendar_year_comparison": True,
    },
    {
        "id": "earnings_market_capture",
        "name": "Earnings and Market Capture",
        "version": "1.0.0",
        "category": "Technical + fundamental",
        "description": "Each week, favor liquid, profitable stocks that held up on weak SPY days and participated on strong days.",
        "definition": "Screen profitable filers by annualized reported income and recent dollar volume. Combine income size and year-over-year growth with each stock’s relative returns on the weakest and strongest 25% of SPY sessions over the past 126 sessions. Select up to 25 stocks, taking tracking risk and existing positions into account. Weight by dollar volume raised to 0.75, subject to the portfolio limits. Decisions execute at the following open.",
        "inputs": "Comparable original SEC 10-Q or 10-K income, dated issuer evidence, and 253 complete daily bars for stocks and SPY including volume and corporate actions.",
        "risk": "The rule was selected on the default historical window. Narrow calendar-year leads can change with costs, dates and portfolio construction.",
        "implemented": True,
        "requires_periodic_income": True,
        "frequency": "weekly",
        "calendar_year_comparison": True,
    },
    {
        "id": "liquidity_breadth",
        "name": "Liquidity and Breadth",
        "version": "1.0.0",
        "category": "Technical",
        "description": "Favor consistently liquid stocks with steadier intermediate trends. Tilt toward resilient sectors and lower market sensitivity when fewer stocks are in uptrends.",
        "definition": "Each week, consider the 48 stocks with the highest 126-session median dollar volume. Score liquidity, intermediate total return and recent volatility compression. In weak markets, increase the weight of sector participation above 200-session averages. Select up to 25 stocks with a tracking-risk penalty and an incumbency preference. As market breadth falls, give more weight to stocks with lower 126-session beta to SPY. Apply the shared portfolio caps and trade at the next open.",
        "inputs": "253 complete daily stock and SPY bars, share volume, corporate actions, and dated universe and sector classifications. All investment signals come from market data.",
        "risk": "The rule was selected on the default historical window. Its calendar-year results can change with costs, dates and portfolio construction.",
        "implemented": True,
        "frequency": "weekly",
        "calendar_year_comparison": True,
    },
    {
        "id": "earnings_pullback_rotation",
        "name": "Earnings and Pullback Rotation",
        "version": "1.0.0",
        "category": "Technical + fundamental",
        "description": "Each week, rank liquid, profitable stocks by earnings growth and relative strength. Switch to short-term pullbacks when SPY's six-month total return falls below −5%.",
        "definition": "Among the 100 most liquid stocks with positive comparable filed income, select up to 25 using beta-adjusted strength and income growth. When SPY's trailing 126-session total return is below −5%, favor higher beta, larger five-session pullbacks, liquidity and earnings growth. Prefer existing targets, use one listing per issuer, and size by liquidity and, in the relative-strength state, beta. Apply the shared portfolio caps and trade at the next open.",
        "inputs": "Comparable original SEC 10-Q or 10-K income, dated issuer evidence, and 253 complete daily bars for stocks and SPY including volume and corporate actions.",
        "risk": "Selected on the full historical study window. High-beta pullbacks can deepen losses, and forward performance is untested.",
        "implemented": True,
        "requires_periodic_income": True,
        "frequency": "weekly",
        "calendar_year_comparison": True,
    },
    {
        "id": "liquidity_volatility_rotation",
        "name": "Liquidity and Volatility Rotation",
        "version": "1.2.0",
        "category": "Technical + fundamental",
        "description": "Favor profitable stocks with high trading liquidity and steadier trends. Shift toward liquid pullbacks when SPY is more than 6.5% below its 252-session average.",
        "definition": "Rank profitable filers by volatility-adjusted dollar volume and risk-adjusted trend. In a market drawdown, favor higher SPY beta, recent pullbacks and dollar volume. Select one listing per issuer and at most six stocks per sector, with a preference for existing targets. Size by liquidity, volatility and beta in the normal market and by square-root dollar volume in the drawdown. Rebalance at the next open after each exchange week.",
        "inputs": "Comparable original SEC 10-Q or 10-K income, dated issuer evidence, and 253 complete daily stock and SPY bars with share volume and corporate actions.",
        "risk": "Selected on the default historical window. The rebound rule can deepen losses if a decline persists. Forward performance is untested.",
        "implemented": True,
        "requires_periodic_income": True,
        "frequency": "weekly",
        "calendar_year_comparison": True,
    },
    {
        "id": "operating_efficiency_volatility",
        "name": "Operating Efficiency and Volatility Budgeting",
        "version": "1.3.0",
        "category": "Technical + fundamental",
        "description": "Rank asset turnover, cash reserves, and revenue growth across the liquid issuer pool. Combine them with price signals and use each stock's volatility to size its position.",
        "definition": "Take the 70 most liquid eligible profitable issuers with comparable revenue and balance-sheet inputs. Rank asset turnover, cash/assets and revenue growth across that pool (60%) and combine them with volatility compression, Kaufman efficiency and daytime minus overnight returns (40%). Select up to 25 stocks and five per sector using 126-session risk against 0.98 times SPY and a preference for incumbents. Size by liquidity, fundamental rank and 63-session stock volatility, subject to stock, sector and cash limits. Retain small feasible close-weight differences and rebalance at the next open.",
        "inputs": "Comparable original SEC 10-Q or 10-K net income, revenue, balance-sheet assets and cash, dated issuer evidence, and 253 complete daily stock and SPY bars with open/close prices, share volume, and corporate actions.",
        "risk": "Portfolio volatility can exceed SPY's. The strategy depends on comparable filed revenue and carries concentrated large-cap exposure. The 2024–2026 comparison reuses previously evaluated dates.",
        "implemented": True,
        "requires_periodic_income": True,
        "frequency": "weekly",
        "calendar_year_comparison": True,
    },
    {
        "id": "payout_stability",
        "name": "Payout Stability",
        "version": "1.0.0",
        "category": "Fundamental",
        "description": "Favor liquid, profitable companies with consistent cash dividends.",
        "definition": "Each week, consider the 120 most liquid profitable issuers with comparable filed income. Require four cash dividends in the past 252 sessions and a completed five-session observation after a dividend. Rank issuers by consistency across their four most recent split-adjusted payouts, with a preference for existing targets. Select up to 25 stocks and six per sector, weight by trailing dollar volume to the 0.35 power under the portfolio caps, and trade at the next open.",
        "inputs": "Comparable original SEC 10-Q or 10-K income, dated issuer evidence, and 253 complete daily stock and SPY bars with cash dividends, share volume and corporate actions.",
        "risk": "The strategy passed development stress tests on reused 2017–2023 dates. The user's final validation is pending.",
        "implemented": True,
        "requires_periodic_income": True,
        "research_only": True,
        "validation_inputs": {
            "cost_profile": "higher",
            "coverage_mode": "strict",
            "dividend_model": "ex_date",
        },
        "frequency": "weekly",
        "calendar_year_comparison": True,
    },
    {
        "id": "payout_stability_price",
        "name": "Payout Stability and Post-Distribution Price Strength",
        "version": "1.0.0",
        "category": "Technical + fundamental",
        "description": "Favor liquid, profitable companies with consistent cash dividends and stronger share-price performance after a payout.",
        "definition": "Use the Payout Stability screen. Rank consistency across the four most recent split-adjusted cash payouts and the stock's relative total return against SPY in the five sessions after the most recent payout with a complete observation. Weight the two ranks equally and favor existing targets. Select up to 25 stocks and six per sector, use the Payout Stability weighting and caps, and trade at the next open.",
        "inputs": "Comparable original SEC 10-Q or 10-K income, dated issuer evidence, and 253 complete daily stock and SPY bars with cash dividends, share volume and corporate actions.",
        "risk": "Passed the development stresses on reused 2017–2023 dates. The one-time final validation slot belongs to Payout Stability.",
        "implemented": True,
        "requires_periodic_income": True,
        "research_only": True,
        "validation_available": False,
        "frequency": "weekly",
        "calendar_year_comparison": True,
    },
    {
        "id": "liquidity_payout_balance",
        "name": "Liquidity and Payout Balance",
        "version": "1.2.0",
        "category": "Technical + fundamental",
        "description": "Combine liquid price leaders and consistent dividend payers to reduce swings relative to SPY.",
        "definition": "Each week, combine half of the Liquidity and Volatility Rotation targets and half of the Payout Stability targets. Each sleeve tracks its own previous basket. Merge share classes by issuer, preserve the stock, sector and cash limits, and retain existing weights within 15 basis points of target when those limits allow. Trade the combined portfolio at the next open.",
        "risk": "Published development tests used the earlier 75-position policy on reused dates through 2023.",
        "inputs": "Comparable original SEC 10-Q or 10-K income, dated issuer evidence, and 253 complete stock and SPY sessions with prices, volume, dividends and corporate actions.",
        "implemented": True,
        "requires_periodic_income": True,
        "research_only": True,
        "validation_inputs": {
            "cost_profile": "higher",
            "coverage_mode": "strict",
            "dividend_model": "ex_date",
        },
        "frequency": "weekly",
        "calendar_year_comparison": True,
    },
    {
        "id": "cash_backed_sector_leaders",
        "name": "Cash-Backed Sector Leaders",
        "version": "1.2.0",
        "category": "Technical + fundamental",
        "description": "Favor cash-rich, profitable companies with slower asset growth in sectors with stronger recent returns.",
        "definition": "Each week, screen the 100 most liquid profitable issuers. Rank cash as a share of assets, capital discipline and sector strength equally. Capital discipline combines return on assets and slower annual asset growth. Sector strength uses the median 63-session relative total return versus SPY. Favor current selections and trade at the next open. Keep continuing weights within 15 basis points of target when limits allow.",
        "inputs": "Comparable original SEC 10-Q or 10-K income and balance sheets with cash, assets and comparable prior-year assets. Dated issuer and sector evidence and 253 complete stock and SPY sessions with prices, volume, dividends and corporate actions.",
        "risk": "Published Higher-cost development checks used the earlier 25-position policy on reused dates through 2023.",
        "implemented": True,
        "requires_periodic_income": True,
        "research_only": True,
        "validation_inputs": {
            "cost_profile": "higher",
            "coverage_mode": "strict",
            "dividend_model": "ex_date",
        },
        "frequency": "weekly",
        "calendar_year_comparison": True,
    },
    {
        "id": "balance_sheet_and_stable_liquidity",
        "name": "Balance Sheet and Stable Liquidity",
        "version": "1.2.0",
        "category": "Technical + fundamental",
        "description": "Combine cash-rich companies, disciplined companies in strong sectors, and stocks with steady trading liquidity.",
        "definition": "Each week, allocate one third each to cash reserves, sector capital discipline and stable trading liquidity. Use up to 25 profitable issuers per sleeve. Combine the sleeve targets into one portfolio, merge share classes by issuer and keep continuing weights within 15 basis points of target when limits allow. Trade at the next open.",
        "inputs": "Comparable original SEC 10-Q or 10-K income and balance sheets with cash, total assets and comparable prior assets. Dated issuer and sector evidence and 253 complete stock and SPY sessions with prices, volume, dividends and corporate actions.",
        "risk": "Published qualification used the earlier 75-position policy. Its lead narrowed to 0.14 annualized percentage points after excluding the two largest contributors.",
        "implemented": True,
        "requires_periodic_income": True,
        "research_only": True,
        "validation_inputs": {
            "cost_profile": "higher",
            "coverage_mode": "strict",
            "dividend_model": "ex_date",
        },
        "frequency": "weekly",
        "calendar_year_comparison": True,
    },
    {
        "id": "diversified_earnings_size",
        "name": "Earnings-Weighted Diversification",
        "version": "1.4.0",
        "category": "Technical + fundamental",
        "description": "Combine earnings-weighted stocks with trading liquidity and dividend stability.",
        "definition": "Each week, allocate 35% to a basket weighted by the square root of annualized filed net income. Allocate 32.5% each to the existing liquidity rotation and payout stability rules. The earnings sleeve ranks the 100 most liquid profitable issuers by earnings size and proposes up to 30 stocks. The combined portfolio merges share classes by issuer. Keep continuing weights within 15 basis points of target when limits allow and trade at the next open.",
        "inputs": "Comparable original net income from SEC 10-Q or 10-K filings, dated issuer and sector evidence, and 253 timely sessions of stock and SPY prices, volume and corporate actions.",
        "risk": "Dropping lower-weight stocks can leave more cash. Published qualification applies to the earlier 80-position configuration. This version's performance is pending the user's backtest.",
        "implemented": True,
        "requires_periodic_income": True,
        "validation_inputs": {
            "cost_profile": "higher",
            "coverage_mode": "strict",
            "dividend_model": "ex_date",
        },
        "frequency": "weekly",
        "calendar_year_comparison": True,
    },
    {
        "id": "sector_peer_catchup",
        "version": "1.0.0",
        "name": "Sector Peer Catch-up",
        "category": "Technical",
        "description": "Buy stocks that have lagged a broad positive move among peers in their sector. Review weekly and refresh the basket every four weeks.",
        "definition": "Compare each stock's 21-session total return with SPY and with the median of its eligible sector peers, excluding the stock itself. When peers beat SPY and the stock trails its peers, multiply the peers' excess log return by the lag, capped at that excess. Give each available sector one slot and distribute the rest by trailing dollar liquidity up to five slots per sector. Rank within each sector, select up to 20 issuers and keep eligible picks between four-week refreshes. Rebalance targets at the next open.",
        "inputs": "Dated S&P 500 membership, archived sector and issuer labels, 63 sessions of dollar liquidity, and split- and distribution-aware stock and SPY returns. For periods after 2023, add dated sectors to the Research snapshot in Data.",
        "risk": "The 2019–2023 Higher-cost development result led SPY by 4.81 annualized percentage points and reached 9.39% relative drawdown. Released for research under a one-time exception to the 8% development cap.",
        "implemented": True,
        "research_only": True,
        "requires_dated_sectors": True,
        "frequency": "weekly",
        "calendar_year_comparison": True,
        "validation_inputs": {
            "cost_profile": "higher",
            "coverage_mode": "strict",
            "dividend_model": "ex_date",
        },
    },
    {
        "id": "recent_insider_investment",
        "version": "1.0.0",
        "name": "Recent Insider Investment",
        "category": "Fundamental",
        "description": "Favor stocks with recent direct purchases reported by officers or directors. Hold a diversified sample of up to 20 S&P 500 stocks.",
        "definition": "Add each reporting owner's direct purchases from the last 45 calendar days. Count owners with at least $25,000 and divide qualifying purchases by estimated issuer market value. Within each sector's 15 largest eligible companies, combine the purchase rank (60%) and size rank (40%), retaining the largest benchmark anchors. Review weekly and rebalance on the first review of each month or after an eligibility change.",
        "inputs": "Dated S&P 500 membership and sectors, SEC annual share counts and Form 4 disclosures, and 252 prior price sessions. For 2024 onward, select Add insider research inputs in Data.",
        "risk": "Released for Research by one-time exception. The frozen 2019–2023 Higher-cost run led SPY by 3.77 annualized points with 7.80% relative drawdown. Excluding Apple and Nvidia reduced the lead to −1.10 points.",
        "implemented": True,
        "requires_dated_sectors": True,
        "requires_insider_research": True,
        "frequency": "weekly",
        "calendar_year_comparison": True,
        "validation_inputs": {
            "cost_profile": "higher",
            "coverage_mode": "strict",
            "dividend_model": "ex_date",
        },
    },
    {
        "id": "sector_balanced_index_sampling",
        "version": "1.0.0",
        "name": "Sector-Balanced Index Sampling",
        "category": "Technical + fundamental",
        "description": "Build a compact S&P 500 portfolio with sector weights based on issuer size. Choose stocks whose combined returns have tracked SPY.",
        "definition": "Measure sector size using dated S&P 500 membership, closing prices and original annual SEC share counts. Shortlist the 18 largest liquid issuers per sector with 252 daily returns and at least $20 million in median daily dollar volume over 63 sessions. Allocate 20 positions across sectors, with equal weights within each sector, a 6% stock cap, a 25% sector cap and at least 3% cash. Use same-sector swaps to improve how the portfolio tracks SPY over the last 252 sessions, with a preference for existing holdings. Review weekly and rebalance at the next open after the first review of each month or an eligibility change.",
        "inputs": "Historical S&P 500 membership, dated sectors, original SEC annual shares and assets, and split- and distribution-aware stock and SPY returns. For 2024 onward, use a Research snapshot with SEC financials and dated sectors.",
        "risk": "Released for Research under a one-time exception to the 8% drawdown cap. The frozen 2019–2023 Higher-cost run led SPY by 3.93 annualized points with 8.0735% relative drawdown. A compact portfolio can still diverge materially from SPY.",
        "implemented": True,
        "requires_dated_sectors": True,
        "requires_filed_shares": True,
        "frequency": "weekly",
        "calendar_year_comparison": True,
        "validation_inputs": {
            "cost_profile": "higher",
            "coverage_mode": "strict",
            "dividend_model": "ex_date",
        },
    },
    *[
        {
            "id": identifier,
            "version": "2.0.0" if identifier in QUARTERLY_VOLUME_IDS else "1.0.0",
            "name": name,
            "category": category,
            "description": description,
            "definition": (
                definition
                + " Keep one liquid listing per issuer. A tracking optimizer selects up to 20 stocks "
                "from the remaining pool and penalizes turnover. Target at most 6% per stock, "
                "25% per sector and at least 3% cash. Review weekly and trade at the next open "
                "after the first weekly close each month or a change in eligibility."
            ),
            "inputs": (
                "Historical S&P 500 membership, dated sectors and 253 stock and SPY sessions. "
                "Require at least $20M median trading volume in dollars over 63 sessions and "
                "complete inputs for 95% of members. " + inputs
            ),
            "risk": risk,
            "implemented": True,
            "requires_dated_sectors": True,
            "requires_accruals": identifier == ACCRUAL_FILTERED,
            "requires_patient_holders": identifier == PATIENT_HOLDERS,
            "requires_macro_factors": identifier in ML_ENHANCED_IDS,
            "frequency": "weekly",
            "calendar_year_comparison": True,
            "fixed_construction": True,
            "backtest_inputs": PRICE_VOLUME_REPLAY_INPUTS,
            "validation_inputs": PRICE_VOLUME_REPLAY_INPUTS,
            "robustness_available": False,
        }
        for identifier, name, category, description, definition, inputs, risk in (
            (
                VOLATILITY_FILTERED,
                "Volatility-Filtered Enhanced Index",
                "Technical",
                "Track SPY after excluding the most volatile 30% of stocks in each sector.",
                "Rank issuers by the standard deviation of 252 daily total returns. Exclude the highest 30% within each sector.",
                "No SEC statements required.",
                "The screen can miss sharp rebounds. In the 2019-2023 study the continuous lead was 2.15 points a year, close to the 2-point threshold.",
            ),
            (
                ACCRUAL_FILTERED,
                "Low-Accrual Enhanced Index",
                "Technical + fundamental",
                "Track SPY after excluding the 30% of issuers in each sector with the weakest cash flow relative to earnings.",
                "Subtract consolidated net income from operating cash flow and divide by average assets from the same annual filing. Exclude the lowest 30% within each sector.",
                "Original annual 10-K reports. From 2024 select a snapshot with SEC financial data.",
                "Working capital changes can distort cash flow. Excluding the two biggest contributors in the 2019-2023 study raised relative drawdown to 12.62%.",
            ),
            (
                EXPECTED_SHORTFALL,
                "Expected Shortfall Filtered Enhanced Index",
                "Technical",
                "Track SPY after excluding the 30% of issuers in each sector with the largest average losses on their worst days.",
                "Average each stock's 13 worst daily total returns over 252 sessions. In sectors with at least four issuers, exclude the lowest 30%, rounded down.",
                "No SEC statements required.",
                "Severe losses can reverse quickly. Removing Apple and Microsoft reduced the 2019-2023 chained lead over SPY to 0.41 percentage points a year.",
            ),
            (
                DOWNSIDE_SEMICOV,
                "Downside Semi-Covariance Enhanced Index",
                "Technical",
                "Track SPY with up to 20 stocks by fitting the covariance tracker solely on negative-SPY trading days.",
                "Over 504 daily total-return sessions (requiring at least 20 negative-SPY days), filter to sessions where SPY fell and solve the zero-alpha Ledoit-Wolf (2004) enhanced-index QP across all liquid CIK-deduplicated S&P 500 issuers with no sector exclusion screen.",
                "No SEC statements required. Requires 504 prior trading sessions.",
                "Can lag strong low-volatility rebounds (2019 trailed SPY by 4.20 points). Extending the lookback 15% longer (580 sessions) lowered the 2019-2023 chained lead to 1.48 points with 9.80% relative drawdown.",
            ),
            (
                PATIENT_HOLDERS,
                "Patient Institutional Holders Enhanced Index",
                "Technical + fundamental",
                "Track SPY after excluding the 30% of issuers in each sector with the highest institutional shareholder turnover.",
                "Using SEC Form 13F filings available 48 days after quarter end, compute Gaspar-Massa-Matos (2005) trailing portfolio churn rates (up to four quarters) for active managers holding 20-500 securities. Average churn weighted by shares held, exclude the highest-churn 30% in each sector with at least four issuers, then run the 252-session Ledoit-Wolf tracker.",
                "SEC Form 13F institutional holdings and CUSIP bridge (bundled through 2023; Add patient-holder inputs or Update dataset in Data for 2024 onward).",
                "48-day reporting lag can trail fast exits. Higher turnover (~192%/yr) raised 5-year Higher-cost drag and same-session proceeds reliance (43/60 rebalances). Removing Apple and Microsoft reduced the 2019-2023 chained lead to 0.64 points.",
            ),
            (
                VOLUME_SPIKE,
                "Volume Spike Enhanced Index",
                "Technical",
                "Track SPY while avoiding stocks likely to see outsized spikes in dollar trading volume.",
                "AC5 uses quadratic ridge regression to rank next month’s peak daily dollar volume relative to its median. Exclude the 30% with the largest predicted spikes in each sector.",
                "Require positive dollar volume throughout the last 252 sessions. Dated models start January 2, 2019. The last fit uses data through March 2022.",
                "The spike forecast was weak. The 2019-2023 continuous relative drawdown was 5.01%, while the portfolio itself lost 32.25% from its peak.",
            ),
            (
                TRADING_DEPTH,
                "Trading Depth Enhanced Index",
                "Technical",
                "Track SPY while favoring stocks expected to sustain high daily dollar trading volume.",
                "AC1 uses quadratic ridge regression to rank next month’s median daily dollar volume. Exclude the lowest 30% in each sector.",
                "Require positive dollar volume throughout the last 252 sessions. Dated models start January 2, 2019. The last fit uses data through March 2022.",
                "Volume measures trading activity, not available order book depth. Recent median dollar volume predicted this outcome as well as the model in the study.",
            ),
            (
                QUARTERLY_SPIKE,
                "Volume Spike Enhanced Index - Quarterly refit",
                "Technical",
                "Experimental AC5 with quarterly retraining. Failed the continuous research checks.",
                "Refit quadratic ridge each quarter using completed monthly outcomes through the prior quarter. Exclude the 30% in each sector with the largest predicted spikes in dollar volume relative to the monthly median.",
                "Start on or after January 2, 2019. Training needs dated membership from March 2017 and 253 price sessions by March 31, 2017. Require 252 sessions of positive dollar volume.",
                "In 2019-2023 the continuous lead was 0.85 points with 8.81% relative drawdown. It trailed the unscreened tracker and original AC5.",
            ),
            (
                QUARTERLY_DEPTH,
                "Trading Depth Enhanced Index - Quarterly refit",
                "Technical",
                "Experimental AC1 with quarterly retraining. Failed the continuous research checks.",
                "Refit quadratic ridge each quarter using completed monthly outcomes through the prior quarter. Exclude the 30% in each sector with the lowest predicted median daily dollar volume next month.",
                "Start on or after January 2, 2019. Training needs dated membership from March 2017 and 253 price sessions by March 31, 2017. Require 252 sessions of positive dollar volume.",
                "In 2019-2023 the continuous lead was 1.49 points with 9.53% relative drawdown. It trailed the unscreened tracker and original AC1.",
            ),
            (
                EXTRATREES_VOLUME_SPIKE,
                "Extra-Trees Volume Spike Enhanced Index",
                "Technical + macro",
                "Track SPY using quarterly-retrained Extra-Trees on 44 price, OHLC, liquidity, network, and macro features to avoid sudden volume spikes.",
                "Each quarter (Jan, Apr, Jul, Oct), retrain an 80-tree Extra-Trees ensemble (depth 5, min leaf 80, 7 features per split) on completed monthly cohorts since March 2017 using 39 cross-sectional stock features and 5 causal macro regime features. At each monthly/event rebuild, exclude the 30% in each sector with the largest predicted volume spikes, then run the 252-session Ledoit-Wolf enhanced-index QP.",
                "Start on or after January 2, 2019. Training needs dated membership from March 2017, 253 OHLCV sessions by March 31, 2017, free FRED daily series (VIXCLS, DAAA, DBAA, DFII10, T10Y2Y; 2-session lag), and Ken French daily FF5 (45-day lag). Bundled through 2023; Update dataset fetches 2024 onward.",
                "Research only (reused 2019-2023 development data; not significant after 30-way search adjustment). Overlaps ~63% of target budget with AC5. In 2019-2023, lagged SPY in 2019 (-3.78 pp) and 2022 (-0.94 pp); two- and four-month refit variants softened to +1.96/+1.23 pp.",
            ),
            (
                PINBALL_GBDT_TAIL,
                "Quantile GBDT Tail-Risk Enhanced Index",
                "Technical + macro",
                "Track SPY using quarterly-retrained quantile gradient-boosted trees to avoid stocks with the worst 1-in-10 active downside.",
                "Each quarter (Jan, Apr, Jul, Oct), retrain a 45-tree regularized 2nd-order histogram GBDT (depth 3, lr 0.05, lambda 25) optimizing smooth pinball loss (tau=0.10) on raw next-month active return vs. SPY using 39 cross-sectional stock features and 5 causal macro regime features. Exclude the 30% in each sector with the lowest predicted 10th-percentile active return, then run the 252-session Ledoit-Wolf tracker.",
                "Start on or after January 2, 2019. Training needs dated membership from March 2017, 253 OHLCV sessions by March 31, 2017, free FRED daily series (VIXCLS, DAAA, DBAA, DFII10, T10Y2Y; 2-session lag), and Ken French daily FF5 (45-day lag). Bundled through 2023; Update dataset fetches 2024 onward.",
                "Research only (reused 2019-2023 development data; not significant after 30-way search adjustment). Higher turnover (~126%/yr cont, 53/60 same-session sales) and strong correlation with low volatility (+0.816). Excluding Apple and Microsoft narrowed the 2019-2023 chained lead to +0.27 pp (10.23% relative drawdown).",
            ),
        )
    ],
    {
        "id": SHARE_DISCIPLINE,
        "version": "1.1.0",
        "issuer_cap": True,
        "name": "Share-Count Discipline Enhanced Index",
        "category": "Technical + fundamental",
        "description": "Favor liquid companies with sustained returns on equity and a declining share count.",
        "definition": "Rank the 80 most liquid listings by 55% liquidity and 45% fundamentals, split evenly between mean annual ROE and share-count reduction. Every two weeks retain holdings in the top 48 unless a challenger scores more than 0.08 higher. Resize 20 stocks weekly by liquidity at the next open. Share classes split a combined target of at most 6% per issuer in proportion to their liquidity weights. Limit sectors to 25% and reserve at least 3% cash.",
        "inputs": "Dated S&P 500 members and sectors, 63 sessions of dollar volume and annual SEC 10-Ks filed before each decision. Require 95% complete inputs. Missing fundamentals receive a 0.35 percentile rank. From 2024 choose a snapshot with dated sectors and SEC financial data.",
        "risk": "Research only. Buybacks can inflate ROE, and share counts can change through acquisitions or compensation. The 2019-2023 results use repeatedly examined data and depend on starting holdings.",
        "implemented": True,
        "requires_dated_sectors": True,
        "requires_share_discipline": True,
        "frequency": "weekly",
        "calendar_year_comparison": True,
        "fixed_construction": True,
        "backtest_inputs": PRICE_VOLUME_REPLAY_INPUTS,
        "validation_inputs": PRICE_VOLUME_REPLAY_INPUTS,
        "robustness_available": False,
    },
    {
        "id": LOW_ACCRUAL,
        "version": "1.0.0",
        "name": "Low Accrual Sector Sampler",
        "category": "Technical + fundamental",
        "description": "Track SPY with 20 stocks while favoring companies whose operating cash flow exceeds reported earnings relative to their assets.",
        "definition": "Rank up to 18 large, liquid issuers in each sector by annual operating cash flow minus consolidated net income, divided by average total assets. Favor higher ranks in same-sector swaps that balance 252-session tracking error and turnover. Allocate by sector size, equally within sectors, with 6% per stock, 25% per sector and at least 3% cash. Review weekly and trade at the next open after the first weekly review of each month or a change in eligibility.",
        "inputs": "Historical S&P 500 membership, dated sectors, 253 stock and SPY sessions and original annual SEC filings. From 2024, select a snapshot with dated sectors and SEC financials. At least 95% of members must have complete inputs.",
        "risk": "Research only. The 2019-2023 development run qualified retrospectively under revised stress limits. Delaying trades raised relative drawdown to 8.57%. Working capital swings can distort cash flow.",
        "implemented": True,
        "requires_dated_sectors": True,
        "requires_filed_shares": True,
        "frequency": "weekly",
        "calendar_year_comparison": True,
        "fixed_construction": True,
        "backtest_inputs": PRICE_VOLUME_REPLAY_INPUTS,
        "validation_inputs": PRICE_VOLUME_REPLAY_INPUTS,
        "robustness_available": False,
    },
    {
        "id": DOWNSIDE_BETA_FILTERED,
        "version": "1.0.0",
        "name": "Downside-Beta Filtered Enhanced Index",
        "category": "Technical",
        "description": "Track SPY with up to 20 S&P 500 stocks while excluding the highest downside-beta 30% of issuers inside each sector.",
        "definition": "Each month, compute trailing 252-session downside beta on negative SPY sessions for liquid, unblocked S&P 500 issuers (at least $20M median 63-session dollar volume, one listing per CIK preferring incumbents). Within each GICS sector of four or more issuers, exclude the 30% with the highest downside beta. On the surviving pool, solve a zero-alpha two-stage Ledoit-Wolf (2004) enhanced-index QP minimizing active tracking variance plus a 17 bp one-way L1 turnover penalty (up to 20 stocks, 6% per stock, 25% per sector, at least 3% cash). Review weekly and rebalance on the first completed week of each month or after an eligibility change.",
        "inputs": "Historical S&P 500 membership, dated sectors, and 253 complete daily stock and SPY sessions with volume, splits and cash distributions. No SEC financial statements required.",
        "risk": "Research only (one-time owner exception). On reused 2019-2023 Higher-cost data, chained windows led SPY by +5.77 pp/yr (5.38% relative drawdown), passed doubled costs (+4.90 pp/yr), delay (+4.39 pp/yr), top-two exclusion (+2.71 pp/yr), and 14/14 sensitivities, while continuous 2019-2023 returned +1.94 pp/yr (6.41% relative drawdown) — 0.06 pp short of the +2.00 pp hurdle. The chained-vs-continuous gap reflects holding-path dependence across resets; average turnover is ~202-229%/yr.",
        "implemented": True,
        "research_only": True,
        "requires_dated_sectors": True,
        "frequency": "weekly",
        "calendar_year_comparison": True,
        "fixed_construction": True,
        "backtest_inputs": PRICE_VOLUME_REPLAY_INPUTS,
        "validation_inputs": PRICE_VOLUME_REPLAY_INPUTS,
        "robustness_available": False,
    },
    {
        "id": "fundamental_momentum_quality",
        "version": "1.0.0",
        "name": "Fundamental Momentum & Cash Quality",
        "category": "Quality",
        "description": (
            "Tracks the S&P 500 under a 20-stock enhanced-index portfolio while tilting toward "
            "issuers combining strong trailing-twelve-month operating cash flow on assets, "
            "cash-backed earnings quality (low accruals), and year-over-year acceleration in both "
            "operating cash flow and return on assets. Uses shrunk single-index risk estimation, "
            "sector-neutral z-scores, and a linear turnover penalty."
        ),
        "risk": (
            "Targets up to 20 stocks (<=6% per stock, <=25% per GICS sector, 3% cash reserve) while "
            "minimizing benchmark tracking error against SPY; remains equity-market exposed."
        ),
        "inputs": (
            "Captured SEC companyfacts (Assets, operating cash flow, net income), dated issuer "
            "and sector classifications, and 253 complete stock and SPY trading sessions."
        ),
        "definition": (
            "After the final trading session of each week, eligible S&P 500 members are deduplicated "
            "per SEC CIK (retaining an active incumbent listing, otherwise selecting the highest "
            "21-session median dollar volume), scored within GICS sector on 1%-99% winsorized "
            "z-scores of TTM OCF/Assets, (OCF-NI)/Assets, YoY delta(OCF/Assets), and YoY delta(NI/Assets), "
            "and weighted via an enhanced-index optimizer against SPY with single-index Ledoit-Wolf "
            "covariance shrinkage (0.25) and a 0.10% linear turnover penalty. Executions occur at next session open."
        ),
        "implemented": True,
        "research_only": True,
        "calendar_year_comparison": True,
        "requires_dated_sectors": True,
        "requires_cashflow_facts": True,
        "frequency": "weekly",
        "validation_inputs": {
            "cost_profile": "higher",
            "coverage_mode": "strict",
            "dividend_model": "ex_date",
        },
    },
    *[
        {
            "id": identifier,
            "version": "1.0.0",
            "name": name,
            "category": "Technical",
            "description": description,
            "definition": definition
            + " Rank within sectors and combine with a liquidity and tracking anchor and a preference for prior selections. Target 20 issuers. Decide after the final session of each exchange week and simulate fills at the next open.",
            "risk": risk,
            "inputs": "Historical S&P 500 membership and dated sector and issuer labels, at least 253 daily as-traded stock and SPY bars, volumes, splits and cash distributions.",
            "implemented": True,
            "research_only": True,
            "requires_dated_sectors": True,
            "frequency": "weekly",
            "calendar_year_comparison": True,
            "fixed_construction": True,
            "backtest_inputs": PRICE_VOLUME_REPLAY_INPUTS,
            "validation_inputs": PRICE_VOLUME_REPLAY_INPUTS,
        }
        for identifier, name, description, definition, risk in PRICE_VOLUME_RECIPES
    ],
    *[
        {
            "id": identifier,
            "version": "1.0.0",
            "name": name,
            "category": "Technical + fundamental"
            if identifier in REFERENCE_FILING_SIGNAL_IDS
            else "Technical",
            "description": description,
            "definition": definition
            + " Rerank the composite within sector and blend it with the liquidity and tracking anchor plus the prior-target bonus. Target 20 issuers at weekly decisions and simulate next-open fills.",
            "risk": risk,
            "inputs": "Historical S&P 500 membership, dated sector and issuer labels, and 253 or more as-traded stock and SPY bars with splits, cash distributions and volume."
            + (
                " Prepare original annual SEC filing signals in Data."
                if identifier in REFERENCE_FILING_SIGNAL_IDS
                else ""
            ),
            "implemented": True,
            "research_only": True,
            "requires_dated_sectors": True,
            "requires_filing_signals": identifier in REFERENCE_FILING_SIGNAL_IDS,
            "frequency": "weekly",
            "calendar_year_comparison": True,
            "fixed_construction": True,
            "backtest_inputs": PRICE_VOLUME_REPLAY_INPUTS,
            "validation_inputs": PRICE_VOLUME_REPLAY_INPUTS,
        }
        for identifier, _, name, description, definition, risk in REFERENCE_SIGNAL_RECIPES
    ],
]

STRATEGIES.extend(
    {
        "id": identifier,
        "name": name,
        "version": "2.0.0" if identifier in ANCHOR_FILING_IDS else "1.0.0",
        "category": "Technical"
        if identifier == OLS_TRACKER
        else "Technical + fundamental",
        "description": description,
        "definition": definition
        + (
            " Keep one class per issuer. Rank size by the mean percentile of estimated market cap and 63-session median dollar volume. Rank satellites through size rank 150 by ordinary dividend yield plus net common share reduction. Issuance lowers the score."
            if identifier in ANCHOR_FILING_IDS
            else ""
        )
        + " Decide after the last session of each week and trade at the next open.",
        "risk": risk
        + (
            " Annual share changes include issuance and corporate events. Target at most 6% per issuer."
            if identifier in ANCHOR_FILING_IDS
            else " The 6% stock limit applies separately to each share class, so combined issuer exposure can exceed 6%."
        ),
        "inputs": "Historical S&P 500 membership, dated sectors, SPY and at least 253 sessions of prices, volume and corporate actions."
        + (
            " Requires original SEC annual earnings, diluted EPS and comparable share counts."
            if identifier in ANCHOR_FILING_IDS
            else ""
        ),
        "implemented": True,
        "requires_dated_sectors": True,
        "requires_filing_signals": identifier in ANCHOR_FILING_IDS,
        "frequency": "weekly",
        "fixed_construction": True,
        "calendar_year_comparison": True,
        "backtest_inputs": PRICE_VOLUME_REPLAY_INPUTS,
        "validation_inputs": PRICE_VOLUME_REPLAY_INPUTS,
    }
    for identifier, name, description, definition, risk in ANCHOR_RECIPES
)

STRATEGIES.extend(
    {
        **recipe,
        "id": f"{recipe['id']}_weekly",
        "name": f"{recipe['name']} · Weekly",
        "version": "1.0.0",
        "variant_of": recipe["id"],
        "frequency": "weekly",
        "risk": recipe["risk"].replace("month-end rebalances", "weekly rebalances"),
        "definition": recipe["definition"]
        .replace("At month end", "After the final trading session of the week")
        .replace("after month end", "after the final trading session of the week"),
    }
    for recipe in tuple(STRATEGIES)
    if recipe["id"]
    in {
        "profitable_liquidity_leaders",
        "session_strength_liquidity",
        "earnings_market_regime",
    }
)


HIDDEN_STRATEGIES = frozenset(
    {
        DOWNSIDE_BETA_FILTERED,
        LOW_ACCRUAL,
        "drawdown_state_buffer",
        "open_close_range_efficiency",
        "quality",
        "quality_value",
        "low_volatility",
        "liquidity_weighted_momentum",
        "profitable_liquidity_leaders_weekly",
        "session_strength_liquidity_weekly",
        "earnings_market_regime_weekly",
        "earnings_market_capture",
        "earnings_market_regime",
        "earnings_pullback_rotation",
        "earnings_reaction_tracker",
        "liquidity_breadth",
        "operating_efficiency_volatility",
        "payout_stability",
        "payout_stability_price",
        "profitable_liquidity_leaders",
        "session_strength_liquidity",
        "balance_sheet_and_stable_liquidity",
        "cash_backed_sector_leaders",
        "liquidity_payout_balance",
        "liquidity_volatility_rotation",
        "diversified_earnings_size",
        "sector_peer_catchup",
        "fundamental_momentum_quality",
        "sma_crossover",
        "rsi_reversal",
        "macd_crossover",
        "momentum",
        "value_momentum",
        "stress_specific_liquidity",
        "failed_gap_exhaustion",
        "narrow_leadership_catchup",
        "illiquidity_quiet_tape",
        "undigested_earnings_improvement",
        "two_year_quality_fragility",
        "first_session_after_holiday_quality",
        "fresh_earnings_uncrowded_response",
        "earnings_recovery_uncrowded_flow",
        "yield_stability_left_tail_repair",
    }
)
ARCHIVED_STRATEGIES = HIDDEN_STRATEGIES

for _recipe in STRATEGIES:
    _id = _recipe["id"]
    if _id not in ARCHIVED_STRATEGIES:
        _paper = PAPER_VERSIONS.get(_id) == _recipe["version"]
        _live = LIVE_VERSIONS.get(_id) == _recipe["version"]
        _recipe.update(
            research_only=not (_paper or _live),
            paper_enabled=_paper,
            live_enabled=_live,
            paper_sp500_only=_paper or _live,
        )


# Append new strategies in first-release order, even when their recipes are
# grouped by family elsewhere. Version changes keep the original position.
STRATEGY_RELEASE_ORDER = (
    "recent_insider_investment",
    "sector_balanced_index_sampling",
    "anchor_satellite_buffer",
    "coverage_capped_shareholder_yield",
    OLS_TRACKER,
    COMBINED_YIELD,
    FASTER_ROTATION,
    VOLATILITY_FILTERED,
    ACCRUAL_FILTERED,
    EXPECTED_SHORTFALL,
    DOWNSIDE_SEMICOV,
    PATIENT_HOLDERS,
    VOLUME_SPIKE,
    TRADING_DEPTH,
    QUARTERLY_SPIKE,
    QUARTERLY_DEPTH,
    EXTRATREES_VOLUME_SPIKE,
    PINBALL_GBDT_TAIL,
    SHARE_DISCIPLINE,
)


def available_strategies(archived: frozenset[str]) -> list[dict]:
    positions = {key: i for i, key in enumerate(STRATEGY_RELEASE_ORDER)}
    return sorted(
        (s for s in STRATEGIES if s["id"] not in archived),
        key=lambda s: positions.get(s["id"], len(positions)),
    )


def strategy(identifier: str) -> dict:
    match = next((item for item in STRATEGIES if item["id"] == identifier), None)
    if match is None:
        raise ResearchError("Choose a strategy from the research library.")
    if not match["implemented"]:
        raise ResearchError(
            "This strategy requires the point-in-time fundamentals milestone. It cannot be run with price-only inputs."
        )
    return match


def runnable_strategy(identifier: str) -> dict:
    recipe = strategy(identifier)
    if identifier in ARCHIVED_STRATEGIES:
        name = "This strategy" if identifier in HIDDEN_STRATEGIES else recipe["name"]
        raise ResearchError(
            f"{name} is archived. Choose an available strategy for new research or paper trading."
        )
    return recipe


def trading_issue(recipe: dict, *, live: bool) -> str | None:
    if recipe.get("research_only"):
        return f"{recipe['name']} is available for research only."
    if live and not recipe.get("live_enabled"):
        return f"{recipe['name']} is unavailable for Live trading."
    if not live and not recipe.get("paper_enabled"):
        return f"{recipe['name']} is unavailable for Paper trading."
    return None


def paper_strategy(identifier: str, *, live: bool = False) -> dict:
    recipe = runnable_strategy(identifier)
    if issue := trading_issue(recipe, live=live):
        raise ResearchError(issue)
    return recipe

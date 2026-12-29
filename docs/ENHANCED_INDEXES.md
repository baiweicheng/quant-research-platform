# Sector screens for enhanced indexing

**Volatility-Filtered Enhanced Index (H2)** and **Low-Accrual Enhanced Index (J1)** are available in Research only, version 1.0.0. Each removes issuers from consideration before building a portfolio that aims to track SPY. The screen determines eligibility. A better score does not increase a stock's target weight.

## Run and inspect a backtest

1. In **Research**, choose **Backtest** on either strategy. Use a historical S&P 500 dataset with SPY, dated sectors and at least 253 sessions of price history by the first weekly decision. To reproduce the continuous development run, use January 2, 2019 through December 29, 2023 and $100,000. Both strategies use weekly decisions, Higher costs, Strict coverage and ex-date accounting.
2. Open **Why these stocks?** in the result and select a decision. Inspect each survivor's sector rank and target weight. Zero weight means the issuer passed the screen but received no allocation. J1 also shows the original annual filing, availability date and calculation inputs.
3. Allocation reviews reconstruct target history. Actual holdings and missed fills in a backtest can produce different decisions. Validation supports custom dates. The fixed 2017 stress preset is unavailable.

For 2024 onward, use a snapshot with dated sector history through the end date. J1 also needs pinned SEC financial data. Later coverage and performance have not been verified.

## Selection and sizing

Check eligibility at the last trading close each week. At least 95% of the dated membership must have complete inputs before combining share classes. Require 252 consecutive daily total returns, positive current volume and a median daily dollar volume of at least $20 million from at least ten positive observations in the last 63 sessions. Keep one listing per issuer, preferring a prior target, then higher liquidity, then ticker order.

In each sector with at least four issuers, remove 30% rounded down, breaking ties in ascending ticker order.

- **H2** removes the highest population standard deviations of daily total returns over 252 sessions.
- **J1** removes the lowest values of (operating cash flow minus consolidated net income) divided by the average of opening and closing assets. Use the latest available original annual 10-K with matched inputs from one accession and a fiscal year end within 550 days. No share count is required. This differs from the archived [Low Accrual Sector Sampler](LOW_ACCRUAL.md), which used the signal in portfolio construction.

At the first weekly close of each month, or when a target leaves the portfolio or loses required membership or market data, estimate a covariance matrix with shrinkage toward its diagonal. Minimize estimated tracking risk with a turnover penalty. Solve across the survivors, keep up to 20 positions and reoptimize their weights. Targets allow at most 6% per stock and 25% per sector, with at least 3% cash. Orders fill at the next trading open under the backtest's cost and cash constraints.

## Development evidence

Both passed all 13 checks of the [research protocol](../new_strategy_research_protocol.md) in a 20-candidate search. Each cell shows annualized lead over SPY in percentage points and maximum relative drawdown. Stresses use the chained windows.

| 2019-2023 | H2 | J1 |
| --- | ---: | ---: |
| Continuous | +2.146 / 6.579% | +2.120 / 6.806% |
| Three reset windows | +3.389 / 7.854% | +4.841 / 7.423% |
| Doubled costs | +2.909 / 8.194% | +4.408 / 7.448% |
| One-session delay | +2.533 / 8.200% | +4.307 / 8.137% |
| Exclude Apple and Microsoft (diagnostic) | +2.294 / 8.131% | +1.125 / 12.622% |

These runs reuse the same five years as earlier searches. Both continuous leads narrowly clear the two-point threshold. J1 was especially sensitive to excluding Apple and Microsoft. The development results give no independent evidence about later returns.

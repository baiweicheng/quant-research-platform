# Enhanced indexes (Research only)

**Volatility-Filtered Enhanced Index (H2)**, **Expected Shortfall Filtered Enhanced Index (P1)**, **Low-Accrual Enhanced Index (J1)**, **Downside Semi-Covariance Enhanced Index (S4)** and **Patient Institutional Holders Enhanced Index (W1)** are available in Research only, version 1.0.0. H2, P1, J1 and W1 remove issuers from consideration before building a portfolio that aims to track SPY; the screen determines eligibility, and a better score does not increase a stock's target weight. S4 applies no sector exclusion screen and instead fits the covariance tracker exclusively on negative-SPY trading days.

## Run and inspect a backtest

1. In **Research**, choose **Backtest** on any of these strategies. Use a historical S&P 500 dataset with SPY and dated sectors. H2, P1, J1 and W1 require at least 253 sessions of price history by the first weekly decision; S4 requires at least 505 sessions (504 prior daily returns). To reproduce the continuous development run, use January 2, 2019 through December 29, 2023 and $100,000. All five use weekly decisions, Higher costs, Strict coverage and ex-date accounting.
2. Open **Why these stocks?** in the result and select a decision. Inspect each survivor's sector rank and target weight. Zero weight means the issuer passed eligibility but received no allocation. J1 also shows the original annual filing, availability date and calculation inputs; S4 shows trailing downside beta, SPY down days and Ledoit-Wolf shrinkage; W1 shows share-weighted institutional holder churn, Form 13F period and 48-day availability date.
3. Allocation reviews reconstruct target history. Actual holdings and missed fills in a backtest can produce different decisions. Validation supports custom dates. The fixed 2017 stress preset is unavailable.

For 2024 onward, use a snapshot with dated sector history through the end date. J1 also needs pinned SEC financial data. W1 also needs SEC Form 13F institutional holdings and CUSIP bridge inputs refreshed via **Data → Update dataset** or **More refresh options → Add/Refresh patient-holder 13F inputs**. Later coverage and performance have not been verified.

## Selection and sizing

Check eligibility at the last trading close each week. At least 95% of the dated membership must have complete inputs before combining share classes. Require 252 consecutive daily total returns (504 for S4), positive current volume and a median daily dollar volume of at least $20 million from at least ten positive observations in the last 63 sessions. Keep one listing per issuer, preferring a prior target, then higher liquidity, then ticker order.

For H2, P1, J1 and W1, in each sector with at least four issuers, remove 30% rounded down, breaking ties in ascending ticker order:

- **P1** takes the worst 5% of each stock’s 252 daily total returns, rounding up to 13 days. The audit displays the negative of their mean as expected shortfall. A mean return of -4% appears as 4% loss. Exclude the highest losses. Each stock has its own worst days, regardless of SPY’s direction.
- **H2** removes the highest population standard deviations of daily total returns over 252 sessions.
- **J1** removes the lowest values of (operating cash flow minus consolidated net income) divided by the average of opening and closing assets. Use the latest available original annual 10-K with matched inputs from one accession and a fiscal year end within 550 days. No share count is required. This differs from the archived [Low Accrual Sector Sampler](LOW_ACCRUAL.md), which used the signal in portfolio construction.
- **W1** uses SEC Form 13F quarterly holdings (original `13F-HR` filings available 48 calendar days after quarter end, excluding `13F-HR/A` amendments, options and non-share lines). Share counts are split-adjusted from snapshot prices and never rely on SEC dollar columns. For active managers holding 20–500 securities, compute the Gaspar, Massa & Matos (2005) quarterly portfolio churn rate and average over up to four trailing quarters. Average manager churn weighted by shares held for each stock, then exclude the highest-churn 30% in each sector with at least four issuers. Missing or stale (> 160-day) 13F scores are excluded before the 95% coverage check.

For **S4**, apply no sector exclusion screen. Use all liquid CIK-deduplicated issuers over 504 daily total-return sessions and restrict both stock and SPY return rows solely to negative-SPY days (requiring at least 20 negative-SPY sessions with non-zero variance) before fitting the covariance tracker.

At the first weekly close of each month, or when a target leaves the portfolio or loses required membership or market data, estimate a covariance matrix with shrinkage toward its diagonal. Minimize estimated tracking risk with a turnover penalty. Solve across the eligible pool, keep up to 20 positions and reoptimize their weights. Targets allow at most 6% per stock and 25% per sector, with at least 3% cash. Orders fill at the next trading open under the backtest's cost and cash constraints.

## Development evidence

All five passed all 13 checks of the [research protocol](../new_strategy_research_protocol.md). H2 and J1 came from a 20-candidate search. P1 was the sole qualifier in a separate search that stopped after 10 evaluations. S4 and W1 were the two qualifiers in a separate 30-candidate novel search (Campaigns S–X). Each cell shows annualized lead over SPY in percentage points and maximum relative drawdown. Stresses use the chained windows.

| 2019-2023 | H2 | J1 | P1 | S4 | W1 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Continuous | +2.146 / 6.579% | +2.120 / 6.806% | +3.152 / 5.888% | +3.100 / 5.728% | +2.657 / 4.621% |
| Three reset windows | +3.389 / 7.854% | +4.841 / 7.423% | +3.772 / 7.124% | +2.822 / 6.061% | +3.310 / 4.799% |
| Doubled costs | +2.909 / 8.194% | +4.408 / 7.448% | +3.243 / 7.326% | +2.562 / 6.187% | +2.848 / 5.066% |
| One-session delay | +2.533 / 8.200% | +4.307 / 8.137% | +2.791 / 7.175% | +1.914 / 7.313% | +2.516 / 5.787% |
| Exclude Apple and Microsoft (diagnostic) | +2.294 / 8.131% | +1.125 / 12.622% | +0.413 / 9.352% | +2.187 / 11.825% | +0.637 / 7.033% |

P1 beat the unscreened tracker by 2.30 annualized points chained and 1.49 continuous. All 22 sensitivity variants beat SPY, including nine with unchanged lead. The continuous portfolio lost 32.29% peak to trough and spent up to 439 days below a prior relative peak. Purchases relied on same-session sale proceeds at 52 of 60 rebalances. Removing Apple and Microsoft left only a small lead.

S4 beat the symmetric 504-day tracker control by 0.67 points chained and 1.39 continuous while lowering relative drawdown from 9.15% to 5.73% continuous. All 14 sensitivity variants beat SPY (median +2.822 pp), though extending the lookback to 580 sessions lowered chained lead to +1.477 pp with 9.80% relative drawdown. Continuous absolute drawdown was 29.93%, 2019 trailed SPY by 4.20 points (longest underwater 439 days), and turnover averaged 97.87%/yr (25 of 61 rebalances relied on same-session sale proceeds).

W1 beat its matched tracker control by 1.84 points chained and 1.00 continuous while cutting relative drawdown from 10.26% to 4.62% continuous (5/5 calendar years positive vs SPY). All 18 sensitivity variants beat SPY (min +1.598 pp, max relative drawdown 7.942%). Continuous absolute drawdown was 30.04%. Turnover averaged 192.16%/yr ($3,120.24 five-year Higher costs; 43 of 60 rebalances relied on same-session sale proceeds), removing Apple and Microsoft reduced the chained lead to +0.637 pp, and post-2023 runs depend on ongoing free SEC Form 13F and fails-to-deliver CUSIP-bridge ingestion.

These runs reuse the same five years as earlier searches. The H2 and J1 continuous leads narrowly clear the two-point threshold. J1 was especially sensitive to excluding Apple and Microsoft. The development results give no independent evidence about later returns.

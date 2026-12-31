# Enhanced indexes (Research only)

**Volatility-Filtered Enhanced Index (H2)**, **Expected Shortfall Filtered Enhanced Index (P1)**, **Low-Accrual Enhanced Index (J1)**, **Downside Semi-Covariance Enhanced Index (S4)**, **Patient Institutional Holders Enhanced Index (W1)**, **Volume Spike Enhanced Index (AC5)** and **Trading Depth Enhanced Index (AC1)** are available in Research only, version 1.0.0. H2, P1, J1, W1, AC5 and AC1 remove issuers from consideration before building a portfolio that aims to track SPY; the screen determines eligibility, and a better score does not increase a stock's target weight. S4 applies no sector exclusion screen and instead fits the covariance tracker exclusively on negative-SPY trading days.

Two additional [quarterly refits](#quarterly-refits) are available for comparison in Research. They missed the continuous qualification checks. Two additional [quarterly ML screens](#quarterly-ml-screens) (**Extra-Trees Volume Spike Enhanced Index** and **Quantile GBDT Tail-Risk Enhanced Index**, version 1.0.0) are also available in Research only. All versions remain unavailable for Paper and Live.

See the separate [Share-Count Discipline guide](SHARE_DISCIPLINE.md) for the weekly liquidity-weighted portfolio. It uses its own selection and sizing rules.

## Run and inspect a backtest

1. In **Research**, choose **Backtest** on any of these strategies. Use a historical S&P 500 dataset with SPY and dated sectors. H2, P1, J1, W1, AC5 and AC1 require at least 253 sessions of price history by the first weekly decision; S4 requires at least 505 sessions (504 prior daily returns). To reproduce the continuous development run, use January 2, 2019 through December 29, 2023 and $100,000. These strategies use weekly decisions, Higher costs, Strict coverage and ex-date accounting.
2. Open **Why these stocks?** in the result and select a decision. Inspect each survivor's sector rank and target weight. Zero weight means the issuer passed eligibility but received no allocation. J1 also shows the original annual filing, availability date and calculation inputs; S4 shows trailing downside beta, SPY down days and Ledoit-Wolf shrinkage; W1 shows share-weighted institutional holder churn, Form 13F period and 48-day availability date.
3. Allocation reviews reconstruct target history. Actual holdings and missed fills in a backtest can produce different decisions. Validation supports custom dates. The fixed 2017 stress preset is unavailable.

For 2024 onward, use a snapshot with dated sector history through the end date. J1 also needs pinned SEC financial data. W1 also needs SEC Form 13F institutional holdings and CUSIP bridge inputs refreshed via **Data → Update dataset** or **More refresh options → Add/Refresh patient-holder 13F inputs**. Later coverage and performance have not been verified.

## Volume forecasts

Both strategies use an existing historical S&P 500 snapshot. They need no new data feed. Start on or after January 2, 2019. Require 252 consecutive total returns, nonzero stock and SPY return dispersion and positive dollar volume on every one of those sessions. Dollar volume is closing price times share volume.

- **AC5** estimates how high the busiest day's dollar volume will be relative to the median day next month. A higher score favors a smaller spike.
- **AC1** estimates the relative level of median daily dollar volume next month. A higher score favors more trading activity. Volume is only a proxy for liquidity.

In **Why these stocks?**, select a signal decision to see the model date, training cutoff, sample size, unitless forecast score, sector rank and target weight. The score ranks stocks within the sector. It is neither a percentage nor a dollar forecast. When comparing runs, use the same snapshot and starting date. Existing targets affect turnover and subsequent holdings.

### Original dated model fits

Aperture uses the [bundled coefficients](../backend/aperture/volume_forecasts_v1.json) for the latest effective date on or before the decision. Version 1.0.0 carries the last fit forward unchanged, including into later custom validation. It never trains on the selected backtest or validation data. The model can become stale as trading patterns change.

| Effective | Last completed training label | Months | Listing-months |
| --- | --- | ---: | ---: |
| January 2, 2019 | December 31, 2018 | 21 | 10,386 |
| August 31, 2020 | July 31, 2020 | 40 | 19,857 |
| April 29, 2022 | March 31, 2022 | 60 | 29,848 |

Training started with March 2017 month-end features and the following full month's outcome. The stock universe was determined on each feature date. Incomplete future training labels were omitted, which can underrepresent terminal events. Predictors are centered cross-sectional midranks before consolidation of multiple share classes. The 13 [features](../backend/aperture/volume_forecasts.py) cover volatility, extremes, market exposure, trend, trading activity and price movement per dollar traded. The short window spans 21 sessions. Quadratic ridge regression uses all 13 terms and their 91 squares and pairwise products. Each fit minimizes mean squared error on ranked outcomes with a unit penalty on squared slopes and an unpenalized intercept. The AC5 outcome is negated before ranking.

### Quarterly refits

In **Research → New backtest**, pair the original AC5 or AC1 with the matching **Quarterly refit** (v2.0.0). The extra entries preserve the original v1.0.0 recipes, protocols and saved results. Choose a historical snapshot with dated membership from March 2017, 253 sessions of price history by March 31, 2017 and history through the end of the run. The quarterly models need this training history even if the backtest starts much later. A truncated history can block the run.

The [quarterly fitter](../backend/aperture/volume_forecasts.py) learns from the selected snapshot. Each January, April, July and October, it expands the sample from March 2017 features through the prior quarter's final completed outcome month. For example, the first trading day of April 2023 was April 3. Its last training pair uses February 28 features and the March outcome ending March 31. A May start uses that same April fit. A fresh cash start never resets training history. Each forecast still uses current inputs, with weekly decisions and the original trading rules.

Each fit uses only fully realized outcomes available before its quarter. Earlier outcomes inside a custom validation period become training data for subsequent quarters. This evaluates a fixed learning rule over time. The original model remains available for a fixed-coefficient comparison. Neither model has been evaluated here on real data from 2024 onward.

**Why these stocks?** shows the effective date, training cutoff, number of completed months, listing-months and omitted training outcomes. The saved decision's `factor_coverage.model_coefficients` contains the intercept, 13 slopes and 91 interaction terms in the order used by `_design`. Coefficients are calculated locally on demand and cached within the run. No scheduled worker or new feed is needed.

## Quarterly ML screens

**Extra-Trees Volume Spike Enhanced Index** (`extra_trees_volume_spike_index`, `ah5_et_vol_spike_screen`) and **Quantile GBDT Tail-Risk Enhanced Index** (`pinball_gbdt_tail_index`, `ak5_gbdt_q10_act_scr`) are available for **Research only** (version 1.0.0). Both retrain automatically every calendar quarter (January, April, July, October) locally inside the backtest using pure Python and NumPy (zero external ML libraries or compiled binaries).

- **44-feature causal panel (`ml_enhanced.py`):** 39 cross-sectional stock features (volatility/dispersion, tails/drawdown, beta/tracking, trend/reversal/smoothness, split-adjusted OHLC microstructure, liquidity shocks, correlation-network topology, 2-session-lagged FRED macro betas, and 45-calendar-day-lagged Ken French FF5 loadings) plus 5 causal macro/market regime state z-scores (`VIXCLS`, `DBAA-DAAA`, `T10Y2Y`, 21-session `DFII10` change, and 21-session smoothed cross-sectional dispersion).
- **Extra-Trees Volume Spike (`ah5`):** 80 randomized trees (`max_depth=5`, `min_leaf=80`, `max_features=7`) predicting the cross-sectional midrank of next-month negative volume spike (`-max(dvol) / median(dvol)`). Excludes the bottom `floor(30%)` per sector (`>= 4` issuers).
- **Quantile GBDT Tail-Risk (`ak5`):** 45 regularized 2nd-order histogram gradient-boosted trees (`max_depth=3`, `lr=0.05`, `reg_lambda=25`, `min_child_w=5`, `subsample=0.8`, `colsample=0.6`, `n_bins=32`) optimizing smooth pinball loss (`tau=0.10`, `eps=0.02`) on raw next-month active return vs. SPY. Excludes the bottom `floor(30%)` per sector (`>= 4` issuers).
- **Data inputs:** Pre-2024 FRED and Ken French FF5 observations are bundled (`macro_factors_through_2023.json.gz`, SHA-256 verified). For 2024 onward, **Data → Update dataset** (or **More refresh options → Add/Refresh macro and factor inputs**) downloads and SHA-pins the free daily series from St. Louis Fed FRED and Ken French's Data Library. Start dates must be on or after January 2, 2019, and snapshots need dated membership from March 2017 plus 253 OHLCV sessions by March 31, 2017.
- **2019–2023 reused development results (Higher costs, 13/13 each):** `ah5` earned `+2.31 pp / 7.19%` chained and `+2.79 pp / 6.12%` continuous (`+1.32 pp` ex-AAPL/MSFT, `28/28` positive variants, `63.1%` budget overlap with `AC5`); `ak5` earned `+3.16 pp / 7.69%` chained and `+2.55 pp / 5.02%` continuous (`+0.27 pp` ex-AAPL/MSFT, `27/28` positive variants, `+0.816` corr with `-vol_252`). Neither is statistically separated after 30-way block bootstrap adjustment (`p >= 0.72` vs. SPY, `>= 0.85` vs. control), and `2024+` remains owner-owned validation. Production parity matched `38/40` quarterly fits within `1e-12` (`20/20` `ah5`, `18/20` `ak5`); a `~1e-16` IEEE-754 tie between two macro regime columns (`z_term` vs `z_disp`) in `ak5` round 8 on Q2–Q3 2019 left training predictions identical (`2.8e-17`) while shifting `ak5` out-of-sample `excl2 2019-01-02` (`$140,707` vs `$135,382`).

## Selection and sizing

Check eligibility at the last trading close each week. At least 95% of the dated membership must have complete inputs before combining share classes. Require 252 consecutive daily total returns (504 for S4), positive current volume and a median daily dollar volume of at least $20 million from at least ten positive observations in the last 63 sessions. Keep one listing per issuer, preferring a prior target, then higher liquidity, then ticker order.

For H2, P1, J1, W1, AC5 and AC1, in each sector with at least four issuers, remove 30% rounded down, breaking ties in ascending ticker order:

- **AC5 and AC1** remove the lowest forecast scores using the [dated models](#volume-forecasts).
- **P1** takes the worst 5% of each stock’s 252 daily total returns, rounding up to 13 days. The audit displays the negative of their mean as expected shortfall. A mean return of -4% appears as 4% loss. Exclude the highest losses. Each stock has its own worst days, regardless of SPY’s direction.
- **H2** removes the highest population standard deviations of daily total returns over 252 sessions.
- **J1** removes the lowest values of (operating cash flow minus consolidated net income) divided by the average of opening and closing assets. Use the latest available original annual 10-K with matched inputs from one accession and a fiscal year end within 550 days. No share count is required. This differs from the archived [Low Accrual Sector Sampler](LOW_ACCRUAL.md), which used the signal in portfolio construction.
- **W1** uses SEC Form 13F quarterly holdings (original `13F-HR` filings available 48 calendar days after quarter end, excluding `13F-HR/A` amendments, options and non-share lines). Share counts are split-adjusted from snapshot prices and never rely on SEC dollar columns. For active managers holding 20–500 securities, compute the Gaspar, Massa & Matos (2005) quarterly portfolio churn rate and average over up to four trailing quarters. Average manager churn weighted by shares held for each stock, then exclude the highest-churn 30% in each sector with at least four issuers. Missing or stale (> 160-day) 13F scores are excluded before the 95% coverage check.

For **S4**, apply no sector exclusion screen. Use all liquid CIK-deduplicated issuers over 504 daily total-return sessions and restrict both stock and SPY return rows solely to negative-SPY days (requiring at least 20 negative-SPY sessions with non-zero variance) before fitting the covariance tracker.

At the first weekly close of each month, or when a target leaves the portfolio or loses required membership or market data, estimate a covariance matrix with shrinkage toward its diagonal. Minimize estimated tracking risk with a turnover penalty. Solve across the eligible pool, keep up to 20 positions and reoptimize their weights. Targets allow at most 6% per stock and 25% per sector, with at least 3% cash. Orders fill at the next trading open under the backtest's cost and cash constraints.

## Development evidence

All seven original strategies passed all 13 checks of the [research protocol](../new_strategy_research_protocol.md). H2 and J1 came from a 20-candidate search. P1 was the sole qualifier in a separate search that stopped after 10 evaluations. S4 and W1 were the two qualifiers in a separate 30-candidate novel search (Campaigns S–X). AC5 and AC1 were two of five qualifiers in a separate 30-candidate machine learning search. Each cell shows annualized lead over SPY in percentage points and maximum relative drawdown. Stresses use the chained windows.

| 2019-2023 | H2 | J1 | P1 | S4 | W1 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Continuous | +2.146 / 6.579% | +2.120 / 6.806% | +3.152 / 5.888% | +3.100 / 5.728% | +2.657 / 4.621% |
| Three reset windows | +3.389 / 7.854% | +4.841 / 7.423% | +3.772 / 7.124% | +2.822 / 6.061% | +3.310 / 4.799% |
| Doubled costs | +2.909 / 8.194% | +4.408 / 7.448% | +3.243 / 7.326% | +2.562 / 6.187% | +2.848 / 5.066% |
| One-session delay | +2.533 / 8.200% | +4.307 / 8.137% | +2.791 / 7.175% | +1.914 / 7.313% | +2.516 / 5.787% |
| Exclude Apple and Microsoft (diagnostic) | +2.294 / 8.131% | +1.125 / 12.622% | +0.413 / 9.352% | +2.187 / 11.825% | +0.637 / 7.033% |

| 2019-2023 | Original AC5 | Original AC1 |
| --- | ---: | ---: |
| Continuous | +2.699 / 5.006% | +2.244 / 5.970% |
| Three reset windows | +4.567 / 4.241% | +4.883 / 5.970% |
| Doubled costs | +4.140 / 4.383% | +4.561 / 6.251% |
| One-session delay | +4.124 / 5.258% | +4.602 / 7.192% |
| Exclude top two issuers | +3.033 / 5.796% (NVDA, MSFT) | +1.968 / 7.380% (AAPL, NVDA) |

AC5 and AC1 beat the same unscreened tracker by 1.04 and 0.58 annualized points continuously. All 24 variants of each beat SPY. Omitting 2019 from the saved continuous returns put both behind the tracker. Neither showed a statistically clear return advantage after accounting for the 30-candidate search. The AC5 spike forecast was weak. Recent historical volume predicted AC1's outcome as accurately as the model. Both use previously studied history and rely on same-session sale proceeds.

**Quarterly refit comparison.** Both scored 10/13 on the same development data. Each passed the chained, stress and sensitivity checks. Both fell short of the continuous +2 point lead, exceeded 8% relative drawdown and trailed the unscreened control (17.43% net CAGR). Each cell below gives annualized lead over SPY in percentage points and maximum relative drawdown.

| 2019-2023 | Quarterly AC5 | Quarterly AC1 |
| --- | ---: | ---: |
| Continuous | +0.845 / 8.806% | +1.494 / 9.527% |
| Three reset windows | +2.593 / 5.455% | +4.694 / 5.971% |
| Doubled costs | +2.229 / 5.611% | +4.362 / 6.253% |
| One-session delay | +1.941 / 5.258% | +4.438 / 7.193% |
| Exclude top two issuers | +2.440 / 7.374% (AAPL, MSFT) | +1.756 / 7.289% (AAPL, NVDA) |

Quarterly refits used 20 training dates versus three. Both had 26/26 positive chained sensitivities, including the two added cadence stresses. Across 57 matched months, average within-sector rank correlation rose slightly for AC5 (0.135 to 0.140) and AC1 (0.9558 to 0.9562). The portfolios held different names on 57 and 35 of 60 continuous decisions, respectively. Both quarterly portfolios incurred lower modeled dollar costs and deeper relative drawdowns. The results depend on earlier holdings and repeated use of the same history.

P1 beat the unscreened tracker by 2.30 annualized points chained and 1.49 continuous. All 22 sensitivity variants beat SPY, including nine with unchanged lead. The continuous portfolio lost 32.29% peak to trough and spent up to 439 days below a prior relative peak. Purchases relied on same-session sale proceeds at 52 of 60 rebalances. Removing Apple and Microsoft left only a small lead.

S4 beat the symmetric 504-day tracker control by 0.67 points chained and 1.39 continuous while lowering relative drawdown from 9.15% to 5.73% continuous. All 14 sensitivity variants beat SPY (median +2.822 pp), though extending the lookback to 580 sessions lowered chained lead to +1.477 pp with 9.80% relative drawdown. Continuous absolute drawdown was 29.93%, 2019 trailed SPY by 4.20 points (longest underwater 439 days), and turnover averaged 97.87%/yr (25 of 61 rebalances relied on same-session sale proceeds).

W1 beat its matched tracker control by 1.84 points chained and 1.00 continuous while cutting relative drawdown from 10.26% to 4.62% continuous (5/5 calendar years positive vs SPY). All 18 sensitivity variants beat SPY (min +1.598 pp, max relative drawdown 7.942%). Continuous absolute drawdown was 30.04%. Turnover averaged 192.16%/yr ($3,120.24 five-year Higher costs; 43 of 60 rebalances relied on same-session sale proceeds), removing Apple and Microsoft reduced the chained lead to +0.637 pp, and post-2023 runs depend on ongoing free SEC Form 13F and fails-to-deliver CUSIP-bridge ingestion.

These runs reuse the same five years as earlier searches. The H2 and J1 continuous leads narrowly clear the two-point threshold. J1 was especially sensitive to excluding Apple and Microsoft. The development results give no independent evidence about later returns.

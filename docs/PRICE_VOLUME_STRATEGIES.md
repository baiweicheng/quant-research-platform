# Weekly price and volume strategies

Open-Close Range Efficiency v1.0.0 is available in Research, with standard backtests, allocation reviews and Validation. The other four v1.0.0 technical strategies documented here are archived. Each recipe tracks its own previous targets and starts a new target history when a backtest resets.

| Strategy | Weekly selection signal |
| --- | --- |
| **Stress-Specific Liquidity** | Normally ranks 20-session median dollar volume. When the last 21 clipped daily SPY log total returns sum below zero, favors lower average downside price impact per million dollars traded. Uses 63 recent sessions, with at least 60 usable observations. |
| **Failed Gap Exhaustion** | Ranks the mean closing location multiplied by the absolute negative overnight log gap over 63 sessions. Valid observations with nonnegative gaps count as zero. Uses consecutive as-traded bars, excludes split and distribution days, and requires at least 51 usable observations. |
| **Narrow Leadership Catch-up** | Favors issuers trailing the three most liquid other issuers in the same sector across the last 21 sessions. Liquidity uses 20-session median dollar volume. Returns remove each issuer’s own SPY beta estimated over 126 sessions. |
| **Illiquidity During Quiet Tape** | Selects the 42 quietest SPY sessions in the trailing 126 by absolute clipped log total return. Ranks the negative median absolute stock–SPY return difference per million dollars traded, requiring 35 usable quiet observations. |
| **Open-Close Range Efficiency** | Ranks the mean signed open-to-close move as a share of the daily range over 63 sessions. Weights each valid day’s contribution by its normalized range relative to the window median, limited to 0.5–2.0×. Requires at least 51 usable bars. |

## Shared construction and inputs

The dated S&P 500 roster is screened for a known sector and issuer, a close of at least $5, at least $20 million in 20-session median dollar volume and 252 consecutive usable daily returns. Keep the most liquid listed share class per issuer. Sector budgets follow a regularized estimate of SPY exposure using the eligible stocks. Within each sector, ranks combine the individual signal at 52%, a liquidity and tracking anchor at 48%, and a 0.22 bonus for the previous target. A missing signal receives a neutral rank and is excluded from signal coverage. Targets use 20 issuers and the shared 6% stock cap, 25% sector cap and 3% cash floor.

The first decision is after the first replay session’s close. Subsequent decisions occur after the final exchange session of each week. Signals use the exchange close plus 15 minutes and modeled fills use the following open. Backtests and Validation use Strict coverage, Higher costs and ex-date total-return accounting.

In **Research**, choose a card and select **Backtest**. Select a historical S&P 500 Research snapshot with SPY and allow at least 252 earlier exchange sessions for warm-up. For dates in 2024 or later, **Data → Update dataset** prepares the dated sector history. Use **More refresh options** to add or refresh dated sectors separately. The five signals use market data and dated issuer/sector classifications without SEC financial statements.

In the pre-2024 development study, Stress-Specific Liquidity, Failed Gap Exhaustion and Narrow Leadership Catch-up cleared the full evaluation. Illiquidity During Quiet Tape missed the annualized return threshold. Open-Close Range Efficiency failed the top-two contributor exclusion. All five were authorized for Research. January 2024 onward remains reserved for user validation.

# Share-Count Discipline Enhanced Index

**Research only · v1.0.0 · December 31, 2026**

This portfolio favors liquid S&P 500 stocks with a history of high returns on equity and a falling share count. It checks the holdings every week, changes the selection every other week and sizes positions by liquidity. It has no Paper or Live approval.

## Reproduce the continuous test

1. In **Research**, choose **Backtest** on **Share-Count Discipline Enhanced Index**. Select a historical S&P 500 snapshot with SPY and at least 63 sessions through the first decision. Use January 2, 2019 through December 29, 2023 and $100,000. The form fixes Higher costs, Strict coverage and ex-date accounting.
2. In **Why these stocks?**, select a week. Holdings appear first. Compare the pool rank, score and target weight. The score affects stock selection. Liquidity and the portfolio limits determine position size. A stock can stay in the portfolio despite falling outside the pool between selection weeks.
3. For owner validation from 2024, use **Data** to refresh dated sectors and SEC financials and select the resulting snapshot. The strategy reads the snapshot's pinned Companyfacts observations. Missing history can block the run. Coverage and performance for those dates have not been verified.

## How it works

Aperture uses dated listings including departures. It resolves each sector and SEC issuer from the dated history. It ranks each available measure on a 0 to 1 scale, averaging ties. Each missing fundamental receives 0.35. Every decision requires complete inputs for at least 95% of all members before any fallback.

- **55% liquidity.** Median closing price times volume over the last 63 sessions, with at least 10 positive observations.
- **22.5% profitability.** Mean of three to five consecutive annual returns on equity. Divide income by average beginning and ending equity, using ending equity alone if the prior balance is unavailable. Clip each return to the range from -1 to 1. Nonpositive average equity scores -1.
- **22.5% share reduction.** One minus the latest annual share count divided by the prior count, clipped to the same range. Fewer shares increase the score. Prefer weighted diluted shares, then weighted basic shares, then outstanding or filing cover shares.

The bundled SEC data cover the development period. Each week uses only annual 10-K facts filed before the decision date, with the latest available comparative updates for each tag and fiscal period. Successive year ends must be 300 to 430 days apart. The latest year end must be within 550 days. Separate 10-K/A forms are excluded. Buybacks, compensation, share splits, acquisitions and fallback reporting dates can change the share measure. Leverage or shrinking equity can raise ROE.

Sort the top 80 liquid listings by the combined score, breaking ties alphabetically. Starting at the first exchange week end and every second week thereafter, retain incumbents in the top 48. A challenger in that group must beat the weakest incumbent by more than 0.08 and leave at most five stocks per sector. Fill openings by rank, relaxing the five-name rule only if needed to reach 20. Between selection weeks, replace ineligible names. Each week, use a weight scale of 0.55 plus 0.90 times liquidity percentile. Cap each stock at 6% and sector at 25%, with at least 3% target cash. Different share classes count separately. The two Alphabet listings together reached 10.11% in the continuous test.

Trade at the next regular open with fractional shares. The simulation uses sale proceeds at that open, adjusts for splits and reinvests distributions at the ex-date close on retained holdings. It assumes no taxes, cash interest or borrowing.

## Development evidence

The submitted rule passed all 13 [research checks](../new_strategy_research_protocol.md) on reused 2019-2023 data. It was already labeled a qualifier by the submitting source. The number of prior outside trials is unknown. Four companion tests of the individual legs, the lower rank and within-sector ranks all failed. These results are sensitive to the selection rule and starting portfolio.

| Run | Net CAGR | SPY CAGR | Annual lead | Maximum relative drawdown |
| --- | ---: | ---: | ---: | ---: |
| Chained, three cash starts | 23.80% | 16.63% | +7.18 pp | 6.94% |
| Continuous | 20.68% | 15.77% | +4.92 pp | 7.22% |
| Double costs | 23.14% | 16.51% | +6.62 pp | 6.87% |
| One-session delay | 22.56% | 16.63% | +5.93 pp | 7.29% |
| Exclude Apple and Eli Lilly | 21.64% | 16.63% | +5.02 pp | 8.68% |

Leads use unrounded CAGRs. The liquidity-only control earned 21.70% chained and 19.33% continuously. The fundamental ranking added 2.10 and 1.35 annual percentage points respectively. It trailed the control in two of the three individual windows. All 38 parameter tests beat SPY, with a median lead of 7.07 points. Four exceeded 8% relative drawdown. The continuous portfolio itself fell **31.37%** from peak to trough. Both bases use the same history and provide no independent validation.

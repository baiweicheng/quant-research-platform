# Share-Count Discipline Enhanced Index

**Research only · v1.1.0 · December 31, 2026**

This portfolio favors liquid S&P 500 stocks with a history of high returns on equity and a falling share count. It checks the holdings every week, changes the selection every other week and sizes positions by liquidity. It has no Paper or Live approval.

## Reproduce the continuous test

1. In **Research**, choose **Backtest** on **Share-Count Discipline Enhanced Index**. Select a historical S&P 500 snapshot with SPY and at least 63 sessions through the first decision. Use January 2, 2019 through December 29, 2023 and $100,000. The form fixes Higher costs, Strict coverage and ex-date accounting.
2. In **Why these stocks?**, select a week. Holdings appear first. Compare the pool rank, score, stock target and combined issuer target. Both GOOG and GOOGL show the same issuer total, so count it once. The score affects stock selection. Liquidity and the portfolio limits determine position size. A stock can stay in the portfolio despite falling outside the pool between selection weeks.
3. For owner validation from 2024, use **Data** to refresh dated sectors and SEC financials and select the resulting snapshot. The strategy reads the snapshot's pinned Companyfacts observations. Missing history can block the run. Coverage and performance for those dates have not been verified.

## How it works

Aperture uses dated listings including departures. It resolves each sector and SEC issuer from the dated history. It ranks each available measure on a 0 to 1 scale, averaging ties. Each missing fundamental receives 0.35. Every decision requires complete inputs for at least 95% of all members before any fallback.

- **55% liquidity.** Median closing price times volume over the last 63 sessions, with at least 10 positive observations.
- **22.5% profitability.** Mean of three to five consecutive annual returns on equity. Divide income by average beginning and ending equity, using ending equity alone if the prior balance is unavailable. Clip each return to the range from -1 to 1. Nonpositive average equity scores -1.
- **22.5% share reduction.** One minus the latest annual share count divided by the prior count, clipped to the same range. Fewer shares increase the score. Prefer weighted diluted shares, then weighted basic shares, then outstanding or filing cover shares.

The bundled SEC data cover the development period. Each week uses only annual 10-K facts filed before the decision date, with the latest available comparative updates for each tag and fiscal period. Successive year ends must be 300 to 430 days apart. The latest year end must be within 550 days. Separate 10-K/A forms are excluded. Buybacks, compensation, share splits, acquisitions and fallback reporting dates can change the share measure. Leverage or shrinking equity can raise ROE.

Sort the top 80 liquid listings by the combined score, breaking ties alphabetically. Starting at the first exchange week end and every second week thereafter, retain incumbents in the top 48. A challenger in that group must beat the weakest incumbent by more than 0.08 and leave at most five stocks per sector. Fill openings by rank, relaxing the five-name rule only if needed to reach 20. Between selection weeks, replace ineligible names. Each week, use a weight scale of 0.55 plus 0.90 times liquidity percentile. Sum the selected scales by issuer using dated SEC identifiers and reviewed successor links. Allocate proportionally with a 6% target cap per issuer, a 25% sector cap and at least 3% cash. Redistribute excess to issuers that have capacity. Leave any remaining excess in cash. Split each issuer budget among its selected listings in proportion to their scales, rounding down to nine decimal places. Two classes use two of the 20 slots and share one issuer limit. Market prices can move actual exposure above 6% between decisions.

Trade at the next regular open with fractional shares. The simulation uses sale proceeds at that open, adjusts for splits and reinvests distributions at the ex-date close on retained holdings. It assumes no taxes, cash interest or borrowing.

## Development evidence

The original v1.0.0 capped each listing separately. The owner requested a 6% combined issuer cap and an in-place update on a full pass. Both versions passed all 13 [research checks](../new_strategy_research_protocol.md) on reused 2019-2023 data under their respective rules. The original source had already selected the rule, with an unknown number of prior trials. Four companion strategies failed in both studies.

| Higher-cost run | v1.0.0 net CAGR | v1.1.0 net CAGR | SPY CAGR | v1.1.0 annual lead | Relative drawdown, both |
| --- | ---: | ---: | ---: | ---: | ---: |
| Chained, three cash starts | 23.80% | 23.97% | 16.63% | +7.35 pp | 6.94% |
| Continuous | 20.68% | 20.70% | 15.77% | +4.94 pp | 7.22% |
| Double costs | 23.14% | 23.30% | 16.51% | +6.79 pp | 6.87% |
| One-session delay | 22.56% | 22.76% | 16.63% | +6.14 pp | 7.29% |
| Exclude Apple and Eli Lilly | 21.64% | 21.59% | 16.63% | +4.96 pp | 8.68% |

In the continuous run both versions chose identical listings at all 260 decisions. Both Alphabet classes appeared at 146 decisions. The peak combined target fell from 10.11% to 6.00%. The final value of $100,000 rose from $255,436.93 to $255,666.88. The largest actual issuer exposure at a daily close fell from 11.06% to 7.62%. The portfolio's own maximum loss remained **31.37%**. Price drift and target weights answer different questions.

Leads use unrounded CAGRs. The v1.1.0 liquidity-only control earned 21.39% chained and 19.05% continuously. The fundamental ranking added 2.58 and 1.66 annual percentage points respectively. It trailed the control in two of the three individual windows. All 38 parameter tests beat SPY, with a median lead of 7.18 points. Three exceeded 8% relative drawdown. Both bases use the same history and provide no independent validation. Earlier saved runs retain their original strategy version and assumptions.

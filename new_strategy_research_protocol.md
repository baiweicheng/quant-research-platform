# New strategy research protocol

**December 27, 2026 · Research only**

Find weekly US stock strategies that outperform buy-and-hold SPY after costs while keeping relative drawdowns small and brief. **Keep every qualifying strategy.** Zero qualifiers is a valid result.

## Qualification requirements

Use **Higher costs** unless specified otherwise. Compare unrounded results. Require all four checks below and any preregistered extra criteria. A failed requirement, breached limit, contradicted thesis or material data or execution defect disqualifies the candidate. Otherwise, mark missing evidence **incomplete** and withhold qualification.

### 1. Data coverage

You may use data already available in the platform, obtain additional data from free external sources, or combine both. The same coverage and data-quality requirements apply regardless of source.

At **every scored rebalance**, at least **95%** of stocks eligible that day must have all required signal inputs by the decision close. Count all eligible stocks under the preregistered rules before dropping or filling missing values. A verified absence of an event counts as observed. A missing feed does not.

### 2. Candidate vs. SPY

Apply each threshold to the full path in that row. The three windows together produce one chained result.

| 2019-2023 test | Annualized lead over SPY | Maximum drawdown relative to SPY |
| --- | ---: | ---: |
| Chained base (three windows) | ≥ +2.00 percentage points | ≤ 8.00% |
| Continuous base (one run) | ≥ +2.00 percentage points | ≤ 8.00% |
| Double costs for candidate and SPY | > 0 | ≤ 8.00% |
| Delay candidate orders one trading session | > 0 | ≤ 8.00% |
| Exclude the candidate's two largest contributing issuers | > 0 | Report only |

Run the last three tests separately on the chained windows. Recalculate sizing, cash and fills each time.

- **Double costs** by doubling slippage, fees and size impact together.
- **Delay orders** to the open one session after normal execution. Keep the original signal and SPY timing.
- **Exclude issuers** by summing each issuer's net dollar gains across all three base windows. Group share classes and successors where possible. Exclude the same top two in all three windows and rerun selection. Keep SPY intact.

### 3. Candidate vs. simplified control

Does the core signal improve returns? Preregister an investable control that removes only that signal. Keep the same eligible universe, remaining rules, limits, dates, capital and costs. If no ranking remains, specify a neutral selection rule in advance. Let each portfolio develop its own holdings and trades.

The candidate's **net CAGR must exceed the control's** in both base runs, chained and continuous. A tie or loss in either fails. The +2.00-point hurdle applies only against SPY. The control can qualify only if separately registered as a candidate.

### 4. Parameter sensitivity

On the chained windows, vary each discretionary numeric parameter separately by approximately ±15%, rounding to distinct feasible values. At least half the variants must beat SPY. The median annualized lead across **all** variants must retain at least half the chained base lead. Explain if no parameters apply. Never promote a stress variant.

## Dates and calculations

| Period | Use |
| --- | --- |
| Before 2017 | Indicator warm-up |
| 2017-2018 | Design and feasibility |
| Jan 2, 2019 - Aug 28, 2020 | Window 1 |
| Aug 31, 2020 - Apr 28, 2022 | Window 2 |
| Apr 29, 2022 - Dec 29, 2023 | Window 3 |
| Jan 2, 2024 onward | Owner-only validation |

Exclude data and outcomes after December 29, 2023 from discovery, coverage checks, fitting and evaluation. Disclose prior exposure. Reveal all three windows together. Both base runs use the same development history and cannot serve as independent validation.

- **Chained.** Restart the candidate, control and SPY with equal cash in each window. For each portfolio, compound all within-window daily returns in order. Omit the two returns spanning window boundaries. Carry the relative wealth peak across resets. Sum the three windows' elapsed calendar days.
- **Continuous.** Start all three portfolios once with equal cash on January 2, 2019. Carry holdings, cash, strategy state and returns through December 29, 2023. Use the full elapsed duration and the same fit schedule.
- **Annualized lead.** For each portfolio, use the full path's compounded net growth factor (the product of the three window growth factors when chained). Compound annual growth rate (CAGR) is `growth factor ^ (365.25 / elapsed calendar days) − 1`. Lead in percentage points is `100 × (strategy CAGR − SPY CAGR)`.
- **Maximum relative drawdown.** Divide daily net strategy wealth by SPY wealth to get `R`. Report the largest value of `100 × (1 − R / running peak of R)`, including inception.

## Before testing returns

1. **Research before registering.** Spend substantial time comparing plausible economic explanations and reading original studies and contrary evidence. Check sample dates, data availability and whether the effect could survive weekly trading costs. Discard weak ideas before backtesting.
2. **Justify the simplest rule.** Explain who pays for the edge, why it could persist, when it should fail and what would disprove it. Derive the signal, direction, horizon and parameters from that reasoning. Do not generate random combinations, sweep parameters for winners or tune rules to past returns.
3. **Declare the origin.** For independent discovery, keep existing strategies and their results out of design. Check duplicates without revealing scores. For extensions, identify the frozen parent and isolate the change.
4. **Preregister the candidate and control together.** Record the thesis, sources, prior exposure, formulas, tie breaks, eligibility, missing-data treatment, sizing, trade rules, costs, dates, stresses, parameter variants and pass criteria. Pin data hashes and code versions. For learned models, predeclare expanding fits using only labels fully observed before each window.

Keep one cumulative ledger across agents, chats and campaigns. Allow **at most six selectable rules per campaign**. Count quick screens, abandoned variants and return-inspected changes. Log nonselectable controls, stresses, repeats and fixes separately. Without the ledger or authorized inputs, stop at design. Freeze the full slate before scoring, run each candidate's suite once and record all outcomes.

## Simulation rules

- **Portfolio.** Use free data and long-only US-listed stocks. Default to dated S&P 500 membership, including departures. No borrowing, leverage or intraday strategies. Hold **at most 20 stocks** across all sleeves combined. At rebalance, target **at most 6% per stock, at most 25% per sector and at least 3% cash**. Apply these limits to controls, stresses and validation. SPY is solely the benchmark and is exempt.
- **Data.** Require Strict price and corporate-action coverage. Check publication dates, amendments, identities, sectors and delistings. Never invent prices or recoveries. Retain eligible and usable counts for each rebalance. Verify at least one decision per window and a relevant event boundary with all later data removed. Inputs, ranks and targets must match.
- **Trading.** Default to $100,000 per portfolio at each cash start. Decide after the week's final exchange close, including the first week. Trade at the next regular open. Skip fills beyond the simulation end or a cash reset. Buy SPY at the open of session two of each simulation and hold.
- **Accounting.** Adjust shares for splits. Use fractional shares, zero cash interest and no taxes. Reinvest dividends at the ex-date close if still held, otherwise retain cash. Disclose reliance on same-session sale proceeds.
- **Higher costs.** Per side, charge 15 basis points of slippage, 1 basis point for fees and `100 × sqrt(min(1, order dollars / median daily dollar volume))` basis points of impact. Use up to 20 preceding sessions with at least 10 positive-volume observations, otherwise use 10 basis points of impact. Flag orders above 1% of recent median daily dollar volume.

## Additional evaluations

Agents may adapt these examples or design other tests for risks specific to the candidate's rationale, construction and live execution.

| Candidate characteristic | Possible evaluation |
| --- | --- |
| High turnover | Combine delayed fills with doubled trading costs |
| Fundamental signals | Simulate late filings and missing data |
| Momentum | Examine sharp market reversals |
| Holding or retention rules | Compare fresh starts with inherited holdings on the same dates |
| Concentrated exposure | Measure dependence on individual issuers or sectors |
| Machine learning | Check feature stability and overfitting across time windows |

Additional tests cannot replace or relax the four mandatory requirements. **Register any extra pass criteria before viewing evaluation results.** Treat later tests as exploratory and disclose all material weaknesses.

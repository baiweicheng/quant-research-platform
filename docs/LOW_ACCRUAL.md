# Low Accrual Sector Sampler

**Archived December 29, 2026.** Version 1.0.0 is hidden from the catalog. The instructions below describe its historical behavior. See the [current enhanced indexes](ENHANCED_INDEXES.md).

## Run and inspect a backtest

1. In **Research → Strategy library**, open **Low Accrual Sector Sampler → Backtest**. Select a historical S&P 500 snapshot with SPY and at least 252 earlier trading sessions.
2. To reproduce the continuous study, choose January 2, 2019 through December 29, 2023 with $100,000. Aperture uses Strict coverage, Higher costs and ex-date total returns. The original data does not have enough complete annual inputs for a 2017 start.
3. In **Backtest results → Why these stocks?**, select a decision to inspect the operating cash flow, consolidated net income, average assets, score, fiscal period, availability date and SEC accession for each selected stock.

The **Validation** tab supports standard trials with custom dates. The older preset starts in 2017 and applies different checks, so it is unavailable for this strategy. Historical qualification does not release reserved final-test dates.

## How the portfolio works

For each issuer, subtract consolidated net income from operating cash flow and divide by the average of opening and closing total assets. A positive score means operating cash flow exceeded earnings. Compare companies within their sector. Temporary swings in receivables or inventory can drive this score even when underlying profitability has not changed.

Use original annual 10-K values from one accession, available starting the next trading session after filing. Reject missing or conflicting inputs and fiscal periods more than 550 days old. At each weekly review, at least 95% of the dated membership must have complete inputs before combining share classes or applying the liquidity cutoff. Keep the more liquid share class.

The [sector sampler](SECTOR_BALANCED_INDEX_SAMPLING.md) allocates 20 slots according to estimated sector capitalization. It shortlists up to 18 large issuers in each sector with at least $20 million median daily dollar volume over 63 sessions. It equally weights holdings within each sector and limits targets to 6% per stock, 25% per sector and at least 3% cash. The optimizer considers same-sector swaps using 252 sessions of returns. It minimizes eight times estimated annual tracking variance less a 0.6% preference for retained weight and a rank preference applied to portfolio weights. The latter ranges linearly from +1% for the highest cash-flow score to -1% for the lowest, with ticker as the tie break and zero for a single candidate.

Decide after the last trading close of each week. Trade at the next open after the first review each month or an eligibility change. A research allocation review replays completed weeks from the covered history beginning in 2019 and carries forward the latest target between rebalances.

## Data and limits

The bundled [annual archive](../backend/aperture/low_accrual_through_2023.json.gz) contains public SEC annual observations through 2023, fallback fiscal share counts and historical symbol mappings checked against issuer IDs. The study supplemented Companyfacts with primary EDGAR statements. The archive is checked by SHA-256 before use. Its report rows contain fiscal end, first available session, accession, operating cash flow, group income, opening assets and closing assets. Share rows contain filing date, period end, accession, shares and assets.

For later dates, use **Data** to refresh SEC financial data and add dated sectors, then select the resulting snapshot. Aperture reads the pinned Companyfacts captures and ignores later filings and 10-K/A revisions for the accrual score. It accepts total operating cash flow or continuing and discontinued flows together, and group profit or net income without a separate minority income measure. The historical manual EDGAR repairs do not extend to new filings. Missing inputs can stop a run at the coverage check.

## Development evidence

The 2019-2023 continuous test returned 20.25% annualized after costs versus 15.77% for SPY, with 7.01% maximum relative drawdown and 33.27% absolute drawdown. The three linked cash starts led SPY by 4.06 percentage points annualized with 7.54% relative drawdown. The last window trailed SPY by 2.43 points. The simulator used same-session sale proceeds in 81 of 93 chained rebalances.

One additional session of execution delay produced 8.57% relative drawdown. This exceeded the original 8% stress limit. The owner requested retrospective scoring under the [revised protocol](../new_strategy_research_protocol.md), which allows up to 9% in each execution stress with at least one annualized point of outperformance. The strategy qualified on reused development data. The signal was also known from previous research. No independent later-period performance is claimed.

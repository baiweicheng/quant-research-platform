# Sector-Balanced Index Sampling

Sector-Balanced Index Sampling v1.0.0 is available in Research and [Paper](PAPER_TRADING.md#approvals-and-rebalance-timing). It selects 20 stocks to track SPY’s returns. Its Technical + fundamental category reflects both its market-price and return inputs and its SEC-filed issuer share counts.

## Stock selection

- Start with the dated S&P 500 roster and dated sector labels. Calculate issuer sizes from closing prices and SEC annual share counts, adjusted for known splits. Keep the more liquid listed class when two classes of an issuer are eligible for measurement. Give each eligible sector one position, then distribute the remaining positions and target weight according to estimated sector size and available capacity.
- Shortlist up to 18 large, liquid issuers per sector. Each must have 252 daily total returns available and median daily dollar volume of at least $20 million over the most recent 63 sessions.
- Start with eligible holdings and fill openings with the largest issuers. Try replacing stocks with others in the same sector when the swap improves estimated tracking of SPY over the last 252 sessions enough to justify the turnover. This uses how the stocks move together and with SPY.
- Weight stocks equally within their sector. Target no more than 6% in one stock or 25% in one sector and leave at least 3% in cash. Review weekly and trade at the next open after the first review of each month or when a holding’s eligibility or identity changes.

## Run a backtest

Select **Sector-Balanced Index Sampling** in Research and choose **Backtest**. Use a historical S&P 500 snapshot containing SPY and at least 252 trading sessions before the start date. The frozen research used **Strict** coverage, **Higher** costs and **Total-return research (ex-date)** dividend accounting.

For dates in 2024 or later, select a historical Research snapshot with original SEC financial captures and dated sector history through the end date. If needed, in **Data**, refresh SEC financial data and use **More refresh options → Add dated sectors**, then select the resulting snapshot. The standard Validation workflow can also register a protocol with the strategy’s frozen input settings.

## Development evidence

The three 2019–2023 windows earned 20.55% annualized versus 16.63% for SPY after Higher costs. The strategy led in all three windows. Its 8.0735% SPY-relative maximum drawdown exceeded the 8% development cap. The user approved proceeding under a one-time exception.

The SPY lead was 3.10 annualized percentage points with doubled costs, 3.46 with stock fills delayed one additional session, and 2.47 after removing Apple and Microsoft and reselecting. A continuous 2017–2023 replay led by 3.53 annualized points with 9.81% relative maximum drawdown. The pre-2024 figures describe development evidence. January 2024 onward is reserved for user validation.

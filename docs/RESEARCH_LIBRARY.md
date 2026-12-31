# Manage saved research

## Reset the research workspace

Open **Data → Workspace maintenance → Reset workspace** and review the counts. Type **RESET WORKSPACE** and choose **Reset permanently**. Cancel closes the preview without changing the workspace. Wait for background tasks to finish, and refresh the preview if the workspace changes before confirmation.

Reset clears downloaded, imported and practice datasets, backtests, allocation reviews, validation protocols and trials, research jobs, and disposable source captures and filing caches. Paper orders, plans, approvals, account history, connection settings and the saved watchlist remain. Any snapshot or membership capture linked to paper records stays available for the paper audit and leaves the research catalog. Minimal research-date markers preserve previously attempted periods. SQLite compacts the workspace after the deletion commits when possible.

## Delete selected records

Use **Manage saved research** in Research, Data, Portfolio → Research allocations, or Activity. Search by name, date, dataset or ID; filter a category; select one item or all shown items; then choose **Review deletion**. Backtests, dataset cards and frozen protocols also have a direct delete button.

The preview lists every affected item and the counts of snapshots, reports, protocols, validation trials and task records. Nothing is deleted until you check the acknowledgment and choose **Delete permanently**. **Keep items** closes the preview without making changes. Deletion cannot be undone; export anything you want to keep first.

## What can be removed

- Backtests and read-only allocation reviews, including their completed task record.
- Frozen validation protocols and their evaluations, trials and task records.
- A validation evaluation as a group, including all trials from that evaluation. Deleting its report does not restore an already consumed final test.
- Completed or failed research task history. Deleting an acquisition task record does not by itself delete the dataset it created.
- Dataset snapshots, with research that requires those inputs. A snapshot's required price parent cannot disappear beneath a retained combined snapshot; the preview includes that dependent snapshot too. Newer self-contained vintages can remain when an older provenance ancestor is removed. Shared price/filing blocks still needed by any retained snapshot are preserved.

Deleting a locked protocol retires its reservation; the preview explains this. A small record of previously attempted research dates remains even after deleting reports or protocols, so an explored period cannot be relabeled unseen. This marker retains dates and attempt identity, not deleted curves, trades or hypotheses.

## Protected records and concurrent work

Paper account history, plans, approvals, orders and account-connection records are excluded. A dataset used by a retained paper plan or pending paper input cannot be deleted here. Account replacement is separate from research cleanup.

Wait for background work before deleting its inputs. The service checks dependencies again inside the deletion transaction. If related research changed after preview, refresh the preview and review the new impact. Other research and shared inputs remain intact if a deletion is blocked or fails.

Deleted unshared data becomes reusable database space. The database file may not shrink immediately; deletion does not perform an automatic full-database rewrite.

## Apply the research corrections to new work

Research engine 0.4.0 allocates cash-constrained buy budgets across the full basket, rather than by ticker order. Existing saved results remain frozen.

New downloads and ordinary updates verify EPS share units against the source filing automatically. To refresh an existing snapshot without downloading prices again, use **Data → More refresh options → Refresh SEC filings & share classes**, then select the newly completed snapshot in Research. This is an optional repair, not a recurring second step. First verification reads historical SEC documents and can take longer; completed checks and captures are reused on retry. Coverage shows supported filing counts and exclusions. Earlier snapshots retain their original eligibility assumptions, with a warning when a new value-based run uses the legacy screen.

## Run several strategies together

The Research library lists nineteen choices in the order they first appeared in Aperture. New strategies go at the end. Version updates keep the original position. The strategy pickers preserve this order for eligible choices. The strategy category identifies technical, fundamental, macro, or combined inputs.

- [Recent Insider Investment](RECENT_INSIDER_INVESTMENT.md)
- [Sector-Balanced Index Sampling](SECTOR_BALANCED_INDEX_SAMPLING.md)
- [Anchor 10 + Satellite 10 with Buffer](ANCHOR_STRATEGIES.md)
- [Coverage-Capped Shareholder Yield Satellite](ANCHOR_STRATEGIES.md)
- [Backward-Elimination OLS Index Tracker](ANCHOR_STRATEGIES.md)
- [Buffered Shareholder Yield](ANCHOR_STRATEGIES.md#validating-the-combined-strategy)
- [Buffered Shareholder Yield - Faster Rotation](ANCHOR_STRATEGIES.md#faster-rotation)
- [Volatility-Filtered Enhanced Index](ENHANCED_INDEXES.md)
- [Low-Accrual Enhanced Index](ENHANCED_INDEXES.md)
- [Expected Shortfall Filtered Enhanced Index](ENHANCED_INDEXES.md)
- [Downside Semi-Covariance Enhanced Index](ENHANCED_INDEXES.md)
- [Patient Institutional Holders Enhanced Index](ENHANCED_INDEXES.md)
- [Volume Spike Enhanced Index](ENHANCED_INDEXES.md#volume-forecasts)
- [Trading Depth Enhanced Index](ENHANCED_INDEXES.md#volume-forecasts)
- [Volume Spike Enhanced Index - Quarterly refit](ENHANCED_INDEXES.md#quarterly-refits)
- [Trading Depth Enhanced Index - Quarterly refit](ENHANCED_INDEXES.md#quarterly-refits)
- [Extra-Trees Volume Spike Enhanced Index](ENHANCED_INDEXES.md#quarterly-ml-screens)
- [Quantile GBDT Tail-Risk Enhanced Index](ENHANCED_INDEXES.md#quarterly-ml-screens)
- [Share-Count Discipline Enhanced Index](SHARE_DISCIPLINE.md)

The two quarterly refits are experimental Research comparisons. Both missed three continuous performance checks. Select an original and its quarterly refit together in **New backtest** to compare them on identical dates. The original versions remain available with their original training schedules.

[Paper Settings](PAPER_TRADING.md) offers Faster Rotation, Backward-Elimination OLS Index Tracker, Sector-Balanced Index Sampling and Recent Insider Investment. Only Faster Rotation is available in [Live](LIVE_TRADING.md). Archived strategies stay out of the catalog and cannot start new runs. Aperture retains their implementations. A locked validation period can still be retired from **Research → Validation**.

In **Research → New backtest**, select one or more strategies, choose the shared dataset, dates, starting capital and accounting options, then choose **Run N backtests**. **Select all** includes every available strategy; larger catalogs also have search. Selection is preserved when search hides an item.

Historical research records remain available in the documentation for [Low Accrual Sector Sampler](LOW_ACCRUAL.md), [Downside-Beta Filtered Enhanced Index](DOWNSIDE_BETA_INDEX.md), [Open-Close Range Efficiency](PRICE_VOLUME_STRATEGIES.md), [Drawdown-State Buffer Widening](ANCHOR_STRATEGIES.md), [Balance Sheet and Stable Liquidity](BALANCE_SHEET_STABLE_LIQUIDITY.md), [Cash-Backed Sector Leaders](CASH_BACKED_SECTOR_LEADERS.md), [Liquidity and Payout Balance](LIQUIDITY_PAYOUT_BALANCE.md), [Liquidity and Volatility Rotation](LIQUIDITY_VOLATILITY_ROTATION.md), and [Sector Peer Catch-up](SECTOR_PEER_CATCHUP.md).

Activity names each strategy and shows its progress separately. Each run produces its own ordinary saved result for the existing comparison view. The local worker processes the queue in order to bound memory use. Repeated submissions reuse identical queued/running tasks. All selected inputs are checked together before anything is queued; final-test date reservations and other existing research safeguards still apply. Allocation reviews continue to use one strategy.

See the [archived weekly filing and payout strategies](ANNUAL_FILING_STRATEGIES.md) for their definitions and input preparation.

## Archived technical baselines

The three archived technical baselines use fixed indicator settings. They use daily closing prices to generate signals and trade at the next session’s open when the target allocation changes.

- **SMA Crossover (50/200)** enters when the 50-day simple moving average crosses above the 200-day average and exits when it crosses below. [Fidelity](https://www.fidelity.com/learning-center/trading-investing/technical-analysis/what-is-technical-analysis)
- **RSI Reversal (14, 30/70)** enters when Wilder’s 14-day RSI recovers above 30 and exits when it falls back below 70. [Charles Schwab](https://www.schwab.com/learn/story/identifying-trend-reversals-with-rsi)
- **MACD Crossover (12/26/9)** enters when the 12-day minus 26-day exponential moving average crosses above its 9-day signal line and exits when it crosses below. [StockCharts ChartSchool](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-indicators/macd-moving-average-convergence-divergence-oscillator)

Each stock’s signal uses split-adjusted prices. The first valid SMA or MACD relationship sets the starting stance. RSI starts in cash until an entry signal appears, and signal history before the backtest start can establish a long stance. Missing or unverified closing prices restart the indicator warm-up. Qualifying stocks share equal target weights within the platform’s position, stock, sector and cash limits, with ties resolved by ticker. Each baseline uses the same backtest metrics, costs and SPY buy-and-hold comparison as other Research strategies. Include SPY in an imported dataset to see the comparison.

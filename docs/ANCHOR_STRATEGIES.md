# Shareholder-yield portfolios and the OLS tracker

These four v1.0.0 strategies are available for Research backtests, weekly allocation reviews and Validation. [Paper Settings](PAPER_TRADING.md#approvals-and-rebalance-timing) also offers **Drawdown-State Buffer Widening** and **Coverage-Capped Shareholder Yield Satellite**. Anchor 10 + Satellite 10 with Buffer and Backward-Elimination OLS Index Tracker remain Research only.

## Weekly paper reviews

Choose one strategy under **Portfolio → Paper portfolio → Edit settings**. Both use **S&P 500 only**. Preparation checks the current roster, sectors and issuer identifiers and captures original annual SEC filings through the decision session. It applies the same publication cutoffs and stock rankings as Research. Paper preparation stops if market coverage is below 95% or fewer than 95% of eligible listings have complete annual inputs. The plan retains a reference to the captured filing evidence.

Drawdown-State starts with empty sleeves. Later reviews retain only stocks still held from each sleeve of the latest earlier completed review for the same account and settings. Coverage-Capped selects both sleeves afresh each week. Weekly recovery uses the original frozen targets. Review combined share-class exposure before approving any plan.

## Getting started

Choose a historical S&P 500 Research dataset with SPY. For dates after December 29, 2023, **Data → Update dataset** prepares dated sectors and the annual history required by the three shareholder-yield strategies. To keep prices frozen, use **More refresh options → Add annual filing signals** or **Refresh annual filing signals**. Select the new snapshot. The OLS tracker requires dated sectors and prices and can run independently of annual filing evidence.

Select **Research → New backtest** and allow at least 252 prior trading sessions for warm-up. The four strategies use Strict market coverage, ex-date total returns and Higher trading costs. They decide after the last exchange session of each week, including holiday-shortened weeks, and simulate orders at the next session's open. A midweek start waits until that week's last trading day. The SPY benchmark enters on the second session. Each backtest and Validation window resets its history. Allocation reviews replay completed weeks from the snapshot's default start.

All four use the shared allocator with up to 20 stocks, 6% per stock, 25% per sector and at least 3% target cash. **Different listed classes of one issuer can both be held.** GOOG and GOOGL together can reach 12% at rebalance. Actual weights can drift after trades.

## Three shareholder-yield portfolios

The anchor sleeve selects the largest stocks using the average of two percentile ranks. One ranks price times positive annual net income divided by positive split-adjusted diluted EPS. The other ranks median dollar volume over 63 sessions. Each anchor gets a weight multiplier of 1.24.

The satellite sleeve ranks non-anchor stocks below the initial anchor cutoff through size rank 150. Shareholder yield adds trailing 252-session ordinary dividends per share divided by price to the positive part of the decline in total assets as a fraction of opening assets. It requires positive dividends, positive annual net income and observed asset growth. The asset term is an indirect proxy for repurchases. Satellite stocks receive a multiplier of 0.64. Each sleeve permits five names per sector. Remaining size-ranked names are substitutes when needed.

- **Drawdown-State Buffer Widening** retains prior targets among the first 14 anchors by size and first 36 satellites by yield. When SPY closes more than 10% below its highest close over 252 sessions, those thresholds widen to 20 and 54. Fill to eight anchors and twelve satellites.
- **Anchor 10 + Satellite 10 with Buffer** uses ten stocks in each sleeve, retaining incumbents through ranks 16 and 40.
- **Coverage-Capped Shareholder Yield Satellite** selects eight anchors and twelve satellites afresh each week. Multiply yield by the smaller of 1 and annual diluted EPS divided by trailing dividends per share before ranking.

Original 10-K values are grouped by fiscal year-end and gated by the modeled next-session publication cutoff. Reports older than 550 days from fiscal year-end expire. Use current and beginning assets from the same accession. Diluted EPS is adjusted for subsequent splits. The historical archive uses the platform's lightweight EPS policy, including available combined basic/diluted and continuing-operations tags. Unequal share units without verified amounts, conflicting facts and unavailable fields stay missing. The missing market-cap or yield component receives percentile 0.35.

**Snapshot details → Annual filing signal coverage** reports the weakest weekly share of eligible listings with observed net income, EPS, asset growth and dividend history since January 2024. A loss or zero dividend is an observation, even when the strategy assigns the default rank. Incomplete evidence can still affect selections. Older snapshots with the first annual signal format require a refresh for these rules.

## Backward-Elimination OLS Index Tracker

At the first scheduled weekly decision of each quarter, select the top 150 members by 63-session median dollar volume. Keep complete 504-session daily total-return histories. Fall back to 252 sessions if fewer than 40 remain. At least 20 are required. Regress SPY returns on the stocks without an intercept. Recompute a ridge penalty of 0.0001 times the mean diagonal of the return cross-product matrix at each fit. Remove the lowest absolute coefficient times return standard deviation until 20 remain.

Clip coefficients to 0–6%, normalize to 97%, divide by the mean and floor the resulting scales at 0.05. Reuse the quarterly selection and scales for weekly rebalancing, checking membership and eligibility each time. Use the remaining complete pool in original liquidity order for substitutions.

## Data limits

The historical roster and sector labels come from dated research archives. Sector revisions can lag membership changes. Historical symbol aliases preserve dated issuer and sector information. The pre-2024 archive retains the evaluated mappings. Later history additionally resolves VMRK/EQR, SKYD/PSKY and ECHO/SATS by issuer ID. A listing without dated sector information or a full liquidity window is ineligible. A decision with less than 95% market coverage stops the run. Historical development results are internal evidence on previously examined dates. Validation results from 2024 onward remain for the user to evaluate.

# Shareholder-yield portfolios and the OLS tracker

The four v1.1.0 shareholder-yield strategies and the v1.0.0 OLS tracker are available for Research backtests, weekly allocation reviews and Validation. [Paper Settings](PAPER_TRADING.md#approvals-and-rebalance-timing) also offers **Drawdown-State Buffer Widening**, **Coverage-Capped Shareholder Yield Satellite** and **Buffered Shareholder Yield**. Anchor 10 + Satellite 10 with Buffer and Backward-Elimination OLS Index Tracker are Research only.

## Weekly paper reviews

Choose one strategy under **Portfolio → Paper portfolio → Edit settings**. All three use **S&P 500 only**. Preparation checks the current roster, sectors and issuer identifiers and captures original annual SEC filings through the decision session. The publication cutoffs and ranking formulas are the same as in Research, but Paper and Live capture their own inputs. A Research filing refresh does not change a trading plan. Research, Paper and Live require at least 95% of the full decision roster to have market history, labels, filing inputs and ordinary payout observations together. A 500-member roster requires 475 complete listings. Incomplete listings are excluded before ranking. In Paper and Live, open **Signals, filings & excluded stocks** for the frozen counts, size and yield ranks, baskets, targets, order instructions and exclusions. The plan retains a reference to the captured filing evidence.

Drawdown-State and Buffered Shareholder Yield start with empty sleeves. Later reviews retain only stocks still held from each sleeve of the latest earlier completed review for the same account and settings. Coverage-Capped selects both sleeves afresh each week. Weekly recovery uses the original frozen targets. Review combined share-class exposure before approving any plan.

## Getting started

Choose a historical S&P 500 Research dataset with SPY. **Data → Update dataset** prepares dated sectors and annual history for the four shareholder-yield strategies, including a review of historical filings through 2023. To keep prices frozen, use **More refresh options → Add annual filing signals** or **Refresh annual filing signals**. Select the new snapshot. The OLS tracker requires dated sectors and prices and can run independently of annual filing evidence.

Select **Research → New backtest** and allow at least 252 prior trading sessions for warm-up. The five strategies use Strict market coverage, ex-date total returns and Higher trading costs. They decide after the last exchange session of each week, including holiday-shortened weeks, and simulate orders at the next session's open. A midweek start waits until that week's last trading day. The SPY benchmark enters on the second session. Each backtest and Validation window resets its history. Allocation reviews replay completed weeks from the snapshot's default start.

All five use the shared allocator with up to 20 stocks, 6% per stock, 25% per sector and at least 3% target cash. **Different listed classes of one issuer can both be held.** GOOG and GOOGL together can reach 12% at rebalance. Actual weights can drift after trades.

## Four shareholder-yield portfolios

The anchor sleeve selects the largest stocks using the average of two percentile ranks. One ranks price times positive annual net income divided by positive split-adjusted diluted EPS. The other ranks median dollar volume over 63 sessions. Each anchor gets a weight multiplier of 1.24.

The satellite sleeve ranks non-anchor stocks below the initial anchor cutoff through size rank 150. Shareholder yield adds trailing 252-session ordinary dividends per share divided by price to the positive part of the decline in total assets as a fraction of opening assets. It requires positive dividends, positive annual net income and observed asset growth. The asset term is an indirect proxy for repurchases. Satellite stocks receive a multiplier of 0.64. Each sleeve permits five names per sector. Remaining size-ranked names are substitutes when needed.

- **Drawdown-State Buffer Widening** retains prior targets among the first 14 anchors by size and first 36 satellites by yield. When SPY closes more than 10% below its highest close over 252 sessions, those thresholds widen to 20 and 54. Fill to eight anchors and twelve satellites.
- **Anchor 10 + Satellite 10 with Buffer** uses ten stocks in each sleeve, retaining incumbents through ranks 16 and 40.
- **Coverage-Capped Shareholder Yield Satellite** selects eight anchors and twelve satellites afresh each week. Multiply yield by the smaller of 1 and annual diluted EPS divided by trailing dividends per share before ranking.
- **Buffered Shareholder Yield** selects eight anchors and twelve satellites. Rank satellites by coverage-adjusted yield for both new selections and incumbent retention. Keep anchors through size rank 14 and satellites through adjusted yield rank 36 within the pool. When SPY closes more than 10% below its trailing 252-session closing high, widen those ranks to 20 and 54. At exactly 10% the normal ranks apply. A dividend exceeding earnings lowers the score but does not force a sale.

Original 10-K values are grouped by fiscal year-end and gated by the modeled next-session publication cutoff. Reports older than 550 days from fiscal year-end expire. Use current and beginning assets from the same accession. Diluted EPS is adjusted for subsequent splits. A late daily record blocks use of its unverified share basis. Once published, its split takes effect in later decisions without making the late price eligible at its original cutoff. The historical archive uses the platform's lightweight EPS policy, including available combined basic/diluted and continuing-operations tags. Unequal share units without verified amounts, conflicting facts and unavailable fields stay missing. A valid loss or zero dividend can leave an economic score undefined. Such a score receives percentile 0.35.

**Snapshot details → Annual filing signal coverage** reports the weakest weekly share of the full decision roster with observed net income, EPS, asset growth and dividend history across the saved decision dates. Open **Review filing corrections and decision dates** to compare counts and export the source evidence. Earlier snapshots retain their original coverage periods. A loss or zero dividend is an observation, even when the strategy assigns the default rank. Special distributions, interest and returns of capital remain in economic cash flows and do not count toward ordinary yield. A paid distribution with unknown classification makes that payout history unavailable. Use **Update dataset** for older inputs. The first [v13 market update](HISTORICAL_COVERAGE.md#verified-corporate-actions-input-contract-v13) rechecks full history and preserves previous results.

### Recovering diluted EPS for a listed share class

SEC Company Facts can omit a value that the issuer reports only for a particular share class. Each Research annual filing refresh and new Paper or Live weekly preparation keeps any usable issuer-wide EPS first. If that value is missing, it can read EPS for the specific listing from the **original 10-K for that fiscal year**, not a comparative in a later filing or a restatement. It requires a reported net diluted (or explicitly combined basic-and-diluted) amount in USD per share, an unambiguous class on the filing's stock-class axis and the matching issuer, fiscal period and listing. The original publication cutoff and share-split checks still apply. Basic-only values, another class's EPS and inferred conversions do not qualify. If the original source is unavailable or the facts conflict, the fallback leaves EPS missing.

The fallback recognizes only the following 12 listings and the stated share identities. Follow each link to an example of the original evidence.

| Listings | Share identity and example |
| --- | --- |
| V | [Visa FY2016](https://www.sec.gov/Archives/edgar/data/1403161/000140316116000058/v-20160930.xml): Class A diluted EPS was $2.48; Class B's $4.09 is not V's EPS. |
| HSY | [Hershey FY2016](https://www.sec.gov/Archives/edgar/data/47111/000004711117000005/hsy-20161231.xml): ordinary common, not Class B. |
| STZ | [Constellation FY2016](https://www.sec.gov/Archives/edgar/data/16918/000001691816000075/stz-20160229.xml): Class A, not B. |
| DISCA, DISCK | [Discovery FY2016](https://www.sec.gov/Archives/edgar/data/1437107/000143710717000007/disca-20161231.xml): the issuer explicitly reported one value for common Series A, B and C. Do not substitute preferred shares or apply the mapping to WBD. |
| GOOGL, GOOG | [Alphabet FY2015](https://www.sec.gov/Archives/edgar/data/1288776/000165204416000012/goog-20151231.xml): Class A for GOOGL, Class C for GOOG. Their amounts can differ. |
| UAA, UA | [Under Armour FY2016](https://www.sec.gov/Archives/edgar/data/1336917/000133691717000017/ua-20161231.xml): the combined A/B amount for Class A (UAA), Class C amount for UA; post-[December 2016 ticker change](https://www.sec.gov/Archives/edgar/data/1336917/000133691716000116/november282016form8-k.htm) only. |
| ERIE | [Erie FY2016](https://www.sec.gov/Archives/edgar/data/922621/000092262117000008/erie-20161231.xml): Class A, not B. |
| BKR | [Baker Hughes FY2025](https://www.sec.gov/Archives/edgar/data/1701605/000170160526000007/bkr-20251231_htm.xml): Class A, only fiscal years starting on or after the [October 18, 2019 BKR ticker change](https://www.sec.gov/Archives/edgar/data/1701605/000095010319013957/dp114144_8k.htm). |
| KKR | [KKR FY2025](https://www.sec.gov/Archives/edgar/data/1404912/000140491226000007/kkr-20251231_htm.xml): common stock, only fiscal years starting on or after the [May 31, 2022 reorganization](https://www.sec.gov/Archives/edgar/data/1404912/000114036122021298/ny20004325x5_8k.htm). |

For BRK.B, the fallback does not derive an amount from Class A EPS or the share-class conversion ratio.

**To update a saved snapshot:** In **Data → More refresh options**, choose **Refresh annual filing signals** (or **Add annual filing signals** on a snapshot with none), then select the newly saved snapshot. No price data needs to be re-downloaded. The old snapshot, its counts and its saved runs stay intact. Under **Review filing corrections and decision dates**, each recovered value in the export identifies its listing, accession, fiscal period, availability cutoff and original XML source. The before/after counts use the same market inputs; they are not a comparison to a separately downloaded snapshot. A recovered value is not necessarily a newly eligible stock: missing payouts, market history, labels or another filing input can still exclude it. The full-roster denominator and 95% requirement are unchanged.

The anchor size input remains `price × issuer net income / diluted EPS`, a ranking proxy, **not the listed class's market capitalization**. Adding a verified observation can change ranks or targets even though the formula is unchanged. New weekly reviews capture the same class evidence independently of Research. Earlier trading captures are excluded from reuse. Existing plans and their recovery targets stay frozen.

## Validating the combined strategy

In **Research → Validation**, select **Buffered Shareholder Yield** and a prepared historical S&P 500 snapshot. Use a current v13 market snapshot with annual filings through the requested end date. Earlier snapshots may show only the parent strategies in the filing coverage list. The combined strategy uses the same coverage measure.

For the standard development split, start on January 3, 2017 and set the final test to start on January 2, 2024. Choose the final session covered by your inputs as the end date. Freeze the protocol and run development validation. The five trials cover the baseline, three forward windows and higher costs. Each starts without incumbents. Review any prior date exposure before choosing **Release final test once**. Release consumes the reserved test even if it fails. See [Validation](RESEARCH_VALIDATION.md) for date reservations.

## Backward-Elimination OLS Index Tracker

At the first scheduled weekly decision of each quarter, select the top 150 members by 63-session median dollar volume. Keep complete 504-session daily total-return histories. Fall back to 252 sessions if fewer than 40 remain. At least 20 are required. Regress SPY returns on the stocks without an intercept. Recompute a ridge penalty of 0.0001 times the mean diagonal of the return cross-product matrix at each fit. Remove the lowest absolute coefficient times return standard deviation until 20 remain.

Clip coefficients to 0–6%, normalize to 97%, divide by the mean and floor the resulting scales at 0.05. Reuse the quarterly selection and scales for weekly rebalancing, checking membership and eligibility each time. Use the remaining complete pool in original liquidity order for substitutions.

## Data limits

The historical roster and sector labels come from dated research archives. Sector revisions can lag membership changes. Historical symbol aliases preserve dated issuer and sector information. The pre-2024 archive retains the evaluated mappings. Later history additionally resolves VMRK/EQR, SKYD/PSKY and ECHO/SATS by issuer ID. A listing without dated sector information or a full liquidity window is ineligible. A decision with less than 95% market coverage stops the run. Historical development results are internal evidence on previously examined dates. Validation results from 2024 onward remain for the user to evaluate.

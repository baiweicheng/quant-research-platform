# Recent Insider Investment

Version 1.0.0 is available in Research and [Paper](PAPER_TRADING.md#approvals-and-rebalance-timing). Its Research release received a one-time exception to the contributor stress requirement.

## Run a backtest

1. Open **Data** and use a historical S&P 500 Research snapshot with SPY and at least 252 trading sessions before your start date.
2. For January 2024 onward, select **Update dataset** in Data. This prepares SEC annual share estimates, Form 4 purchases and dated sector labels in a new snapshot. Use **More refresh options** to add or refresh the insider inputs separately. If the job asks for original companyfacts, use **Refresh SEC financial data** and retry. If the Form 4 archive runs through an earlier date than prices, use the coverage date shown in Data.
3. Open **Research → Strategy library → Recent Insider Investment → Backtest** and select the resulting snapshot. To compare with the development setup, use $100,000, Higher costs, Strict coverage and ex-date dividend reinvestment. January 2024 onward is reserved for the user to backtest.

## Portfolio rule

The strategy reviews the historical S&P 500 weekly using sector and issuer labels published as of the review. It estimates capitalization from the latest eligible original annual share count with split adjustments. Eligible stocks need 252 prior price sessions and $20 million in 63-session median daily dollar volume. The most liquid eligible share class represents each issuer.

The portfolio allocates sector slots using estimated market value. Within each sector it normally shortlists the 15 largest eligible companies. A qualifying purchase is a recent direct acquisition of common or ordinary shares by an officer or director, reported on an original Form 4. The strategy ignores flagged trading plans and equity swaps. It sums purchases from the last 45 calendar days for each reporting owner and counts owners with at least $25,000 of qualifying purchases. The purchase score divides that amount by estimated market capitalization. Filings first enter the signal after the following exchange close.

The strategy combines the insider purchase rank at 60% and the size rank at 40%, retaining large benchmark anchors and giving incumbent holdings a two-rank buffer. It selects up to 20 stocks and weights them by the square root of estimated capitalization within each sector. Stock and sector targets are capped at 6% and 25%, with a 3% cash floor. The next regular open follows the first review of each month or an eligibility change. Between rebalances the portfolio holds existing positions.

Missing disclosures receive a neutral score. Older plan flags can be incomplete and the Form 4 purchase code includes some privately negotiated acquisitions. Historical sector labels can lag, and annual share estimates approximate market values. [SEC Form 4](https://www.sec.gov/files/form4.pdf) · [SEC-derived disclosure archive](https://huggingface.co/datasets/austin-starks/sec-ownership-disclosures)

## Evaluation

Across the three independently started 2019–2023 Higher-cost windows, the frozen portfolio returned 20.40% annualized versus 16.63% for SPY, with 7.80% SPY-relative drawdown and 31.87% absolute drawdown. Its annualized lead was +3.77 percentage points. It beat SPY in all three windows.

| Replay | Annualized lead vs SPY | SPY-relative drawdown |
| --- | ---: | ---: |
| Double modeled trading costs | +3.22 pp | 8.49% |
| Delay stock fills by one trading session | +3.20 pp | 8.91% |
| Reselect with Apple and Nvidia excluded | −1.10 pp | 14.29% |

The size-only comparison selected both companies at effectively the same target weights. The strategy still led the size-only comparison by 1.74 annualized points with both names excluded, while trailing SPY. All 22 tested parameter changes retained positive SPY leads. The development spans were reused for research. The January 2024 onward period was held out.

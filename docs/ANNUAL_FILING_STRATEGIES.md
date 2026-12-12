# Weekly filing and payout strategies

The six recipes appear in Research and Validation. Each keeps its own weekly targets and prior-target history. The five filing strategies use technical and fundamental inputs. Yield Stability After Left-Tail Repair uses daily prices, return paths and observed payouts. All six are Research only.

| Recipe | Signal |
| --- | --- |
| Undigested Earnings Improvement | Same-filing annual earnings improvement and weak returns after the filing became usable. |
| Two-Year Quality With Fragility Penalty | The lower profitability from two consecutive original annual filings, combined with low downside movement per dollar traded. |
| First Session After Holiday Quality | Filed profitability and relative performance on the first exchange session after a long calendar gap. |
| Fresh Earnings and Uncrowded Early Response | Same-filing earnings improvement, a recency weight, and muted dollar volume after a filing. |
| Earnings Recovery Without Crowded Dollar Flow | Reported recovery from nonpositive to positive annual earnings and less concentration in daily dollar volume. |
| Yield Stability After Left-Tail Repair | Stability of observed ordinary payouts and relative recovery after the stock’s large relative losses. |

Each recipe uses the dated S&P 500 cohort and one liquid listing per issuer, with ranks computed within each sector. The shared sampler targets 20 stocks, up to 6% per stock and 25% per sector, with at least 3% target cash. Decisions use information available at the exchange close plus 15 minutes. Fills use the next open. Backtests and Validation use Strict market coverage, ex-date total-return accounting and Higher modeled costs.

## Prepare the data

Choose a historical S&P 500 Research snapshot in **Data → More refresh options → Prepare annual filing signals**. This adds the dated sector archive and filing evidence to a new snapshot. Open **Snapshot details → Annual filing signal coverage** to see each strategy’s weakest weekly decision and count of decisions below 95%. Preparation checks coverage without running a backtest. Yield Stability can also use a Research snapshot with dated sectors alone. Pre-2024 filing evidence is bundled for repeatable development replay.

Choose the prepared snapshot for new Research or Validation runs. **Update dataset** carries this preparation forward when started from a prepared snapshot. You can rerun preparation after a source interruption. Earlier snapshots and results remain available.

## Filing provenance

Financial inputs retain the issuer CIK, original 10-K accession, fiscal dates and normalized availability. The cutoff for date-only SEC reports is close plus 15 minutes on the first exchange session after the filing date. The source acceptance time is retained separately. Standardized SEC Company Facts supply consolidated USD observations. When inputs are missing, Aperture can check the exact accession’s filed XBRL instance and verify eligible net income directly against the consolidated statement. Beginning assets must match the exact opening balance-sheet date. A comparison in a later filing does not supply the prior original for Two-Year Quality. Dated identity corrections resolve verified issuer mismatches without combining filings across distinct issuers.

The coverage check keeps the full eligible denominator. A missing or conflicting value stays unavailable and receives a neutral rank in a backtest. Strict market coverage and signal coverage measure different inputs. Newly listed issuers, missing disclosures and changing sources can affect future coverage. Check the selected snapshot before freezing a Validation protocol. [SEC EDGAR APIs](https://www.sec.gov/search-filings/edgar-application-programming-interfaces)

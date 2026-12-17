# Weekly filing and payout strategies

These six Research recipes are archived. Each keeps its own weekly targets and prior-target history. The five filing strategies use technical and fundamental inputs. Yield Stability After Left-Tail Repair uses daily prices, return paths and observed payouts.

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

When a filing recipe is available in Research, **Data → Update dataset** adds or refreshes the dated sector archive and filing evidence for a historical S&P 500 snapshot. It also carries forward filing preparation already used by that snapshot family. **More refresh options** can add or refresh annual filing signals separately. **Snapshot details → Annual filing signal coverage** shows the weakest weekly decision and the count of decisions below 95% for available strategies. Yield Stability can also use a Research snapshot with dated sectors alone. Pre-2024 filing evidence is bundled for repeatable development replay.

## Filing provenance

Financial inputs retain the issuer CIK, original 10-K accession, fiscal dates and normalized availability. The cutoff for date-only SEC reports is close plus 15 minutes on the first exchange session after the filing date. The source acceptance time is retained separately. Standardized SEC Company Facts supply consolidated USD observations. When inputs are missing, Aperture can check the exact accession’s filed XBRL instance and verify eligible net income directly against the consolidated statement. Beginning assets must match the exact opening balance-sheet date. A comparison in a later filing does not supply the prior original for Two-Year Quality. Dated identity corrections resolve verified issuer mismatches without combining filings across distinct issuers.

The coverage check keeps the full eligible denominator. A missing or conflicting value stays unavailable and receives a neutral rank in a backtest. Strict market coverage and signal coverage measure different inputs. Newly listed issuers, missing disclosures and changing sources can affect future coverage. [SEC EDGAR APIs](https://www.sec.gov/search-filings/edgar-application-programming-interfaces)

## Historical filing corrections in 0.22.0

**Data → Update dataset** also checks earlier original filings for the historical S&P 500 series. To keep prices frozen, use **More refresh options → Refresh annual filing signals** or **Add annual filing signals**. This works even for a snapshot ending in 2023. Acquisition uses the existing [SEC submissions and Company Facts](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) cache and filing-document recovery. A refresh can take longer over a large history.

A correction replaces an entire matching original filing only in the new snapshot. The issuer, accession, filing date, fiscal end, currency and publication cutoff must agree. Conflicts or loss of existing facts keep the bundled row. Saved results retain their old data. The publication cutoff models when an original filing became usable. A later data repair does not prove that the corrected extraction was historically available.

Open **Snapshot details → Review filing corrections and decision dates**. The before and after counts use identical market inputs, changing only the matching bundled filings. Filter to affected dates and export the coverage, original and corrected fields, skipped reasons, source URLs and fingerprints. An input change can affect ranks even if coverage is unchanged. These counts do not estimate a change in returns.

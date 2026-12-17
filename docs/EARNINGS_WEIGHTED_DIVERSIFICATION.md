# Earnings-Weighted Diversification v1.4.0

Earnings-Weighted Diversification is a weekly, long-only US equity strategy available in Aperture Research and Paper Settings. It allocates 35% of its target budget to an earnings-weighted stock basket and 32.5% each to the existing Liquidity and Volatility Rotation and Payout Stability rules.

## Weekly decisions

Beginning with Aperture 0.22.0, weekly backtests, weekly Validation trials and Research allocation reviews wait for the first completed exchange week. For a Tuesday start in an ordinary week, Friday is the first decision and Monday is the first possible purchase. The opportunity-cost benchmark buys SPY on Wednesday. A holiday can move either date. No midweek selection enters the incumbent history. Earlier saved runs can have a midweek initial portfolio. The separate monthly sensitivity trial uses its own schedule.

At least 95% of the original roster must have complete inputs across all three sleeves together. Each sleeve also requires 95% usable inputs in its applicable liquidity pool. A missing stock shared by multiple sleeves counts once in the joint check. Nonpositive reported earnings and genuine nonpayers count as observations. If missing data could explain an empty sleeve, the decision stops. If data are complete but no stocks qualify, the sleeve's unused share of the investment budget remains in cash even when the 20-stock limit binds. Earlier results retain their original rules. Paper and Live require independent settings and approvals for this version.

- Screen the decision-date S&P 500 roster for positive comparable income in an original SEC annual or quarterly filing available before the decision date and at most 150 days old. Require 253 timely sessions and at least ten positive-volume days in the latest 20 sessions.
- Keep the most liquid eligible share class per issuer, measured by median dollar turnover over 63 sessions. Among the 100 most liquid issuers, rank annualized filed net income and add 0.10 percentile units for names in the previous earnings basket. Select up to 30 issuers with at most six in a sector. Set relative weights by the square root of annualized filed earnings. [Fundamental indexation research](https://doi.org/10.2469/faj.v61.n2.2718)
- Form the two existing baskets independently. Combine the three proposals and merge share classes by issuer. Select up to 20 stocks by their combined proposals, using eligible names from sectors with available capacity when needed. Reallocate the available budget across the selected names when the position limit clips the combined basket. Cap any issuer at 6% and any sector at 25%, with a 3% target cash floor. Retain continuing close weights within 15 basis points of target when the caps allow. Use the final close of each exchange week and execute at the next session's open.

In a saved backtest, expand **Why these stocks?** to see each sleeve's proposed contribution and the final target after position and sector limits.

## Paper settings

Select **Earnings-Weighted Diversification · v1.4.0** in **Portfolio → Paper portfolio → Edit settings**. Research and Paper use the same allocation policy with up to 20 stocks, a 6% stock cap, a 25% sector cap and a 3% cash floor. Paper preparation applies the saved policy and reconciled closing weights. It carries each sleeve's prior targets forward from the latest completed review under the same account and settings. The first review under a new configuration starts with no prior sleeve targets. Trading version 1.4.0 requires settings and approval matching that version, account and policy. Manual mode also requires approval of each prepared rebalance.

## Backtests and prior qualification

New Research backtests use the 20-position policy of v1.4.0. Saved results keep their original settings. Version 1.0.0 used an 80-position default and v1.1.0 used 25. The qualification below applies to v1.0.0.

The original v1.0.0 protocol froze S&P 500 capture `e4e8e404174a4b277f729c75`, January 2, 2024 through November 27, 2026, $100,000, Higher costs, Strict coverage and ex-date total return. Its historical comparison rules used a positive net lead versus buy-and-hold SPY and a maximum 6% drawdown of the daily strategy-to-SPY net wealth ratio. Development used reused dates ending December 29, 2023. Earlier studies exposed the historical comparison dates for related strategies. Historical roster and sector classifications are partly reconstructed.

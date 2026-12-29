# Downside-Beta Filtered Enhanced Index

**Archived December 29, 2026.** Version 1.0.0 is hidden from the catalog. The instructions below describe its historical behavior. See the [current enhanced indexes](ENHANCED_INDEXES.md).

## Run and inspect a backtest

1. In **Research → Strategy library**, open **Downside-Beta Filtered Enhanced Index → Backtest**. Select a historical S&P 500 snapshot with SPY and at least 252 earlier trading sessions.
2. To reproduce the continuous study, choose January 2, 2019 through December 29, 2023 with $100,000. Aperture uses Strict coverage, Higher costs and ex-date total returns.
3. In **Backtest results → Why these stocks?**, select a decision to inspect each surviving stock's trailing 252-session downside beta, sector rank, number of negative SPY sessions, predicted tracking error, shrinkage factor, and target weight. Screened-out issuers appear in exclusions with their downside beta and sector.

## How the portfolio works

At the first weekly close of each calendar month (or on an intermediate weekly close if a held stock leaves eligibility, loses its dated sector/issuer label, becomes blocked, or is excluded):

1. Keep dated S&P 500 members with valid dated GICS sector and CIK, strict ex-date price/corporate-action history over 252 sessions, positive volume on the decision session, at least 10 positive-dollar-volume observations in the trailing 63 sessions, and at least $20 million median 63-session dollar volume. At least 95% of dated members must have valid price, sector, and issuer inputs.
2. Compute each stock's **downside beta** strictly on negative SPY total-return sessions inside the trailing 252 sessions (requiring at least 20 negative SPY sessions; Ang, Chen & Xing 2006).
3. Deduplicate share classes to one listing per SEC CIK, preferring an active incumbent listing and otherwise choosing the highest 63-session median dollar volume (tiebreak: ticker ascending).
4. Within each GICS sector with at least four usable issuers, exclude the bottom `floor(0.30 × n_s)` issuers with the **highest** downside beta (tiebreak: ticker ascending). This negative screen follows Stambaugh, Yu & Yuan (2012): avoiding high crash-sensitivity losers in a long-only portfolio rather than chasing extreme positive alpha outliers.
5. On the surviving pool, solve a zero-alpha two-stage Ledoit-Wolf (2004) analytic diagonal-shrinkage Enhanced-Index QP minimizing `0.5 w^T Sigma w - c^T w + (0.0017 / 10) ||w - w_prev||_1` subject to up to 20 stocks, at most 6% per stock, at most 25% per sector, and at least 3% cash. Trade at the next regular session open.

## Data and limits

No SEC financial statements are required — only historical S&P 500 membership, dated sector/issuer revisions, and split/dividend-adjusted daily OHLCV bars for stocks and SPY. For dates after 2023, add dated sectors to the Research snapshot in **Data** (automatically included by **Update dataset**).

## Development evidence and exception

Under [new_strategy_research_protocol.md](../new_strategy_research_protocol.md) (`47df57e`), this candidate (`f4_avoid_downside_beta` in Campaign F of the 30-candidate December 29, 2026 search) passed **12 of 13** checks on reused `2019-01-02..2023-12-29` Higher-cost data:

- **Chained base (`W1–W3`):** `22.40%` vs `16.63%` SPY (`+5.77 pp/yr`, `5.38%` max relative drawdown, window leads `+2.58 / +12.06 / +2.75 pp`, `229.3%/yr` turnover).
- **Continuous base:** `17.71%` vs `15.77%` SPY (`+1.94 pp/yr`, `6.41%` max relative drawdown, `202.3%/yr` turnover) — **missed the `+2.00 pp/yr` hurdle by `0.06 pp`.**
- **Matched zero-alpha unscreened control:** `+1.47 pp/yr` (`10.26%` RelDD) chained and `+1.66 pp/yr` (`10.26%` RelDD) continuous.
- **Stresses (chained):** Double costs `+4.90 pp/yr` (`5.63%` RelDD); +1-session delay `+4.39 pp/yr` (`6.92%` RelDD); exclude top-2 contributors (`AAPL`, `MSFT`) `+2.71 pp/yr` (`8.08%` RelDD, report only).
- **Sensitivity (`±15%` OAT):** `14/14` variants beat SPY (median `+3.75 pp/yr`, RelDD `5.21%–8.37%`).

Released for Research only under a one-time owner exception to the continuous `+2.00 pp/yr` hurdle. The `+3.83 pp/yr` gap between chained and continuous results reflects holding-path dependence across window resets / L1 turnover anchoring, and turnover (~`202–229%/yr`) relies heavily on same-session sale proceeds in simulation. No post-2023 performance validation or trading authorization is claimed.

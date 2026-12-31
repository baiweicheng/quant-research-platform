# Reproducible research validation

Research → Validation freezes a hypothesis, one strategy version, an immutable dataset fingerprint, engine version, capital and allocation policy. The combined portfolio allows up to 20 stocks, a 25% sector cap and a 3% target cash floor. The [new strategy research protocol](../new_strategy_research_protocol.md) requires a 6% combined target cap per issuer for new registrations, including validation. Earlier recipes retain their own rules and may cap each stock separately. Check the selected version's definition. Keep at least 252 development sessions and 63 final-test sessions, with earlier signal warm-up history in the same snapshot. A meaningful hypothesis is recorded before the final result.

The custom plan starts with five development trials covering the full development baseline, three consecutive forward evaluation windows with expanding prior history and a 10 bps increase in base slippage with the same fee allowance and order-size adjustment. Fixed-construction strategies such as the [combined drawdown buffer and coverage rule](ANCHOR_STRATEGIES.md#validating-the-combined-strategy) keep their allocation limits and schedule. Other strategies add three trials with a 3% stock cap, 15 positions and an alternate rebalance schedule, respectively. The baseline and final test use the recipe's own cadence. The alternate is monthly for weekly recipes and weekly for Profitable Liquidity Leaders. Forward windows keep the recipe fixed and begin from cash. All runs retain curves, fills, historical decisions, filing components and exclusions. Inspect and export each trial with the same chart periods and audit as ordinary backtests.

New protocols using the standard January 2017 through December 2023 development period reserve 2017–2018 for design and divide 2019–2023 into the three forward scoring windows by exchange session count. Custom development periods divide their second half into three forward windows. Existing protocols use the dates saved when they were frozen.

## Optional robustness plan

In **Research → Validation**, choose a historical snapshot, a strategy and **Robustness**. Write the hypothesis before freezing. Keep sufficient warm-up data before 2017 and check that the snapshot has the inputs needed for the eventual final test. The preset fixes Strict coverage, Higher costs and ex-date dividends. It reserves January 2024 through the snapshot end for a separate, one-time release.

The development job saves the seven-year baseline and the ordinary additional 10 bps trial. It scores three independent forward windows covering 2019-2023, using 2017-2018 for design. It starts each window with the same capital and compounds returns within windows, ignoring cash resets between them. Results appear together after completion. A failed suite can be retried. Inspect the frozen settings and each saved trial.

- The base strategy needs at least a 2 percentage point annual lead over SPY and at most 8% relative drawdown. The scorecard also reports absolute drawdown, the worst annualized spread, winning windows and information ratio.
- Each stress replay must finish ahead of SPY. The first doubles fees, slippage and liquidity impact for both portfolios. The second delays strategy execution one additional session with unchanged benchmark timing. The third removes the two issuers with the highest combined dollar gains across the base windows and repeats selection. Issuer grouping uses dated filing identifiers where available.
- Registered strategy parameters vary individually by about 15%, rounded to distinct feasible values. At least half of these variations must beat SPY and the median annual lead must retain at least half the base lead. These trials measure sensitivity. They never change the selected recipe.

The checks are diagnostic. Review data quality, earlier exposure and the thesis independently. Only the user can release the final period. That test uses the original settings and reports a positive lead and the 8% relative drawdown check. Running validation grants no trading permission.

## Final period

The final test is reserved by calendar dates across snapshots and strategies in this workspace. Ordinary queued backtests cannot overlap a locked reservation. Development validation finishes before an explicit final release. Release is atomic and consumes the final test even if interrupted or failed; it cannot be run again under that protocol. Further tuning needs a new protocol and new unseen data. A protocol can be retired without deleting its record to lift its reservation.

A queued or running validation blocks a new final test that overlaps the dates of its development or final phase. Wait for it to finish or choose different dates. The worker rechecks existing reservations before running validation.

After an engine version change, saved trials remain available. To continue an unfinished study on the new version, create a new protocol. Retire the old protocol first if you need to release its locked dates. Previously explored dates stay explored.

Earlier overlapping backtests and validation trials mark the final period as previously explored. This includes queued backtests and failed or interrupted attempts. A validation attempt with no matching trials counts once. When matching trials exist, each counts once and the job adds no extra count. Records deleted before 0.30.1 may still count both because the archive lacks the link between them. The registry cannot detect outside research or data already inspected elsewhere. Multiple comparisons and repeated searching still inflate the chance of false discoveries. These records establish neither statistical significance nor trading approval.

The workflow follows chronological evaluation principles described in [TimeSeriesSplit](https://scikit-learn.org/stable/modules/generated/sklearn.model_selection.TimeSeriesSplit.html). Trial-count disclosure addresses the selection-bias concern in [Bailey and López de Prado, The Deflated Sharpe Ratio](https://www.davidhbailey.com/dhbpapers/deflated-sharpe.pdf); this implementation does not claim to implement that statistic.

Validation cannot repair fixed-list survivorship, missing departed-security returns, current classifications, annual-only fundamental coverage, ticker/share-class history or modeled publication timing. Those limits remain in the [input contract](RESEARCH_CONTRACT.md). Research results inform a separate strategy-version/environment/policy approval decision; they never activate trading.

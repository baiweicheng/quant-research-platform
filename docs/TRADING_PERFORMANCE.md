# Monitoring trading performance

**Overview** opens on Live. Switch to Paper to see the same summary for simulated trading. If Live has no snapshot, the page says so. A workspace without either account shows research planning capital. The latest broker value can differ from the last completed close. Use **View performance** to keep the selected account and period while opening the detailed report.

**Performance** brings the six views together. Switching accounts clears any selected plan. Live and Paper keep separate histories, cash, orders and approvals. Refresh the relevant portfolio to update broker records. Model comparisons, attribution and opening-price breakdowns can fetch market prices on request. The monitoring controls cannot submit orders.

## Trading evidence

In **Performance → Returns**, expand **Sources, cash flows & comparison** for the selected account. **Export account history** includes daily equity and the time and status of any cash observation. **Export trading evidence** downloads private JSON with review and recovery identifiers, targets, instructions, order changes, available activities, positions and split evidence. Keep these files private. Research reset preserves these records in the workspace.

The running worker checks for a missing observation each minute after the exchange close, including early closes. It makes up to three read attempts per connected account that day per worker run. A full account refresh also saves a snapshot. The first reading within 15 minutes of the close can supply observed cash. A later reading is labeled delayed. If the worker was offline, a future day's positions cannot fill the gap. The snapshot time records when Aperture checked the account. Broker marks can differ from official closing prices.

Unobserved cash and unverified receivables are null. A measured zero stays zero. The unexplained balance is observed equity less cash and marked positions when available. Spendable cash reflects policy reserves and estimated unsettled sales. Daily returns continue to use the broker equity series.

Receipt changes and revisions are retained in observation order. Older orders begin with their last saved receipt at upgrade. Earlier unobserved transitions cannot be reconstructed. Match activities by ID and follow the plan and client references. Revisions of an activity and cumulative successor quantities can describe the same shares. Adding them would overstate trading.

## Returns

Start with the dates and coverage. Account tracking begins at the first captured funded close. The strategy line uses account results since the close before the earliest confirmed fill in the latest continuous run of a strategy version. A prepared switch alone does not restart this line. Prior holdings and cash can still affect it.

Investment gain equals ending equity less opening equity and net external funding after the opening close. A deposit increases equity without counting as investment gain. The return compounds daily changes after removing external flows at the close, so intraday funding makes it an estimate. The SPY comparison uses matching total returns. A percentage point (pp) is the difference between two percentages.

**Compare returns** shows the account, saved target model and SPY over matching dates. Check for shorter model history, unsubmitted plans, missing reviews and the Paper sensitivity without dividends. Read the [model assumptions](PAPER_TRADING.md#account-performance-diagnostics) before interpreting a gap. Open **Sources, cash flows & comparison** to inspect notices and export the account history.

### What explains the gap?

Open **Compare returns** and select a period. Contributions are percentage points of the account return minus the model return on the same dates. Positive values favored the account.

- **Fill prices** compare actual buys and sells to the opening print on their fill date. Price effects already include slippage.
- **Missed and partial orders** capture differences in exposure to those stocks, including deferred buys and any recovery fills, up to the next model rebalance. For the remaining stocks, **cash exposure** values the difference in invested weight at the model basket’s return. **Other weight differences** capture the remaining stock mix.
- **Dividend difference** compares posted cash with ex-date model income. Paper omits dividend credits. Posted fees, interest and other recognized cash entries use the account history. Deposits and withdrawals are external flows.
- **Unexplained** is the remainder after daily contributions are compounded over the selected period. Timing, broker marks and incomplete evidence can matter. Displayed numbers may round.

Refresh the account if the breakdown is unavailable. Missing fill details, unresolved orders or conflicting listing evidence can leave the comparison visible without a breakdown.

## Calendar and Risk

Switch the calendar between account return and differences against SPY or the model. Select a month to inspect its weeks, executions and stock contributors. Months use the prior close and weeks are clipped to the selected month. Asterisks mark partial periods or gaps. Only complete months with matching benchmark data count toward the win rate.

Risk shows current and worst declines, time below peak, recovery dates and the rolling 13-week lead. Relative declines measure the fall from a peak in account growth divided by SPY growth. Selected-period peaks reset at the starting close. The strategy comparison uses the tracked strategy interval. Rolling returns use the last close on or before the date 13 weeks earlier. Volatility and tracking error use sample deviations of daily returns and daily return differences, respectively, scaled by the square root of 252 after at least 20 observations. Missing closes suppress dependent figures.

## Attribution

Check the dollar reconciliation before ranking winners. Starting shares are rebased to the starting close. Actual trades use average cost within the period, including shares later sold. These figures describe investment results, not tax lots. Sector totals use saved classifications. Stock return contributions divide daily price gains by prior equity and multiply by cumulative account growth through the prior close before summing across days.

Posted dividends, fees, interest and other cash are separate. Unexplained includes unavailable components, pricing and timing differences. Actual fill prices already affect gains. The estimated cash weight uses equity less marked holdings. The approximate cash effect sums the negative of each prior close's cash weight times SPY's next daily return, before interest or compounding. Neither the cash estimate nor execution comparisons are deducted again.

Reconstruction needs a saved starting portfolio, consistent listing identities, dated [broker activities](https://docs.alpaca.markets/us/docs/account-activities) and verified market prices. Refresh the account to populate fill details for older records within the broker retrieval window. A shorter period may help if evidence is missing. Both `SSP` and `SPLIT` require a verified split factor for the same symbol and date. Reconstruction applies the price record's factor once. Missing factors, unsupported actions, contradictory receipts or holdings can leave the stock breakdown unavailable.

## Execution

Each weekly decision groups original and remaining-trade plans. A missing review can predate trading. It differs from a hold or a skipped plan. Unverified weeks are excluded from cost totals. Counts describe instructions, including retry instructions. Positive reference differences are adverse on either side. Basis points divide aggregate dollar differences by filled reference value and multiply by 10,000. Gross turnover sums buys and sales relative to each plan's starting equity. Drift is half the total absolute difference in cash and position weights at the last verified plan's marks.

An unsubmitted recovery draft leaves the earlier execution totals intact. A potentially submitted order with an unknown outcome still requires reconciliation. When prices and share counts straddle a split, Aperture converts the reference price and starting shares to the execution units using verified daily factors. Refresh Performance after the execution close. Until units can be verified, confirmed fills and turnover remain visible while affected cost, drift and allocation comparisons are unavailable. Up to four batches are checked per refresh.

**Load opening prices** separates reference-to-open moves from open-to-fill costs for matched individual fills. Open-to-fill costs can include delays. Check match counts before comparing these figures to weekly totals. Open a [saved execution report](PAPER_TRADING.md#cash-stress-test-and-execution-report) for receipts and weights. The model gap can also reflect cash, missed trades, dividends or fees.

## Compare

Compare requires the same confirmed strategy version and overlapping, complete trading sessions. Both lines begin at zero return. Check differences in starting equity and holdings, last available close, execution and targets. Allocation differences use the latest common execution date in the period, at each plan's own reference marks. Account balances are never pooled. [Paper execution is simulated](https://docs.alpaca.markets/us/docs/paper-trading) and omits dividend credits. Live equity reflects posted income and charges.

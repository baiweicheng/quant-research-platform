# Manual Alpaca Live trading

Live uses real money. Paper remains available in the same app. Each account has its own strategy, approvals, holdings, history, orders, stop controls and reconciliation. Overview defaults to Live and offers a Paper toggle. [Performance](TRADING_PERFORMANCE.md) brings both accounts’ reports together. Check the environment label before acting.

## Connect on your Mac

1. Start Aperture with **Launch Aperture.command**. Keep it local. Do not expose the local service to a network or a public URL.
2. Keep your existing Paper keys and SEC contact in the ignored `.env` file. Check the shared data connection in **Data**. Those credentials are still needed for market and filing acquisition.
3. Open the [Alpaca dashboard](https://app.alpaca.markets/) and select your dedicated Live brokerage account. Generate its API key ID and secret. Alpaca [displays the secret once](https://alpaca.markets/learn/api-key-security-best-practices-for-alpaca-builders). Keep both private.
4. Open **Live → Live API credentials**. Enter both values directly and choose **Verify & save Live keys**. Allow macOS Keychain access when prompted. The backend checks the Live account, stores the pair in Keychain and queues a read-only refresh. It does not change your broker settings, fund the account or submit orders.
5. Verify the account suffix, account value, cash, buying power, holdings and outstanding orders against Alpaca. To rotate keys, use **Replace keys for the same account**. The workspace binds to the first Live account. Another account cannot inherit its approvals. Revoke compromised credentials at Alpaca.

## Review and submit

Check [weekly readiness](PAPER_TRADING.md#weekly-readiness) on Overview before preparing. The panel shows stored evidence and the next action. Live preparation and order confirmation remain manual.

- Select the strategy and save Live settings. The only Live choice is [Buffered Shareholder Yield - Faster Rotation v2.0.0](ANCHOR_STRATEGIES.md#faster-rotation). Earlier choices remain in saved history. If an old selection is unavailable, reconcile outstanding orders and use **Edit settings** to select Faster Rotation. Saving does not grant trading permission.
- After the final trading session's data becomes available and before the next regular open, prepare the weekly review. Inspect eligibility, exclusions, target weights, quantities, dollar limits and projected cash. Check Activity for failures. You can stop here without approving anything.
- For an account you intend to trade, refresh the account, review the policy and record the rationale, typed Live strategy/version phrase and acknowledgment. A Paper approval never grants Live permission. The approval binds the strategy version, policy, universe and account.
- Review the specific frozen batch, acknowledge the risks and type the displayed **STAGE LIVE** phrase including the review code. **Submit real orders to Alpaca** sends the orders immediately for the next regular session. Live has no automatic submission mode.
- Keep Aperture open until the full batch is confirmed accepted. Orders are sent separately. A partial failure can leave accepted orders at Alpaca. Closing the app, stopping future submissions or revoking approval does not cancel those orders. **Stop & cancel Aperture orders** requests cancellation of Aperture's outstanding orders in that account. Check cancellation and fills directly at Alpaca if uncertain.
- Refresh after execution. Reconcile every outstanding or uncertain order before another review. Never resend an unresolved order. Review remaining trades only after reconciliation and give a new batch confirmation. Check for a negative cash warning and its timestamp. A stale or unavailable check cannot establish that a debit has cleared.

If capacity prevents staging all intended purchases, review funding and prepare a fresh full plan. A remaining-trades review cannot recover a Live plan with deferred buys. Once capacity is available, verify both sides of the new plan and confirm the batch separately. A prepared recovery after an interruption has its own staging cutoff on Overview.

A held index member missing required annual inputs stops preparation. Resolve the named input before trying again. Sector limits are checked throughout staging. When a broker replaces an order, refresh to reconcile the verified successor and any original partial fills. Conflicting or incomplete evidence can block another review. [Trading evidence](TRADING_PERFORMANCE.md#trading-evidence) keeps the observed receipt changes and available executions for the selected account.

## Weekly plan diagnostics

### Live dry run

After preparing a weekly plan with orders, go to **Live → Weekly review → Live dry run → Check plan**. This optional check uses the connected Live account. You can run it before strategy approval. It reads broker information without approving, submitting, canceling or reconciling orders.

Review the items at the top first. The seven checks cover account changes and open orders, order limits, funding, eligible listings, the next opening and cutoff, the cancellation worker and strategy approval. The result shows when it ran and the reported buying power. Use **Check again** if the snapshot is stale or circumstances change. Resolve discrepancies separately via the account refresh. A pass cannot guarantee acceptance or fills. The existing confirmation and submission checks still apply.

### Account performance

Open **Performance → Live → Returns** for [drawdown versus SPY and the model portfolio comparison](PAPER_TRADING.md#account-performance-diagnostics). The model uses Live plans and Live account history. It reads prices through the shared market data connection. Its ideal opening fills cannot reproduce actual fees, interest or execution prices.

### Plan reports

Open **Weekly review → Why the portfolio changed** for the evidence behind changes since the prior completed review. **Current positions → Portfolio drift** compares the full account snapshot with the last completed targets. [Weekly reports and calculations](PAPER_TRADING.md#weekly-changes-split-checks-and-drift)

**Live → Weekly review** shows a cash stress test and links to the [execution report](PAPER_TRADING.md#cash-stress-test-and-execution-report) in **Performance → Live → Execution**. Check the reserve and potential debit before submission. After the regular session, refresh to see confirmed fills, differences from reference prices, incomplete orders and reconstructed weights. Inspect remaining-trades reviews separately. Opening these reports never stages orders or changes a limit. Verify unresolved fills and actual cash directly at Alpaca.

## Replacement orders and rejections in 0.23.1

At startup, Aperture checks each environment separately for earlier replacement receipts without a verified terminal chain. An old cancellation confirmation can reopen. A **Replacement unresolved** warning includes the broker reference. Check the linked orders and fills in the matching Alpaca account and refresh. A missing link, unavailable broker response or open successor keeps the warning active. **Stop & cancel Aperture orders** never grants cancellation rights over a linked successor.

Every refresh compares the entire replacement chain with previously observed links and the open orders that point back to them. If an intermediate receipt loses a link, or an open order contradicts an earlier confirmation, cancellation stays under review across restarts. Disappearance from the open list alone cannot resolve it. The full chain must agree and end in a verified terminal order. Check linked fills separately.

A definitive HTTP rejection stops staging and retains the broker response status. A timeout, ambiguous response or identity mismatch requires reconciliation. Neither outcome automatically resends the instruction. Inspect any earlier orders in the batch separately.

## Order safety in 0.21.0

- Save settings and obtain a separate approval per account for each changed strategy version before staging. A new review freezes listing IDs alongside tickers. The app compares them to market captures, current broker assets and positions. Missing or changed identity blocks staging.
- Start before the cutoff shown in the review. The first order requires more than 40 seconds plus 6 seconds per instruction before the open, checked again at dispatch against both clocks. For 20 orders allow more than 2 minutes 40 seconds plus time for checks. Each later submission still needs more than 10 seconds. Delays and rejection can interrupt a batch.
- While the Live portfolio is open, unresolved orders trigger a read-only check about every 30 seconds. A cash check alone leaves the order timestamp unchanged. The screen flags snapshots older than 90 seconds. Verify at Alpaca if the app is closed, suspended or stale.
- Cancellation checks follow [Alpaca replacement links](https://docs.alpaca.markets/us/docs/orders-at-alpaca) read-only. Check unresolved successors directly at Alpaca. Aperture does not cancel an unrecognized order on the strength of a ticker or link. A terminal outcome can include fills.
- After a restart or interruption, refresh the account and check accepted, filled, unsent and uncertain counts. No Live order is retried automatically. After reconciliation, a remaining-trades review within the execution week requires fresh approval. If every instruction was unsent, verify the whole new batch.
- Positive deposits and cash journals are reserved until the first regular open after the recorded funding date, including holidays. This local buffer cannot establish clearance. Check actual availability at the broker. Deposits, withdrawals and journals can explain a cash difference after a fresh, explicit adjustment review. Duplicate IDs count once. A date without a time cannot establish a movement after a same-day starting snapshot.

## Account history and roster changes

Live uses the [same performance checks as Paper](PAPER_TRADING.md) with its own account records. Aperture uses [broker equity](https://docs.alpaca.markets/us/reference/getaccountportfoliohistory-1) for valuation and [account activity codes](https://docs.alpaca.markets/us/reference/getaccountactivitiesbyactivitytype-1) to distinguish external funding from internal corporate actions. Check dated gaps and any refresh warning before interpreting returns. Weekly preparation applies S&P 500 additions and removals automatically. The approval follows the index and any explicitly selected supplements. Each account keeps its own settings, approvals, pause, held departures and change notice. Every Live batch still requires your confirmation.

The roster effective at the weekly decision close controls selection, even when preparing on Monday before the open. An announced Monday change first applies to the next weekly decision on or after Monday. The portfolio reports upcoming changes separately. The platform compares public constituent metadata and the dated roster reconstructed from the archive and S&P announcements. If sources disagree or member information is unavailable, preparation stops. Retry after the sources refresh. The previous roster remains intact. Held departures outside the selected universe stay available only for sale. Unexpected holdings still require reconciliation.

## Final checks in 0.24.0

The service validates the combined targets, checks each planned change against holdings and reference prices and checks order amounts and identities again before sending. Keep the app running. Live submission requires a recent response from the local cancellation worker. Trading jobs take priority over queued research, but a running download finishes first. A failed cancellation can leave active orders. Check open orders and fills directly at Alpaca if the worker is unavailable or confirmation is delayed.

## Funding and execution limits

Targets use actual broker equity, up to 20 listings, a 6% target cap per issuer, a 25% sector cap and a 3% target cash floor. The [shareholder-yield strategies](ANCHOR_STRATEGIES.md) select one class per issuer before ranking. Version 2 needs its own settings and Live approval. Existing holdings and open orders may differ from the new targets. At $30,000 the floor is $900. Targets can leave more cash because of eligibility, sector limits, rounding, sub-dollar trades or order cushions. No fixed deposit is assumed.

[Alpaca margin capacity](https://docs.alpaca.markets/us/docs/margin-and-short-selling) can bridge the timing gap between buys and sells. Aperture does not increase portfolio targets to use it. The Live check limits purchases to projected cash after reference sales, reserves and cushions, and separately checks the lower of broker buying power and Regulation T buying power. It does not count outstanding sales toward broker capacity. A recent deposit may still be reserved. Missing buying power, insufficient funds or deferred buys can block the batch.

[Market DAY orders](https://docs.alpaca.markets/us/docs/orders-at-alpaca) have no price cap. Extended hours are disabled. Eligible buys use dollar amounts and sells use quantities. Sales are submitted first in the same sitting, but acceptance and fill order are not guaranteed. Failed sales, price gaps or partial fills may leave a real debit and interest charges. Aperture does not automatically liquidate positions, transfer cash or resolve the debit. Use the broker directly when action is needed.

## Stopping and reconciling a batch

**Resume** allows a new review. A stopped plan stays stopped. A submission already in flight can still fill. Aperture checks the plan and approval again before dispatch and pauses further submissions if a prior order loses confirmed acceptance, including during cancellation or replacement.

During cancellation, Aperture looks up missing orders by client reference and, if needed, by known broker ID. Check any unresolved order directly at Alpaca. A missing entry in the open list does not confirm cancellation.

Even after Stop, unresolved full or partial fills must reconcile with cash and holdings before a new review, Live dry run or submission. Each changed holding needs fresh broker evidence naming that symbol before you can confirm a share adjustment. Verify the quantities and cash amounts yourself at Alpaca. Aperture does not infer a split ratio or a successor ticker from an activity label.

For pending split adjustments, **Split quantity check** independently compares expected shares with Alpaca using verified market data. Check any difference at the broker, including cash in lieu. The check is advisory only. It cannot confirm an adjustment, change permissions or block the workflow, even when data is unavailable.

## Running both accounts

The worker queues downloads and preparation jobs in sequence. The other account can reuse a matching completed price and filing capture once within 24 hours. Repeating the review in the same account runs the input checks again. The request includes the universe, applicable membership captures, symbols and dates. Different inputs can require additional work. Matching annual filing histories are shared by data fingerprint, issuer set, calculation version and decision date. Each plan retains its own references and account state. Separate account cancellations can run while a download is underway.

Research reset preserves trading history and referenced inputs. Keep database backups and exported plans private. The Keychain secret is separate from the database. Cloud hosting, remote authentication and iPhone installation remain future work.

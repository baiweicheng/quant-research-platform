# Manual Alpaca Live trading

Live uses real money. Paper remains available in the same app. Each tab has its own strategy, approvals, holdings, performance, orders, stop controls and reconciliation. Overview defaults to Live after the first successful Live sync. Check the environment label before acting.

## Connect on your Mac

1. Start Aperture with **Launch Aperture.command**. Keep it local. Do not expose the local service to a network or a public URL.
2. Keep your existing Paper keys and SEC contact in the ignored `.env` file. Check the shared data connection in **Data**. Those credentials are still needed for market and filing acquisition.
3. Open the [Alpaca dashboard](https://app.alpaca.markets/) and select your dedicated Live brokerage account. Generate its API key ID and secret. Alpaca [displays the secret once](https://alpaca.markets/learn/api-key-security-best-practices-for-alpaca-builders). Keep both private.
4. Open **Live → Live API credentials**. Enter both values directly and choose **Verify & save Live keys**. Allow macOS Keychain access when prompted. The backend checks the Live account, stores the pair in Keychain and queues a read-only refresh. It does not change your broker settings, fund the account or submit orders.
5. Verify the account suffix, account value, cash, buying power, holdings and outstanding orders against Alpaca. To rotate keys, use **Replace keys for the same account**. The workspace binds to the first Live account. Another account cannot inherit its approvals. Revoke compromised credentials at Alpaca.

## Review and submit

- Select the strategy and save Live settings. The available weekly choices are Earnings-Weighted Diversification, Drawdown-State Buffer Widening, Coverage-Capped Shareholder Yield Satellite and Buffered Shareholder Yield. Saving does not grant trading permission.
- After the final trading session's data becomes available and before the next regular open, prepare the weekly review. Inspect eligibility, exclusions, target weights, quantities, dollar limits and projected cash. Check Activity for failures. You can stop here without approving anything.
- For an account you intend to trade, refresh the account, review the policy and record the rationale, typed Live strategy/version phrase and acknowledgment. A Paper approval never grants Live permission. The approval binds the strategy version, policy, universe and account.
- Review the specific frozen batch, acknowledge the risks and type the displayed **STAGE LIVE** phrase including the review code. **Submit real orders to Alpaca** sends the orders immediately for the next regular session. Live has no automatic submission mode.
- Keep Aperture open until the full batch is confirmed accepted. Orders are sent separately. A partial failure can leave accepted orders at Alpaca. Closing the app, stopping future submissions or revoking approval does not cancel those orders. **Stop & cancel Aperture orders** requests cancellation of Aperture's outstanding orders in that account. Check cancellation and fills directly at Alpaca if uncertain.
- Refresh after execution. Reconcile every outstanding or uncertain order before another review. Never resend an unresolved order. Review remaining trades only after reconciliation and give a new batch confirmation. Check for a negative cash warning and its timestamp. A stale or unavailable check cannot establish that a debit has cleared.

## Funding and execution limits

Targets use actual broker equity, up to 20 listings, a 6% cap per listing, a 25% sector cap and a 3% target cash floor. Two share classes can total 12% in one issuer. At $30,000 the floor is $900. Targets can leave more cash because of eligibility, sector limits, rounding, sub-dollar trades or order cushions. No fixed deposit is assumed.

[Alpaca margin capacity](https://docs.alpaca.markets/us/docs/margin-and-short-selling) can bridge the timing gap between buys and sells. Aperture does not increase portfolio targets to use it. The Live check limits purchases to projected cash after reference sales, reserves and cushions, and separately checks the lower of broker buying power and Regulation T buying power. It does not count outstanding sales toward broker capacity. A recent deposit may still be reserved. Missing buying power, insufficient funds or deferred buys can block the batch.

[Market DAY orders](https://docs.alpaca.markets/us/docs/orders-at-alpaca) have no price cap. Extended hours are disabled. Eligible buys use dollar amounts and sells use quantities. Sales are submitted first in the same sitting, but acceptance and fill order are not guaranteed. Failed sales, price gaps or partial fills may leave a real debit and interest charges. Aperture does not automatically liquidate positions, transfer cash or resolve the debit. Use the broker directly when action is needed.

## Running both accounts

The worker queues downloads and preparation jobs in sequence. The other account can reuse a matching completed price and filing capture once within 24 hours. Repeating the review in the same account runs the input checks again. The request includes the universe, applicable membership captures, symbols and dates. Different inputs can require additional work. Matching annual filing histories are shared by data fingerprint, issuer set, calculation version and decision date. Each plan retains its own references and account state. Separate account cancellations can run while a download is underway.

Research reset preserves trading history and referenced inputs. Keep database backups and exported plans private. The Keychain secret is separate from the database. Cloud hosting, remote authentication and iPhone installation remain future work.

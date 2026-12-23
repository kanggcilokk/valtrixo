# Spot portfolio

The portfolio is the owner's own record of Spot transactions on Binance. Holdings, average cost, P/L and the
USDT balance are recomputed from those transactions, in time order, every time they are read
(`valtrixo/portfolio/ledger.py`). Nothing else writes here: a BUY signal never adds a coin, and SELL or HOLD
advice (step 4) will only ever be given for coins recorded here, sized from the recorded quantity.

## Transactions

| Kind | Fields | Effect |
| --- | --- | --- |
| BUY | coin, quantity, USDT price, fee, fee coin, time, note | adds quantity and cost; spends USDT |
| SELL | same | removes quantity at average cost; realizes P/L; returns USDT |
| DEPOSIT | USDT amount, fee in USDT, time, note | USDT in |
| WITHDRAW | USDT amount, fee in USDT, time, note | USDT out |

The same coin can be bought and sold any number of times. Transactions are never deleted. A mistake is
**edited** (every later transaction is recomputed) or **reversed** (it stays, marked as cancelled). Both are
written to an audit trail with the values before and after. An edit or reversal that would make a later sale
larger than the holding at that moment is refused, with the sale and the balance named in the message.

## Weighted average cost

Average cost only changes on a BUY:

```latex
\text{avg}_{new} = \frac{q_{held} \cdot \text{avg}_{held} + q_{bought} \cdot p + \text{fee}_{USDT}}{q_{held} + q_{received}}
```

A SELL removes its share of the cost (`cost x sold / held`; selling everything removes all of it, so no
rounding residue is left). Realized P/L = proceeds after the fee minus that cost. Unrealized P/L = market value
minus the cost of what is still held.

## Fees

| Fee paid in | BUY | SELL |
| --- | --- | --- |
| USDT | added to the cost; spent from the USDT balance | subtracted from the proceeds and the USDT balance |
| the traded coin | the quantity received is smaller; cost unchanged | that extra quantity leaves at average cost, with no proceeds |
| BNB or another coin | its USDT value is added to the cost | its USDT value is subtracted from the proceeds |

The USDT value of a BNB fee is taken from Binance: the close of the BNBUSDT 1-minute candle containing the
trade's time. It can be corrected by hand; the correction is marked `manual` and kept in the audit trail. If
BNB itself is in the portfolio at that moment, the fee also leaves the BNB holding at BNB's average cost, and
the difference between its USDT value and that cost is realized P/L on BNB. If the BNB holding is too small,
the transaction is refused until the BNB purchase is recorded. If BNB is not in the portfolio, the fee is only
counted in USDT.

## The numbers on the page

| Number | Meaning |
| --- | --- |
| Modal tertanam | Cost of what is still held, fees included. Not money available to spend. |
| Nilai pasar aset | Holdings at the latest price. |
| Saldo USDT | Deposits - withdrawals - BUY costs + SELL proceeds - fees paid in USDT. |
| Total nilai portfolio | Market value of the holdings + the USDT balance. |
| Realized P/L | From sales (and BNB spent on fees), all coins. |
| Unrealized P/L | Market value - cost, for priced holdings. |

A BUY is never refused for lack of USDT, because earlier deposits may not have been recorded yet. A negative
USDT balance is shown as a warning asking for the missing deposit.

Prices come from Binance's public ticker (cached 15 seconds). If Binance does not answer, the newest stored
candle is used and marked as stored; a coin with no price at all is left out of the market value and named in
a warning. No exchange key is used.

## Tracking

A coin can be switched to *not tracked*. Its holding and history stay, but it gets no personal HOLD or SELL
advice. The owner can keep a reason for holding it and an optional invalidation price.

## Bought because of a signal

A BUY can name the signal it follows ("Beli karena sinyal?", or the link on the signal's card). That part of the coin
then gets its own advice, by the signal's own exits worked out from the price and time that were recorded
(DECISION_ENGINE.md, "Positions that follow a signal"). The rest of the coin keeps the general advice, and a coin can
have both at the same time.

A SELL can name the signal too, and never more than is left of it. A SELL that names nothing takes the part that
follows no signal first, then the oldest signals. The weighted average cost, the fees and the profit do not change:
the link only decides which advice a part gets (`portfolio/lots.py`). It can be added, changed or removed later by
editing the transaction, and the audit history shows it.

The list offers the signals of the last 14 days, and older ones of which something is left.

## Limits

- DEPOSIT and WITHDRAW are for USDT only. A coin moved in from another wallet is recorded as a BUY at its cost.
- Only pairs Binance Spot lists against USDT can be recorded, which keeps typos out but also refuses a delisted
  coin.
- Times entered on the page are the browser's local time; messages show WIB.

## Rollback

The step added migration `0007` (three tables, nothing else changed). `migrate.sh --rollback <commit before this
step>` backs up the database, drops the three tables with their data and installs the earlier release; the
backup keeps the transactions.

The link to a signal came later, with migration `0012` (one empty column on `portfolio_transactions` and one on
`trading_journal`). Undoing only that one keeps every transaction and loses the links.

# Coins held for the long term

Why it exists: every coin in the portfolio that followed no signal was judged by one rule, a stop below the price with a
trend filter (`decision/holdings.py`). In history that rule sold after two to three weeks in the middle case. For someone who
holds for years its advice was mostly "sell everything". Since step 6 the owner says per coin what it is held for:

| Purpose | Advice | Rule |
| --- | --- | --- |
| Not chosen yet | as before, with a note that asks for a purpose | `holdings.py` |
| Jangka pendek | HOLD, sell a part, sell all | `holdings.py` |
| Jangka panjang | HOLD or sell all, and a message when to come back | `longterm.py` |
| Simpan | always HOLD, with what is risky about it | `longterm.py`, `decide_keep` |

A purchase recorded as following a signal keeps that signal's exits, whatever the purpose.

## The rule

Hold while one of these is true, stay out while neither is:

1. BTC closes above its 200-day average (it has to pass the line by 2% to change sides);
2. BTC is cheap: MVRV below 1, until it is above 1.1. MVRV is the price over what all holders paid for their coins on average;
   below 1 the average holder is at a loss.

It looks at BTC only, also for other coins. MVRV of a day is published during the next one, so a daily close is judged with the
value of the day before, in the test and live. A value older than four days counts as missing: then the advice there is stays.

The rule gives advice to sell **only when it passed its history test on this server** (below). Otherwise the page and Telegram
say what the rule thinks, marked as information.

## What was tested, and what it showed

Research of 24 December 2026, on daily prices of the largest coins of every month (Coin Metrics, dead coins included) from 2018
to May 2026. Bought on the first of every month among the 20 largest, looked at a year later, 0.15% per trade, a result counted as
at most +500%:

| Way | Average | Middle | Worst tenth |
| --- | --- | --- | --- |
| Hold whatever happens | +50% | −5% | −69% |
| The general advice (`holdings.py`, on daily closes) | +4% | −6% | −18% |
| In while BTC is above its 200-day average | +37% | −7% | −59% |
| **That, or while BTC is cheap** | **+56%** | **+6%** | **−57%** |
| In while the coin itself is above its 200-day average | +26% | −17% | −56% |

- Limits for "cheap" from 0.8 to 1.1 and averages of 150 to 250 days gave the same picture. 1 was chosen because of what it means;
  the room on both sides to have about five changes a year instead of ten.
- On 2012 to 2016, which was looked at only afterwards (364 purchases of 14 coins): worst tenth −39% instead of −60%, middle +161%
  against +160%.
- **How weak the evidence is.** BTC was that cheap five times since 2012. A year later its price was +173% (January 2012), −27%
  (October 2014), +69% (November 2018), +1056% (March 2020) and +16% (June 2022), after falling another 0 to 47% first.
- With the room and the day's delay, the app's own test on the same prices (2019 on) gave a middle result of +8% against 0% and a
  worst tenth of −58% against −69%. In its second half, purchases since March 2022, the worst tenth was no better (−67% against
  −66%): large coins can sink while BTC does well, and the rule does not see that. So the verdict there was "not passed". The
  server's test uses Binance's coins and later months and decides for itself.

### The conditions

Written before the server's first result, in `longterm._report`. All must hold: 200 purchases or more; middle result at least that
of holding; worst tenth better than that of holding; average better than the general advice's; worst tenth not worse than that of
holding in either half of the years. `valtrixo-evaluate` repeats the test every week; by hand:

```bash
cd /opt/valtrixo/services/engine && .venv/bin/python -m valtrixo.decision.evaluate --only holdings --dry-run
```

## Fundamentals of a coin

Shown per coin, with the source: market value, coins in circulation and active addresses against a year ago, and the coin's own MVRV.
**They change no advice**, because they did not predict. For up to 78 coins, every month: did the measure rank the coins the way
their next year did? (1 is perfectly, 0 not at all; *t* above 2 is unlikely to be luck.)

| Measure | 2016–2021 | 2022–2026 |
| --- | --- | --- |
| Addresses per dollar of market value ("value") | +0.04 (t 2.1) | +0.02 (t 0.5) |
| Growth of active addresses, 90 days | +0.04 (t 1.0) | −0.02 (t −0.7) |
| Cheap by its own MVRV | −0.03 (t −0.5) | −0.15 (t −4.7) |
| Little new supply in a year | +0.14 (t 4.4) | −0.01 (t −0.3) |
| Momentum, 90 days | 0.00 (t 0.0) | +0.08 (t 2.8) |
| Small coin | −0.05 (t −0.8) | −0.24 (t −3.1) |

What worked in one half did not in the other. Only size pointed the same way twice: small coins did worse. The page therefore calls
a coin below a billion dollars riskier, and nothing more. Published work does find a value effect from addresses in a far larger
set of coins ([Management Science](https://pubsonline.informs.org/doi/10.1287/mnsc.2024.05875)); among the large coins this app
trades it was too weak to use.

A coin is matched by its ticker. If Coin Metrics' price differs more than 10% from Binance's it is another coin with the same name
and nothing is shown.

## The price range

For 3, 6 and 12 months: today's price times and divided by e^(1.28 × daily volatility of the last year × √days). About four of five
prices should end inside. Out of sample, for the 50 largest coins of the month: 82%, 78% and 78% in 2019–2021, and 84%, 87% and 90% in
2022–2026. The weekly test counts this again; a range is shown only while 70 to 95% ended inside in both halves.

No direction is given. Ranges and middles learned from the past, from BTC's side of its average, from MVRV and from both together
were all worse than "around today's price", by 2 to 43%. The chance of ever touching a price again (such as the owner's average cost)
was tried too and left out: where the formula said 71%, it happened in about half the cases since 2022.

## Where the data comes from

The [Coin Metrics community API](https://community-api.coinmetrics.io/v4), free and without a key, for non-commercial use
(CC BY-NC 4.0). `market/onchain.py` in the worker asks once a finished day is missing, at most every half hour and less often after
errors, beside the loop so that a slow answer holds nothing up. Every request names the whole universe together with the coins ever
recorded in the portfolio; amounts are never sent. The rows are in `coin_days`. `ONCHAIN_ENABLED=false` turns it off: the rule
then knows no "cheap" and says nothing while BTC is below its average.

The service may change or stop. Nothing else depends on it.

## Rollback

`migrate.sh --rollback <commit>` undoes migration `0016`: the choices of purpose and the downloaded values are dropped, and every coin
is judged by the general rule again. Transactions are not touched.

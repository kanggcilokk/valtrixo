# Two trading modes: the test

**Status:** a test on history only. No mode gives signals, and the engine that is paper trading (DECISION_ENGINE.md,
version 1.0) is unchanged. Results appear under Riset › Performa › Uji dua mode.

Why: the first full test of the engine on the server (241 Spot and 350 futures pairs, delisted ones included) showed
no edge: −0.08R per trade on Spot and 0.00R on futures. The owner wants two kinds of signals, short and long term, each
saying how much it usually makes and until when. Before such signals exist, both ways of trading have to show that they
work.

**Version 4 (this one)** takes the 4H breakout out of the short-term buys; they follow daily candles only. Version 3 had
limited them to the largest coins and added a comparison with random entries for every short-term mode. The long-term mode
and the short mode keep their rules.

## The rules

| | Days (jangka pendek) | Weeks (jangka panjang) |
| --- | --- | --- |
| Market | Spot long; futures long and short | Spot long |
| Coins | longs: the 15 most traded of the month; shorts: the 50 most traded | the 50 most traded of the month |
| Buy | longs: the existing trend breakout on 1D; shorts: those on 4H and 1D | the daily close is above the closes of 10, 20, 40 and 80 days ago |
| Only when | BTC's daily close is above its 200-day average (longs) | the same |
| Sell | stop 2 ATR, targets at 2R and 4R, trailing stop, a week at most | at most two of the four horizons are still up, BTC falls below its average, or a stop 3 daily ATR below the entry |
| Tested on | three years, hourly candles | from January 2019, daily candles |

Every mode trades the same account: 1% risk per trade, at most 10 positions, at most 20% of the money in one coin, never
more than the account's own money, valued every day. The owner's risk settings are not used, so results can be compared
over time. Which coins are the most traded is decided at the start of each month from the 30 days before; a coin that was
delisted while held is valued at its last price.

Next to each mode: the same without the BTC filter, with 10, 20 or all coins and with the 4H breakout added (short-term
longs), entering a day late
(weeks), doubled costs, without its five best trades, holding BTC, and holding the same coins.

## What a mode has to show

Written down on 23 December 2026, before the test ran on the server.

| Condition | Meaning |
| --- | --- |
| `enough` | at least 60 trades in at least 12 different months |
| `double_cost` | still a profit with twice the fees, slippage and spread |
| `better_than_btc` | a profit, and more yearly return per unit of deepest fall than holding BTC |
| `both_halves` | a profit in the first and in the second half of the period |
| `better_than_random` | short-term modes, new in version 3: a better result than 95% of 200 accounts that made the same number of trades in the same coins with the same exits, but got in at random moments at which the mode could have traded |
| `potential_right` | the share of winners it announced is within 10 points of what happened, and 35 to 65% of the winners fell in the range that should hold half |

- **failed** (tidak lolos): one or more conditions missed. No signals.
- **paper** (lolos, belum terbukti): all met. It may go on to PAPER signals in a next step.
- **proven** (lolos, buktinya kuat): all met, and the lower bound of the average monthly result is above zero at a
  level that allows for the eight candidates tested so far: four modes, two of them in three versions.

Neither is permission to use real money; that comes after paper trading that resembles the test.

**How strict is this?** On 120 simulated markets of 20 coins where nothing can be earned, 9% passed the five conditions
by luck and 1% was called proven. With a real edge of about 12% a year, 78% passed. So with four modes there is a chance
of roughly one in three that at least one passes by luck, which is what paper trading is for.

## Potential

"How much and until when" comes from finished trades of the same mode: the share that won, the middle half of the winners
and of the losers (as multiples of the stop distance, so they fit any coin), and how long they lasted. To check it, the
test goes back month by month, says what was likely from the trades finished by then, and compares that with what
happened. The weeks mode has no closing date: it ends when the trend does, so its duration is what winners usually took.

## What went wrong with the short-term buys, and the correction

Version 2 on the server (23 December 2026, three years, delisted coins included):

| Mode | Result | Deepest fall | Verdict |
| --- | --- | --- | --- |
| Spot days | −21% | 44% | failed |
| Futures days, long | −25% | 46% | failed |
| Futures days, short | +221% | 27% | passed, not proven |
| Spot weeks | +517% since 2019 | 38% | passed, not proven |

The cause was looked for in daily prices, volumes and market values of about 750 coins from Coin Metrics (2020 to 23 May
2026, coins that stopped trading included; not part of this repository), with a simplified daily version of the rule: buy
a close above the 20-day high, sell on a 3 ATR trailing stop or after seven days. In order:

1. **A better market filter did not help.** Thirty combinations of market filter, strength against BTC and holding time
   were compared on 2020–2023. The best one (buy only while the average altcoin rises) was then tried once on 2024–2026
   and lost 28%; 28 of the 30 lost there.
2. **Other signals did not help either.** Sixteen kinds of buys (sharp drops, panics, volume surges, quiet breakouts,
   strongest and weakest coins) were compared. None made money in all three periods on the coins ranked 11 to 50.
3. **The size of the coin did.** The same breakout, with the BTC filter, by how many of the month's most traded coins may
   be bought:

| Coins | 2020–21 | 2022–23 | 2024–May 2026 |
| --- | --- | --- | --- |
| 5 | +63% | +18% | +28% |
| 10 | +90% | +36% | +52% |
| **15** | +119% | +42% | +48% |
| 20 | +248% | +58% | +47% |
| 30 | +237% | +41% | +26% |
| 50 | – | +11% | −32% |

The 2020–21 figure for 50 coins is left out: errors in the source's market values of small coins distort it.

Up to 20 coins every variant tried (three filters, three holding times, four sizes) made money in all three periods. On
15 coins the signal beat 85% of random entries in 2022–23 and 99% in 2024–26. This agrees with published work: weekly
momentum exists in large, liquid coins, and small, illiquid ones reverse (Fičura 2023, FFA Working Papers 5:003).

15 was taken because it lies in the middle of the sizes that worked, not because it was the best.

### Version 3 on the server, and the 4H breakout

| Mode, 23 December 2026 | Result | Deepest fall | Verdict |
| --- | --- | --- | --- |
| Spot days | +5% | 37% | failed: double cost, BTC, first half −17% |
| Futures days, long | +41% | 30% | passed, not proven; with 20 coins −5% |
| Futures days, short | +221% | 27% | failed: better than 84% of random shorts, which made +133% themselves |
| Spot weeks | +517% since 2019 | 38% | passed, not proven |

The research above had used daily candles only, but the mode also traded the 4H breakout. Apart, on ten large coins with
real hourly candles (September 2022 to December 2026, only while among the 15 most traded, Spot costs):

| Signal | Trades | Average | Median stop | Result | Deepest fall | Halves |
| --- | --- | --- | --- | --- | --- | --- |
| 4H and 1D (version 3) | 491 | +1.1% | 4.2% | +75% | 24% | 0 / +78% |
| 4H only | 480 | +0.9% | 3.9% | +57% | 25% | −3 / +64% |
| **1D only** | 238 | +2.6% | 9.4% | +95% | 20% | +29 / +54% |

The 4H stop is so close that ordinary noise hits it, and with 1% risk a close stop means a large position, so every trade
pays more in costs. On the wide daily data 24 settings of the daily breakout (10, 20 or 40-day high; 7 or 14 days; 10, 15,
20 or 30 coins) were compared from 2019: on 10 to 20 coins 17 of 18 made money in all three periods, and the 20-day high
held for 7 days did on every size. The rule keeps those existing values.

What this does not prove: everything up to 23 December 2026 was looked at while choosing, so good results there are
expected. Only days from 24 December 2026 are new to the rule. The page shows them on their own line as they come.

### Shorts: no edge found

Short versions were tested on the wide daily data from 2019 to May 2026: the breakdown rule on 50 coins, only older or
only young coins, only in a weak BTC or altcoin market, only coins weaker than BTC, and nine trend lengths at once. All
lost over the whole period (−2% to −58%); 2022 was the only year in which every one made money. The server's three years
were good because the average coin lost 90%. That data has few of the coins that were listed in 2024 to 2026, so the
server's result for those years is not contradicted, but it depends on such a market. The mode stays on the page and gives no
signals.

### A published model as a check

Zarattini, Pagani and Barbon (2025, Swiss Finance Institute 25-80) combine breakouts of 5 to 360 days on the 20 most
traded coins, sized by volatility. Rebuilt on the wide data it made about 0.9 in return per unit of volatility (Sharpe) from
2019, on 5 as well as 50 coins, and nothing in the 14 months after its data ends (0% on 20 coins, against −13% for BTC). At equal sizing
the weeks mode comes close to it (0.76 against 0.90 on 50 coins), so it was not replaced.

### Expect long silences

Buys wait while BTC is below its 200-day average. That kept both buying modes out of the market in 2022, and it is so again since the close of 12 November 2026: on 21
December BTC was 34% below it. The page says so above the results.

## Why these rules

They were chosen on ten large Spot coins that still exist, which flatters every result; the server's test is the one that
counts.

- All nine variants of the weeks mode tried there (stops of 2 to 4 ATR, other entry and exit thresholds, a trailing stop,
  5 positions, no filter, double costs) made between +86% and +180% from 2022 to 2026, against −6% for BTC. The chosen
  variant (+140%) is not the best one: it needs half as many trades, which matters when a person places them.
- The BTC filter improved the short-term longs (+0.20R instead of +0.14R per trade). Shorting only in a weak market did
  worse than shorting always, so the short mode has no filter; the other version is shown next to it.
- Harvesting funding (long Spot, short futures) was left out: published results turned negative in 2025.

## Running it

`valtrixo-evaluate.service` runs it after the engine's own evaluation, every week. By hand:

```bash
systemctl start --no-block valtrixo-evaluate                              # everything
cd /opt/valtrixo/services/engine && .venv/bin/python -m valtrixo.decision.evaluate --only modes --dry-run
```

The first run downloads daily candles back to April 2018, for coins that were delisted since then too, so it takes longer.
They stay in the cache. In a rehearsal with the history in place the whole evaluation took about three minutes and
0.57 GB. Results are rows in `setup_records` with `strategy_key` `mode:…` and `engine_version` `4.0-uji`; there is no
migration. Rows of earlier versions stay and are no longer shown.

## Rollback

`migrate.sh --rollback <commit>` returns to the previous release; no database change has to be undone. The rows of the
test may stay: nothing else reads them. `DELETE FROM setup_records WHERE engine_version = '4.0-uji'` removes them; the previous release then shows its
own results again.

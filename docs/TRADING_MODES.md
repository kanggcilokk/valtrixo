# Two trading modes: the test

**Status:** a test on history only. No mode gives signals, and the engine that is paper trading (DECISION_ENGINE.md,
version 1.0) is unchanged. Results appear under Riset › Performa › Uji dua mode.

Why: the first full test of the engine on the server (241 Spot and 350 futures pairs, delisted ones included) showed
no edge: −0.08R per trade on Spot and 0.00R on futures. The owner wants two kinds of signals, short and long term, each
saying how much it usually makes and until when. Before such signals exist, both ways of trading have to show that they
work.

## The rules

| | Days (jangka pendek) | Weeks (jangka panjang) |
| --- | --- | --- |
| Market | Spot long; futures long and short | Spot long |
| Buy | the existing trend breakouts on 4H and 1D | the daily close is above the closes of 10, 20, 40 and 80 days ago |
| Only when | BTC's daily close is above its 200-day average (longs) | the same |
| Sell | stop 2 ATR, targets at 2R and 4R, trailing stop, a week at most | at most two of the four horizons are still up, BTC falls below its average, or a stop 3 daily ATR below the entry |
| Tested on | three years, hourly candles | from January 2019, daily candles |

Every mode trades the same account: 1% risk per trade, at most 10 positions, at most 20% of the money in one coin, never
more than the account's own money, valued every day. The owner's risk settings are not used, so results can be compared
over time. Coins are those among the most liquid 50 of each month; a coin that was delisted while held is valued at its
last price.

Next to each mode: the same without the BTC filter, entering a day late (weeks), doubled costs, without its five best
trades, holding BTC, and holding all coins.

## What a mode has to show

Written down on 23 December 2026, before the test ran on the server.

| Condition | Meaning |
| --- | --- |
| `enough` | at least 60 trades in at least 12 different months |
| `double_cost` | still a profit with twice the fees, slippage and spread |
| `better_than_btc` | a profit, and more yearly return per unit of deepest fall than holding BTC |
| `both_halves` | a profit in the first and in the second half of the period |
| `potential_right` | the share of winners it announced is within 10 points of what happened, and 35 to 65% of the winners fell in the range that should hold half |

- **failed** (tidak lolos): one or more conditions missed. No signals.
- **paper** (lolos, belum terbukti): all met. It may go on to PAPER signals in a next step.
- **proven** (lolos, buktinya kuat): all met, and the lower bound of the average monthly result is above zero at a
  level that allows for four modes being tested at once.

Neither is permission to use real money; that comes after paper trading that resembles the test.

**How strict is this?** On 120 simulated markets of 20 coins where nothing can be earned, 9% passed the five conditions
by luck and 1% was called proven. With a real edge of about 12% a year, 78% passed. So with four modes there is a chance
of roughly one in three that at least one passes by luck, which is what paper trading is for.

## Potential

"How much and until when" comes from finished trades of the same mode: the share that won, the middle half of the winners
and of the losers (as multiples of the stop distance, so they fit any coin), and how long they lasted. To check it, the
test goes back month by month, says what was likely from the trades finished by then, and compares that with what
happened. The weeks mode has no closing date: it ends when the trend does, so its duration is what winners usually took.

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
0.57 GB. Results are rows in `setup_records` with `strategy_key` `mode:…` and `engine_version` `2.0-uji`; there is no
migration.

## Rollback

`migrate.sh --rollback <commit>` returns to the previous release; no database change has to be undone. The rows of the
test may stay: nothing else reads them. `DELETE FROM setup_records WHERE engine_version = '2.0-uji'` removes them.

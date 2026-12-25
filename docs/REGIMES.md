# Which strategy earns in which kind of market

Phase 3 of the Adaptive Signal Intelligence design. Code: `decision/permits.py` (cells and conditions, pure),
`decision/regimes.py` (the weekly run), table `strategy_permits`, `GET /api/regime/permits`, Riset › Performa › Kondisi
pasar. Off by default (`REGIME_TESTS_ENABLED`).

**It only measures.** No strategy, filter, live signal or PAPER trade reads the results. The signal categories
([CATEGORIES.md](CATEGORIES.md)) do, once they are switched on. The weekly evaluation of the engine and the modes is a run of its own and gives the same figures as before.

## The kinds of market

From BTC's closed daily candles, by the same function that labels every day live (`opportunity/regime.py`):

| Question | Answers |
| --- | --- |
| Trend | `bullish`: close above the 50-day EMA and the 20-day EMA above the 50-day one. `bearish`: both the other way round. `sideways`: anything else |
| Volatility | The last 14 days against their own median over 180 days. `high` from 1.3 times, `low` up to 0.75 times, `normal` in between |

A trade belongs to the newest day that had ended when its signal came. The two questions are kept apart: six cells per
strategy, not nine, because nine would hold too few trades each.

## What gets cells

The short-term strategies of the decision engine (6 on Spot, 10 on futures), the detectors that are only recorded (2 and 3,
[DETECTORS.md](DETECTORS.md)) and the modes that may run on PAPER, spares included, plus the short mode below: 31 in all, 186
cells. Trades are simulated by the code of the weekly tests, with fees,
spread, slippage and funding, on the coins that were the most traded in each month, delisted ones included, over the last
three years. The same is done once for July 2020 to November 2023, and once more when
something new is measured.

## The conditions

Written down on 25 December 2026, before the first run:

| `checks` | Holds when |
| --- | --- |
| `enough` | At least 60 trades, in 12 different weeks and 3 separate periods of that kind of market |
| `double_cost` | The average trade still earns something with fees, spread and slippage twice as high |
| `both_halves` | It earned in the first and in the second half of the days of that kind, with 10 trades or more in each |
| `better_than_random` | The lower 95% bound of its average is above the average of random entries in the same coins, with the same stop and exits, in the same kind of market |
| `older_years` | The same cell earned in 2020 to 2023 at double cost, with 30 trades or more |
| `not_luck` | The lower bound is above zero with the strictness that 186 cells ask for (3.5 standard errors), so that a run without any edge has a 5% chance to show even one |

Bounds treat a week as one observation, because coins move together.

| Verdict | Meaning |
| --- | --- |
| `passed` ("Lolos") | All six |
| `candidate` ("Untung, belum terbukti") | The first four |
| `failed` ("Tidak lolos") | One of the first four does not hold |
| `few` ("Contoh kurang") | Not `enough` |

A condition that cannot be told is stored as `null`. The long-term mode and the BTC and ETH mode have no random entries to
compare with, so they cannot be more than a candidate. Without the older years nothing can.

## The short mode for a weak BTC (`futures_weak_short`)

Short a coin that closes a day below its low of the 20 days before and below its 50-day EMA, only while BTC is below its
200-day average. The 50 most traded contracts. Stop 3 daily ATR, no target, closed after 20 days at most. Decided once a day.
Fixed in the design before this test was written; compared with the same rule without the BTC filter, on 15 coins only, and
held for a week.

It has to meet the same conditions as every other mode ([TRADING_MODES.md](TRADING_MODES.md)), the older years included. As
the fifteenth candidate it needs a slightly stricter bound to be called proven (2.72 instead of 2.69); the others keep theirs.

**It is tested, not used.** It is in no PAPER group, so it opens no trades whatever its verdict. If it passes on the server,
putting it on PAPER is a change of its own, for the owner to approve. The opportunity tracker does not look at it either.

## Rehearsal on real prices, 25 December 2026

Binance **Spot** prices of 731 pairs, 262 of them no longer trading, stood in for futures, without funding, because the build
environment cannot reach Binance Futures. This shows that the test works and what to expect. **The run on the server, on
futures candles and funding, decides.** July 2020 to December 2026, the 241 (Spot) and 212 (futures) coins that counted since
December 2023:

- 0 of 156 cells passed, 5 are candidates, 121 failed, 30 had too few trades.
- Candidates: morning orders on Spot in a bullish market (+0.19R, 284 trades), selling the bounce in a bullish market (daily,
  +0.36R, 70) and at normal volatility (hourly +0.31R, 195; daily +0.28R, 136), and the 1H pullback short at low volatility
  (+0.30R, 408).
- In a bearish market nothing was even a candidate.
- The short mode **failed**: -0.7% in three years with a fall of 26%, better than 20% of random accounts, and +7% in 2020 to
  2023. An earlier study had found +23% to +35% per period. It looked at closing prices only; with stops that are hit within
  the day little is left.

## On the server, 25 December 2026

Futures candles with funding, the owner's 50 pairs per market and delisted ones, 45 minutes with the first download:

- 0 of 156 cells passed, 5 are candidates, 122 failed, 29 had too few trades.
- Candidates: selling the bounce at normal volatility (hourly +0.26R, 194 trades; daily +0.24R, 124), the 1H pullback short at low
  volatility (+0.21R, 611), morning orders on Spot in a bullish market (+0.19R, 284), and the daily breakdown short in a sideways
  market (+0.08R, 155). The first four were candidates in the rehearsal too.
- The short mode **failed**: -7.8% in three years, 175 trades. It is not installed.

## Running it

```bash
bash /root/valtrixo/deploy/vps/regime-tests.sh on        # every week, after the evaluation
bash /root/valtrixo/deploy/vps/regime-tests.sh run       # now, in the background
bash /root/valtrixo/deploy/vps/regime-tests.sh status
bash /root/valtrixo/deploy/vps/regime-tests.sh off
```

A service of its own (`valtrixo-regimes`), started when `valtrixo-evaluate` ends, with the lowest priority and at most 1.5 GB of
memory. It reads the history that the training has downloaded. The first run also downloads hourly candles of 2020 to 2023,
once, into `data/forecast/older-regimes`, and removes them when their cells are stored. The rehearsal took 12 minutes and
0.6 GB without downloads, on two cores.

`python -m valtrixo.decision.regimes --dry-run` prints everything and stores nothing.

## Rollback

`regime-tests.sh off`. The rows stay; after 15 days the signal categories no longer go by them. Migration `0020` adds one table and changes nothing
else; `migrate.sh --rollback <commit>` drops it, and the next run measures it again.

Tests: `tests/unit/test_permits.py`, `tests/integration/test_regimes.py`, and the rule in `tests/unit/test_modes.py`.

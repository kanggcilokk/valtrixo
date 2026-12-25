# Detectors for levels and for a sideways market

Phase 6 of the Adaptive Signal Intelligence design, the last one. The opportunity tracker ([OPPORTUNITIES.md](OPPORTUNITIES.md))
looks for three more kinds of setups. They are **only recorded** until the weekly test on the server has proven them: no engine,
no PAPER mode, no live signal and no strategy page knows them.

| Key | Name on the page | Market | What it finds |
| --- | --- | --- | --- |
| `narrow_range` | Keluar dari range sempit | Spot, futures LONG | A coin whose 20-day range is among the narrowest fifth of the last 180 days closes an hour above that range |
| `range_floor` | Mantul dari dasar range | Spot, futures LONG | A coin that went nowhere for 20 days comes back up through the lowest 15% of its range, without having broken it |
| `retest_short` | Short di support yang jebol | futures SHORT | A support that held at least twice was lost at a daily close; within ten days the price comes back to it from below and is turned away |

The rules are in `signals/strategies.py` (`DETECTORS`), the levels in `signals/levels.py`.
Levels, ranges and the ATR come from days that had ended before the hour did. Exits: the plan of the trend strategies (targets at 2R
and 4R, then a trailing stop, a week at most) with a stop of 2 daily ATR; `range_floor` has a stop of 1 ATR.

## How they were chosen

The design asked for two things that did not exist: a rejection at support or resistance, and a strategy for a sideways market.
Rules, variants and conditions were written down on 25 December 2026 **before** anything was calculated:

- five families, four variants each, long and short: 40 variants;
- of each family and side one variant is chosen on **July 2020 to November 2023**, by its average at double cost over its error (a
  week counts as one observation);
- those ten are tested once on **December 2023 to December 2026**. A **candidate** needs 60 trades in 12 weeks, a profit at double
  cost, a profit in both halves, and a lower 95% bound above random entries in the same coins with the same exits;
- what counts: for levels every trade, for the range families the trades on days on which BTC goes sideways;
- candidates are recorded. So is a variant that beat random entries in both periods. The rest is not installed.

Prices: hourly Binance **Spot** candles of the 50 most traded coins of each month, delisted ones included, with fees, spread and
slippage. For futures they are a stand-in without funding. The verdict that counts is the weekly test on the server, with the
contracts' own candles.

### What came out

Average per trade in R after costs, the lower 95% bound in brackets.

| Family | Side | 2020 to 2023 | Random | 2023 to 2026 | Random | |
| --- | --- | --- | --- | --- | --- | --- |
| False break of a 20-day low or high | LONG | -0.07 (-0.37) | +0.02 | -0.03 (-0.39) | -0.18 | not installed |
| | SHORT | 0.00 (-0.25) | +0.02 | -0.08 (-0.30) | +0.09 | not installed |
| Rejection at a tested level | LONG | -0.12 (-0.37) | -0.03 | -0.17 (-0.39) | -0.16 | not installed |
| | SHORT | -0.22 (-0.43) | -0.05 | +0.03 (-0.21) | +0.08 | not installed |
| Lost level, tested from the other side | LONG | **+0.37 (+0.18)** | +0.04 | **-0.24 (-0.38)** | -0.13 | not installed |
| | SHORT | +0.05 (-0.08) | -0.04 | +0.10 (0.00) | +0.03 | `retest_short`, recorded |
| Edge of a range, BTC sideways | LONG | -0.21 (-0.41) | +0.02 | +0.14 (-0.10) | -0.13 | `range_floor`, recorded |
| | SHORT | -0.15 (-0.40) | -0.03 | -0.05 (-0.41) | 0.00 | not installed |
| Out of a narrow range, BTC sideways | LONG | **+0.41 (+0.11)** | +0.08 | **+0.49 (+0.01)** | -0.03 | `narrow_range`, candidate |
| | SHORT | +0.50 (+0.33) | -0.03 | -0.36 (-0.51) | +0.26 | not installed |

What this says, in plain words:

- **Buying at support and selling at resistance loses**, in both periods and in nearly every variant. In the older years the simplest
  versions lost 0.12 to 0.21R per trade with t-values of -3.5 to -5.7. In this market a level that is reached tends to break.
- **`narrow_range` is the only one that held up** where it was meant to: 189 trades in a sideways market in the older years, 142 in the
  newer ones, about +0.4 to +0.5R in both. Over all days it averages +0.12R and +0.15R.
- It is **a clue, not proof**. With ten tests one or two pass by luck, and its lower bound in the newer years is barely above zero. About
  78% of its trades are found by the breakout that PAPER already uses (`trend_1d_hourly`). What it adds is the narrow range: without
  that condition the same breakouts made +0.30R and +0.21R in a sideways market.
- **The long retest shows why one period is not enough**: +0.37R with a t-value of 2.9 on 433 trades, then -0.24R on 327.
- `range_floor` lost in the older years and is recorded because the rule written down beforehand says so. `retest_short` is small but
  went the same way twice.

There was one second round, for the "lost level" family, declared after the first round and before it was calculated, because the older
years said that going against a level loses. There was no third.

The weekly regime test itself, run on the same prices with its own code, gives the same picture. `narrow_range` is a candidate in a
sideways market on Spot (+0.49R, 142 trades, random -0.03R; older years +0.41R) and on the futures stand-in (+0.47R, 95 trades; older
years +0.45R), and nowhere else. `range_floor` is a candidate there on Spot only and lost in the older years. `retest_short` is a
candidate nowhere: its average is above random entries in all six kinds of market, but never by enough. The 156 cells of the other
strategies and the reports of the modes came out as before, figure by figure.

## Until they are proven

- Every setup of theirs is refused with the reason "Detektor baru, cuma dicatat sampai terbukti di uji mingguan" and followed to its
  end like any other. On the tab Peluang they are groups of their own under Strategi.
- The weekly regime test ([REGIMES.md](REGIMES.md)) measures them like the engine's strategies, in six kinds of market, and shows them
  as "Detektor baru, cuma dicatat". There are now more cells, so the condition "not luck" is a little stricter for everybody (3.46
  standard errors instead of 3.41).
- The signal categories ([CATEGORIES.md](CATEGORIES.md)), once they are switched on, may give one of them an OPPORTUNITY, labelled "belum
  terbukti", by the same rule as any strategy **and one condition more**: a kind of market only speaks for a detector when it also earned
  there in 2020 to 2023. They were chosen from 40 variants, so good recent years alone say less for them. By the figures above only
  `narrow_range` could get one, and only while BTC goes sideways.
- They are not on the watchlist.

## What an update changes on the server

- The first weekly regime test after it measures the years 2020 to 2023 again, once, because the detectors were not in them. That
  downloads that history again and takes longer than usual. If it fails, the other strategies keep what was measured before.
- New opportunities carry detector version 2. `opportunities.sh verify` does not ask for detectors' setups in hours from before the
  update.
- A few more rows: by the history test about five a day on 50 Spot pairs and 50 contracts together.

## Database and rollback

No migration and no switch of their own: they run inside the tracker (`OPPORTUNITIES_ENABLED`).

An older release does not know these three names. It would stop following every coin that has an open one, and its
`opportunities.sh verify` cannot check them. So before
`migrate.sh --rollback <commit>` to a release without them, end those rows first:

```
sudo -u postgres psql valtrixo -c "UPDATE opportunities SET state='missed', exit_reason='no_data', ended_at=now(), waits_for=NULL
  WHERE state IN ('waiting','open') AND strategy IN ('narrow_range','range_floor','retest_short')"
```

## Rehearsed

With real Binance candles of 10 to 15 August 2025 on ten coins, the whole program hour by hour as on the server: eight setups of
`narrow_range`, none of the other two, every one refused as "Detektor baru" and followed. PAPER trades, states, live signals, messages
and the 387 opportunities of the other strategies were those of the run without detectors.

## Tests

`tests/unit/test_detectors.py`: the levels by hand, every entry against its rules, that a decision is the same when everything after
it is cut off, that no engine, mode or page knows them, that the strategies' own trades are the same with and without them, and the
stricter rule for a category. `tests/integration/test_opportunities.py`: written down, refused, followed to the end, never a signal.
`tests/integration/test_regimes.py`: the older years are measured once more, and nothing is lost when that fails.

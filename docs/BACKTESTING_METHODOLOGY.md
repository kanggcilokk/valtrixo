# Backtesting methodology

**Status:** implemented in phase 3 and extended in phase 4 (`valtrixo/backtest/`): ATR and structure stops,
targets in R, results before and after costs, a holdout period, and a candle pattern report. Run it from the
Backtesting page (the worker executes the job) or from the command line on the server. Live paper trading uses
the same position code (`backtest/positions.py`), so a backtest and a paper trade fill and exit identically.

## Data

- 15m Spot klines from Binance's public archive, data.binance.vision: monthly files for complete months, daily
  files for the current and previous month (monthly files appear a few days after a month ends).
- Every zip is checked against its published SHA-256 `.CHECKSUM` before use. A mismatch stops the run.
- Spot archive timestamps are in microseconds from 2025-01-01 and milliseconds before; both are normalised.
  Files with and without a header row are accepted. Rows with misaligned times or impossible prices are rejected
  and counted.
- Files are cached under `VALTRIXO_DATA_DIR/archive` (not in the database), with a `.sha256` sidecar.
- 1H, 4H and 1D candles are built from the 15m data; a bucket with any missing 15m candle is dropped.
- Each run loads 70 extra days before the start so the daily EMA50 is ready on the first day.
- Gaps are reported per symbol; an entry whose next candle is missing is skipped.
- The run stores a fingerprint (hash of every verified file's checksum), so a result can be tied to its data.

## Simulation rules

1. Decisions use closed candles only. A higher-timeframe candle is visible only after it has closed.
2. A signal on a closed 15m candle is filled at the **next** candle's open plus slippage and half the spread.
3. The size comes from `risk/sizing.py`, the same code as the dashboard calculator: risk percent of current
   equity, fees, slippage and spread included, exchange minimum order value, exposure and open-position limits.
4. Stops are stop-market orders, filled at the stop, or at the open if the candle gaps below it, minus slippage and
   half the spread. Take-profits are limit orders, filled at the target only when the candle trades at least
   1 basis point above it.
5. **If one candle touches both the stop and a target, the stop is assumed to have filled first.**
6. Stop moves (to the entry after TP1, trailing) take effect from the next candle, because the order of prices
   inside a candle is unknown.
7. Anything still open after the maximum holding time exits at that candle's close; anything open at the end of
   the test exits at the last close.
8. After the daily loss limit is hit, no new entries until 00:00 UTC. After an exit, a pair waits 4 candles
   (1 hour) before it can be entered again. When more signals arrive than free slots, the one with the higher
   volume ratio goes first.
9. Fees are charged on every fill (0.1% per side by default); slippage 5 bps per side and spread 2 bps by
   default, all editable per run.
10. **Futures** (`market: "futures"`): USDT-M perpetual 15m klines and the monthly `fundingRate` files from
    data.binance.vision (checksummed like the Spot files); taker fee 0.05% on market fills and stops, maker fee
    0.02% on take-profits by default; funding charged or credited at each settlement while a position is open
    (mark = that bar's open); size and leverage from `risk.futures`, with margin per trade instead of cash.
    Short strategies can only be tested on futures. The current month's funding file is published after the
    month ends, so those days carry no funding (the report says so).
11. Stops are a fixed %, a multiple of ATR(14) on the strategy's decision timeframe, or 0.1% below the setup's
    own low; ATR and structure stops outside 0.3%–25% below the entry skip the signal. Targets are % above the
    entry or multiples of the risk (R). Details and presets in SIGNAL_ENGINE.md.

The rules are tested trade by trade on hand-made candles (`tests/unit/test_backtest_engine.py`), including a
check that trades closed before a cut-off are identical whether or not later data exists.

## Choosing the stop and target percentages

| Method | What it does | How far to trust it |
| --- | --- | --- |
| Single test | One run with one exit plan | As a description of the past |
| Grid | Every combination of the given stops (fixed %, ATR multiples, or structure), TP1 levels (% for fixed stops, R otherwise; TP2 = 2 × TP1; `none` = no fixed target), trailing (% and/or ATR multiples) and holding times | Optimistic: the winner is chosen on the data it is measured on |
| Out-of-sample | Picks the best combination on the first 70% of the period, reports only the last 30% | Better; one split can be lucky |
| Walk-forward | Splits the period into slices; for each test slice, chooses on the two slices before it; chains the test slices | The most honest: every reported trade used settings chosen before it |

The ranking objective is average R per trade, and only combinations with at least 10 trades in the selection
window qualify. At most 300 combinations per run. A request without combinations uses the strategy's own grid
when it has one (the trend strategies), otherwise the standard grid.

**Holdout.** With *Keep the last 6 months unseen* (on by default in the dashboard; `holdout_days` in the API),
the last part of the period is removed before any choosing happens, at least 60 days must remain, and the plan
the method finally picks is run once on the holdout. Its result is shown separately and is the number to trust:
nothing about it was tuned. A plan that wins on the selection data and loses on the holdout was fitted to noise.

## Benchmarks: is the strategy better than doing nothing clever?

Every run except the pattern report ends with **Compared with**, over the same period as the headline result
(the holdout when there is one; the test slices for out-of-sample and walk-forward; the whole period otherwise).
`backtest/benchmarks.py`:

- **Buy BTC and hold** and **buy the tested pairs and hold** (equal weights, pairs with data at the start): buy
  at the first 15m open, sell at the last 15m close, fee and market cost on both sides, no funding. The worst
  drop is measured on hourly closes. Holding puts all the money in from day one while the strategy risks a small
  part per trade, so read the result together with the worst drop.
- **Random entries:** each pair gets as many entries as the strategy actually traded there, on random bars where
  the strategy could have decided (the close of its timeframe), with the same direction, exit plan, costs and
  risk. Entries that land while a position is open are skipped, so when too few trades result, more entries
  are offered (up to 4×) to get close to the strategy's count. Ten runs with fixed seeds (`random_runs`, 0 to 50;
  `benchmarks: 0` turns the section off). The report shows their average and how many of them the strategy beat
  on average R.

If the strategy beats random entries in fewer than 8 of 10 runs, its signals add little: whatever it made came
from the market move or the exit plan, and a random entry would have done about as well.

## Candle pattern report

Mode `pattern_report` places no trades. For every bullish candle pattern on closed 1H candles (definitions in
SIGNAL_ENGINE.md), and as a baseline for **every** hour, it enters at the next 15m open and asks which comes
first within the horizon: +barrier or −barrier (2% and 48 h by default; loss first if both fall in one 15m
candle). It reports, for any market and for uptrends only (1D close above EMA50 and 4H EMA20 above EMA50): how
often each pattern was seen, up-first, down-first and neither rates, the edge over the baseline in percentage
points, the average result after the round-trip cost (2 × fee + 2 × slippage + spread), and the average 24-hour
move. A pattern is only worth trading if it beats the baseline clearly, over hundreds of cases, **and** its
average after costs is above zero.

## Reported metrics

Net result, trades, win rate, profit factor, average R, average result per trade in percent, maximum drawdown
(and its length), CAGR (periods of 30 days or more), Sharpe and Sortino (daily returns, √365), average and
longest hold, average win and loss, best and worst trade, longest losing streak, time in the market, trades per
week, fees and slippage paid and their share of gross profit, how often each take-profit was reached, how trades
ended, skipped signals and why, and results per pair. Every trade is also priced without costs, giving the
**average R before costs**, the profit factor before costs and the **cost per trade in R**. When the net result
is negative this tells the two failures apart: an edge that costs eat (positive before costs) or entries with no
edge at all (negative even before costs).

Warnings are shown when there are fewer than 30 trades, the profit factor is below 1, the drawdown exceeds 20%,
costs took more than half of the gross profit, there were six or more losses in a row, or the net result is
negative (with the before-costs explanation above).

## Command line

```bash
cd services/engine
.venv/bin/python -m valtrixo.backtest download --symbols BTCUSDT,ETHUSDT --start 2024-01-01 --end 2025-11-30
.venv/bin/python -m valtrixo.backtest run --strategy pullback --mode walk_forward \
    --symbols ETHUSDT,SOLUSDT,BNBUSDT --start 2024-06-01 --end 2025-11-30 --json result.json
```

## Limits to keep in mind

- **Trend strategies need a long period.** They trade rarely (a few times per pair per quarter) and make their
  money on a few large winners, so a few months say almost nothing. Test two years or more, with many pairs.
- **Survivorship bias:** if you test today's most liquid pairs, the coins that collapsed are missing. Include
  some that fell out of favour, or treat the result as an upper bound.
- Candles say nothing about the order book; fast moves can fill worse than the slippage setting.
- Past results do not guarantee future ones. Use the paper-trading criteria in IMPLEMENTATION_PLAN.md before
  trusting a strategy with money.

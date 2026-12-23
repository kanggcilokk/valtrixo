# Signal engine

**Status:** implemented. Eight versioned strategies (six long, two short) can be backtested and run live on
closed candles (`valtrixo/paper/live.py`), on Spot or, for longs and shorts, on USDT-M futures. Live signals are followed as paper trades with the backtester's own fill
and exit rules, recorded in the journal, and sent to Telegram if you set it up. A strategy's signals deserve
money only after it passes walk-forward backtesting with a holdout and the paper-trading criteria in
IMPLEMENTATION_PLAN.md.

## Inputs and preconditions

- Only **closed** candles from `market_candles`. Forming candles are never used.
- The worker checks every 15 seconds whether a new 15m candle has closed. It processes it 30 seconds after the
  close, once every universe pair has stored that candle and every higher-timeframe candle closing at the same
  moment (at most 3 minutes of waiting; after that the bar is processed anyway and late pairs are skipped).
- A pair is evaluated only if every timeframe passes the freshness check shared with the AI analyst
  (`ai/context.check_fresh`). A pair with out-of-date data gets no signal; the dashboard lists how many were
  skipped.
- Evaluation is deterministic: the same candles and strategy version always give the same output, and the live
  path calls the same `Strategy.evaluate` as the backtester.

## Indicators

Implemented in NumPy in `valtrixo/signals/indicators.py`. Each has unit tests against hand-computed values and a
no-look-ahead test (the value at bar t is identical whether or not later bars exist).

| Indicator | Definition |
| --- | --- |
| SMA n | Simple mean of the last n values |
| EMA n | α = 2 / (n + 1), seeded with the SMA of the first n values |
| RSI 14 | Wilder smoothing (α = 1/n) of gains and losses, seeded with simple means |
| MACD 12, 26, 9 | EMA12 − EMA26; signal = EMA9 of MACD; histogram = MACD − signal |
| ATR 14 | Wilder smoothing of the true range |
| Bollinger 20, 2 | SMA20 ± 2 × population standard deviation |
| Highest / lowest n | Rolling maximum of highs / minimum of lows |
| Swing low / high (k = 3) | Fractal pivot with k bars each side; reported only k bars later, once confirmed |
| Volume ratio | Volume ÷ its 20-bar SMA |

Warm-up values are NaN, never extrapolated. ADX, VWAP and BOS/CHoCH from the original brief are not implemented;
neither strategy needs them.

## Timeframe roles

Short-term defaults (`TIMEFRAMES=1m,15m,1h,4h,1d`): **1D** decides whether the pair is in an uptrend at all,
**4H** is the primary trend, **1H** confirms, **15m** times the entry. 1m is the base stream every higher
timeframe is built from. Higher-timeframe values are read from the newest candle that had **closed** at the 15m
decision time (`signals/bars.align`), never from a forming candle.


## Strategies (versioned)

Fifteen strategies in three groups (the `category` the API returns and the dashboard shows):

- **Spot jangka pendek** (`spot_short`): eight long strategies held hours to two weeks, on Spot or futures.
- **Futures** (`futures`): four short strategies, USDT-M futures only.
- **Spot jangka panjang** (`spot_long`): three long strategies on the daily chart, held weeks to months, Spot
  only (months of funding would eat a futures position). They need 240 days of history before the first
  decision, so backtests load that much before the start.

The shared
long **trend filter** is: 1D close above EMA50; 4H EMA20 above EMA50
and 4H close above EMA50; 1H close above EMA50; BTC 4H close above its EMA50 (no new longs while BTC is falling).

| Key | Name | Decides on | Rules besides the trend filter | Default exit plan |
| --- | --- | --- | --- | --- |
| `pullback` | Trend pullback 1.0.0 | 15m | low within 0.3% of EMA20 in the last 6 bars; close back above EMA20; RSI dipped below 45 and crosses back above 50; volume ≥ its 20-bar average; close ≤ 1 ATR above EMA20 | standard |
| `breakout` | Range breakout 1.0.0 | 15m | close above the highest high of the previous 48 bars; volume ≥ 1.5× average; close in the top 30% of the bar; close ≤ 2.5 ATR above EMA20 | standard |
| `pullback_1h` | Trend pullback (1H) 1.0.0 | 1H | the pullback rules on 1H candles (touch within 3 bars, no extension rule) | atr |
| `mean_reversion` | Mean reversion (1H) 1.0.0 | 1H | **its own filter:** 1D close above EMA50; 1H close above EMA200; 1H RSI(2) below 10; 1H close below the lower Bollinger band (20, 2) | reversion |
| `candle` | Candle pattern (alone) 1.0.0 | 1H | a bullish pattern closes; no trend filter (a control, to measure what patterns are worth alone) | structure |
| `candle_trend` | Candle pattern in an uptrend 1.0.0 | 1H | trend filter without the 1H EMA50 rule; a bullish pattern; a 1H low within 0.5% of EMA20 or EMA50 in the last 3 bars; volume ≥ average | structure |
| `pullback_1h_short` | Trend pullback short (1H) 1.0.0 | 1H | the mirror of `pullback_1h`: 1D close below EMA50, 4H EMA20 below EMA50 and 4H close below EMA50, 1H close below EMA50, BTC 4H below its EMA50; a 1H high within 0.3% of EMA20 in the last 3 bars; close back below EMA20; RSI rose above 55 in the last 6 bars and crosses back below 50; volume ≥ average | atr |
| `mean_reversion_short` | Mean reversion short (1H) 1.0.0 | 1H | its own filter: 1D close below EMA50; 1H close below EMA200; 1H RSI(2) above 90; close above the upper Bollinger band (20, 2) | reversion |
| `trend_4h` | Trend breakout (4H) 1.0.0 | 4H | **its own filter:** 1D close above EMA50; BTC 4H close above its EMA50; 4H close above the highest high of the previous 30 4H bars (5 days) | trend |
| `trend_1d` | Trend breakout (1D) 1.0.0 | 1D | its own filter: 1D close above EMA50; BTC 4H close above its EMA50; daily close above the highest high of the previous 20 days | trend |
| `trend_4h_short` | Trend breakdown short (4H) 1.0.0 | 4H | the mirror of `trend_4h`: 1D close below EMA50; BTC 4H below its EMA50; 4H close below the lowest low of the previous 30 4H bars | trend |
| `trend_1d_short` | Trend breakdown short (1D) 1.0.0 | 1D | the mirror of `trend_1d`: daily close below the lowest low of the previous 20 days | trend |
| `golden_cross` | Golden cross (1D) 1.0.0 | 1D | **its own filter:** daily SMA50 crossed above SMA200 in the last 5 days; close above SMA200; BTC daily close above its SMA200 | long_term |
| `breakout_55d` | Breakout 55 hari (1D) 1.0.0 | 1D | daily close above the highest high of the previous 55 days; close above SMA200; BTC daily above its SMA200 | long_term |
| `dip_long` | Beli koreksi di tren besar (1D) 1.0.0 | 1D | close above SMA200 and SMA50 above SMA200; daily RSI(14) below 40 in the last 5 days and now crossing above 45; BTC daily above its SMA200 | long_term |

The trend strategies are classic channel (Donchian) breakouts. They win rarely but let winners run: the default
`trend` plan has no fixed target, only a stop that trails 3 × ATR behind the best price, and a two-week time
limit. Expect a low win rate and holds of days to weeks. Their own grid (used when a grid, out-of-sample or
walk-forward run sends no combinations) tries ATR stops of 2 and 3 × ATR, ATR trails of 2, 3 and 4 × ATR, and
time limits of 7 and 14 days.

A 1H, 4H or 1D decision is placed on the 15m candle that closes with that candle (UTC), so every strategy enters
at the open of the next 15m candle. Candle patterns (`signals/candles.py`, each detector causal):

- **Bullish engulfing:** a bearish bar, then a bullish bar whose body covers the previous body.
- **Hammer:** after a short decline (close below the close 3 bars earlier), a small body in the upper part of the
  range with a lower wick at least twice the body.
- **Morning star:** a long bearish bar, a small-bodied bar, then a bullish bar closing above the middle of the
  first body.
- **Inside-bar breakout:** a bar inside the previous bar's range, then a close above that previous bar.

Every signal carries the reasons behind it (the actual indicator values). Changing any rule or number makes a
new version; the `strategies` table stores name, version, rules and parameters.

## Exit plans

`signals/exits.py`: a stop, up to five take-profits each selling a share of the position, the stop moved to the
entry after TP1, an optional trailing stop for the remainder, and a maximum holding time. The trailing stop is a
percentage below the best price, or a multiple of the ATR at the signal (a chandelier stop); with no targets it
is active from the first bar and decides the exit. The stop is placed one of three ways:

- **Fixed %** below the entry;
- **ATR multiple:** entry minus *k* × ATR(14) on the strategy's decision timeframe at the signal, so it widens
  in wild markets;
- **Structure:** 0.1% below the setup's own low (the candle pattern's low, or the lowest low of the last 6 bars
  of the decision timeframe); for a short, 0.1% above the highest high of the last 6 bars.

For a short everything is mirrored: the stop sits above the entry and the targets below it.

ATR and structure stops must end up between 0.3% and 25% below the entry, or the signal is skipped. Targets are
percentages above the entry, or multiples of the risk (R, where 1R is the entry-to-stop distance).

| Preset | Plan |
| --- | --- |
| quick | stop −3%, +3% sell 50%, +6% sell 30%, trail 2.5%, max 48 h |
| standard | stop −5%, +5% sell 50%, +10% sell 30%, trail 4%, max 48 h |
| patient | stop −10%, +5% sell 40%, +12% sell 30%, trail 6%, max 168 h |
| atr | stop 2 × ATR, +1R sell 50%, +2R sell 30%, trail 4%, max 48 h |
| structure | stop below the setup's low, +1.5R sell 50%, +3R sell 30%, trail 4%, max 48 h |
| reversion | stop 2 × ATR, +1R sell 60%, +2R sell 40%, max 24 h |
| trend | stop 2 × ATR, no target, trail 3 × ATR, max 336 h |
| long_term | stop 2.5 × daily ATR, no target, trail 4 × ATR, max 180 days |

The size always follows from the risk per trade, so a wider stop trades a smaller position. Walk-forward
backtesting with a holdout is the intended way to choose a plan.

## Live signals (phase 4)

On each processed 15m candle the engine first moves every open signal forward, then looks for new ones:

1. **New signal.** For each strategy switched on under Riset › Strategi, every fresh universe pair is
   evaluated on the newest closed candle. When every rule passes and the pair has no open signal for that
   strategy, a signal is created in state ACTIVE with the reasons, the ATR and structure low at that moment,
   the exit plan, and the size your risk settings would give (with your limits applied: if they would block the
   trade, the signal says so). With no trading capital set, a nominal 1,000 USDT is used and labelled.
2. **Paper entry.** The next 15m candle's open plus slippage and half the spread is the paper entry. Stop and
   targets are recomputed from that price, exactly as in the backtester → TRIGGERED, and (if paper trading is on)
   a paper trade is opened in the journal (`is_paper`, linked by `signal_id`, tagged `auto-paper`). Paper trades
   are sized at your risk per trade without the portfolio limits, so every signal can be measured.
3. **Following the trade.** Each later candle goes through `backtest/positions.step`, the same function the
   backtester uses: stop first if a candle touches both, take-profits only when traded through, stop moves from
   the next candle, time limit. Missed candles (worker down) are caught up in order.
4. **End.** COMPLETED if any target filled, STOPPED if the stop hit before any target, EXPIRED on the time limit
   without a target or when no entry was possible (missing next candle, stop impossible, size zero). The paper
   trade gets its weighted exit price, total fees and P/L; the signal gets its result in % and R.

A signal is a rule match, not a prediction: there is no partial score. `score` is stored as 100 with the list
of rules that passed. Results per strategy (signals, closed, win rate, average and total R) are shown on the
Riset › Strategi page from these paper fills.

**AI second opinion** (optional per strategy): after a new signal is stored, the AI analyst is asked about the
pair with your saved key and daily cap; its answer is linked to the signal (`ai_prediction_id`), sent to
Telegram, and scored like any other prediction. It never changes the signal.

**Telegram alerts:** a bot token from @BotFather, stored encrypted with `AI_KEY_ENCRYPTION_SECRET`; the chat is
found from the bot's latest message. Alerts: new signals (pair, strategy, stop and targets with %, size, the
reasons), and optionally entries, targets and exits. Errors never echo the token. Valtrixo never places orders.

## Futures signals

Each live strategy runs on **Spot** or **Futures** (chosen per strategy under Riset › Strategi; short
strategies are futures only). Spot strategies scan the Spot universe on Spot candles. Futures strategies scan
the **futures universe on futures candles only** (since step 2); Spot candles are never used in their place.

- The worker's futures data service (`market/futures_data.py`) keeps its own universe: the most liquid
  trading USDT-M perpetuals by 24h futures volume (default 50, with spread and age filters), stored in
  `futures_symbols`. It stores their closed 15m, 1h, 4h and 1d candles (`futures_candles`; BTCUSDT too, for
  the market filter) and every 5 minutes their mark and index price, basis, funding rate and open interest
  (`futures_metrics`).
- A futures strategy is evaluated on a contract only when its newest stored futures 15m candle is the bar being
  processed and every timeframe is fresh. A late contract waits (listed as `futures_stale` in the engine's
  status and on Trading › Sinyal); a later bar is tried again. The engine waits up to three minutes after a
  close for the futures universe to store the bar when a futures strategy runs live.
- The signal is priced at the contract's **mark price** and sized with the leverage recommendation in
  RISK_MANAGEMENT.md (leverage, margin, approximate liquidation price), plus the current funding rate.
- The paper trade is filled and followed on **futures 15m candles** (stored ones, or fetched from Binance when a
  candle is missing), with the taker fee on market fills and stops, the maker fee on take-profits, and
  **funding** paid or received at each settlement. The journal paper trade records market, direction, leverage
  and funding.
- A contract without a Spot pair of the same symbol (for example 1000-prefixed contracts) gets its own `assets`
  record, marked `FUTURES_ONLY` and never part of the Spot universe, so it can carry signals and journal trades.

If Binance Futures cannot be reached (for example HTTP 451 from a restricted server location), the data service
pauses and retries, the reason is shown on Pasar › Scanner › Futures and on Trading › Sinyal, no futures signal is
created, and open futures paper trades catch up once data is available again. Spot signals are unaffected.
`FUTURES_ENABLED=false` switches the futures data off; futures signals then wait.

## State machine

```
ACTIVE → TRIGGERED → TP1 → TP2 → TP3 → COMPLETED
   │         │        │     │
   └─────────┴────────┴─────┴──▶ STOPPED | EXPIRED
```

Signals of the decision engine (DECISION_ENGINE.md) start in `PENDING_ENTRY` instead of `ACTIVE`: they enter on the
first 15m open inside their zone, become `INVALIDATED` when the stop is touched first, or `EXPIRED` after 4 hours.

- Every change is written to `signal_events` (append-only, enforced by trigger) with a snapshot, in the same
  transaction as the `signals` update.
- `setup_key` is `strategy:symbol:bar`; at most one open signal per pair and strategy.
- Price-driven transitions use closed 15m candles. The worker's state (`signal_engine_state`) records the last
  processed candle and any error, shown at the top of Trading › Sinyal.

## Tests

- Indicator reference and no-look-ahead tests (`tests/unit/test_indicators.py`).
- Strategy tests on synthetic markets, including 1H alignment and a falling market that must give no long
  signals (`tests/unit/test_strategies.py`, `test_candles.py`).
- Live engine against PostgreSQL (`tests/integration/test_signals.py`): signal → paper entry → TP1 (stop moved
  to entry) → TP2 → COMPLETED with the expected R and journal exit; a stop-out; a missing entry candle; waiting
  for candles that are not stored yet; no signal on stale data; Telegram switches; the AI second opinion; the
  live-strategy, signals and Telegram API routes; and that the event history cannot be edited.

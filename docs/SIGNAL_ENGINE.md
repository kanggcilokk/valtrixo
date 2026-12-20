# Signal engine (strategies implemented in phase 3; live signals in phase 4)

**Status:** indicators, the two strategies and their exit plans are implemented and backtestable
(`valtrixo/signals/`). Nothing yet evaluates them on live candles or shows live signals; that is phase 4. A
strategy's signals are treated as actionable only after it passes walk-forward backtesting and the paper-trading
criteria in IMPLEMENTATION_PLAN.md.

## Inputs and preconditions

- Only **closed** candles from `market_candles` with a native source (`rest` or `ws`). Aggregated candles awaiting
  verification and forming candles are never used.
- An asset is evaluated only when its latest snapshot is `data_status = ok` on every timeframe the strategy uses.
  Otherwise the result is WAIT with reason "stale or incomplete market data".
- Evaluation runs from `MarketDataEngine.scan_hooks` after each scanner pass.
- Each evaluation is deterministic: the same candles and strategy version always give the same output.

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

Both are long-only and share a trend filter: 1D close above EMA50; 4H EMA20 above EMA50 and 4H close above EMA50;
1H close above EMA50; BTC 4H close above its EMA50 (no new longs while BTC is falling).

**Trend pullback 1.0.0** adds: a 15m low within 0.3% of the 15m EMA20 in the last 6 bars; 15m close back above
EMA20; 15m RSI dipped below 45 in the last 6 bars and now crosses back above 50; volume at least its 20-bar
average; close no more than 1 ATR above EMA20.

**Range breakout 1.0.0** adds: 15m close above the highest high of the previous 48 bars (12 hours); volume at
least 1.5× its average; close in the top 30% of the bar's range; close no more than 2.5 ATR above EMA20.

Every signal carries the reasons behind it (the actual indicator values). Changing any rule or number makes a
new version; the `strategies` table stores name, version, rules and parameters.

## Exit plans

Percent of the entry price (`signals/exits.py`): a stop, up to five take-profits each selling a share of the
position, the stop moved to the entry after TP1, an optional trailing stop for the remainder, and a maximum
holding time. Presets: *quick* (stop 3%, +3% / +6%, trail 2.5%, 48 h), *standard* (stop 5%, +5% / +10%, trail 4%,
48 h), *patient* (stop 10%, +5% / +12%, trail 6%, 168 h). The size always follows from the risk per trade, so the
patient preset trades a smaller position. The backtester's walk-forward mode is the intended way to choose the
percentages.

## Scoring (phase 4 design)


| Component | Points |
| --- | --- |
| Higher-timeframe trend | 25 |
| Market structure | 20 |
| Momentum | 20 |
| Volume confirmation | 15 |
| Entry quality | 10 |
| Risk/reward quality | 10 |

Bands: 85–100 strong setup, 75–84 valid setup, 60–74 watchlist, below 60 no trade. **A score ranks setups; it is
not a probability of winning,** and the UI will say so wherever a score appears.

## Signal types

- **BUY:** bullish trend and structure, positive momentum, acceptable volume, a valid entry zone, risk/reward at
  or above the configured minimum, and approval from the risk engine (`risk/sizing.py`, already implemented).
- **SELL:** in Spot mode, exit or reduce an existing holding, triggered by explicit exit or invalidation rules.
  Never presented as opening a short.
- **WAIT:** insufficient confirmation, conflicting timeframes, poor entry, unacceptable risk/reward, or stale or
  incomplete data. The reason is always recorded.

Every signal stores: symbol, direction, score and breakdown, strategy name and version, current price, entry zone,
stop loss, TP1–TP3, risk/reward, timeframe confirmation, indicator snapshot, explanation, invalidation
conditions, creation and expiry time, and `data_as_of` (close time of the newest candle used). The table already
exists (see DATABASE_SCHEMA.md).

## State machine

```
WAIT → CANDIDATE → ACTIVE → TRIGGERED → TP1 → TP2 → TP3 → COMPLETED
                      │          │        │     │
                      └──────────┴────────┴─────┴──▶ STOPPED | EXPIRED
```
- Transitions are validated in code against an allow-list and written to `signal_events` (append-only, enforced by
  trigger) with a full snapshot, in the same transaction as the `signals` update.
- `setup_key` identifies one setup (for example strategy version + entry timeframe + the swing that defines the
  setup). The partial unique index rejects a second open signal for the same asset, strategy and setup.
- Price-driven transitions (TRIGGERED, TP1–3, STOPPED) use closed 1m candles; when one candle touches both stop and
  target, the stop is assumed first (conservative).

## Tests required before this work is called complete

- Indicator reference tests, including warm-up behaviour.
- Scoring tests with fixed candle sets for each band boundary.
- State-machine tests: every allowed transition, every forbidden one, duplicate-setup rejection.
- A look-ahead test: evaluating at time t must give the same result whether or not candles after t exist.

# Signal engine (Phase 2 design)

**Status: designed, not implemented.** Nothing in the running system generates signals yet, and the dashboard
shows no signal data. This document fixes the rules so Phase 2 can be built and tested against them.

## Inputs and preconditions

- Only **closed** candles from `market_candles` with a native source (`rest` or `ws`). Aggregated candles awaiting
  verification and forming candles are never used.
- An asset is evaluated only when its latest snapshot is `data_status = ok` on every timeframe the strategy uses.
  Otherwise the result is WAIT with reason "stale or incomplete market data".
- Evaluation runs from `MarketDataEngine.scan_hooks` after each scanner pass.
- Each evaluation is deterministic: the same candles and strategy version always give the same output.

## Indicators

Implemented in NumPy under `valtrixo/signals/indicators.py`, each with unit tests against hand-computed or
published reference values:

| Indicator | Definition |
| --- | --- |
| EMA 20 / 50 / 200 | α = 2 / (n + 1), seeded with the SMA of the first n closes |
| RSI 14 | Wilder smoothing of gains and losses |
| MACD 12, 26, 9 | EMA12 − EMA26; signal = EMA9 of MACD; histogram = MACD − signal |
| ATR 14 | Wilder smoothing of true range |
| ADX 14 | Wilder +DI / −DI and DX smoothing |
| VWAP | Session VWAP reset at 00:00 UTC, typical price × volume |
| Volume SMA 20 | Simple mean of the last 20 volumes |
| Bollinger Bands 20, 2 | SMA20 ± 2 × population standard deviation |
| Swing high / low | Fractal pivot with k candles each side; confirmed only k candles after the pivot (no look-ahead) |
| BOS / CHoCH | Break of the last confirmed swing in the trend direction (BOS) or against it (CHoCH), on a close beyond the level |

Warm-up: an indicator value exists only after enough candles (for example EMA200 needs 200); before that the
value is null, never extrapolated.

## Timeframe roles

1D macro trend · 4H primary trend · 1H setup confirmation · 15m entry confirmation · 5m entry refinement · 1m
optional execution timing.

## Scoring (maximum 100)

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
  or above the configured minimum, and approval from the risk engine (Phase 3).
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

## Tests required before Phase 2 is called complete

- Indicator reference tests, including warm-up behaviour.
- Scoring tests with fixed candle sets for each band boundary.
- State-machine tests: every allowed transition, every forbidden one, duplicate-setup rejection.
- A look-ahead test: evaluating at time t must give the same result whether or not candles after t exist.

# Technical design

This document describes how Phase 1 works. Later phases have their own design documents (SIGNAL_ENGINE.md,
RISK_MANAGEMENT.md, BACKTESTING_METHODOLOGY.md).

## 1. Time

- Every timestamp is integer UTC milliseconds in Python and `timestamptz` in PostgreSQL. Naive datetimes are
  rejected (`datetime_to_ms` raises).
- Binance conventions: a kline's `close_time = open_time + interval − 1 ms`. Intraday and daily buckets align to
  00:00 UTC; weekly buckets open Monday 00:00 UTC (`Timeframe.bucket_start`).
- Database sessions run with `timezone=UTC`.

## 2. Binance REST client (`market/binance_rest.py`)

| Concern | Behaviour |
| --- | --- |
| Endpoints | `exchangeInfo` (weight 20), `ticker/24hr` all symbols (80), `ticker/bookTicker` all symbols (4), `klines` (2, max 1000 rows), `time`, `ping` |
| Weight budget | `WeightLimiter` uses fixed one-minute windows like Binance. Default budget is 50% of the limit reported in `exchangeInfo.rateLimits`. A request waits for the next window rather than exceed the budget. |
| Server count | `X-MBX-USED-WEIGHT-1M` is adopted when it is higher than the local estimate (other clients on the same IP). |
| 429 | `Retry-After` blocks every request for that long, then the request is retried. |
| 418 | Blocks for `Retry-After` and raises `BinanceBannedError`; the worker backs off for at least that long. |
| 451 | Raises `BinanceRestrictedLocationError` immediately (not retryable). The worker retries startup every 15 minutes and reports the reason. |
| 403 (WAF), 5XX, network errors | Exponential backoff with jitter, up to `BINANCE_MAX_RETRIES`. GET requests are idempotent, so retrying is safe. |
| Other 4XX | `BinanceRequestError` with Binance's `code` and `msg`; not retried. |
| History | `klines_range` pages forward 1000 at a time; `closed_only` drops the forming kline. |

## 3. WebSocket client (`market/binance_ws.py`)

- Combined stream URL: `<base>/stream?streams=btcusdt@kline_1m/ethusdt@kline_1m/...`.
- Symbols are split into connections of at most `WS_MAX_STREAMS_PER_CONNECTION` (sorted, so chunks are stable
  when the universe changes; only changed chunks reconnect).
- The server pings every 20 s; the `websockets` library answers automatically. No client pings are sent, which
  keeps well inside the 5-messages-per-second limit.
- A connection silent for `WS_STALE_SECONDS` is closed and replaced. Connections rotate at `WS_ROTATE_HOURS`
  (Binance disconnects at 24 h). `serverShutdown` events trigger an immediate reconnect.
- Reconnects use exponential backoff (1 s base, 60 s cap, jitter), well inside the 300 connection attempts per
  5 minutes per IP.
- After each reconnect `on_reconnect` is called with the disconnect time. Missed candles are recovered by the
  gap logic below.

## 4. Candle processing (`market/aggregator.py`, `scanner/engine.py`)

```
WS event ─▶ parse ─▶ validate_candle ─▶ CandleAggregator.ingest ─┬─ duplicate ─▶ counted, dropped
                                                                  ├─ gap ───────▶ REST fill, in order ─▶ ingest
                                                                  └─ result ────▶ closed buffer ─▶ market_candles
                                                                                  forming buffer ─▶ market_candles_forming
                                                                                  reconcile queue ─▶ native REST kline
```

**Validation** (`market/validation.py`). Each candle is rejected when: its open time is not aligned to the
timeframe; its close time ≠ open + interval − 1; any price ≤ 0; low > min(open, close) or high < max(open,
close); volume, quote volume or trades are negative; taker volume exceeds total volume; it opens more than 5 s
in the future; or it is flagged closed before its close time. Series validation also reports out-of-order
input, identical duplicates (dropped) and conflicting duplicates (both dropped), plus gaps.

**Idempotency.** The aggregator tracks the last processed closed 1m open time per symbol. Any closed or forming
candle at or before it is a duplicate. In the database, the primary key `(asset_id, timeframe, open_time)`
plus `ON CONFLICT ... DO UPDATE WHERE values differ` makes re-writes no-ops.

**Gaps.** A 1m candle that skips minutes is not applied. The engine fetches the missing minutes over REST and
feeds them in order, then applies the waiting candle. If REST lacks the newest minute (not final yet), it
retries for up to about 3 seconds. Minutes Binance genuinely has no data for (exchange outages) are accepted
with `accept_gap`; every higher-timeframe bucket that lost minutes is marked incomplete.

**Higher timeframes.** Each higher timeframe keeps a running bucket of closed 1m candles. When the bucket's
last minute closes:
- every constituent seen → an `aggregated` closed candle is emitted immediately and queued for reconciliation;
- otherwise → nothing is emitted and Binance's native kline is fetched instead.

**Reconciliation.** After `RECONCILE_DELAY_SECONDS`, the native kline for each aggregated candle is fetched.
It always replaces the aggregated row (`source='rest'`); differences increment `reconcile_mismatches` and
are logged as `data.reconcile_mismatch`. Not-yet-closed native klines are retried with backoff (5 attempts).

**Seeding after backfill.** When a symbol is added, every timeframe is backfilled over REST (`BACKFILL_CANDLES`
each, only what the database lacks). The current bucket of each higher timeframe is then rebuilt by tiling
`[bucket_start, last_closed_1m]` with the largest stored closed candles (for example 1d + 1h + 1m pieces for
the weekly bucket), so the first live close produces a complete candle without replaying thousands of minutes.

**Forming candles.** Every timeframe has a forming view: the closed minutes of the bucket so far merged with
the forming 1m candle. Views missing earlier minutes are flagged `is_partial`. Forming candles are flushed
every `FORMING_FLUSH_SECONDS` and never used for confirmed signals.

## 5. Universe (`market/universe.py`)

1. All Spot symbols quoted in USDT from `exchangeInfo`.
2. Excluded, with a recorded reason: not `TRADING` or spot trading disabled (`inactive`); stablecoin or fiat
   base asset (`stablecoin_pair`); manual list (`manual_exclusion`); no 24h ticker; 24h quote volume below
   `UNIVERSE_MIN_QUOTE_VOLUME` (`insufficient_liquidity`); empty or crossed book (`no_order_book`); spread
   above `UNIVERSE_MAX_SPREAD_BPS` (`spread_too_wide`).
3. Ranked by 24h quote volume (default universe: 30). Walking down the ranking, symbols whose first daily kline is younger than
   `UNIVERSE_MIN_HISTORY_DAYS` are excluded (`insufficient_history`) until `UNIVERSE_SIZE` are selected;
   the rest are `below_rank_cutoff`.
4. Listing dates are cached in `assets.listed_at`, so the history check costs one request per symbol, once.
5. Refreshed every `UNIVERSE_REFRESH_MINUTES`. Each scanner run stores the exact universe it scanned
   (`scanner_runs.universe`) to support survivorship-bias-free backtests later.

Spread (bps) = (ask − bid) / ((ask + bid) / 2) × 10,000.

## 6. Scanner and freshness (`scanner/engine.py`, `scanner/health.py`)

Every `SCANNER_INTERVAL_MINUTES` (default 5), 5 seconds after the boundary, the scanner records a
`scanner_runs` row and one `market_snapshots` row per universe asset: last price, 24h statistics, bid/ask, spread, rank, and per-timeframe health.

A timeframe is **stale** when `now − (last_closed_open + interval) > interval × (DATA_STALE_FACTOR − 1) +
DATA_STALE_GRACE_SECONDS`, and **missing** when no closed candle is stored. An asset is `ok` only when every
timeframe is ok; `incomplete` if any is missing; `stale` if any is stale; `unavailable` without a ticker.
The signal engine (phases 3–4) will refuse to publish a signal for any asset that is not `ok` (brief: never publish signals based on
stale data).

## 7. Worker supervision (`worker.py`)

- Polls `scanner_state.desired_state` every `SCANNER_CONTROL_POLL_SECONDS`; starts or stops the engine.
- Heartbeats every `SCANNER_HEARTBEAT_SECONDS` with observed state and engine counters.
- Observed state: `starting`, `running`, `degraded` (a stream disconnected, or no closed candle for 3 minutes),
  `stopped`, `error`.
- Startup failures back off: 15 minutes after HTTP 451, at least `Retry-After` after a ban, otherwise 15 s
  doubling to 10 minutes.
- SIGTERM stops the engine, flushes buffers and reports `stopped`.
- The API treats a heartbeat older than 3 intervals plus one poll as a dead worker and reports `error`.

## 8. API security

| Mechanism | Detail |
| --- | --- |
| Roles | `read` (`API_READ_TOKEN`), `write` (`API_WRITE_TOKEN`: journal and risk limits) and `admin` (`API_ADMIN_TOKEN`: scanner control). Bearer tokens compared in constant time; each role includes the ones before it. |
| Production guard | Startup fails unless the read, admin and ticket secrets are at least 32 characters (and the write token too, when set). |
| Development | With no tokens at all, read and write endpoints are open; admin endpoints stay disabled (503) without an admin token. |
| Dashboard edits | The Next.js server holds the write token and forwards journal and risk edits only when `DASHBOARD_BASIC_AUTH` protects the dashboard (or in local development). |
| WebSockets | `?ticket=` from `POST /api/auth/ws-ticket`: HMAC-SHA256 over `{exp, role}`, default lifetime 60 s. The dashboard server requests it with the read token, so long-lived tokens never reach the browser. |
| Rate limiting | Sliding 60-second window per client IP (`X-Forwarded-For` only when `API_TRUST_PROXY_HEADERS=true`). In memory, per instance. `/api/health` is exempt. |
| Input | Symbols must match `^[A-Z0-9]{2,30}$`; timeframes are an enum; limits are bounded. |
| Headers | `X-Request-ID`, `X-Content-Type-Options: nosniff`, `Cache-Control: no-store`. OpenAPI docs are disabled in production. |

## 9. Observability

Structured JSON logs on stdout (Render captures them). Notable events: `ws.connected`, `ws.stale`,
`ws.reconnect_scheduled`, `binance.rest.rate_limited`, `engine.gap_filled`, `engine.exchange_gap`,
`data.reconcile_mismatch`, `engine.candle_rejected`, `scanner.run`, `worker.start_failed`, `http.request`.
Engine counters are published in the heartbeat and shown on the dashboard under Pengaturan › Sistem.

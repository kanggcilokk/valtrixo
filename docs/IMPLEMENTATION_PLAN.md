# Implementation plan

One phase at a time. A phase is complete only when its tests, lint, type checks and build pass and its known
limitations are written down here.

## Phase 1: foundation and market data — complete (December 2026)

| # | Brief item | Delivered in |
| --- | --- | --- |
| 1 | Next.js dashboard foundation | `apps/web`: 9-section shell, Overview, Market scanner, Asset analysis, Settings; later sections state their phase and show no sample data |
| 2 | FastAPI backend | `valtrixo/api`: typed schemas, bearer roles, rate limiting, uniform errors |
| 3 | Binance REST integration | `market/binance_rest.py`: weight budget, 429/418/451 handling, paging |
| 4 | Binance WebSocket integration | `market/binance_ws.py`: combined streams, stale detection, 24 h rotation, backoff |
| 5 | Historical OHLCV collection | `MarketDataEngine._backfill_symbol`: per-timeframe backfill of what the database lacks |
| 6 | Market data validation | `market/validation.py`: candle and series checks; database CHECK constraints |
| 7 | Multi-timeframe candle processor | `market/aggregator.py` + native reconciliation in `scanner/engine.py` |
| 8 | Dynamic cryptocurrency universe | `market/universe.py`: top 100 USDT pairs, liquidity, spread, history and stablecoin filters |
| 9 | Market scanner | `scanner/engine.py` (runs every minute) + `worker.py` (always on, independent of the dashboard) |
| 10 | Database schema | Alembic `0001`: all 12 required tables plus `market_candles_forming` and `scanner_state` |

Brief requirements checked: closed candles for confirmed data and forming candles tracked separately;
duplicate processing prevented (aggregator cursor plus primary key); disconnects handled with automatic
reconnect; missing candles detected and recovered; timestamps normalised to UTC; rate limits handled.

### Verification (run in the build sandbox)

| Check | Result |
| --- | --- |
| Backend tests (`pytest`) | 88 passed; 11 live-Binance tests skipped (no network access to Binance from the sandbox) |
| Backend lint (`ruff check`, `ruff format --check`) | clean |
| Backend types (`mypy --strict`) | clean, 33 files |
| Migration | upgrade, downgrade, upgrade, `alembic check`: no drift |
| Dashboard lint (`eslint`), types (`tsc --noEmit`), tests (`node --test`) | clean; 4 formatting tests passed |
| Dashboard build (`next build`) | succeeded |
| Process smoke test | worker and API started against PostgreSQL; with Binance unreachable the worker reported `error` with the exact cause and backed off; start/stop through the admin API took effect within one poll |
| End-to-end UI check | dashboard → API → PostgreSQL in headless Chrome, including the WebSocket ticket flow (rendered against throwaway test fixtures) |

What the tests cover: timeframe maths (including Monday weekly buckets), every validation rule, the rate
limiter, the REST client's status-code handling and paging, the WebSocket client (URL, reconnect, stale
connection, server shutdown, chunking) against a local server, universe filters, aggregation with exact
expected values, gap handling, seeding, upsert precedence, append-only signal events, unique open setups,
retention, API auth/roles/validation/rate limiting, WebSockets, and a full pipeline test (universe → backfill →
live candles → gap fill → aggregation → reconciliation → snapshots → staleness).

### Known limitations of Phase 1

1. **Never run against live Binance yet.** Run `VALTRIXO_LIVE_TESTS=1 pytest tests/live` from a permitted
   location before relying on the data.
2. WebSocket pushes poll PostgreSQL every `API_WS_POLL_SECONDS` (default 2 s), so dashboard updates lag by up to
   that much. Redis pub/sub can replace polling later without changing the WebSocket contract.
3. The API's rate limiter is in memory, so it is per instance.
4. The dashboard has no user accounts. Protect it with Vercel Deployment Protection or `DASHBOARD_BASIC_AUTH`
   before Phase 3 adds a journal and risk data. Scanner start/stop needs the admin token, so it happens
   through the API rather than a dashboard button.
5. Universe refresh reconnects only the changed WebSocket chunks; symbols in those chunks rely on gap
   recovery for the seconds of reconnection.
6. The 24h ticker and book ticker come from REST every minute (84 weight a minute), not from streams.

## Phase 2: signal engine

Design: SIGNAL_ENGINE.md.
1. Indicators in NumPy with reference-value tests (EMA, RSI, MACD, ATR, ADX, VWAP, volume SMA, Bollinger,
   swings, BOS/CHoCH).
2. Strategy registry (`strategies` rows, immutable versions).
3. Multi-timeframe evaluation and weighted scoring; WAIT reasons.
4. Signal state machine with append-only events; duplicate-setup protection already in the schema.
5. `indicator_values` persistence; `GET /api/signals`, `GET /api/signals/{id}`, `WS /ws/signals`.
6. Dashboard: Trading signals page; trend, score and signal columns in the scanner; indicator panels and
   signal history in Asset analysis.
Exit criteria: look-ahead test, state-machine tests, scoring boundary tests.

## Phase 3: risk management

Design: RISK_MANAGEMENT.md. Calculator with exchange precision and costs; portfolio checks gating BUY signals;
`POST /api/risk/calculate`, `GET|PUT /api/settings/risk`; journal endpoints and pages; dashboard
authentication (Supabase Auth or equivalent) before any personal data is stored.

## Phase 4: backtesting

Design: BACKTESTING_METHODOLOGY.md. Event-driven engine reusing Phase 2 and 3 code; historical, chronological,
walk-forward and out-of-sample modes; metrics with formula tests; `POST /api/backtest/run`,
`GET /api/backtest/results/{id}`; Backtesting and Strategy lab pages.

## Phase 5: paper trading

Simulated entries and exits on live closed candles with virtual capital; stop and target monitoring; trade
history, equity curve and analytics. No exchange orders, ever.

## Dependencies and conflicts to watch

- `pandas-ta`: use NumPy implementations instead (archival risk, NumPy 2 compatibility).
- Next.js 16 uses Cache Components; any server-side data fetching must sit inside `<Suspense>` or the build
  fails. The dashboard fetches client-side through `/api/v/*` for that reason.
- `NEXT_PUBLIC_VALTRIXO_WS_URL` is inlined at build time.

# Architecture

Valtrixo Trading Intelligence is a crypto market-scanning and signal-analysis platform for Binance Spot
USDT pairs. **Execution is manual**: no component holds exchange credentials, signs requests or places
orders. The Binance client can only call public market-data endpoints.

Priority order from the brief, used to settle every trade-off:
**data integrity > signal quality > risk management > backtesting > UI polish.**

**Direction (20 December 2026):** a personal tool for the owner's own short-term trading (positions held up to
about two days). Defaults are 50 pairs (plus held coins) and 1m (base) / 15m / 1H / 4H / 1D; position sizing and the journal came
before signals, and a strategy (or the AI analyst) must pass backtesting and paper trading before its signals
are treated as actionable. The phase order is in
IMPLEMENTATION_PLAN.md.

## 1. Pre-build assessment (December 2026)

| Item | Finding |
| --- | --- |
| Existing repository | None found. The owner's GitHub account had four unrelated repositories and the workspace was empty, so this is a new monorepo. Nothing existing was replaced. |
| Toolchain verified | Node 22, pnpm 10, Python 3.13, pandas 3.0, NumPy 2.5, PostgreSQL 16 |
| Network constraint | The build sandbox could not reach Binance. Everything was built against Binance's documented API and tested against a local fake Binance (REST and WebSocket). A live test suite (`tests/live`) must be run from a permitted network. |
| Indicator library | The original `pandas-ta` announced it would be archived after July 2026 without more support; it now survives as community forks. Phase 3 implemented the indicators in NumPy, validated against reference values. |

### Risks and compatibility concerns

1. **Binance geo-restriction.** Binance answers HTTP 451 to restricted locations, including the US. Render
   defaults to Oregon, so the API and worker are pinned to Frankfurt in `render.yaml`, and the
   market-data-only hosts (`data-api.binance.vision`, `data-stream.binance.vision`) are the defaults. A 451
   is surfaced as a distinct error and retried only every 15 minutes. The browser and Vercel never call Binance.
2. **Always-on scanner.** Render's free instances spin down after 15 minutes idle, and background workers have
   no free instance type, so the worker needs a paid plan.
3. **Supabase connections.** The transaction pooler (port 6543) cannot keep prepared statements; asyncpg
   caches them by default. `DATABASE_POOLER_MODE=transaction` turns caching off. The worker uses the session
   pooler (IPv4, prepared statements allowed).
4. **WebSocket limits.** Binance allows 1024 streams per connection and 5 incoming messages per second, and
   drops each connection at 24 hours. Valtrixo subscribes to 1m klines only (100 streams), sends no client
   pings, and rotates connections at 23 hours.
5. **REST bans.** A 429 escalates to a 418 IP ban (2 minutes up to 3 days). The client keeps its own weight
   budget (50% of the exchange limit by default), adopts the server's `X-MBX-USED-WEIGHT-1M` count, and obeys
   `Retry-After`.
6. **Vercel and WebSockets.** Vercel functions cannot hold WebSocket connections, so the browser connects to
   the API on Render directly, using a short-lived signed ticket.
7. **Storage.** 186 bytes per candle row measured with indexes. With the personal defaults (30 pairs, 1m kept
   two days) the database settles around 130 MB; see DATABASE_SCHEMA.md.

## 2. System context

```
                 ┌──────────────────────────── Render (Frankfurt) ────────────────────────────┐
 Binance Spot    │  valtrixo-worker (background worker)          valtrixo-api (web service)   │
 market data ───▶│  ├─ universe selection (REST, hourly)         ├─ REST  /api/...             │
 REST + WS       │  ├─ kline streams (WS, 1m)                    ├─ WS    /ws/market            │
 (read-only)     │  ├─ candle processor + gap fill               │        /ws/scanner-status    │
                 │  ├─ native reconciliation (REST)              ├─ bearer-token roles          │
                 │  └─ scanner loop (every minute)               └─ rate limiting               │
                 └───────────────┬─────────────────────────────────────────┬──────────────────┘
                                 │ writes                         reads    │  desired state
                                 ▼                                         ▼
                         ┌──────────────── PostgreSQL (Supabase) ────────────────┐
                         │ assets, market_candles, market_candles_forming,        │
                         │ market_snapshots, scanner_runs, scanner_state, ...     │
                         └────────────────────────────────────────────────────────┘
                                                   ▲
         Browser ──▶ Next.js on Vercel (server routes hold the read token) ──▶ API
         Browser ──WebSocket with ticket──────────────────────────────────▶ API /ws/*
```

The worker is the only process that talks to Binance. The API and dashboard read only from PostgreSQL, so
the scanner keeps running whether or not anyone has the dashboard open, and dashboard traffic can never
consume Binance rate limit.

## 3. Repository layout

```
valtrixo/
├─ apps/web/                     Next.js 16 App Router dashboard (TypeScript, Tailwind 4, Lightweight Charts 5)
│  └─ src/
│     ├─ app/                    pages (10 sections) + route handlers (/api/v/*, /api/ws-ticket)
│     ├─ components/             rail, status strip, integrity matrix, candle and equity charts, states
│     ├─ lib/                    typed API contracts, formatting, polling + stream hooks
│     └─ proxy.ts                optional HTTP Basic protection
├─ services/engine/              Python package `valtrixo`
│  ├─ valtrixo/core/             settings, logging, timeframe maths, domain models
│  ├─ valtrixo/market/           Binance REST/WS clients, rate limiter, validation, aggregator, universe
│  ├─ valtrixo/scanner/          market-data engine, freshness rules
│  ├─ valtrixo/db/               ORM models, repositories, Alembic migrations
│  ├─ valtrixo/api/              FastAPI app, schemas, auth, rate limiting, WebSockets
│  ├─ valtrixo/risk/             position sizing and journal arithmetic (pure Decimal)
│  ├─ valtrixo/signals/          indicators, multi-timeframe bars, strategies, exit plans
│  ├─ valtrixo/backtest/         archive loader, backtester, metrics, optimisation, jobs, CLI
│  ├─ valtrixo/ai/               AI analyst: key encryption, provider clients, context, checks, scoring
│  ├─ valtrixo/paper/            live signal engine and paper trading
│  ├─ valtrixo/decision/         decision engine: rules and score, holdings, strategy records, messages
│  ├─ valtrixo/opportunity/      every setup found and how it ended, market regimes; a process of its own
│  ├─ valtrixo/alerts/           Telegram client and the look of the messages
│  ├─ valtrixo/worker.py         supervisor process
│  └─ tests/                     unit/ integration/ live/
├─ docs/                         this documentation set
├─ deploy/vps/                   systemd units, Caddyfile and update script for a single VPS
├─ render.yaml                   Render Blueprint (API + worker, Frankfurt)
├─ docker-compose.yml            optional local PostgreSQL
├─ Makefile                      setup, run, check targets
└─ .env.example                  every environment variable, documented
```

## 4. Module boundaries

| Module | Responsibility | Depends on |
| --- | --- | --- |
| `core` | Settings, timeframe arithmetic, typed domain models | — |
| `market` | Binance I/O, validation, aggregation, universe rules; fundamentals from Coin Metrics (`onchain`). `aggregator` and `validation` are pure (no I/O). | `core` |
| `db` | Schema, migrations, idempotent repositories | `core`, `market` (types only) |
| `scanner` | Orchestrates market → db; computes freshness; scanner runs | `market`, `db` |
| `risk` | Position sizing and journal statistics; pure functions with no I/O | — |
| `api` | HTTP/WS contracts, auth (read / write / admin), rate limiting. Never calls Binance; calls the AI provider only on request. | `db`, `risk`, `scanner.health`, `backtest`, `ai` |
| `signals` | Indicators, closed-candle multi-timeframe alignment, versioned strategies, exit plans; pure NumPy | `core` |
| `backtest` | History archive (checksummed), event-driven backtester sizing every entry with `risk`, metrics, grid / out-of-sample / walk-forward, job runner | `signals`, `risk`, `db` (jobs only) |
| `ai` | The owner's OpenAI / Anthropic key (encrypted), context from stored candles, JSON-schema requests, rule checks, prediction log, forward scoring | `signals`, `risk`, `db`, `scanner.health` |
| `worker` | Process supervision, desired/observed state, heartbeat; runs queued backtests, the signal engine and AI scoring | `scanner`, `backtest`, `ai`, `paper` |
| `paper` | Live signals on each closed 15m candle and their paper trades, using `backtest.positions` for fills and exits | `signals`, `backtest`, `db`, `risk`, `alerts`, `ai` |
| `decision` | `rules`, `holdings` and `records` are pure: which setups become signals, what to do with holdings, how strategies and the engine did in history. `service` runs them inside the signal engine's transaction; `messages` sends the outbox; `evaluate` is the weekly command | `signals`, `backtest`, `portfolio`, `forecast` (history, results), `db` |
| `opportunity` | Every setup the strategies find, why it was refused, how it ended; the market regime. `regime`, `detect`, `follow` and `gates` are pure; `worker` is its process. Reads what the others wrote in read-only transactions and writes its own four tables. No other module imports it, except the API's read-only routes | `signals`, `backtest`, `decision`, `paper` (sizing, candle counts), `market`, `db` |
| `alerts` | Telegram Bot API client; errors never contain the token | — |

The dashboard depends only on the API's typed contracts (`apps/web/src/lib/types.ts` mirrors
`valtrixo/api/schemas.py`).

## 5. Key decisions

- **One ingestion point.** Only the worker calls Binance; everything else reads PostgreSQL.
- **1m streams, local aggregation, native verification.** Higher timeframes are built from complete runs of
  closed 1m candles for immediacy, then replaced by Binance's own closed kline a few seconds later. Mismatches
  are counted and logged.
- **Closed and forming candles are physically separate** (`market_candles` vs `market_candles_forming`). The
  repository refuses to write a forming candle to the closed table.
- **Database-mediated control.** `POST /api/scanner/start|stop` writes a desired state; the worker polls it,
  so no Redis is needed in Phase 1.
- **Decimal end to end.** Prices and volumes stay `Decimal` in Python, `numeric` in PostgreSQL and strings in
  JSON. Float conversion happens only inside the chart.
- **No sample data in the product.** Sections for later phases state what they will contain and show nothing
  else. Test fixtures live under `tests/` only.

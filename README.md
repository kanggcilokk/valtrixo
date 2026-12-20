# Valtrixo Trading Intelligence

Crypto market scanning and explainable signal analysis for Binance Spot USDT pairs.

**Manual execution only.** Valtrixo reads public market data. It holds no exchange keys, never places orders
and never requests withdrawal permissions. Signals (from Phase 2) are information for a person to act on, and a
signal score is never a probability of winning.

## Status

| Phase | Scope | State |
| --- | --- | --- |
| 1 | Foundation and market data: Binance REST + WebSocket ingestion, validation, multi-timeframe candles, dynamic top-100 universe, always-on scanner, database schema, API, dashboard shell | **Complete** (see the verification table in [IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md)) |
| 2 | Signal engine | Designed ([SIGNAL_ENGINE.md](docs/SIGNAL_ENGINE.md)) |
| 3 | Risk management | Designed ([RISK_MANAGEMENT.md](docs/RISK_MANAGEMENT.md)) |
| 4 | Backtesting | Designed ([BACKTESTING_METHODOLOGY.md](docs/BACKTESTING_METHODOLOGY.md)) |
| 5 | Paper trading | Planned |

Phase 1 has not yet run against live Binance: the build environment had no network access to it. Run the live
test suite (below) from a permitted location first.

## How it fits together

```
Binance (read-only) ──▶ worker ──▶ PostgreSQL ◀── API ◀── Next.js dashboard ◀── you
                         │                        ▲
                         └─ scanner every minute  └─ WebSocket (signed ticket) from the browser
```
Only the worker talks to Binance, so the scanner keeps running when nobody has the dashboard open. Details:
[ARCHITECTURE.md](docs/ARCHITECTURE.md) and [TECHNICAL_DESIGN.md](docs/TECHNICAL_DESIGN.md).

## Quick start (local)

Requirements: Python 3.12+ (3.13 tested), Node 22.18+, pnpm 10, PostgreSQL 16, and network access to Binance
from a permitted location (not the US).

```bash
make setup                       # backend venv + dashboard packages
cp .env.example services/engine/.env
cp .env.example apps/web/.env.local
docker compose up -d postgres    # or a native PostgreSQL with role/password valtrixo
make migrate
make worker                      # terminal 1: backfills, then streams and scans
make api                         # terminal 2: http://localhost:8000/api/docs
make web                         # terminal 3: http://localhost:3000
```

The worker starts because the migration sets the scanner's desired state to `running`. To stop or start it,
set `API_ADMIN_TOKEN` in `services/engine/.env`, restart the API, then:
```bash
curl -X POST -H "Authorization: Bearer $API_ADMIN_TOKEN" localhost:8000/api/scanner/stop
```

## Checks

```bash
make check                       # ruff, mypy, eslint, tsc, pytest, node tests, next build
cd services/engine && VALTRIXO_LIVE_TESTS=1 .venv/bin/pytest tests/live -v   # real Binance, permitted network only
```
Integration tests need a disposable PostgreSQL database (`TEST_DATABASE_URL`, default
`valtrixo_test` on localhost); they are skipped if it is unreachable.

## Repository

```
apps/web/          Next.js 16 dashboard
services/engine/   Python package: market data, scanner, API, worker (+ tests, migrations)
docs/              Architecture, design, schema, API, phases, deployment
render.yaml        Render Blueprint (API + worker in Frankfurt)
.env.example       Every environment variable, documented
```

## Documentation

- [ARCHITECTURE.md](docs/ARCHITECTURE.md): assessment, risks, system context, module boundaries
- [TECHNICAL_DESIGN.md](docs/TECHNICAL_DESIGN.md): rate limits, streams, candle processing, freshness, security
- [IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md): phase plan, Phase 1 verification, known limitations
- [DATABASE_SCHEMA.md](docs/DATABASE_SCHEMA.md): tables, constraints, retention, capacity
- [API_DOCUMENTATION.md](docs/API_DOCUMENTATION.md): endpoints, auth, errors, WebSocket protocol
- [SIGNAL_ENGINE.md](docs/SIGNAL_ENGINE.md), [RISK_MANAGEMENT.md](docs/RISK_MANAGEMENT.md), [BACKTESTING_METHODOLOGY.md](docs/BACKTESTING_METHODOLOGY.md): designs for phases 2–4
- [DEPLOYMENT_GUIDE.md](docs/DEPLOYMENT_GUIDE.md): Supabase, Render, Vercel, operations

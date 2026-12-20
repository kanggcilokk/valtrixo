# Database schema

PostgreSQL 16 (Supabase in production). The schema is owned by Alembic: `services/engine/valtrixo/db/migrations`.
Revision `0001` creates every table below; `alembic check` reports no drift between the ORM models and the
migration.

Conventions:
- Every timestamp is `timestamptz`, written in UTC (sessions run with `timezone=UTC`).
- Prices and volumes are unconstrained `numeric`: exact decimals, stored with trailing zeros removed.
- Timeframes are stored as Binance interval strings and checked against `('1m','5m','15m','30m','1h','4h','1d','1w')`.

## Tables

### Market data (Phase 1, populated)

| Table | Purpose | Key | Notable constraints and indexes |
| --- | --- | --- | --- |
| `assets` | Every Binance Spot USDT symbol seen, with exchange precision rules, listing date, universe membership, rank and exclusion reason | `id`; unique `symbol` | `ix_assets_in_universe_rank` |
| `market_candles` | **Closed candles only**, every timeframe | PK `(asset_id, timeframe, open_time)` | `CHECK low <= high AND low > 0`; `source IN ('rest','ws','aggregated')`; BRIN on `open_time` for retention deletes |
| `market_candles_forming` | Latest forming candle per asset and timeframe; never used for signals | PK `(asset_id, timeframe)` | `is_partial` marks buckets missing earlier minutes; upserts never move `open_time` backwards |
| `scanner_runs` | One row per scanner pass, including the exact universe scanned (survivorship-bias record) | `id` | `status IN ('running','completed','partial','failed')`; index on `started_at` |
| `market_snapshots` | Per-asset scan output: price, 24h stats, bid/ask, spread, rank, per-timeframe health | `id`; FK `scanner_run_id` (cascade) | index `(asset_id, captured_at DESC)` and `(scanner_run_id)` |
| `scanner_state` | Singleton (`id = 1`): desired state from the API, observed state and heartbeat from the worker | `id` | `CHECK id = 1` |

### Analysis (created now, populated from Phase 2 onwards)

| Table | Purpose | Key | Notable constraints and indexes |
| --- | --- | --- | --- |
| `strategies` | Strategy name, version, parameters | `id`; unique `(name, version)` | — |
| `indicator_values` | Indicator snapshot per closed candle and indicator-set version | PK `(asset_id, timeframe, open_time, indicator_set)` | — |
| `signals` | One row per signal with every field the brief requires (score, breakdown, entry zone, stop, TP1–3, R:R, timeframe confirmation, indicator snapshot, explanation, invalidation, creation, expiry) | `id`; FKs to `assets`, `strategies`, `scanner_runs` | direction `BUY/SELL/WAIT`; state machine values; `score` 0–100; `expires_at > created_at`; **unique partial index** on `(asset_id, strategy_id, setup_key)` while the state is not terminal, which prevents duplicate open signals for one setup |
| `signal_events` | Every state transition with a full signal snapshot | `id`; FK `signal_id` | **Append-only**: triggers reject `UPDATE`, `DELETE` and `TRUNCATE` |
| `backtest_runs` | Strategy, mode (historical / walk-forward / out-of-sample), symbols, period, parameters, cost model, data fingerprint, metrics, equity curve | `id` | `period_end > period_start` |
| `backtest_trades` | Simulated fills per run | `id`; FK run (cascade) | `side IN ('LONG')` (Spot: no shorts); `quantity > 0` |
| `trading_journal` | Manual (and later paper) trades, linked to signal and strategy | `id` | positive quantity and price; exit not before entry |
| `risk_settings` | Risk profiles | `id`; unique `profile` | range checks on every limit; at most one active profile. Migration seeds `default` with the brief's test defaults (1% risk, 3 positions, 3% daily loss, 1:2 R:R, 50% exposure, warning after 3 losses; 0.1% fee and 5 bps slippage as configurable starting assumptions) |

Signal states: `WAIT → CANDIDATE → ACTIVE → TRIGGERED → TP1 → TP2 → TP3 → COMPLETED`, with terminal
alternatives `STOPPED` and `EXPIRED`.

## Write rules

- `market_candles` upsert: insert, or update only when values differ. A native Binance candle (`rest`/`ws`)
  replaces an `aggregated` one; an aggregated candle never replaces a native one. Forming candles are refused.
- `signal_events` is never updated or deleted (enforced by trigger).
- `scanner_runs` referenced by a signal are never deleted by retention.

## Retention

Run by the worker shortly after start and then every 6 hours (`repositories.apply_retention`).

| Data | Default | Setting |
| --- | --- | --- |
| 1m candles | 7 days | `RETENTION_DAYS` |
| 5m | 30 days | 〃 |
| 15m | 90 days | 〃 |
| 30m | 180 days | 〃 |
| 1h | 730 days | 〃 |
| 4h, 1d, 1w | kept | 〃 (`0` = keep) |
| Market snapshots | 1 day | `SNAPSHOT_RETENTION_DAYS` |
| Scanner runs | 90 days (unless a signal references them) | `SCANNER_RUN_RETENTION_DAYS` |
| Signals, signal events, backtests, journal | kept | never deleted automatically |

## Capacity planning

Measured on PostgreSQL 16 with realistic BTC values (`tests/integration/test_repositories.py::test_measure_candle_row_size`):
**186 bytes per `market_candles` row including the primary-key and BRIN indexes.** Snapshot rows average
about 926 bytes before indexes, mostly the per-timeframe health JSON.

For 100 assets and the default retention:

| Data | Rows | Size |
| --- | --- | --- |
| 1m, 7 days | 1,008,000 | ≈ 187 MB |
| 5m, 30 days | 864,000 | ≈ 161 MB |
| 15m, 90 days | 864,000 | ≈ 161 MB |
| 30m, 180 days | 864,000 | ≈ 161 MB |
| 1h, 730 days | 1,752,000 | ≈ 326 MB (reached after two years; the initial backfill is 1000 h) |
| 4h + 1d + 1w | +261,000 a year | ≈ +49 MB a year |
| Snapshots, 1 day | 144,000 | ≈ 140 MB |
| **Steady state** | | **≈ 1.1 GB**, plus ≈ 49 MB a year |

On a small database plan (for example Supabase's Free plan, whose size limit was 500 MB at the time of
writing), use a tighter preset and fewer assets:

```
UNIVERSE_SIZE=50
RETENTION_DAYS=1m=2,5m=7,15m=30,30m=60,1h=180
SNAPSHOT_RETENTION_DAYS=1
```
That keeps about 140 MB of candles (growing about 25 MB a year) and 70 MB of snapshots for 50 assets.

## Migrations

```bash
cd services/engine
alembic upgrade head          # apply
alembic downgrade -1          # roll back one revision
alembic check                 # fail if models and migrations differ
alembic revision --autogenerate -m "describe change"   # then review the generated file by hand
```
Changes after Phase 1 must be new revisions (never edit `0001`), additive where possible.

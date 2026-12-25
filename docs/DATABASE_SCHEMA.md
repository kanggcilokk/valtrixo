# Database schema

PostgreSQL 16 (on the VPS, or Supabase). The schema is owned by Alembic: `services/engine/valtrixo/db/migrations`.
Revision `0001` creates every table below; `0002` adds the journal's `setup` label, its integrity checks and an
`exit_time` index. `alembic check` reports no drift between the ORM models and the migrations.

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

### Analysis and trading (journal and risk settings since phase 2; strategies and backtests since phase 3; live signals since phase 4)

| Table | Purpose | Key | Notable constraints and indexes |
| --- | --- | --- | --- |
| `strategies` | Strategy name, version, parameters | `id`; unique `(name, version)` | — |
| `indicator_values` | Indicator snapshot per closed candle and indicator-set version | PK `(asset_id, timeframe, open_time, indicator_set)` | — |
| `signals` | One row per signal with every field the brief requires (score, breakdown, entry zone, stop, TP1–3, R:R, timeframe confirmation, indicator snapshot, explanation, invalidation, creation, expiry) | `id`; FKs to `assets`, `strategies`, `scanner_runs` | direction `BUY/SELL/WAIT`; state machine values; `score` 0–100; `expires_at > created_at`; **unique partial index** on `(asset_id, strategy_id, setup_key)` while the state is not terminal, which prevents duplicate open signals for one setup. Phase 4 adds `exit_plan`, `sizing`, the paper `position` state, `paper_journal_id` and `ai_prediction_id` (both set null on delete), `result_r`, `result_pct`, `closed_at` |
| `signal_events` | Every state transition with a full signal snapshot | `id`; FK `signal_id` | **Append-only**: triggers reject `UPDATE`, `DELETE` and `TRUNCATE` |
| `backtest_runs` | One backtest job: strategy, mode (historical / grid / out_of_sample / walk_forward), symbols, period, request parameters, cost model, data fingerprint, metrics, report (grid rows, folds, notes, data quality), equity curve, progress, error, created/started/finished times | `id` | status `queued/running/completed/failed`; `period_end > period_start`; index `(status, created_at)` for the worker's queue |
| `backtest_trades` | One row per simulated position, with the symbol, average exit, P/L, R, fees, slippage, exit reason and every fill in `details` | `id`; FK run (cascade); optional FK asset (set null) | `side IN ('LONG')` (Spot: no shorts); `quantity > 0` |
| `trading_journal` | Your trades (live or paper) and the signal engine's paper trades (tag `auto-paper`), with a free `setup` label and optional links to signal, strategy and the PAPER signal of a mode it follows (`mode_trade_id`) | `id` | positive quantity and price; stop below entry (long only); exit price and time together; exit not before entry; fees ≥ 0; indexes on `entry_time`, `exit_time`, `asset_id` |
| `risk_settings` | Risk profiles | `id`; unique `profile` | range checks on every limit; at most one active profile. Migration seeds `default` with the brief's test defaults (1% risk, 3 positions, 3% daily loss, 1:2 R:R, 50% exposure, warning after 3 losses; 0.1% fee and 5 bps slippage as configurable starting assumptions) |

### Live signals and alerts (phase 4)

| Table | Purpose | Key | Notable constraints |
| --- | --- | --- | --- |
| `live_strategies` | Which strategies run live, with their exit plan and switches for paper trading, AI second opinion and alerts | PK `strategy_key` | rows created on first use, all switched off |
| `alert_settings` | Telegram bot token (AES-256-GCM encrypted, last four characters as hint), chat id, switches | PK `id = 1` (single row, seeded) | `CHECK id = 1` |
| `futures_symbols` | USDT-M perpetual contracts with their order rules (step size, minimum quantity and order value, tick size), and since `0008` the futures universe: base asset, listing date, `in_universe`, rank, 24h last price, change and quote volume, spread, exclusion reason; refreshed hourly by the futures data service | PK `symbol` | index `(in_universe, universe_rank)` |
| `futures_candles` | Closed USDT-M perpetual candles (15m, 1h, 4h, 1d) for the futures universe and BTCUSDT; futures signals read only these. 15m kept 60 days, 1h 400 days | PK `(symbol, timeframe, open_time)` | timeframe in `15m/1h/4h/1d`; OHLC and volume checks; index `(timeframe, open_time)` |
| `futures_metrics` | Every 5 minutes per contract: mark and index price, basis (bps), last funding rate, next funding time, open interest (contracts and USDT). Kept 30 days | PK `(symbol, captured_at)` | mark > 0; index `captured_at` |
| `signal_engine_state` | Last processed 15m candle, last run, last error and that run's counts | PK `id = 1` (single row, seeded) | `CHECK id = 1` |

### Spot portfolio (step 1, migration `0007`)

| Table | Purpose | Key | Notable constraints |
| --- | --- | --- | --- |
| `portfolio_assets` | Coins in the Spot portfolio: tracked or not (off stops personal HOLD/SELL advice; transactions stay), the owner's note, optional invalidation price, and what it is held for (`purpose`, empty until chosen) | PK `asset` | code `^[A-Z0-9]{1,20}$`; invalidation > 0; purpose `short`, `long` or `keep` |
| `coin_days` | Fundamentals per coin and day from Coin Metrics: price, market value, MVRV, active addresses. Measures it does not have are empty | PK (`asset`, `day`) | |
| `coin_sources` | Coins whose fundamentals were asked for, also those Coin Metrics does not have | PK `asset` | |
| `portfolio_transactions` | BUY, SELL, DEPOSIT and WITHDRAW the owner recorded: quantity, USDT price, fee, fee coin, the fee's USDT value and where it came from (`usdt`, `coin`, `auto` from Binance at the trade's minute, `manual`), time, note, status | `id` | cash moves are USDT only; price for BUY/SELL only; quantity > 0; fee >= 0 with its coin; `status IN ('active','reversed')` with `reversed_at`; indexes `(asset, executed_at)` and `executed_at`; optional FK `mode_trade_id`, the signal it follows (restrict, BUY and SELL only) |
| `portfolio_transaction_audit` | Every create, edit and reversal with the row before and after, and the reason | `id`; FK transaction (restrict) | `action IN ('create','edit','reverse')`; append-only (trigger) |

Holdings, average cost, P/L and the USDT balance are not stored: they are replayed from the active
transactions on every read (docs/PORTFOLIO.md).

### Forecasts (steps 3a, 3b and 3c, migrations `0009` and `0017`)

| Table | Purpose | Key | Notable constraints |
| --- | --- | --- | --- |
| `forecast_models` | Model registry: one row per model, version, market and horizon with its parameters, features, training period, validation results and status. Trained models (`lightgbm`, and `side` for higher or lower) name their file under `<data_dir>/forecast/models` and its SHA-256 in `params` | `id`; unique (key, version, market, horizon) | status `baseline`, `candidate`, `active` or `retired`; at most one `active` per market and horizon (partial unique index) |
| `forecasts` | One forecast (10/50/90% quantiles of the log return, direction, uncertainty, regime, evidence; `chance_up` for the models that say higher or lower) and its outcome | `id`; unique (symbol, model, reference time); FK model (restrict) | quantiles in order; target after reference; a scored row has its outcome; trigger refuses changing a prediction, changing a closed row, DELETE and TRUNCATE; partial index on open rows |

### Decision engine (step 4, migration `0010`)

| Table | Purpose | Key | Notable constraints |
| --- | --- | --- | --- |
| `setup_records` | How each strategy's setups did in history by the engine's rules, per market and engine version; `strategy_key = 'engine'` holds the walk-forward test (`details`), `mode:…` the test of a trading mode (TRADING_MODES.md), `holding:long` that of the long-term rule (LONG_TERM.md). A row per evaluation, the newest counts | `id` | tier `proven`, `trial`, `losing`, `unmeasured` or `report`; index (market, strategy_key, id desc) |
| `asset_decisions` | The current decision per subject: a pair, a held coin (`ref_id` = the signal a part of it follows, 0 for the rest) or a journal position (`ref_id` = journal id), with reasons, risks, score and the data's time | `id`; unique (market, symbol, kind, ref_id) | decision and kind lists; FK signal (set null) |
| `decision_events` | Every change of a decision; `to_decision` is null when the subject is gone | `id` | append-only (trigger) |
| `mode_trades` | PAPER trades of the trading modes (TRADING_MODES.md), also those their account had no room for (`taken` false) | `id`; unique (`mode`, `symbol`, `signal_at`) | state `waiting`, `open`, `closed` or `missed`; worked out again from the candles at every step. With `order_until` it starts as a buy order at `price` |
| `mode_state` | Per mode: the newest day decided on and BTC against its 200-day average | `mode` | `version` changes start a new comparison |
| `notification_log` | Outbox and log of the engine's Telegram messages | `id`; unique `fingerprint` | kind `signal`, `exit`, `decision`, `health`, `weekly`, `trial`, and of the categories `high`, `chance`, `watch`; status `queued`, `sent`, `failed`, `muted` |

`signals` gains `source` (`strategy` or `engine`), `engine_version`, `entry_until`, `forecast` and `risks`, and the
states `PENDING_ENTRY` and `INVALIDATED`. `alert_settings` gains `notify_decisions`. A futures contract without a Spot
pair of the same name gets an `assets` row with `exchange_status = 'FUTURES_ONLY'`, never part of the Spot universe.

### Opportunity tracking (step 7a, migration `0019`)

Written by the tracker only ([OPPORTUNITIES.md](OPPORTUNITIES.md)). No other table refers to these or is referred to by them.

| Table | Purpose | Key | Notable constraints |
| --- | --- | --- | --- |
| `opportunities` | Every setup the strategies found: `verdict` `issued` (with `refs` to the signal or PAPER trade) or `rejected` (with every reason in `reasons`), and how it ended after costs | `id`; unique (`market`, `symbol`, `side`, `strategy`, `signal_at`) | state `waiting`, `open`, `closed` or `missed`; Spot is long only; `ended_at` exactly when it has ended |
| `opportunity_events` | Its stages (`found`, `entry`, `tp1`, `tp2`, `closed`, `missed`, and `linked` when an engine made its signal later) by the candle's time, and when each was written | `id`; unique (`opportunity_id`, `stage`) | append-only (trigger) |
| `market_regimes` | BTC's trend and volatility after each daily close | (`market`, `closes_at`) | written once per day, never changed |
| `opportunity_state` | How far the tracker has looked: `worker`, and one row per pair | `key` | |

### Regime tests (step 7c, migration `0020`)

| Table | Purpose | Key | Notable constraints |
| --- | --- | --- | --- |
| `strategy_permits` | How each strategy did in each kind of market: six rows per strategy and weekly run, the newest count. `period` `older` holds 2020 to 2023, measured once. Written by `decision.regimes` only ([REGIMES.md](REGIMES.md)) | `id` | `regime` has to fit `kind`; `verdict IN ('passed','candidate','failed','few')` |

### Signal categories (step 7d, migration `0021`)

Written by the category step only ([CATEGORIES.md](CATEGORIES.md)).

| Table | Purpose | Key | Notable constraints |
| --- | --- | --- | --- |
| `opportunity_categories` | The category of a recorded opportunity with its evidence, size, the Risk Engine's word and the reasons; `current` follows the market, `category` stays. `told_as` is the message that told it, `quiet` why it got none of its own | `opportunity_id` (FK, restrict) | category `high`, `opportunity`, `rejected` |
| `watchlist_items` | Setups that lacked only the price at 07:00 or 19:00 WIB, with the trigger; `told` false when nothing on the list was new | `id`; unique (`listed_at`, `market`, `symbol`, `side`, `strategy`) | |
| `category_state` | How far the step has come, and since when it judges | `id = 1` | |

`alert_settings` gains `notify_high`, `notify_chance` and `notify_watch`, on by default.

### AI analyst (phase 3)

| Table | Purpose | Key | Notable constraints |
| --- | --- | --- | --- |
| `ai_provider_keys` | Your OpenAI / Anthropic key, AES-256-GCM encrypted, with the last four characters and the chosen model | PK `provider` | `provider IN ('openai','anthropic')` |
| `ai_settings` | Default provider, answer language, daily request limit, answer length limit | PK `id = 1` (single row, seeded) | language `id`/`en`; limit 1–1000; tokens 256–32000 |
| `ai_predictions` | Every AI request: model, pair, time of the newest candle sent, price, answer, rule checks, sizing, tokens, latency, error, hash of the data sent, and the forward outcome | `id`; optional FK asset (set null) | status `accepted/rejected/wait/error`; action `BUY/WAIT`; indexes on `created_at DESC` and `(outcome, status)` |
| `ai_explanations` | Every request to explain a decision (AI_ANALYST.md): subject, digest of the facts sent, the answer that was shown or why it was refused, tokens | `id` | status `shown/rejected/error`; an answer only when shown; index `(subject, digest)` and `created_at` |

Signal states: `WAIT → CANDIDATE → ACTIVE → TRIGGERED → TP1 → TP2 → TP3 → COMPLETED`, with terminal
alternatives `STOPPED` and `EXPIRED`.

## Write rules

- `market_candles` upsert: insert, or update only when values differ. A native Binance candle (`rest`/`ws`)
  replaces an `aggregated` one; an aggregated candle never replaces a native one. Forming candles are refused.
- `signal_events` and `decision_events` are never updated or deleted (enforced by trigger).
- `portfolio_transactions` rows are never deleted: a mistake is reversed (`status = 'reversed'`) or edited, and
  `portfolio_transaction_audit` (append-only, enforced by trigger) keeps the before and after. Only the
  portfolio API writes them; signals never do.
- `scanner_runs` referenced by a signal are never deleted by retention.

## Retention

Run by the worker shortly after start and then every 6 hours (`repositories.apply_retention`).

| Data | Default | Setting |
| --- | --- | --- |
| 1m candles | 2 days (base stream only) | `RETENTION_DAYS` |
| 5m | 30 days | 〃 |
| 15m | 90 days | 〃 |
| 30m | 180 days | 〃 |
| 1h | 730 days | 〃 |
| 4h, 1d, 1w | kept | 〃 (`0` = keep) |
| Market snapshots | 1 day | `SNAPSHOT_RETENTION_DAYS` |
| Scanner runs | 90 days (unless a signal references them) | `SCANNER_RUN_RETENTION_DAYS` |
| Signals, signal events, decision events, messages, backtests, journal, opportunities, regimes | kept | never deleted automatically |

## Capacity planning

Measured on PostgreSQL 16 with realistic BTC values (`tests/integration/test_repositories.py::test_measure_candle_row_size`):
**186 bytes per `market_candles` row including the primary-key and BRIN indexes.** Snapshot rows average
about 926 bytes before indexes, mostly the per-timeframe health JSON.

With the personal defaults (30 assets; 1m, 1H, 4H, 1D, 1W; snapshots every 5 minutes):

| Data | Rows | Size |
| --- | --- | --- |
| 1m, 2 days | 86,400 | ≈ 16 MB |
| 1h, 730 days | 525,600 | ≈ 98 MB (reached after two years; the initial backfill is 1000 h) |
| 4h + 1d + 1w | +78,000 a year | ≈ +15 MB a year |
| Snapshots, 1 day | 8,640 | ≈ 8 MB |
| **Steady state** | | **≈ 125 MB**, plus ≈ 15 MB a year |

The original brief's scale (100 assets, all eight timeframes, 1m kept 7 days, snapshots every minute) settles
around 1.1 GB, which still fits a small VPS disk but not a 500 MB hosted free tier.

## Migrations

```bash
cd services/engine
alembic upgrade head          # apply
alembic downgrade -1          # roll back one revision
alembic check                 # fail if models and migrations differ
alembic revision --autogenerate -m "describe change"   # then review the generated file by hand
```
Changes after Phase 1 must be new revisions (never edit `0001`), additive where possible. Current head: `0021`
(`0002` journal checks, `0003` backtest jobs, `0004` AI analyst, `0005` live signals and alerts, `0006` futures:
market and side on signals, live strategies and journal trades; leverage and funding on journal trades; futures
risk settings; `futures_symbols`; short backtest trades; `0007` Spot portfolio: three new tables, nothing else
changed; its downgrade drops them with their data; `0008` futures data: `futures_candles`, `futures_metrics` and
universe columns on `futures_symbols`, nothing else changed; its downgrade drops them, the candles are
downloaded again; `0009` forecasts: `forecast_models` and `forecasts`, nothing else changed; `0010` decision engine: four new tables,
five columns and two states on `signals`, one switch on `alert_settings`; its downgrade drops them, and signals that
were waiting or cancelled before an entry become EXPIRED; `0011` PAPER trades of the modes: `mode_trades` and
`mode_state`, nothing else changed; its downgrade drops them with the PAPER results; `0012` the signal a trade
follows: `mode_trade_id` on `portfolio_transactions` (BUY and SELL only) and `trading_journal`, both empty for existing
rows; its downgrade drops the columns, so only the links are lost; `0013` `ai_explanations`,
a new table, nothing else changed; its downgrade drops it with the texts; `0014` the weekly recap: a switch on
`alert_settings` and one more kind in `notification_log`; its downgrade files sent recaps under `decision`; `0015` the trial
without the BTC filter: another switch and kind in the same two tables, with the same downgrade; `0016` coins held for the long
term: `purpose` on `portfolio_assets`, empty for existing coins, and the tables `coin_days` and `coin_sources`; its downgrade
drops them, so the choices are lost and the fundamentals are downloaded again; `0017` higher or lower: `chance_up` on
`forecasts`, empty for existing rows, and the trigger that protects predictions covers it too; its downgrade drops the column; `0018` orders in the
morning: `order_until` on `mode_trades` and `listed_at` on `mode_state`, empty for existing rows; its downgrade marks waiting
orders as missed and drops both; `0019` opportunity tracking: four new tables, nothing else changed. Every statement is
`IF NOT EXISTS` or `OR REPLACE`, so it can run twice; its downgrade drops the four with what was recorded; `0020` regime
tests: `strategy_permits`, a new table, nothing else changed; it can run twice, and its downgrade drops the table, which the
next weekly run fills again; `0021` signal categories: three new tables, three switches on `alert_settings` and three kinds in
`notification_log`; it can run twice, and its downgrade drops them and files the messages that were sent under `decision`).

On the VPS, migrations run only through `deploy/vps/migrate.sh` (backup and confirmation first; see
DEPLOYMENT_GUIDE.md).

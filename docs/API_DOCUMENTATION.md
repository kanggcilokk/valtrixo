# API documentation

Base URL: the `valtrixo-api` service (locally `http://localhost:8000`). Interactive OpenAPI docs are served at
`/api/docs` outside production. Request and response bodies are validated by the Pydantic models in
`services/engine/valtrixo/api/schemas.py`; the dashboard mirrors them in `apps/web/src/lib/types.ts`.

## Conventions

- **Decimals are strings** (`"64123.45"`) so no precision is lost. Candle times are UTC milliseconds; other
  timestamps are ISO 8601 UTC.
- **Authentication:** `Authorization: Bearer <token>`. Three roles, each including the ones before it:
  `read` (`API_READ_TOKEN`), `write` (`API_WRITE_TOKEN`: journal, portfolio, risk settings, backtests, AI keys and AI requests, live strategies, Telegram) and `admin`
  (`API_ADMIN_TOKEN`: scanner control). In development with no tokens configured, read and write endpoints are open.
- **Errors** use one shape:
  ```json
  { "error": { "code": "not_found", "message": "unknown symbol FOOUSDT" } }
  ```
  Codes: `bad_request` 400, `unauthorized` 401, `forbidden` 403, `not_found` 404, `conflict` 409,
  `validation_error` 422, `rate_limited` 429 (with `Retry-After` for the API limit), `internal_error` 500,
  `upstream_error` 502 (an AI provider failed), `unavailable` 503.
- **Rate limit:** `API_RATE_LIMIT_PER_MINUTE` per client IP (default 240), sliding 60 s window.
- Every response carries `X-Request-ID`.

## Implemented

| Method | Path | Role | Purpose |
| --- | --- | --- | --- |
| GET | `/api/health` | public | Liveness and database check |
| GET | `/api/system/config` | read | Enabled timeframes, universe size, scan cadence |
| GET | `/api/market/assets` | read | Universe assets (or all with `universe_only=false`) |
| GET | `/api/market/ticker` | read | Latest scan per asset |
| GET | `/api/market/candles` | read | Closed candles plus the forming candle |
| GET | `/api/scanner/status` | read | Desired/observed state, heartbeat, engine counters, last run |
| GET | `/api/scanner/runs` | read | Recent scanner runs (additive endpoint) |
| POST | `/api/scanner/start` | admin | Ask the worker to run |
| POST | `/api/scanner/stop` | admin | Ask the worker to stop (additive endpoint) |
| POST | `/api/auth/ws-ticket` | read | Short-lived WebSocket ticket (additive endpoint) |
| GET | `/api/settings/risk` | read | Active risk limits |
| PUT | `/api/settings/risk` | write | Replace the risk limits |
| GET | `/api/risk/status` | read | Open positions, exposure, today's P/L, alerts |
| GET | `/api/risk/engine` | read | The Risk Engine: switched on, risk used per direction with the positions behind it, what is held back now and why, today's realized loss, open losses, exposure with long-term coins apart, warnings, and the last 30 live signals it looked at with their result. Works while it is off |
| POST | `/api/risk/calculate` | read | Position size for a planned trade (no side effects) |
| GET | `/api/journal` | read | Journal entries and statistics |
| POST | `/api/journal` | write | Record a trade (open or already closed) |
| PATCH | `/api/journal/{id}` | write | Edit, close or reopen a trade (additive endpoint) |
| DELETE | `/api/journal/{id}` | write | Delete a mistaken entry (additive endpoint) |
| GET | `/api/futures/universe` | read | Futures universe (rank, mark, 24h change, volume, funding, basis, open interest, spread, freshness per timeframe) and the futures data service's status |
| GET | `/api/futures/candles` | read | Stored futures candles (`symbol`, `timeframe` 15m/1h/4h/1d, `limit` ≤ 1000) |
| GET | `/api/futures/metrics` | read | Metric history of one contract (`symbol`, `hours` ≤ 720) |
| GET | `/api/forecasts` | read | Newest forecast per coin and horizon (`market` spot/futures), held coins first; `validated`: the range comes from a trained model that beat the baseline out of sample; `direction` is null while `edge` is false; `side` says higher or lower for every horizon: `lean`, `chance_up_pct`, `proven`, `right_pct` (how often answers of that strength were right on unseen data), `gain_pct` against `cost_pct`, and `reasons`; the forecast service's status |
| GET | `/api/forecasts/{symbol}` | read | One coin: current forecasts, facts leaning up or down, finished forecasts of one `horizon` (`limit` ≤ 200) |
| GET | `/api/forecasts/models` | read | Model registry with validation results (`current=true` leaves out replaced models) |
| GET | `/api/forecasts/training` | read | Trained models: switched on, how many in use, problems, and the last or running training |
| GET | `/api/performance/forecasts` | read | Measured results per horizon and kind of model, all versions together (`market`, `days`, `by` none/regime); percentages are null below 30 distinct times |
| GET | `/api/decisions` | read | Current decisions (`market` optional; `held=true` leaves out the pairs): held coins and futures positions first, then pairs; each with reasons, risks, score parts and whether its data is late |
| GET | `/api/decisions/records` | read | Every strategy's record in history per market, the walk-forward test of the engine, and the last or running evaluation |
| GET | `/api/decisions/paper` | read | PAPER trades of the modes that passed: the market filter now, running and finished trades with their potential, results next to the history test, and per mode what is still missing before real money (`ready`, `needs`) and whether it waits for a healthy market (`filtered`). `active` without `passed`: a mode that runs without having passed its test. `trend`: BTC and ETH by the rule of `futures_trend`: the last daily close, its averages, whether they agree (`agreed`, `agreed_days`; `late`: for too long to join) and the closes that would change something (`long_above`, `short_below`, `out_long`, `out_short`). `orders`: this morning's buy orders that have not been hit, with their level (`price`), `limit` and `until`; they are in neither `running` nor `finished`. `trials`: the same for the buys that the BTC filter holds back, always with empty `needs` |
| GET | `/api/decisions/linkable` | read | Signals a trade can say it follows (`market` = `spot` or `futures`): the last 14 days and older ones still held, with what is held. Not those of the trial |
| GET | `/api/decisions/modes` | read | The test of the two trading modes: per mode the verdict, conditions, results after tax (`after_tax`), whether it runs on PAPER without having passed (`unproven`), next to BTC, random entries and variants, years, equity curve and potential |
| GET | `/api/decisions/{symbol}/history` | read | How the decisions for one symbol changed (`market`, `limit` ≤ 200) |
| GET | `/api/performance/signals` | read | Paper results of the current engine version's signals per market; rates and averages are null below 30 finished trades |
| GET | `/api/opportunities` | read | Every setup the strategies found, newest first, signal or not (`market`, `strategy`, `verdict`, `state`, `symbol`, `signal` = whether it became a signal that was sent, `days` ≤ 730, `limit` ≤ 200, `before` = `next` of the page before) |
| GET | `/api/opportunities/{id}` | read | One of them with its facts, costs, stages, category, evidence and the reasons against it |
| GET | `/api/performance/opportunities` | read | What became of all of them (`market`): how far they came, how they ended by strategy, side, trend, volatility, timeframe and category, refused ones apart from signals, and per filter whether it is too strict. Averages are null below 30 finished; a filter is judged from 100 in 12 weeks that it alone kept back ([EVALUATION.md](EVALUATION.md)) |
| GET | `/api/opportunities/summary` | read | How many were found, refused by what, and how those ended (`market`, `days`); `enough` is false below 30 finished; and what the tracker did last |
| GET | `/api/opportunities/categories` | read | Signal categories: `enabled`, per market which strategies may give an OPPORTUNITY or HIGH CONVICTION now, the last seven days, why the rest was rejected, `told_twice` (has to be 0) and the newest ones ([CATEGORIES.md](CATEGORIES.md)) |
| GET | `/api/regime` | read | Trend and volatility of the market after each daily close (`market`, `days`); recorded only |
| GET | `/api/regime/permits` | read | Which strategy earned in which kind of market, by the newest weekly test: `permits` with `verdict`, averages in R and every condition in `checks` (null: it cannot be told), the market `now`, and `run`: how far a calculation is, or why the last one failed. The signal categories go by it ([REGIMES.md](REGIMES.md)) |
| GET | `/api/guard` | read | What the guard found last, and the state of the backups; never the address it calls |
| GET | `/api/notifications` | read | The decision engine's Telegram messages with their status (`limit` ≤ 200) |
| GET | `/api/portfolio/overview` | read | Spot holdings at average cost and market value; capital invested, USDT balance, total value, realized and unrealized P/L, each separate |
| GET | `/api/portfolio/transactions` | read | Transactions, newest first (`asset`, `include_reversed`, `limit` ≤ 1000), each with its audit history |
| GET | `/api/portfolio/transactions/{id}` | read | One transaction with its audit history |
| POST | `/api/portfolio/transactions` | write | Record a BUY, SELL, DEPOSIT or WITHDRAW; 409 when it would sell more than was held |
| PUT | `/api/portfolio/transactions/{id}` | write | Edit; later transactions are recomputed; 409 when a later sale would no longer fit |
| POST | `/api/portfolio/transactions/{id}/reverse` | write | Cancel; it stays in the history; 409 when a later sale depends on it |
| GET | `/api/portfolio/assets/{asset}` | read | One coin's holding and every transaction that changed it (fees paid in it included) |
| PATCH | `/api/portfolio/assets/{asset}` | write | Tracking on or off, what it is held for (`purpose`: `short`, `long` or `keep`; the advice follows with the next 15m candle), note, invalidation price |
| GET | `/api/portfolio/assets/{asset}/outlook` | read | A coin over months: BTC as the long-term rule sees it (`market`), tested price ranges for 90, 180 and 365 days, fundamentals from Coin Metrics, and the rule's newest history test. Parts without data are `null` or empty ([LONG_TERM.md](LONG_TERM.md)) |
| GET | `/api/strategies` | read | Strategies (group `category`: `spot_short`, `futures` or `spot_long`; allowed `markets`; their own grid when they have one), rules, exit presets, default grid, modes |
| POST | `/api/backtest/run` | write | Queue a backtest (202); the worker runs it |
| GET | `/api/backtest/runs` | read | Recent backtests with headline metrics |
| GET | `/api/backtest/results/{id}` | read | Metrics, report, equity curve and trades |
| DELETE | `/api/backtest/runs/{id}` | write | Delete a backtest that is not running |
| GET | `/api/ai/settings` | read | AI provider status (key hint only), preferences, usage today |
| PUT | `/api/ai/settings` | write | Default provider, language, daily limit, answer length |
| PUT | `/api/ai/keys/{provider}` | write | Save or replace a key and model (`openai` or `anthropic`) |
| DELETE | `/api/ai/keys/{provider}` | write | Remove a saved key |
| POST | `/api/ai/keys/{provider}/models` | write | Check the saved key by listing its models |
| POST | `/api/ai/analyze` | write | Ask the AI about one pair; returns the checked prediction |
| POST | `/api/ai/explain` | write | One decision in plain words. `subject` is `today`, `signal:<PAPER trade id>` or `held:<market>:<symbol>:<ref_id>`. Returns `short`, `why`, `watch` and `cached`; 404 when the subject is gone, 422 without a key, 429 at the daily limit, 502 when the provider fails or its answer holds a number, promise or advice that is not in the engine's data |
| GET | `/api/ai/predictions` | read | Prediction log and per-model track record |
| GET | `/api/ai/predictions/{id}` | read | One prediction |
| GET | `/api/signals` | read | Live signals (`status=open|closed|all`, `limit` ≤ 500) and results per strategy |
| GET | `/api/signals/{id}` | read | One signal with its event history and indicator snapshot |
| GET | `/api/live/strategies` | read | Which strategies run live, their exit plans, presets, engine status |
| PUT | `/api/live/strategies/{key}` | write | Switch a strategy on or off; exit plan; paper trading, AI, alerts |
| GET | `/api/alerts/settings` | read | Telegram status (token hint only), chat, switches |
| PUT | `/api/alerts/telegram` | write | Save the bot token (checked with Telegram first), chat id, switches |
| DELETE | `/api/alerts/telegram` | write | Remove the token and turn alerts off |
| POST | `/api/alerts/telegram/detect-chat` | write | Take the chat from the bot's latest message |
| POST | `/api/alerts/telegram/test` | write | Send a test message |
| POST | `/api/alerts/telegram/recap` | write | Send the recap of the seven days up to the last daily close now; not logged, and Monday's still comes |
| WS | `/ws/market` | ticket | Closed and forming candles for one symbol/timeframe |
| WS | `/ws/scanner-status` | ticket | Scanner status changes |

### GET /api/health
```json
{ "status": "ok", "database": true, "version": "0.1.0", "time": "2026-12-20T00:25:32Z" }
```

### GET /api/system/config
```json
{ "timeframes": ["1m","1h","4h","1d","1w"], "quote_asset": "USDT", "universe_size": 30,
  "scanner_interval_minutes": 5, "scan_stale_after_seconds": 660.0, "version": "0.1.0" }
```

### GET /api/market/assets
Query: `universe_only` (bool, default `true`). Ordered by universe rank.
```json
[{ "symbol": "BTCUSDT", "base_asset": "BTC", "quote_asset": "USDT", "in_universe": true,
   "universe_rank": 1, "exclusion_reason": null, "listed_at": "2017-08-17T00:00:00Z",
   "tick_size": "0.01", "step_size": "0.00001", "min_notional": "5" }]
```
`exclusion_reason` is one of `inactive`, `stablecoin_pair`, `manual_exclusion`, `no_ticker`,
`insufficient_liquidity`, `no_order_book`, `spread_too_wide`, `insufficient_history`, `below_rank_cutoff`.

### GET /api/market/ticker
Query: `symbol` (optional, `^[A-Z0-9]{2,30}$`). Returns the newest completed scan.
```json
{ "scanner_run_id": 812, "captured_at": "2026-12-20T00:31:05Z", "age_seconds": 21.4, "is_stale": false,
  "tickers": [{
    "symbol": "BTCUSDT", "universe_rank": 1, "last_price": "64000.5", "price_change_pct_24h": "-1.2",
    "high_24h": "65120", "low_24h": "63010.01", "volume_24h": "21345.1", "quote_volume_24h": "1372345678.12",
    "bid_price": "64000.49", "ask_price": "64000.5", "spread_bps": "0.0016", "data_status": "ok",
    "timeframe_health": { "1m": { "status": "ok", "last_closed_open_time": 1797725400000, "forming_partial": false } },
    "captured_at": "2026-12-20T00:31:05Z" }] }
```
`is_stale` is true when the newest scan is older than two scan intervals plus a minute (11 minutes by default). `data_status`: `ok`, `stale`,
`incomplete`, `unavailable` (rules in TECHNICAL_DESIGN.md §6). 404 if `symbol` is not in the scan.

### GET /api/market/candles
Query: `symbol` (required), `timeframe` (`1m`…`1w`, required), `limit` (1–1000, default 500), `end_time`
(UTC ms, optional; newest open time to include, for paging back).
```json
{ "symbol": "BTCUSDT", "timeframe": "1h", "data_status": "ok",
  "candles": [{ "open_time": 1797717600000, "close_time": 1797721199999, "open": "64010.5", "high": "64200",
                "low": "63990.01", "close": "64150.99", "volume": "812.3", "quote_volume": "52044123.9",
                "trades": 120344, "source": "rest" }],
  "forming": { "open_time": 1797721200000, "open": "64150.99", "high": "64170", "low": "64100",
               "close": "64120.5", "volume": "51.2", "trades": 8123, "is_partial": false,
               "updated_at": "2026-12-20T00:33:10Z" } }
```
Candles are closed only, oldest first. `source`: `ws`/`rest` = Binance's own kline; `aggregated` = built
locally and awaiting verification. `forming` is omitted when `end_time` is set. Errors: 400 timeframe not
enabled, 404 unknown symbol, 422 invalid parameters.

### GET /api/scanner/status
```json
{ "desired_state": "running", "observed_state": "running", "worker_alive": true,
  "worker_id": "srv-abc-1", "heartbeat_at": "2026-12-20T00:33:02Z", "heartbeat_age_seconds": 3.1,
  "started_at": "2026-12-19T22:00:01Z", "last_error": null, "universe_size": 100,
  "details": { "ws_connections": 1, "ws_connected": 1, "weight_used_1m": 412, "weight_budget_1m": 3000,
               "counters": { "closed_1m": 5120, "gaps_detected": 2, "reconcile_mismatches": 0 } },
  "last_run": { "id": 812, "status": "completed", "assets_scanned": 100, "assets_ok": 98, "assets_degraded": 2 } }
```
`observed_state` is reported as `error` when the heartbeat is older than three heartbeat intervals.

### POST /api/scanner/start · POST /api/scanner/stop
Admin. Writes the desired state and returns the status above. The worker applies it within
`SCANNER_CONTROL_POLL_SECONDS`. 403 with a read token; 503 when no admin token is configured.
```bash
curl -X POST -H "Authorization: Bearer $API_ADMIN_TOKEN" https://<api>/api/scanner/start
```

### POST /api/auth/ws-ticket
Read. `{ "ticket": "<payload>.<hmac>", "expires_at": 1797725460 }`. 503 when `API_WS_TICKET_SECRET` is not set.

### WS /ws/market?symbol=BTCUSDT&timeframe=1m&ticket=…
Closes with code 1008 for a missing or expired ticket or invalid parameters. First message:
```json
{ "type": "snapshot", "symbol": "BTCUSDT", "timeframe": "1m", "closed": [ …up to 300 candles… ], "forming": { … } }
```
Then `"type": "update"` whenever new closed candles or a changed forming candle appear (checked every
`API_WS_POLL_SECONDS`). `closed` holds only candles newer than those already sent.

### WS /ws/scanner-status?ticket=…
`{ "type": "scanner_status", …same fields as GET /api/scanner/status… }`, sent on connect and on every change.

### GET /api/settings/risk · PUT /api/settings/risk
PUT takes every field (extra fields are rejected) and returns the stored profile:
```json
{ "trading_capital": "10000", "risk_per_trade_pct": "1", "max_open_positions": 3, "daily_loss_limit_pct": "3",
  "min_risk_reward": "2", "max_portfolio_exposure_pct": "50", "consecutive_loss_warning": 3,
  "fee_rate_pct": "0.1", "slippage_bps": "5" }
```
Percentages must be in (0, 100]; capital ≥ 0; counts ≥ 1. 422 on invalid values, 403 with a read token.

### POST /api/risk/calculate
```json
{ "symbol": "SOLUSDT", "entry_price": "100", "stop_loss": "95", "take_profits": ["115", "120"], "spread_bps": null }
```
Response (abridged):
```json
{ "symbol": "SOLUSDT", "status": "ok", "quantity": "18.89", "notional": "1889.00", "risk_budget": "100.00",
  "risk_amount": "99.98", "risk_pct_of_capital": "1.00", "loss_per_unit": "5.2925",
  "estimated_costs_if_stopped": "5.53", "exposure_after_pct": "18.89", "primary_risk_reward": "2.77",
  "targets": [{ "price": "115", "reward_per_unit": "14.6775", "risk_reward": "2.77", "profit": "277.26" }],
  "caps_applied": [], "reasons": [], "warnings": [],
  "inputs": { "capital": "10000.00", "fee_rate_pct": "0.1000", "slippage_bps": "5.000", "spread_bps": null,
              "step_size": "0.01", "min_qty": "0.01", "min_notional": "5", "tick_size": "0.01",
              "open_positions": 0, "open_exposure": "0", "realized_pnl_today": "0", "consecutive_losses": 0 } }
```
`status` is `blocked` when a limit is broken; `reasons` say which. 400 for invalid trades (capital not set,
stop not below entry, targets not ascending and above entry); 404 for an unknown symbol. Formulas:
RISK_MANAGEMENT.md.

### GET /api/risk/status
```json
{ "settings": { … }, "open_positions": 1, "open_exposure": "1000", "exposure_pct": "10.00",
  "realized_pnl_today": "-1", "daily_loss_used_pct": "0.33", "consecutive_losses": 1, "open_without_stop": 0,
  "alerts": [{ "level": "warning", "message": "1 open trade(s) have no stop loss in the journal." }] }
```
Live trades only; "today" is the UTC day.

### GET /api/risk/engine
```json
{ "enabled": true, "version": "1.0", "capital": "1000",
  "directions": [{ "side": "long", "used_pct": "1.5", "used": "15", "limit_pct": "3",
                   "holds": [{ "code": "stop_missing", "text": "Posisi LONG ETH di Jurnal belum punya stop loss, …" }],
                   "positions": [{ "source": "journal", "symbol": "BTCUSDT", "market": "futures", "value": "100",
                                   "risk": "15", "risk_pct": "1.5", "ref": 12 }] }, { "side": "short", … }],
  "daily": { "realized": "-12.4", "lost": "12.4", "limit": "30", "limit_pct": "3", "open_losses": "0" },
  "exposure": { "value": "127.4", "pct": "12.74", "limit_pct": "50", "long_term": "5014.9", "long_term_coins": ["BTC"] },
  "warnings": [], "signals": [ … ], "results": { "held": { … }, "passed": { … }, "reasons": { "stop_missing": 2 } } }
```
Rules and codes: RISK_MANAGEMENT.md. `risk` is null when a position has no stop. `/api/signals` gives the same verdict per
signal as `risk_engine` (null when the Risk Engine did not look at it).

### GET /api/journal
Query: `status` (`open` | `closed` | `all`, default `all`), `is_paper` (default `false`), `limit` (≤ 1000).
Returns `{ "entries": [...], "stats": {...} }`. Each entry includes computed `notional`, `realized_pnl`,
`initial_risk`, `r_multiple` and `holding_hours`. Stats: `closed_trades`, `wins`, `losses`, `breakeven`,
`win_rate_pct`, `gross_profit`, `gross_loss`, `net_pnl`, `profit_factor`, `average_win`, `average_loss`,
`expectancy`, `average_r`, `average_holding_hours`, `current_loss_streak`, `longest_loss_streak`.

### POST /api/journal
```json
{ "symbol": "SOLUSDT", "is_paper": false, "entry_time": "2026-12-20T07:05:00+07:00", "entry_price": "100",
  "quantity": "10", "stop_loss": "95", "take_profit": "115", "fees": "0", "setup": "4H breakout retest",
  "notes": null, "tags": ["breakout"], "exit_time": null, "exit_price": null }
```
Times must carry a timezone. Rules: stop below entry; exit time and price together; exit not before entry; no
times more than 5 minutes in the future. Returns 201 with the entry; realised P/L is computed by the server.

`mode_trade_id` (optional) names the PAPER signal the trade follows, for a live futures trade only: same coin and side,
entry not before the signal (422 otherwise). `follows` in the answer is that signal's mode.

### PATCH /api/journal/{id}
Send only the fields to change. Close a trade with `{ "exit_time": "...", "exit_price": "110", "fees": "1" }`;
reopen it with `{ "exit_time": null, "exit_price": null }`. The same rules apply to the merged result.

### DELETE /api/journal/{id}
204 on success, 404 if it does not exist. Deletion is permanent.

### POST /api/portfolio/transactions · PUT /api/portfolio/transactions/{id}
```json
{ "kind": "BUY", "asset": "ETH", "quantity": "0.3", "price": "3401.5", "fee": "0.0004", "fee_asset": "BNB",
  "fee_usdt": null, "executed_at": "2026-11-05T20:40:00+07:00", "note": "optional" }
```
`kind` is `BUY`, `SELL` (a coin against USDT; `price` in USDT required) or `DEPOSIT`, `WITHDRAW` (USDT only, no
price; `asset` may be left out). `fee_asset` defaults to USDT when a fee is given. A fee in a third coin (BNB) is
valued at Binance's price at the trade's minute unless `fee_usdt` gives the value by hand; 503 when Binance
cannot be asked and no value is given, 400 when that pair does not exist. A BUY or SELL of a pair Binance Spot
does not list is refused (400), and so is a time more than five minutes ahead. Returns the transaction with
`total` (quantity x price), `fee_usdt`, `fee_usdt_source` (`usdt`, `coin`, `auto`, `manual`) and `audit`. Writes
are serialized, so two requests cannot both pass the oversell check.

`mode_trade_id` (optional, BUY and SELL) names the PAPER signal it follows: a Spot signal of that coin, not later than
the purchase (422 otherwise). 409 when a SELL names a signal of which less is left. A PUT replaces the whole
transaction, so leaving it out removes the link. `follows` in the answer is that signal's mode.

### POST /api/portfolio/transactions/{id}/reverse
`{ "reason": "optional" }`. The row stays with `status: "reversed"`; an audit row records the reason.

### GET /api/portfolio/overview
`invested` (cost of what is still held), `market_value`, `usdt_balance`, `total_value` (market value + USDT),
`realized_pnl`, `unrealized_pnl`, `unrealized_pct`, `fees_usdt`, `deposited`, `withdrawn`, `usdt_allocation_pct`,
`complete` (every holding priced), `holdings` and `closed` (per coin: quantity, `avg_cost`, `cost`, `price` with
`price_source` `binance` or `stored` and `price_at`, `market_value`, P/L, fees, `allocation_pct`, `tracked`, note,
`invalidation_price`) and `warnings` (a negative USDT balance, missing prices, prices taken from stored candles).
Prices come from Binance's public ticker (cached 15 s; one attempt, then 30 s on stored prices after a failure).

### POST /api/backtest/run
```json
{ "strategy": "pullback", "symbols": ["ETHUSDT", "SOLUSDT"], "start": "2024-06-01", "end": "2025-11-30",
  "mode": "walk_forward", "preset": "standard", "exit_plan": null,
  "risk": { "initial_equity": 1000, "risk_per_trade_pct": 1, "max_open_positions": 3, "fee_rate_pct": 0.1,
            "slippage_bps": 5, "spread_bps": 2 },
  "grid": { "stop_pcts": [0.03, 0.05], "tp1_pcts": [0.03, 0.05], "trail_pcts": [null, 0.04], "max_hold_hours": [48] },
  "options": { "folds": 4, "train_folds": 2 } }
```
`mode`: `historical`, `grid`, `out_of_sample` (option `in_sample_fraction`, default 0.7), `walk_forward`, or
`pattern_report` (options `barrier_pct`, default 2, and `horizon_hours`, default 48; no trades). Option
`holdout_days` keeps the last days out of all choosing (not for `historical`; at least 60 days must remain).
Options `random_runs` (default 10, 0 to 50) and `benchmarks` (0 turns them off) control the benchmarks.
Give a `preset` (`quick`, `standard`, `patient`, `atr`, `structure`, `reversion`, `trend`, or `default` for
the strategy's own) or a custom `exit_plan`
(`{ "stop_pct": 0.05, "take_profits": [{ "pct": 0.05, "fraction": 0.5 }], "trail_pct": 0.04,
"breakeven_after_tp1": true, "max_hold_hours": 48, "stop_mode": "pct", "atr_mult": 2, "targets_in_r": false,
"trail_atr_mult": null }`). `take_profits` may be empty; `trail_atr_mult` (0.5 to 20) trails by a multiple of the
ATR instead of `trail_pct` (not both).
`market` is `spot` (default) or `futures` (USDT-M data, futures fees and funding; required for short strategies;
extra `risk` keys `maker_fee_pct`, `max_leverage`, `maintenance_margin_pct`). `stop_mode` is `pct`, `atr` or `structure`; with `targets_in_r` each `pct` is a multiple of the risk (1.5 = 1.5R).
Percentages are fractions (0.05 = 5%). Grid keys for ATR or structure stops: `"stop_mode": "atr"`,
`atr_mults` and `tp1_rs` instead of `stop_pcts` and `tp1_pcts`; `null` in `tp1_rs` or `tp1_pcts` means no fixed
target, and `trail_atr_mults` adds ATR trailing stops to try. An empty `grid` uses the strategy's own grid
(`grid` in `GET /api/strategies`) or the standard one. Other `risk` keys:
`max_exposure_pct`, `daily_loss_limit_pct`, `trade_through_bps`, `cooldown_bars`, `min_notional`. Returns 202 with
the run (`status: "queued"`); 409 when three runs are already queued or running; 422 for invalid input. At most
60 symbols, three years and 300 grid combinations.

### GET /api/backtest/results/{id}
Query `trades_limit` (default 1000, ≤ 5000). Returns the run summary plus `parameters`, `cost_model`,
`data_fingerprint`, `metrics` (see BACKTESTING_METHODOLOGY.md), `report` (notes, chosen exit plan, grid rows,
walk-forward folds, holdout, `benchmarks`, data quality per symbol), `equity_curve` (`[[ms, equity], …]`, at most ~1,500 points) and
`trades` (each with `details`: fills, reasons, targets hit, holding hours, best and worst move).

### PUT /api/ai/keys/{provider}
```json
{ "api_key": "sk-…", "model": "claude-sonnet-5-5" }
```
Omit `api_key` (or send `null`) to change only the model. The key is encrypted with
`AI_KEY_ENCRYPTION_SECRET` (503 when it is not set) and never returned; responses carry `key_hint` (last four
characters). Returns the same body as `GET /api/ai/settings`.

### POST /api/ai/analyze
```json
{ "symbol": "ETHUSDT", "provider": null }
```
`provider` defaults to the saved default. Returns the prediction: `status` (`accepted`, `rejected`, `wait`),
`action`, `confidence`, `entry`, `stop_loss`, `take_profits`, `max_hold_hours`, `summary`, `reasons`, `risks`,
`invalidation`, `check_reasons`, `check_warnings`, `sizing` (quantity, risk amount, stop % and per-target %,
R:R and profit), token counts, latency, and `outcome` once scored. Errors: 409 when market data is stale or
missing (nothing was sent), 422 when no key is saved, 429 when the daily AI limit is used, 502 when the provider
failed (the failed request is still logged). May take up to `AI_REQUEST_TIMEOUT_SECONDS` (default 120).

### GET /api/ai/predictions
Query `limit` (≤ 500) and `symbol`. Returns `{ "predictions": [...], "stats": { "<provider>/<model>": {...} } }`
with requests, BUYs passed and blocked, WAITs, errors, outcome counts, TP1 rate, average and total result, and
the average confidence of winners and losers.

### GET /api/signals
Each signal: `id`, `symbol`, `strategy` (key), `strategy_name`, `strategy_version`, `state` (`ACTIVE`,
`TRIGGERED`, `TP1`–`TP3`, `COMPLETED`, `STOPPED`, `EXPIRED`), `created_at`, `data_as_of` (close of the candle that
produced it), `expires_at` (time limit), `closed_at`, `price_at_signal`, `entry_price` (paper fill), `stop_loss`
(initial), `current_stop` (after break-even or trailing), `take_profits`, `exit_plan` and its label, `sizing` (at
your risk settings, with `status` and the reasons your limits would block it), `explanation`, `targets_hit`,
`result_r`, `result_pct`, `paper_journal_id` and `ai` (the linked second opinion, if any). `stats` per strategy:
signals, open, closed, wins, win rate, average and total R (signals of strategies you switched on; the decision
engine's results are in `/api/performance/signals`).

Signals of the decision engine have `source: "engine"`, `engine_version`, `entry_low`, `entry_high`, `entry_until`,
`score`, `score_breakdown` (`total` and `parts`), `forecast`, `risks`, and the extra states `PENDING_ENTRY` (waiting for
the entry zone) and `INVALIDATED` (stop touched before an entry).

### PUT /api/live/strategies/{key}
```json
{ "enabled": true, "market": "futures", "preset": "default", "exit_plan": null, "paper_trading": true, "ai_second_opinion": false,
  "alerts": true }
```
Give a `preset` or an `exit_plan` (same shape as for backtests) to change the plan; omit both to keep it.
Returns the same body as `GET /api/live/strategies`, which also carries `engine`: the last processed candle,
the last run time, the last error and that run's counts (signals updated, closed, new, pairs skipped as stale).

Signals carry `market` (`spot`/`futures`) and `side` (`long`/`short`); a futures signal's `sizing` adds
`leverage`, `max_safe_leverage`, `max_leverage`, `margin`, `liquidation_price`, `liquidation_distance_pct`,
`mark_price`, `funding_rate` and `funding_per_8h`. Short strategies accept only `"market": "futures"` (422
otherwise).

### POST /api/risk/calculate (futures)
Add `"market": "futures"` and `"side": "long"` or `"short"`. The response adds `market`, `side` and `futures`:
recommended `leverage`, `max_safe_leverage`, `max_leverage`, `margin`, `margin_budget`, `liquidation_price`,
`liquidation_distance_pct`, `stop_distance_pct`. Spot with `"side": "short"` returns 400. Journal entries accept
`market`, `side`, `leverage` and `funding` (paid, negative when received) and return `margin`.

### PUT /api/alerts/telegram
```json
{ "token": "123456789:AA…", "chat_id": "518204417", "enabled": true, "notify_signals": true, "notify_exits": true,
  "notify_decisions": true, "notify_weekly": true, "notify_trial": true,
  "notify_high": true, "notify_chance": true, "notify_watch": true }
```
`token`, `chat_id` and every `notify_…` but the first two are optional; left out, they keep their value. A new token is checked with Telegram's `getMe` before it is stored
(AES-256-GCM with `AI_KEY_ENCRYPTION_SECRET`; 503 when that is not set) and is never returned. 422 when the token
is malformed or rejected, or when alerts are switched on with no token saved. `detect-chat` returns 404 until
the bot has received a message.

## Planned (not yet implemented)

| Endpoint | Phase |
| --- | --- |
| `WS /ws/signals` (live push; the dashboard polls every 15 s meanwhile) | 5 |

Backward compatibility: response fields are only ever added; removing or renaming a field requires a new
versioned path.

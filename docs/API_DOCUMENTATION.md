# API documentation

Base URL: the `valtrixo-api` service (locally `http://localhost:8000`). Interactive OpenAPI docs are served at
`/api/docs` outside production. Request and response bodies are validated by the Pydantic models in
`services/engine/valtrixo/api/schemas.py`; the dashboard mirrors them in `apps/web/src/lib/types.ts`.

## Conventions

- **Decimals are strings** (`"64123.45"`) so no precision is lost. Candle times are UTC milliseconds; other
  timestamps are ISO 8601 UTC.
- **Authentication:** `Authorization: Bearer <token>`. `read` endpoints accept the read or admin token;
  `admin` endpoints need the admin token. In development with `API_READ_TOKEN` empty, read endpoints are open.
- **Errors** use one shape:
  ```json
  { "error": { "code": "not_found", "message": "unknown symbol FOOUSDT" } }
  ```
  Codes: `bad_request` 400, `unauthorized` 401, `forbidden` 403, `not_found` 404, `validation_error` 422,
  `rate_limited` 429 (with `Retry-After`), `internal_error` 500, `unavailable` 503.
- **Rate limit:** `API_RATE_LIMIT_PER_MINUTE` per client IP (default 240), sliding 60 s window.
- Every response carries `X-Request-ID`.

## Implemented in Phase 1

| Method | Path | Role | Purpose |
| --- | --- | --- | --- |
| GET | `/api/health` | public | Liveness and database check |
| GET | `/api/market/assets` | read | Universe assets (or all with `universe_only=false`) |
| GET | `/api/market/ticker` | read | Latest scan per asset |
| GET | `/api/market/candles` | read | Closed candles plus the forming candle |
| GET | `/api/scanner/status` | read | Desired/observed state, heartbeat, engine counters, last run |
| GET | `/api/scanner/runs` | read | Recent scanner runs (additive endpoint) |
| POST | `/api/scanner/start` | admin | Ask the worker to run |
| POST | `/api/scanner/stop` | admin | Ask the worker to stop (additive endpoint) |
| POST | `/api/auth/ws-ticket` | read | Short-lived WebSocket ticket (additive endpoint) |
| WS | `/ws/market` | ticket | Closed and forming candles for one symbol/timeframe |
| WS | `/ws/scanner-status` | ticket | Scanner status changes |

### GET /api/health
```json
{ "status": "ok", "database": true, "version": "0.1.0", "time": "2026-12-20T00:25:32Z" }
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
`is_stale` is true when the newest scan is older than 3 minutes. `data_status`: `ok`, `stale`,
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

## Planned (not yet implemented)

These endpoints from the brief arrive with their phase. They are not stubbed: calling them today returns 404.

| Endpoint | Phase |
| --- | --- |
| `GET /api/signals`, `GET /api/signals/{id}`, `WS /ws/signals` | 2 |
| `POST /api/risk/calculate`, `GET /api/settings/risk`, `PUT /api/settings/risk` | 3 |
| `GET /api/journal`, `POST /api/journal` | 3 |
| `POST /api/backtest/run`, `GET /api/backtest/results/{id}` | 4 |

Backward compatibility: response fields are only ever added; removing or renaming a field requires a new
versioned path.

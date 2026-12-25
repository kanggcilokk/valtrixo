# Implementation plan

One phase at a time. A phase is complete only when its tests, lint, type checks and build pass and its known
limitations are written down here.

## Direction (decided 20 December 2026, refined the same day)

Valtrixo is a **personal tool for the owner's own short-term trading**, not a product for other users. The order
of work follows from that:

- **Make decisions disciplined and measurable first.** Position sizing and a journal are useful on day one,
  whether or not any strategy has an edge.
- **Prove a strategy before trusting it.** Strategies are built together with a backtester, then forward-tested
  in paper trading against pass/fail criteria written down in advance. Signals become "actionable" only after
  that. The same applies to the AI analyst: every AI answer is logged and scored against what the market did.
- **Short-term horizon, small universe.** Trades are normally held up to two days (up to a week when a losing
  trade still has a reasonable chance to recover). 1D and 4H decide direction, 1H confirms, 15m times the entry.
  About 30 liquid pairs. 1m is collected only as the base stream and kept for two days.
- **Stops and targets in percent of the entry**, with the position size following from the risk per trade, so a
  wider stop means a smaller position, not a bigger loss. Which percentages work is chosen by walk-forward
  testing, not by hand.
- **Simple, cheap operations.** One small VPS in a Binance-permitted region (Singapore) runs everything (see
  DEPLOYMENT_GUIDE.md). Render + Supabase + Vercel remains documented as an alternative.
- **Alerts over screen time** (Telegram, phase 4), and eventually one app with the Porto portfolio dashboard so
  holdings and risk live in one place.

## Direction v2: market intelligence (decided 21 December 2026)

Valtrixo grows from a scanner with rule strategies into a system that watches Binance Spot and USDT-M futures
all the time, forecasts 1H, 4H, 24H, 3D and 7D with quantitative models tested against baselines, turns setups
into decisions and scores every forecast and signal against what happened next.

- Spot: BUY for any eligible pair; HOLD, PARTIAL SELL and FULL SELL only for assets in the owner's recorded
  portfolio, sized from the recorded quantity. A signal never changes the portfolio; only recorded transactions do.
- Futures: own universe, candles, funding and risk. LONG and SHORT, and HOLD or CLOSE only for positions
  recorded in the journal. Spot candles are never used in their place, and a Spot SELL is not a futures SHORT.
- WAIT when nothing meets the criteria; no daily quota. Telegram gets material changes only, without duplicates.
- Unchanged: no orders to Binance, no withdrawal permissions, no keys in the browser. The AI explains numbers the
  engine computed; it never makes up prices, levels, probabilities or results. Forecast performance and signal
  performance are reported separately, and a horizon without a proven edge is shown as such.

Every step is one branch and one pull request with automated tests, documentation, its database changes and its
rollback steps. Production migrations run only through `deploy/vps/migrate.sh`, after review.

| Step | Scope | Database | Gate |
| --- | --- | --- | --- |
| 0 | Preparation: long-term strategies kept from the old branch without the LLM chart outlook; updates no longer apply migrations | none | reviewed and merged |
| 1 | Spot portfolio: BUY, SELL, DEPOSIT, WITHDRAW, weighted average cost, USDT balance, BNB fee converted at the trade's time with manual correction, audit history | 3 new tables | numbers match Binance for real transactions |
| 2 | Separate futures data: universe, candles, funding, basis, open interest; short strategies on futures candles | 2 new tables | futures reachable from the VPS, gap checks pass |
| 3a | Forecast baselines and their evaluation | 2 new tables | baseline forecasts recorded and scored for a week |
| 3b | LightGBM quantile models with calibrated ranges; the chart shows the model forecast | none | per horizon, skill above the baseline on at least 300 out-of-sample forecasts (built stricter: see Step 3b) |
| 4 | Decision engine and notifications | 4 new tables, new signal columns | costed backtest against the current strategies and buy-and-hold (done, not proven: DECISION_ENGINE.md) |
| Paper | 14 days of paper trading: signals labelled PAPER on Telegram, engine logic frozen, report at the end | none | the owner reads the report and decides the fixes |
| 5 | Dashboard (overview, portfolio, forecasts, performance) and the AI as explainer | none | checked on phone and laptop |
| 6 | Hardening; a read-only Binance integration only if the owner approves it | — | — |

Two weeks of paper trading is a check for weaknesses, not proof of profit.

## Phase 1: foundation and market data — complete

Binance REST and WebSocket ingestion, validation, multi-timeframe candle processing with native verification,
dynamic universe, always-on scanner, database schema, API and dashboard shell. Details of what was delivered
are in ARCHITECTURE.md and TECHNICAL_DESIGN.md.

Defaults changed after the direction decision: `UNIVERSE_SIZE=30`, `TIMEFRAMES=1m,1h,4h,1d,1w`, 1m retention
2 days, market snapshots every 5 minutes (`SCANNER_INTERVAL_MINUTES`). Everything stays configurable.

## Phase 2: position sizing and trading journal — complete

| Delivered | Where |
| --- | --- |
| Position sizing with fees, slippage, spread, exchange step size, minimum quantity and order value, exposure cap, open-position and daily-loss limits, R:R after costs | `valtrixo/risk/sizing.py` |
| Journal arithmetic: realised P/L, R multiple, win rate, profit factor, expectancy, holding time, loss streaks | `valtrixo/risk/journal.py` |
| Migration `0002`: journal setup label, exit completeness, long-only stop and non-negative fee checks | `db/migrations/versions/0002_…` |
| `GET/PUT /api/settings/risk`, `POST /api/risk/calculate`, `GET /api/risk/status`, `GET/POST /api/journal`, `PATCH/DELETE /api/journal/{id}`, `GET /api/system/config` | `api/routes_trading.py`, `api/routes.py` |
| `write` role (`API_WRITE_TOKEN`) between read and admin | `api/security.py`, `api/deps.py` |
| Risk management page (calculator, limits, live status and alerts), Trading journal page (live and paper, record, close, delete, stats), risk summary on Overview | `apps/web/src/app/risk`, `apps/web/src/app/journal` |
| Dashboard edits allowed only when the dashboard is password-protected (`DASHBOARD_BASIC_AUTH`) in production | `apps/web/src/lib/backend.ts` |

Rules worth knowing (full detail in RISK_MANAGEMENT.md): the minimum R:R is checked against TP1 *after* costs;
open exposure, open positions, today's realised P/L (UTC day) and the losing streak come from open and closed
**live** journal trades; paper trades never affect live limits; a plan that breaks a limit is returned as
blocked with its reasons and is never resized past the limit.

### Verification (run in the build sandbox)

| Check | Result |
| --- | --- |
| Backend tests (`pytest`) | 119 passed; 11 live-Binance tests skipped (no network access to Binance from the sandbox) |
| Backend lint and formatting (`ruff`) | clean |
| Backend types (`mypy --strict`) | clean, 37 files |
| Migrations | 0001 → 0002, down to 0001 and back up; `alembic check`: no drift |
| Dashboard lint, types, tests, build | clean; 5 formatting tests passed; `next build` succeeded |
| End-to-end in headless Chrome (password-protected dashboard → API → PostgreSQL, throwaway test data) | set limits, sized a trade (correctly blocked at 1:1.98 after costs, allowed at TP1 580), recorded it from the calculator, recorded a closed loss, closed the open trade; journal P/L, R, win rate, profit factor and average R matched hand calculations |

## Phase 3: strategies, backtesting and the AI analyst — complete

The AI analyst was planned for phase 4. It was moved into phase 3 at the owner's request; it uses the same
indicators, risk checks and data-freshness rules.

| Delivered | Where |
| --- | --- |
| Short-term defaults: `TIMEFRAMES=1m,15m,1h,4h,1d`, 15m kept 60 days | `core/config.py` |
| Indicators in NumPy (SMA, EMA, Wilder RSI and ATR, MACD, Bollinger, highest/lowest, confirmed swing highs and lows, volume ratio) with hand-computed reference tests and a no-look-ahead test for each | `signals/indicators.py` |
| Multi-timeframe alignment that only uses higher-timeframe candles once they have closed; aggregation that drops incomplete buckets | `signals/bars.py` |
| Two versioned strategies, *Trend pullback 1.0.0* and *Range breakout 1.0.0*, with a BTC 4H market filter and a reason for every rule | `signals/strategies.py` |
| Exit plans in percent: stop, take-profit ladder with sell fractions, break-even after TP1, trailing remainder, maximum holding time; presets *quick*, *standard*, *patient* | `signals/exits.py` |
| Historical loader for data.binance.vision: monthly and daily files, SHA-256 checksum verification, microsecond timestamps, header detection, gap and bad-row report, on-disk cache, data fingerprint | `backtest/archive.py` |
| Event-driven portfolio backtester on 15m candles reusing `risk/sizing.py` for every entry (rules in BACKTESTING_METHODOLOGY.md) | `backtest/engine.py` |
| Metrics, warnings and a downsampled equity curve | `backtest/metrics.py` |
| Grid, out-of-sample and walk-forward selection of the stop and target percentages | `backtest/optimize.py` |
| CLI: `python -m valtrixo.backtest download|run` | `backtest/cli.py` |
| Backtest jobs: queued by the API, run by the worker in a thread, interrupted runs marked failed at boot | `backtest/jobs.py`, `worker.py` |
| AI analyst: the owner's OpenAI or Anthropic key, stored encrypted; JSON-schema answers; checks against price, long-only rules and risk limits; prediction log; daily request cap; forward scoring by the worker (details in AI_ANALYST.md) | `valtrixo/ai/` |
| Migrations `0003` (backtest job columns, symbol on trades) and `0004` (AI tables) | `db/migrations/versions/` |
| `GET /api/strategies`, `POST /api/backtest/run`, `GET /api/backtest/runs`, `GET /api/backtest/results/{id}`, `DELETE /api/backtest/runs/{id}`, `/api/ai/*` | `api/routes_backtest.py`, `api/routes_ai.py` |
| Backtesting, Strategy lab and AI analyst pages | `apps/web/src/app/backtesting`, `strategy-lab`, `ai` |

### Verification (run in the build sandbox)

| Check | Result |
| --- | --- |
| Backend tests (`pytest`) | 207 passed; 11 live-Binance tests skipped (no network access to Binance from the sandbox) |
| Backend lint, formatting, types | `ruff` clean; `mypy --strict` clean, 59 files |
| Migrations | base → 0004 and back; `alembic check`: no drift |
| Dashboard | `eslint` and `tsc` clean; 5 node tests passed; `next build` succeeded |
| End-to-end in headless Chrome (password-protected dashboard → API → worker → PostgreSQL) with a local stand-in for data.binance.vision and for the Anthropic API serving **synthetic test data** | saved a key (never present in any page or response), checked it, asked for an analysis: a BUY with a 6% stop and a 5% TP1 was correctly blocked at R:R 1:0.76, a tighter one passed and was sized; queued a walk-forward backtest that the worker downloaded, verified and ran; results, equity curve, slices and trades displayed; no horizontal overflow at 390 px |

The sandbox cannot reach Binance, data.binance.vision, OpenAI or Anthropic, so **no real backtest has been run
and no real AI request has been sent.** Both clients follow the providers' published request formats and are
tested against recorded response shapes.

### Before trusting a strategy: pass/fail criteria for paper trading

Written down now so they cannot be bent later. A strategy (or an AI model) earns "actionable" status only if,
on walk-forward results **and** then on at least 2 months of paper trading:

1. at least 100 out-of-sample trades in the backtest and 30 paper trades;
2. positive expectancy after fees, slippage and spread (average R above +0.10);
3. profit factor above 1.2;
4. maximum drawdown below 15% at 1% risk per trade;
5. paper results not worse than half of the walk-forward expectancy.

## Strategy v2 (between phases 3 and 4)

Every backtest the owner ran with the phase 3 strategies lost money (pullback and breakout, 5 and 15 pairs, two
years, single and walk-forward: average −0.03R to −0.13R per trade). Costs of about 0.3% per round trip turn
signals with no edge into losers, so v2 adds the tools to see *why* a strategy loses and more strategies to test.

| Delivered | Where |
| --- | --- |
| ATR and structure stops, targets in R, three presets (*atr*, *structure*, *reversion*); stop distance kept between 0.3% and 25% | `signals/exits.py` |
| Position bookkeeping shared by the backtester and paper trading (fills, ladder, break-even, trailing, time limit, gross and net P/L) | `backtest/positions.py` |
| Results before costs: average R and profit factor before costs, cost per trade in R, and a warning saying which kind of loss it is | `backtest/metrics.py` |
| Holdout: the last N days kept out of all choosing and tested once | `backtest/optimize.py` |
| Four new strategies: *Trend pullback (1H)*, *Mean reversion (1H)*, *Candle pattern (alone)*, *Candle pattern in an uptrend*; candle pattern detectors | `signals/strategies.py`, `signals/candles.py` |
| Candle pattern report (barrier test against an every-hour baseline, after costs) | `backtest/patterns.py` |
| Grid over ATR multiples and R targets | `backtest/optimize.py` |

## Phase 4: live signals, paper trading and alerts — complete

| Delivered | Where |
| --- | --- |
| Signal engine: on each closed 15m candle (once every pair has stored it), follows open signals and looks for new ones with the switched-on strategies, on fresh data only | `paper/live.py`, `worker.py` |
| Paper trading: entry at the next open with costs, the backtester's exit rules, a journal paper trade per signal with its exit, fees and P/L; results in % and R | `paper/live.py`, `backtest/positions.py` |
| Signal history in append-only `signal_events`; engine state with last processed candle and last error | migration `0005` |
| Telegram alerts: encrypted bot token, chat detection, test message, separate switches for new signals and for entries/targets/exits | `alerts/telegram.py`, `api/routes_signals.py` |
| Optional AI second opinion on each new signal, within the daily cap, linked to the signal and scored | `paper/live.py` |
| Journal trades can name the signal they followed (`signal_id`) | `api/routes_trading.py` |
| `GET /api/signals`, `GET /api/signals/{id}`, `GET/PUT /api/live/strategies`, `/api/alerts/*` | `api/routes_signals.py` |
| Trading signals page (open signals with stop, targets, size, AI opinion and history; results per strategy; live strategy switches; history; Telegram setup); backtest form for stop types, R targets, holdout and the pattern report | `apps/web/src/app/signals`, `backtesting` |

### Verification (run in the build sandbox)

| Check | Result |
| --- | --- |
| Backend tests (`pytest`) | 234 passed; 11 live-Binance tests deselected (no network access to Binance from the sandbox) |
| Backend lint, formatting, types | `ruff` clean; `mypy --strict` clean, 66 files |
| Migrations | base → 0005, 0005 → 0004 → 0005; `alembic check`: no drift |
| Dashboard | `eslint` and `tsc` clean; 5 node tests passed; `next build` succeeded |
| Preview in headless Chrome (password-protected dashboard → API → PostgreSQL) with **synthetic candles** and a stand-in Telegram server | signals in every state (entering, TP1 with the stop at entry, completed, stopped); 11 Telegram messages with correct prices and R; the % ↔ R switch converts targets; a pattern-report job submitted from the form; walk-forward with holdout and the pattern table displayed; no console errors; works at 390 px |

The sandbox cannot reach Binance or Telegram, so **no live signal has been produced on real data and no real
Telegram message has been sent.** The Telegram client follows the Bot API's published format and is tested
against a stand-in.

## Futures update: long and short signals with a leverage recommendation — complete

| Delivered | Where |
| --- | --- |
| Positions for both sides (stops above and targets below for shorts), maker/taker fees, funding | `backtest/positions.py`, `signals/exits.py` |
| Futures sizing: margin per trade, lowest leverage that fits, safe-leverage cap from the liquidation estimate, your maximum | `risk/futures.py` |
| Two short strategies (1H pullback short, 1H mean reversion short) | `signals/strategies.py` |
| Futures backtests on USDT-M klines and funding files from data.binance.vision | `backtest/archive.py`, `engine.py`, `runner.py` |
| Live futures signals: contracts, mark price and funding from Binance's public futures API; paper trades on futures candles with funding | `market/binance_futures.py`, `paper/live.py` |
| Journal for both sides with leverage and funding; futures calculator; futures risk settings | migration `0006`, `api/routes_trading.py` |
| Dashboard: market per live strategy, LONG/SHORT signals with leverage, margin and liquidation; futures backtests; long/short calculator; journal fields | `apps/web` |

Verification: 249 backend tests pass (including a futures short followed from signal to TP2 with leverage 3x and a
funding settlement, a stand-in Binance Futures API refusing with HTTP 451, futures backtests with funding,
short sizing and journal arithmetic); `ruff`, `mypy --strict` (68 files), migrations base → 0006 and back, dashboard
lint, types, tests and build clean; preview in headless Chrome with synthetic data. **Not yet run against the
real Binance Futures API** (the sandbox cannot reach it); the installer now checks whether the server can.

## Trend update: 4H and daily trend following, and benchmarks — complete

The first real backtests (walk-forward with a holdout, spot and futures) were negative **before costs**: the
short-term entries had no edge, so no stop or target setting could fix them. This update tries a different style
and adds the yardsticks needed to judge any strategy.

| Delivered | Where |
| --- | --- |
| ATR trailing stop (a multiple of the ATR at the signal), plans without fixed targets, `trend` preset | `signals/exits.py`, `backtest/positions.py` |
| Four channel-breakout strategies: 4H and 1D, long, and short for futures | `signals/strategies.py` |
| Strategy-specific grids (no target; ATR stops and trails; 7 and 14 day limits) | `backtest/optimize.py`, `backtest/runner.py` |
| Benchmarks in every backtest: buy and hold BTC, buy and hold the tested pairs, random entries with the same exits | `backtest/benchmarks.py` |
| Dashboard: ATR trailing fields, strategy grids filled in when a trend strategy is chosen, **Compared with** table | `apps/web/src/app/backtesting` |

Verification: 263 backend tests pass (including an ATR trail followed bar by bar for a long and a short, the
trend grid, benchmarks that repeat exactly on a rerun, and benchmarks stored with a queued backtest); `ruff`,
`mypy --strict` (69 files), no model drift; dashboard lint, types, tests and build clean; preview in headless
Chrome with synthetic data. **Not yet run on real Binance history** (the sandbox cannot reach the archive).

## Dashboard regrouped, in Indonesian — complete

Ten flat menu items and setup screens mixed into daily pages made the dashboard hard to use. The menu now has
four groups, and every page and server message is in Indonesian (trading terms such as stop loss, take profit,
long, short and leverage stay in English).

| Group | Pages | Address |
| --- | --- | --- |
| Trading | Ringkasan (home, since step 5a), Sinyal, Portfolio, Jurnal, Kalkulator posisi | `/`, `/signals`, `/portfolio`, `/journal`, `/risk` |
| Riset | Backtest (tabs *Hasil* and *Tes baru*), Strategi (which strategies run live, signal results, rules, exit plans) | `/backtesting`, `/strategy-lab` |
| Pasar | Scanner (with the day's biggest movers), Analisis koin, AI analyst | `/scanner`, `/analysis`, `/ai` |
| Pengaturan | Modal & risiko, Telegram, AI keys, Sistem (scanner state, data health, scan history) | `/settings`, `/settings/telegram`, `/settings/ai`, `/settings/system` |

Laptops get a sidebar; phones get a bottom bar with the four groups and tabs for the pages inside a group.
The old Overview page is gone: its market movers moved to Scanner, its risk
summary to Sinyal and its scanner state to Sistem. Signals, backtests and journal entries stored before this
update keep their English texts; new ones are in Indonesian.

## Step 0: preparation — complete

| Delivered | Where |
| --- | --- |
| Strategies grouped into Spot jangka pendek, Futures and Spot jangka panjang on Riset › Strategi and in the backtest form | `signals/strategies.py`, `apps/web/src/lib/strategies.ts` |
| Three long-term spot strategies on the daily chart (golden cross, 55-day breakout, dip in a long-term uptrend), `long_term` exit preset and grid, holds up to a year, 240 days of warmup | `signals/strategies.py`, `signals/exits.py`, `backtest/runner.py` |
| The chart can draw price levels (for forecast ranges and entry, stop and targets later) and opens on the latest 160 candles | `components/CandleChart.tsx` |
| Updates never apply database migrations: the installer stops before changing anything and lists them; `migrate.sh` shows them and their SQL, takes a backup, asks for confirmation and installs; `migrate.sh --rollback COMMIT` undoes newer migrations and installs an earlier release; every install is recorded in `/var/lib/valtrixo/releases.log` | `deploy/vps/install.sh`, `update.sh`, `migrate.sh`, `migrations.py`, `backup.sh` |

Left out on purpose: the LLM chart outlook from the `ai-outlook-longterm` branch (table `ai_outlooks`,
migration 0007, `/api/ai/outlook`). A forecast must come from a tested quantitative model (step 3b), so that
branch is not merged and the next migration is numbered 0007 again.

Database: no change. Rollback: revert the pull request. The long-term strategies have only been tested on
synthetic data; the decision engine uses them only after a costed backtest on real history. The deploy scripts
were tested in a sandbox against a throwaway database (status, cancelled and confirmed apply, rollback with a
real downgrade, the installer's check for every database state); systemd and the real VPS were not part of it.

## Step 1: Spot portfolio — complete

| Delivered | Where |
| --- | --- |
| Transactions the owner records (BUY, SELL, DEPOSIT, WITHDRAW), never deleted: edited or reversed, both audited with the values before and after | `portfolio/ledger.py`, `db/portfolio_repo.py`, `api/routes_portfolio.py`, migration `0007` |
| Weighted average cost, realized and unrealized P/L, capital invested, USDT balance and total value, each separate; fees in USDT, in the traded coin or in BNB | `portfolio/ledger.py` (rules in PORTFOLIO.md) |
| A sale larger than the holding at that moment refused, also when an older transaction is edited or reversed | `portfolio/ledger.py`, `api/routes_portfolio.py` |
| BNB fees valued at Binance's price at the trade's minute, correctable by hand; prices from Binance's public ticker with stored candles as fallback | `portfolio/prices.py` |
| Tracking per coin (off stops personal HOLD/SELL advice later; history stays), a note and an invalidation price | `api/routes_portfolio.py` |
| Trading › Portfolio: summary, holdings, coins sold out, coin detail, transaction form, history with edit, reverse and audit trail; phone layout | `apps/web/src/app/portfolio` |

Database: three new tables (`0007`), nothing else changed. Rollback: `migrate.sh --rollback <commit before this
step>` drops the three tables (after a backup) and installs the earlier release.

Checked with unit tests of the accounting rules, API tests against PostgreSQL with a stand-in for Binance prices,
a downgrade and upgrade of `0007` with data present, and the page on laptop and phone widths against a local
price stub. Not yet checked against real Binance prices from here.

## Step 2: separate futures data — complete

| Delivered | Where |
| --- | --- |
| Futures universe: the most liquid trading USDT-M perpetuals by 24h futures volume (default 50), with spread, age and stablecoin filters and the reason each other contract is left out; refreshed hourly | `market/futures_data.py`, `futures_symbols` |
| Futures candles: closed 15m, 1h, 4h and 1d candles for the universe and BTCUSDT, backfilled when a contract joins and gap-filled every tick within a request-weight budget; checked like Spot candles; 15m kept 60 days, 1h 400 days | `market/futures_data.py`, `db/futures_repo.py`, `futures_candles` |
| Futures metrics every 5 minutes: mark and index price, basis, funding rate, next funding, open interest in contracts and USDT; kept 30 days | `futures_metrics` |
| Futures signals decided only on futures candles of the futures universe; a late contract waits; the engine waits for the futures bar when a futures strategy runs live | `paper/live.py` |
| Pasar › Scanner › Futures: universe with mark, 24h change, volume, funding, basis, open interest, spread and candle freshness; data-service errors and backfill progress | `api/routes_futures.py`, `apps/web/src/app/scanner/futures-view.tsx` |
| `FUTURES_ENABLED` switch (default on) and limits in `.env` | `core/config.py`, `.env.example` |

Database: migration `0008` adds `futures_candles`, `futures_metrics` and universe columns on `futures_symbols`;
no existing column changes. Rollback: set `FUTURES_ENABLED=false` (futures signals then wait), or
`migrate.sh --rollback <commit before this step>`, which drops the new tables and columns after a backup (the
candles are downloaded again from Binance).

Checked with unit tests of universe selection and fetch planning, integration tests of the data service against
a stand-in for Binance Futures (backfill across ticks, gap fill, metrics, refusal and pause, switch off,
retention, API) and of futures signals (futures-only data, a late futures candle makes the contract wait, Spot
fresh is no substitute). Backtests for the futures market already used futures history from the archive. Checked
on the VPS on 23 December 2026: 50 of 50 contracts up to date on all four timeframes, no Binance errors.

## Step 3a: forecast baselines and their evaluation — complete

| Delivered | Where |
| --- | --- |
| Two baselines (random walk with a volatility range, simple momentum) for 1H, 4H, 24H, 3D and 7D; closed candles only; direction needs more than costs and a quarter of the volatility | `forecast/baseline.py` (rules in FORECASTS.md) |
| Issued on schedule for Spot and futures separately, only with up-to-date data and never after the fact; scored from the candle at the target time, also for coins that left the universe | `forecast/service.py`, `worker.py` |
| Model registry with at most one active model per market and horizon; predictions and outcomes the database refuses to change | migration `0009`, `db/forecast_repo.py` |
| Coverage, MAE, RMSE, pinball loss, skill against the random walk, direction accuracy; percentages withheld below 30 distinct times | `api/routes_forecast.py` |
| Pasar › Forecast (range per horizon, "belum ada edge", coin detail with finished forecasts) and Riset › Performa | `apps/web/src/app/forecast`, `app/performance` |
| Decision 1 completed: 50 Spot pairs by default, and every held, tracked coin is watched even outside the top 50. Such a coin has no rank and gets no new BUY signal from being held | `market/universe.py`, `db/portfolio_repo.py`, `paper/live.py` |

Database: migration `0009` adds two tables; nothing else changes. Rollback: `FORECAST_ENABLED=false`, or
`migrate.sh --rollback <commit before this step>` (drops both tables after a backup).

Checked with unit tests (schedule, no look-ahead, ranges, scoring), integration tests against PostgreSQL (separate
markets, late data, a coin leaving the universe, frozen rows, API) and 57 simulated hours of the real service on
random price paths, where the random walk's range covered 76–80% and momentum scored worse than the random walk, as it
should when there is no pattern. Running on the VPS with real prices since 23 December 2026.

## Step 3b: trained forecast models — complete

| Delivered | Where |
| --- | --- |
| Inputs from closed candles with one function for training and live use; a live row equals the training row, later candles cannot change it | `forecast/features.py` |
| LightGBM quantile models on volatility-scaled returns, conformal calibration, purged walk-forward, separate tests for the forecast and for the direction | `forecast/model.py` |
| Three years of history with the most liquid coins of each month, delisted ones included; cached, rate-limited, resumable | `forecast/history.py` |
| Weekly training as a separate low-priority process; the newest verdict decides, a bad live record overrules it | `forecast/train.py`, `forecast/store.py`, `deploy/vps/valtrixo-train.*` |
| The worker issues model forecasts next to the baselines; missing inputs, a damaged file or an old model leave the baseline in charge | `forecast/service.py` |
| Forecast range drawn on the coin chart; "model teruji" or "patokan" per range; results and reasons per model on Riset › Performa | `apps/web/src/app/analysis`, `app/forecast`, `app/performance` |
| Daily backups leave out `futures_candles`, which are downloaded again | `deploy/vps/backup.sh` |

Database: no change. New packages: `lightgbm`, `scipy`, and `libgomp1` on the server. Switch:
`FORECAST_MODEL_ENABLED`, off by default. Rollback: docs/FORECASTS.md.

Deviations from the design: moving averages instead of EMAs in the model's inputs (exact match between training and
live), no basis or open interest (too little history), a stricter gate, and direction judged apart from the range.

Checked with unit and integration tests (look-ahead, parity, noise that must not pass, planted patterns that must,
downloads, registry, API), on real hourly prices of ten Spot coins (results in FORECASTS.md: a better range at 1H and
4H, no direction anywhere), and with a full-size rehearsal of the training command against a stand-in for Binance
(150 Spot and 155 futures pairs, 30 and 25 of them delisted). Not yet run against the real Binance archive.

## Step 4: decision engine and notifications — complete

| Delivered | Where |
| --- | --- |
| Setups become signals only with a strategy record that is not a loss, a score of at least 65 and every check passed; score parts and reasons are stored and shown, WAIT included | `decision/rules.py`, `decision/service.py` |
| Entry zone with a time limit, staged targets, and the new states `PENDING_ENTRY` and `INVALIDATED`, followed by the existing paper-trade code | `paper/live.py` |
| HOLD, PARTIAL_SELL and FULL_SELL for coins with recorded transactions; HOLD and CLOSE for open futures trades in the journal | `decision/holdings.py` |
| Weekly record per strategy and walk-forward test of the engine on three years, delisted coins included; compared with taking every setup, BTC and all coins | `decision/records.py`, `decision/evaluate.py`, `deploy/vps/valtrixo-evaluate.service` |
| Messages written with the change they report and sent once, with retries, a PAPER label, a switch per kind and a log | `decision/messages.py`, `notification_log` |
| Futures candles for contracts with an open position; contracts without a Spot pair can carry signals and journal trades | `market/futures_data.py`, `db/futures_repo.py` |
| Trading › Sinyal (holdings, signals, why pairs are WAIT), Portfolio (decision per coin), Riset › Performa › Sinyal (paper results, engine test, records), Pengaturan › Telegram (switch and log) | `apps/web/src/app` |

Database: migration `0010` (docs/DATABASE_SCHEMA.md). Switch: `DECISION_ENGINE_ENABLED`, off by default. Rollback:
docs/DECISION_ENGINE.md.

Deviations from the design: a strategy needs a positive record before the score counts at all, because on real prices
the score could not turn losing setups into winning ones; long-term and 15m strategies give no engine signals;
`setup_records` is an extra table; weights are fixed in code during paper trading instead of editable in Pengaturan
(the score threshold is an environment setting until step 5).

Checked with unit tests (every rule, no look-ahead, limits, statistics), integration tests (the live engine on
PostgreSQL, one trade equal in the live engine and the record's simulation, duplicates, retries, failures, migration
down and up with data, API), on real Spot prices of ten coins (results in DECISION_ENGINE.md), with a rehearsal of the
live engine over 16 days of real 15m candles of those coins (1,537 candles in a row, three futures signals, 15
messages, none twice; it found three faults, fixed here: stops of futures positions that drifted, advice that
flipped back after a stop was hit, and unreadable small prices), and with a full-size run of the evaluation against a stand-in for Binance (69 Spot and 70
futures coins, 50 a month: two and a half minutes, 0.57 GB at its peak). On that stand-in, whose coins are shuffled noise,
the engine ends at −2%: it does not find profit where there is none. Not yet run against the real Binance.

## Step 4b: test of two trading modes — complete

| Delivered | Where |
| --- | --- |
| Days and weeks modes as pure rules, one account valued every day, comparisons, potential with a backward check, conditions fixed in advance | `decision/modes.py` |
| Part of the weekly evaluation; daily candles from 2018, kept in the cache next to the training's | `decision/evaluate.py`, `forecast/history.py` |
| The engine's own test keeps positions within the exposure limit | `decision/records.py` |
| Riset › Performa › Uji dua mode; the engine's test says plainly when there is no edge | `apps/web/src/app/performance` |

Database: no change. No signals, no change to the engine that is paper trading. Rollback: docs/TRADING_MODES.md.

## Step 4c: the short-term buys corrected — complete

| Work | Where |
| --- | --- |
| Each coin's place by volume, month by month | `valtrixo/forecast/history.py` (`places`, `largest`) |
| Short-term buys on the 15 most traded coins; comparisons with 10, 20 and all coins | `valtrixo/decision/modes.py` |
| Random entries in the same coins with the same exits, as a sixth condition for short-term modes | `modes.py` (`DaysCoin.random`), `evaluate.py` |
| Days after the research data on their own line; no "never calculated" line while a calculation runs | `apps/web/src/app/performance/modes.tsx` |

Database: no change. No signals, no change to the engine that is paper trading. Rollback: docs/TRADING_MODES.md.

## Step 4d: short-term buys on daily candles — complete

| Work | Where |
| --- | --- |
| Short-term buys follow the daily breakout only; the version with 4H stays as a comparison | `valtrixo/decision/modes.py` |
| BTC against its 200-day average now, and since when | `modes.py` (`market_now`), `apps/web/src/app/performance/modes.tsx` |
| Shorts and a published trend model checked on wide data from 2019 | docs/TRADING_MODES.md |

Database: no change. No signals, no change to the engine that is paper trading. Rollback: docs/TRADING_MODES.md.

## Step 4e: PAPER signals of the modes that passed — complete

| Work | Where |
| --- | --- |
| Following a trade with the test's own rules, worked out again from its candles | `valtrixo/decision/paper.py` |
| Deciding once a day, the PAPER account's limits, messages, the market filter's turns | `valtrixo/decision/paper_service.py`, `paper_messages.py` |
| Tables `mode_trades` and `mode_state` | migration `0011`, `valtrixo/db/mode_repo.py` |
| Candles of coins with a running PAPER trade stay followed | `valtrixo/scanner/engine.py`, `valtrixo/market/futures_data.py` |
| Sinyal page: market filter, running trades, results next to the history test | `GET /api/decisions/paper`, `apps/web/src/app/signals/paper-modes.tsx` |

Database: two new tables, nothing existing changed. The decision engine 1.0 is unchanged; an error in the modes cannot
undo its step. Rollback: docs/TRADING_MODES.md.

## Step 4f: the short mode turned around — complete

| Work | Where |
| --- | --- |
| Shorting the bounce of a weak coin, for the modes only (`MODE_STRATEGIES`) | `valtrixo/signals/strategies.py` |
| The mode `futures_days_fade` with four variants and the old breakdown next to it | `valtrixo/decision/modes.py` |
| PAPER signals for shorts; a mode that passes later joins by itself | `paper_service.py`, `paper_messages.py` |
| How it was found, and everything that was tried | docs/TRADING_MODES.md |

Database: no change. The other modes keep their version and their PAPER trades. Rollback: docs/TRADING_MODES.md.

## Step 4g: short-term modes every hour — complete

| Work | Where |
| --- | --- |
| Daily levels and ATR looked at on every hourly close | `valtrixo/signals/strategies.py` (`HourlyBreakout`, `HourlyFade`) |
| Hourly modes with their variants; the daily ones as spares that are tested in full | `valtrixo/decision/modes.py` |
| Deciding every hour, and which version may open trades | `valtrixo/decision/paper_service.py` |
| How often a mode looks, on the Sinyal page and in Uji dua mode | `apps/web/src/app/signals/paper-modes.tsx`, `app/performance/modes.tsx` |

Database: no change. Rollback: docs/TRADING_MODES.md.

Checked with unit tests (no look-ahead, gaps, delisting, accounting, every condition, noise against planted trends),
integration tests (storage, API, dry run), simulated markets without any edge (nothing earned before costs), ten real
coins, and a full-size rehearsal against a stand-in for Binance. Not yet run on the real delisted coins: that is what
the server is for.

## Step 4h: the old engine's signals off Telegram — complete

| Work | Where |
| --- | --- |
| Signal messages of engine v1.0 are logged as "tidak dikirim" instead of sent | `valtrixo/decision/messages.py` |
| Switch to send them again | `OLD_ENGINE_MESSAGES_ENABLED` in `valtrixo/core/config.py`, default false |

Database: no change. Rollback: set `OLD_ENGINE_MESSAGES_ENABLED=true` and restart the worker.

## Step 4i: the short-term modes on older years — complete

| Work | Where |
| --- | --- |
| The same test on July 2020 to November 2023, measured once, in a cache of its own | `valtrixo/decision/evaluate.py` (`older_years`), `valtrixo/forecast/history.py` (`folder`) |
| Both periods judged together | `valtrixo/decision/modes.py` (`with_older`) |
| A mode that lost there gives no PAPER signals | `valtrixo/db/mode_repo.py` (`passed_reports`) |
| Both periods next to each other in Uji dua mode | `apps/web/src/app/performance/modes.tsx` |

Database: no migration; rows `mode:…@2020` in `setup_records`. Rollback: the previous release ignores them, and
`DELETE FROM setup_records WHERE strategy_key LIKE '%@2020'` removes them.

## Step 4j: signals tied to the portfolio and the journal — complete

| Work | Where |
| --- | --- |
| A transaction and a journal trade can name the signal they follow | migration `0012`, `valtrixo/api/links.py` |
| Which part of a coin follows which signal | `valtrixo/portfolio/lots.py` |
| Advice and messages by the signal's own exits, from the owner's entry | `valtrixo/decision/linked.py`, `valtrixo/decision/paper.py` (`follow_own`), `valtrixo/decision/service.py` |
| Forms, a link on each signal's card, advice per part | `apps/web/src/app/portfolio`, `apps/web/src/app/journal`, `apps/web/src/app/signals`, `apps/web/src/lib/follow.ts` |

Database: migration `0012` adds one empty column to `portfolio_transactions` and one to `trading_journal`, each with a
foreign key and an index. Existing rows are not changed. Rollback: `migrate.sh --rollback <commit>` drops both columns;
the transactions stay, only the links are lost.

## Step 6a: the guard and backup copies — complete

Taken before step 5, because two to three months of PAPER results must not have holes that nobody noticed.

| Work | Where |
| --- | --- |
| A check every five minutes, told on Telegram | `valtrixo/ops/guard.py`, `deploy/vps/valtrixo-guard.{service,timer}` |
| A call to a service outside the server after every check | `HEARTBEAT_URL`, `deploy/vps/guard.sh` |
| An encrypted copy of the backup to Telegram, and restoring | `deploy/vps/backup-copy.sh`, `valtrixo/ops/backup.py` |
| Both on the system page | `GET /api/guard`, `apps/web/src/app/settings/system/system-view.tsx` |

Database: no change; the state is in `guard.json` and `backup.json` in the data folder. Rollback: the previous release
ignores them and the timer skips quietly; to switch it off, `systemctl disable --now valtrixo-guard.timer` and
`backup-copy.sh off`.

Rehearsed on a pretend server with a stand-in for Telegram: a copy sent whole and in parts, data deleted and restored from
the copy with the key typed in, a wrong key, a damaged and an incomplete file, a backup older and newer than the app. Not
yet run with the real Telegram and systemd.

## Step 5a: the Ringkasan page — complete

One page that answers "what do I have to do now", because the answer was spread over Sinyal, Portfolio, Jurnal and Sistem.

| Work | Where |
| --- | --- |
| New home page: one sentence with what to do, then problems, advice to sell or close, new signals and what can wait; money; what is held | `apps/web/src/app/summary`, `apps/web/src/lib/summary.ts` |
| "Nothing to do" is only said when everything was read, the worker is alive and candles were checked in the last 50 minutes | `apps/web/src/lib/summary.ts` (`todos`, `headline`) |
| Conditions before real money, fixed before there were results | `valtrixo/decision/ready.py`, TRADING_MODES.md |
| Sinyal moved to `/signals` and shows only the modes; the old engine is folded away; held assets and today's risk moved to Ringkasan | `apps/web/src/app/signals` |

Database: no change. Rollback: install the previous release; nothing is stored by this step.

## Step 5b: the AI as explainer — complete

| Work | Where |
| --- | --- |
| Finished facts per subject, without quantities or balances | `valtrixo/ai/facts.py` |
| The request, and the check that refuses numbers, promises and advice that are not in the facts | `valtrixo/ai/explain.py`, `POST /api/ai/explain` |
| Table `ai_explanations`; one daily limit for everything the AI is asked | migration `0013` |
| The button | `apps/web/src/components/Explain.tsx` |
| A warning on the older AI analyst page that its levels are the AI's own | `apps/web/src/app/ai/ai-view.tsx` |

Database: one new table. Rollback: `migrate.sh --rollback <commit>` drops it with its texts; no decision depends on them.

Tested with a stand-in for the provider. The real models have not been asked yet: how often they pass the check has to
show in use (`SELECT status, count(*) FROM ai_explanations GROUP BY status`).

## Step 5c: clearer pages — complete

The pages said the right things but were tiring to read: everything on one background with hairlines nobody could see
(1.3:1), small grey text (3.0:1), and every explanation always open.

| Work | Where |
| --- | --- |
| What belongs together lies on one sheet with a title strip; larger text, every text colour at least 4.5:1 | `apps/web/src/app/globals.css`, `components/ui.tsx` |
| Explanations fold behind "Penjelasan"; long evidence behind a button | `Panel`, `More` in `components/ui.tsx` |
| The price line: stop, entry, targets and today's price to scale, with the distance to each | `lib/ladder.ts`, `components/Ladder.tsx` |
| Phones: bottom bar with the four daily pages, the rest on a menu page; tables become blocks, or keep only the columns that matter | `components/Rail.tsx`, `app/menu`, `.stack` and `.slim` in `globals.css` |
| "Salin hasil uji" copies the whole test of the modes as text | `app/performance/modes.tsx` |
| Fixed on the way: "Tersimpan" vanished at once after saving risk or AI settings; the closing form of a journal trade was too wide for a phone; a long decimal tail in the AI answers | `app/settings`, `app/journal`, `app/ai` |

No rule, number or API changed. Database: no change. Rollback: install the previous release.

Checked by clicking through every page and form in a browser at 1440 and 390 pixels wide, with data, in a silent
market, and with an empty database.

## Step 5d: readable messages and a weekly recap — complete

| Work | Where |
| --- | --- |
| One look for every Telegram message: a first line that says it all, prices in a box, short blocks, one sign per meaning | `valtrixo/alerts/layout.py`, `decision/{messages,paper_messages,linked}.py`, `paper/live.py`, `ops/guard.py` |
| A long message is cut between its tags; one Telegram cannot read goes out as plain text instead of not at all | `alerts/layout.py` (`clip`), `alerts/telegram.py` |
| The weekly recap, its switch and "Kirim rekap sekarang" | `decision/weekly.py`, migration `0014`, `POST /api/alerts/telegram/recap` |
| The figures of the PAPER trades in one place, for the page and the recap | `decision/progress.py` |
| The message log on the page looks like the message | `apps/web/src/lib/telegram.ts`, `app/settings/telegram` |

No rule, level or moment of sending changed: only the wording, and one message a week more.

Database: a switch with a default and one more allowed kind. Rollback: `migrate.sh --rollback <commit>`; recaps that were
sent stay in the log as `decision`.

Tested with a stand-in for Telegram, which cannot show how the real app draws the messages.

## Step 5e: a PAPER trial without the BTC filter — complete

| Work | Where |
| --- | --- |
| Two rules that buy only what the BTC filter holds back; tested every week with the others | `decision/modes.py` (`TRIALS`), `decision/evaluate.py` |
| The older years are measured per rule, so a new one does not measure the others again | `decision/evaluate.py` (`older_years`) |
| Followed on live prices with an account of their own | `decision/paper_service.py`, `decision/progress.py` |
| Messages that cannot be taken for a signal, with their own switch; a short part in the weekly recap | `decision/{paper_messages,messages,weekly}.py`, migration `0015` |
| "Uji tanpa filter BTC" on the Sinyal page | `trials` in `GET /api/decisions/paper`, `app/signals/paper-modes.tsx` |

The modes, their filter, levels, results and conditions for real money did not change; an integration test runs them next to
the trial. What to expect from it: [TRADING_MODES.md](TRADING_MODES.md), "The trial without the BTC filter".

Database: a switch with a default and one more allowed kind. The trial's trades use `mode_trades` as it is. Rollback:
`TRIAL_MODES_ENABLED=false`, or `migrate.sh --rollback <commit>`; the previous release does not look at the trial's trades.

## Step 5f: buy orders in the morning, with the hourly signals as a net — complete

| Work | Where |
| --- | --- |
| Orders at the 20-day high for coins close below it, for a day; hourly signals for the others. Tested like every mode, orders that are not hit included | `decision/modes.py` (`Mornings`, `DaysCoin.orders`, `spot_orders`), `decision/records.py` (`fill_order`) |
| Followed live from the same function, so an order fills where the test says | `decision/paper.py` (`follow_order`), `decision/paper_service.py` (`_list_orders`) |
| The morning list, what to cancel, and a message when an order is hit that also helps without one | `decision/paper_messages.py`, migration `0018` |
| "Order pagi" on the Sinyal page and Ringkasan; its test on Riset › Performa | `orders` in `GET /api/decisions/paper`, `app/signals/paper-modes.tsx`, `app/performance/modes.tsx` |

It opens nothing before it has passed its test on the server; until then the hourly Spot mode goes on unchanged. The rules,
the measurements and what was tried: [TRADING_MODES.md](TRADING_MODES.md), "Orders in the morning".

Database: migration `0018` adds two empty columns. Rollback: `migrate.sh --rollback <commit>`, which closes orders that are
still waiting; their coins then get hourly signals again.

## Step 5g: BTC and ETH futures, long and short — complete

| Work | Where |
| --- | --- |
| The rule: long above the 20, 50 and 100-day averages, short below all three, out when two have turned or at a stop; only at the start of a trend | `decision/trend.py` |
| Tested like every mode, on futures candles and funding from March 2020, against accounts that follow the same sides at the wrong time | `decision/modes.py` (`futures_trend` and six comparisons), `decision/evaluate.py` (`evaluate_trend`, `--only trend`) |
| Followed live from the same functions, in any market | `decision/paper.py` (`follow_trend`), `decision/paper_service.py` |
| Your own position in the journal ends by the same rule | `decision/linked.py`, `decision/service.py` |
| A card per coin on Ringkasan and Sinyal; every mode's result after tax on Riset › Performa | `trend` in `GET /api/decisions/paper`, `components/TrendCards.tsx`, `after_tax` in the reports |

It opens nothing, and shows no cards, before it has passed its test on the server. The other modes did not change. The rules, the
measurements and what speaks against it: [TRADING_MODES.md](TRADING_MODES.md), "BTC and ETH, long and short".

Database: no migration. Rollback: the previous commit; it ignores the rows of this mode. A running PAPER trade of it then stays
as it is.

## Step 5h: a menu for trading only — complete

| Work | Where |
| --- | --- |
| Five entries: Ringkasan, Sinyal, Portfolio, Jurnal and Riset, with Pengaturan below. Riset opens with tabs: Scanner, Analisis koin, Forecast, Kalkulator posisi, Performa, Backtest, Strategi, AI analyst. Addresses did not change | `lib/nav.ts`, `components/Rail.tsx` |
| Sinyal shows what passed its test. The trial without the filter, strategies switched on by hand and engine v1.0 are in one fold, "Cuma dicatat, jangan diikuti" | `app/signals` |
| "Kapan boleh pakai uang asli?" and the PAPER table leave out modes that failed; Riset › Performa folds them away | `app/summary`, `app/performance` |

Nothing was removed and nothing works differently; only the dashboard changed. Database: none. Rollback: the previous commit.

## Step 5i: BTC and ETH on PAPER without having passed — complete

| Work | Where |
| --- | --- |
| The mode runs while the only condition it misses is the one on its own potential figures; any other miss keeps it off. The conditions did not change, and it does not count as passed | `decision/modes.py` (`UNPROVEN`, `runs_unproven`), `decision/paper_service.py` (`usable_reports`), `decision/progress.py` |
| Figures that missed their check are not told, by any mode | `decision/paper.py` (`potential_for`), `decision/paper_messages.py` |
| "Belum lolos uji" on the cards, in the first message, in each signal, in the recap and in what the AI is told; Performa says which part of a condition was missed | `components/TrendCards.tsx`, `app/performance/modes.tsx`, `decision/weekly.py`, `ai/facts.py` |

Asked for by the owner after the test on the server. Why, and the results: [TRADING_MODES.md](TRADING_MODES.md), "BTC and ETH, long
and short".

Database: none. Rollback: the previous commit; the mode then waits again, and a running PAPER trade of it is still followed.

## Step 6: coins held for the long term — complete

| Work | Where |
| --- | --- |
| A purpose per coin, chosen by the owner; coins without one keep the advice they had | `portfolio_assets.purpose`, `PATCH /api/portfolio/assets/{asset}`, Portfolio and Ringkasan pages |
| The long-term rule: hold while BTC is above its 200-day average or cheap | `decision/longterm.py`, `decision/service.py` |
| Its history test, every week, against holding and the general advice; no advice to sell without a pass | `longterm.history_test`, `evaluate.py` (`--only holdings`) |
| Fundamentals from Coin Metrics, once a day | `market/onchain.py`, `db/onchain_repo.py`, `decision/fundamentals.py` |
| The sheet of a coin: market, price range, fundamentals, and how well the rule is proven | `GET /api/portfolio/assets/{asset}/outlook`, `apps/web/src/app/portfolio/outlook.tsx` |

`holdings.py`, the signals and the trading modes did not change. The research, with what did not work:
[LONG_TERM.md](LONG_TERM.md).

Database: migration `0016` adds one empty column and two tables. Rollback: `migrate.sh --rollback <commit>`.

Not tested here: Coin Metrics from the server itself. Its answers were read once by hand on 24 December 2026, and the tests use a
stand-in with the same shape.

## Step 3c: higher or lower for every horizon — complete

| Work | Where |
| --- | --- |
| A model per market and horizon that gives the chance of ending higher, judged on unseen data with a stricter test than "above 50%" | `forecast/side.py` |
| Trained every week next to the range model; a bad live record takes "terbukti" away | `forecast/train.py` |
| Answers issued with every forecast and scored like it, protected against later changes | `forecast/service.py`, migration `0017` |
| Naik or turun per horizon with its own record, the likelier side coloured on the chart | `side` in `/api/forecasts`, `components/SideCall.tsx`, Analisis koin, Forecast, Performa |

Signals, modes, PAPER trades and advice did not change: none of them reads these answers. Results on real prices, and why
this is no trading signal: [FORECASTS.md](FORECASTS.md), "Higher or lower".

Database: migration `0017` adds one empty column. Rollback: `FORECAST_MODEL_ENABLED=false`, or
`migrate.sh --rollback <commit>`.

## Step 7a: opportunity tracking and market regimes — built, waiting for review

Phase 1 of the Adaptive Signal Intelligence design: data about every opportunity, not more trades.

| Work | Where |
| --- | --- |
| Every setup of the existing strategies on every close, refused ones too, on Spot and futures | `opportunity/detect.py` |
| Every reason it was refused for, by the engine's own checks and the modes' own gates | `opportunity/gates.py`, `opportunity/service.py` |
| Followed to its end with fees, spread, slippage, settled funding and the exits of the history test | `opportunity/follow.py` |
| Trend and volatility of the market per day, written once | `opportunity/regime.py` |
| A process of its own with its own switch, retries and Binance budget | `opportunity/worker.py`, `opportunity/source.py`, `deploy/vps/valtrixo-opportunities.service`, `deploy/vps/opportunities.sh` |
| Reading and checking it | `/api/opportunities`, `/api/regime`, `opportunity/verify.py` |

No strategy, filter, risk setting, PAPER decision or message changed; no file of `decision/`, `paper/`, `signals/`, `risk/` or
`alerts/` was touched.

Database: migration `0019` adds four tables. Rollback: `opportunities.sh off`, or `migrate.sh --rollback <commit>`.

Next phases: a risk engine that keeps positions in one direction together within 3% of the capital (phase 2, Step 7b
below), a test of strategy by regime (3, Step 7c), signal categories with OPPORTUNITY on Telegram labelled "belum terbukti" (4, Step 7d), and
a page for the results (5, Step 7e).

Found on the way and left as it is, because this phase changes nothing that exists: `uq_signals_open_setup` does not include the
market. If the decision engine 1.0 opens the same long strategy on the same pair and candle on Spot **and** futures, the second
one is refused by the database, and the whole step of that candle is undone, the PAPER modes' part included. On the server it
cannot happen now, because none of that engine's strategies has a record that lets it give signals. **That was wrong:** the
1D breakout may give signals on both markets. See "After step 7d" below.

The first recorded reasons also show that with a minimum reward/risk of 1:2 (`min_risk_reward`, the default) the engine 1.0 can
never give a signal of `pullback_1h`, `mean_reversion` or their shorts: their targets average 1.5R and 1.4R. Nothing was changed.

## Step 7b: Risk Engine — built, waiting for review

Phase 2 of the Adaptive Signal Intelligence design. Installed after phase 1 has run for two weeks with a clean `verify`.

| Work | Where |
| --- | --- |
| The rules: 3% per direction, daily loss, exposure, positions without a stop | `risk/limits.py` |
| The owner's money from the journal, the Portfolio and signals just sent; the verdict kept with the signal | `risk/engine.py` |
| Between a live signal and its message, for strategies and for the decision engine | `paper/live.py`, `decision/service.py`, `decision/messages.py` |
| Reading it | `/api/risk/engine`, `risk/status.py`, Pengaturan › Modal & risiko, Sinyal |
| The switch | `RISK_ENGINE_ENABLED`, `deploy/vps/risk-engine.sh` |

Decided by the owner on 25 December 2026: 3% per direction and not in all; only live signals, PAPER stays as it is; the daily
loss is what was closed since 07:00 WIB; a journal position without a stop holds back its direction.

No strategy, filter, exit, size or PAPER decision changed, and nothing at all while it is off. Compared on five days of real
candles (nine coins, 480 steps, 41,084 rows): off gives the same tables and messages as before. On, with positions and a loss
that hold signals back, gives the same PAPER trades, PAPER messages, signals and results; only the messages of the held
signals are gone. The tracker's `verify` stays clean next to it.

Database: none. Rollback: `risk-engine.sh off`, or the commit before.

## Step 7c: strategies per kind of market, and a short mode for a weak BTC — built, waiting for review

Phase 3 of the Adaptive Signal Intelligence design: [REGIMES.md](REGIMES.md).

| Work | Where |
| --- | --- |
| Six cells per strategy, their conditions and verdicts | `decision/permits.py` |
| The weekly run, on the history that is there, and once on 2020 to 2023 | `decision/regimes.py`, `deploy/vps/valtrixo-regimes.service` |
| The rule of the short mode, tested by the code and conditions of the other modes | `signals/strategies.py`, `decision/rules.py`, `decision/modes.py` |
| Reading it | `/api/regime/permits`, Riset › Performa › Kondisi pasar |
| The switch | `REGIME_TESTS_ENABLED`, `deploy/vps/regime-tests.sh` |

Not in it: using the results. Signals are not filtered by them, and the short mode is in no PAPER group. In the rehearsal it
failed its test, so there is no code to put it on PAPER.

On real prices of three and a half and three years the weekly evaluation gives the same records and reports with the new code
as with the old, figure by figure, and five days of the live worker give the same tables and messages.

Database: migration `0020` adds one table. Rollback: `regime-tests.sh off`, or `migrate.sh --rollback <commit>`.

## Step 7d: signal categories on Telegram — built, waiting for review

Phase 4 of the Adaptive Signal Intelligence design: [CATEGORIES.md](CATEGORIES.md).

| Work | Where |
| --- | --- |
| Which category the evidence allows, tested on years that did not choose it | `categories/rules.py` |
| The step after each cycle of the tracker: size, Risk Engine, messages, what happened since | `categories/service.py`, `opportunity/worker.py` |
| The watchlist | `categories/watch.py` |
| Three kinds of messages with a switch each, and three lines in the recap | `decision/messages.py`, `decision/weekly.py`, Pengaturan › Telegram |
| Reading it | `GET /api/opportunities/categories`, `categories.sh status` and `preview` |
| The switch | `CATEGORIES_ENABLED`, `deploy/vps/categories.sh` |

Not in it: a page for the results (phase 5). PAPER trades, their messages and live signals are not touched.

Next: switch it on when the opportunity tracker has 14 clean days, and look for messages that came twice for a week.

Database: migration `0021` adds three tables and three switches. Rollback: `categories.sh off`, or
`migrate.sh --rollback <commit>`.

### After step 7d: the same setup on two markets

On 25 December 2026 at 07:00 WIB the worker's step failed on the server for 15 minutes, about every 18 seconds, until the next
candle. The PAPER modes decided at 07:15 instead of 07:00; six setups that engine 1.0 would have taken were lost (its messages are
off). In the test database the clash described under step 7a gives exactly this.

- The setup key of the engine's futures signals now has the market in it. No migration; signals from before keep their key.
- The step of engine 1.0 has a savepoint of its own: when it fails, only that is undone. PAPER, the running signals and the recap
  go on, and the error stays on the page until the next candle.

## Step 7e: the Peluang page — built, waiting for review

Phase 5 of the Adaptive Signal Intelligence design: [EVALUATION.md](EVALUATION.md).

| Work | Where |
| --- | --- |
| How far every opportunity came, how they ended, and per filter whether it is too strict | `opportunity/results.py` |
| Reading it | `GET /api/performance/opportunities`, `GET /api/opportunities?signal=` |
| The tab Peluang on the page Sinyal | `apps/web/src/app/signals/opportunities.tsx` |

It only reads. No filter, limit, strategy, PAPER trade or message changed. A filter needs 100 finished opportunities in 12
different weeks before anything is said about it, so the first conclusion cannot come before the middle of March 2027.

Database: no migration. No switch: without a running tracker the page says how to start it.

Along the way: `test_paper_does_not_notice_the_risk_engine` compared journal rows in the order the database returned them and
failed now and then in CI. It sorts them now.

Not in it: new detectors for a sideways market and for support and resistance (phase 6, Step 7f below).

## Step 7f: detectors for levels and a sideways market — built, waiting for review

Phase 6 of the Adaptive Signal Intelligence design, the last one: [DETECTORS.md](DETECTORS.md).

| Work | Where |
| --- | --- |
| Rules, variants and conditions written down first; 40 variants on 2020 to 2023, ten of them once on 2023 to 2026 | `docs/DETECTORS.md` |
| Levels and ranges; three detectors that qualified | `signals/levels.py`, `DETECTORS` in `signals/strategies.py` |
| Found, refused with "Detektor baru" and followed to the end | `opportunity/detect.py`, `opportunity/service.py` |
| Measured by the weekly regime test, next to the strategies | `decision/regimes.py`, `decision/records.py` |
| A category for them needs the older years too | `categories/rules.py` |

Rejections at support and resistance lost in both periods and are not installed. Only `narrow_range` held up, in a sideways market:
+0.41R and +0.49R. It is a candidate, not proven.

No engine, PAPER mode, live signal, message or strategy page knows them. Database: no migration. Rollback: end their open rows first,
see [DETECTORS.md](DETECTORS.md).

## Later: one app with Porto (not scheduled)

Signal history and indicators in Asset analysis, a watchlist, and integration with the Porto portfolio
dashboard so live holdings drive exit signals and portfolio-level risk.

## Known limitations

1. **Never run against live Binance yet.** Run `VALTRIXO_LIVE_TESTS=1 pytest tests/live` from a permitted
   location before relying on the data.
2. Manual trades on another exchange: the calculator uses Binance's lot size, tick size and the latest Binance
   spread. Check prices on the exchange you actually use.
3. Dashboard WebSocket updates poll PostgreSQL every `API_WS_POLL_SECONDS` (default 2 s).
4. The API rate limiter is in memory and keyed by client IP. Behind the dashboard all requests share the
   server's IP; 240/minute is ample for one person but raise `API_RATE_LIMIT_PER_MINUTE` if you keep many tabs open.
5. No user accounts: one person, protected by `DASHBOARD_BASIC_AUTH` (and HTTPS from Caddy or Vercel).
6. The 24h ticker and book ticker come from REST every scan (84 weight per scan), not from streams.
7. Backtests use the symbols you choose. Choosing today's most liquid pairs is survivorship bias: coins that
   collapsed or were delisted are missing, so results look better than reality.
8. Backtests run in a thread inside the worker; a large grid on many pairs slows the worker's other work while it
   runs (a 30-pair, one-year single run takes about half a second; a 36-combination grid about 15 seconds).
9. The AI analyst cannot see news, order books or anything outside the candles it is sent. Its confidence number
   is the model's own estimate, not a measured probability; the track record on the AI page is the measurement.
10. `AI_KEY_ENCRYPTION_SECRET` protects stored keys (and the Telegram bot token) at rest. Anyone with shell access to the server can read both
    the secret and the database, so keep the VPS itself locked down (SSH keys only, firewall).
11. Paper trades ignore the portfolio limits (open positions, daily loss) so that every signal is measured; the
    signal itself says when your limits would have blocked it. With the Risk Engine on, it is not sent either.
12. Live signals need the market-data worker to store 1H, 4H and 1D candles on time; a pair with any late
    timeframe is skipped for that candle rather than judged on old data.
13. A signal and its paper trade use candle prices. A real order placed by hand later than the next 15m open
    will fill at a different price.
14. Futures signals are decided on futures candles of the futures universe and priced at the mark price
    (since step 2). A contract with no Spot pair of the same symbol (1000-prefixed contracts) gets no signal
    yet, because signals are keyed to a Spot pair record.
15. Liquidation prices are estimates (one maintenance-margin rate, no fees, no margin tiers).
16. The trend strategies and benchmarks have only been tested on synthetic data here; whether trend following
    has an edge on Binance pairs is for the walk-forward runs on the server to show. Random-entry benchmarks
    sometimes take fewer trades than the strategy (entries landing on an open position are skipped), so compare
    average R first.

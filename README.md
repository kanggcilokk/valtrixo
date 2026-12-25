# Valtrixo Trading Intelligence

A personal short-term crypto trading assistant for Binance Spot USDT pairs: clean market data, position sizing,
a trading journal, strategies with an honest backtester, live signals followed as paper trades with Telegram
alerts, and an AI analyst that uses your own OpenAI or Claude key. Every idea, rule-based or AI, has to prove
itself before it is trusted.

**Manual execution only.** Valtrixo reads public market data (Spot and USDT-M futures). It holds no exchange
keys, never places orders and never requests withdrawal permissions. Leverage is only ever a recommendation. A signal score or an AI confidence is never a probability of winning.

## Status

| Phase | Scope | State |
| --- | --- | --- |
| 1 | Market data foundation: Binance REST + WebSocket ingestion, validation, multi-timeframe candles, dynamic universe, always-on scanner, schema, API, dashboard | **Complete** |
| 2 | Position sizing (fees, slippage, spread, exchange rules, exposure and daily-loss limits) and trading journal (P/L, R, win rate, expectancy) | **Complete** |
| 3 | Indicators, two short-term strategies with percent-based exits, backtester with grid / out-of-sample / walk-forward, AI analyst (OpenAI or Claude, your key) with rule checks and a track record | **Complete** ([SIGNAL_ENGINE.md](docs/SIGNAL_ENGINE.md), [BACKTESTING_METHODOLOGY.md](docs/BACKTESTING_METHODOLOGY.md), [AI_ANALYST.md](docs/AI_ANALYST.md)) |
| 3b | Strategy v2: ATR and structure stops, targets in R, results before costs, holdout, four new strategies (1H pullback, mean reversion, candle patterns), candle pattern report | **Complete** |
| 4 | Live signals on closed candles, paper trades with the backtester's rules, Telegram alerts, AI second opinion, Trading signals page | **Complete** ([SIGNAL_ENGINE.md](docs/SIGNAL_ENGINE.md)) |
| 4b | USDT-M futures: long and short signals with a leverage recommendation, margin and liquidation estimate, funding, futures backtests and paper trades | **Complete** ([RISK_MANAGEMENT.md](docs/RISK_MANAGEMENT.md)) |
| 4c | Trend following on 4H and daily charts (long, and short on futures) with an ATR trailing stop; every backtest compared with buying and holding and with random entries | **Complete** ([BACKTESTING_METHODOLOGY.md](docs/BACKTESTING_METHODOLOGY.md)) |
| 4d | Dashboard regrouped into Trading, Riset, Pasar and Pengaturan, with a phone layout; dashboard and server messages in Indonesian | **Complete** ([IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md)) |
| 4e | Strategies grouped into short-term spot, futures and long-term spot, with three long-term daily strategies; updates no longer apply database migrations (review, backup and confirm with `migrate.sh`, rollback per release) | **Complete** ([DEPLOYMENT_GUIDE.md](docs/DEPLOYMENT_GUIDE.md)) |
| Step 1 | Spot portfolio from your own transactions: BUY, SELL, deposits and withdrawals, weighted average cost, realized and unrealized P/L, USDT balance, BNB fees, edits and reversals with an audit trail | **Complete** ([PORTFOLIO.md](docs/PORTFOLIO.md)) |
| Step 2 | Separate USDT-M futures data: own universe, candles (15m to 1d), funding, basis and open interest; futures signals decided on futures data only | **Complete** ([SIGNAL_ENGINE.md](docs/SIGNAL_ENGINE.md)) |
| Step 3a | Forecast baselines for 1H, 4H, 24H, 3D and 7D on Spot and futures, scored automatically; 50 Spot pairs plus every held coin | **Complete**, off until `FORECAST_ENABLED=true` ([FORECASTS.md](docs/FORECASTS.md)) |
| Step 3b | LightGBM forecast models, trained weekly on three years including delisted coins, used only where they beat the baselines on unseen data; forecast range on the coin chart | **Complete**, off until `FORECAST_MODEL_ENABLED=true` ([FORECASTS.md](docs/FORECASTS.md)) |
| Step 4 | Decision engine: scored PAPER signals from strategies whose record in history is not a loss, HOLD/SELL for held coins, HOLD/CLOSE for futures positions in the journal, each message sent once; weekly strategy records and a walk-forward test of the engine | **Complete**, off until `DECISION_ENGINE_ENABLED=true`; not proven profitable ([DECISION_ENGINE.md](docs/DECISION_ENGINE.md)) |
| Step 4b | Test of two trading modes, days and weeks, on up to eight years including delisted coins, with conditions set in advance and a check of "how much and until when" | **Complete**; a test only, no signals ([TRADING_MODES.md](docs/TRADING_MODES.md)) |
| Step 4c | Short-term buys corrected: only the 15 most traded coins of the month; every short-term mode compared with random entries | **Complete**; a test only, no signals |
| Step 4d | Short-term buys on daily candles only, after the 4H breakout turned out to cost more than it earned; the page says whether BTC allows buying now | **Complete**; a test only, no signals |
| Step 4e | PAPER signals of the three modes that passed: entry, stop, how much and until when; results next to the history test on the Sinyal page | **Complete**; PAPER only |
| Step 4f | Short mode turned around: weak coins are shorted while they bounce, in a healthy market; joins PAPER by itself if it passes on the server | **Complete**; test, then PAPER |
| Step 4g | Short-term modes look every hour instead of once a day, with the daily levels and stops; the daily versions stay as spares | **Complete**; test, then PAPER |
| Step 4h | Telegram no longer gets the signals of the old engine v1.0, whose history test lost money; they stay in the log and on the Sinyal page | **Complete** |
| Step 4i | The short-term modes tested a second time, on July 2020 to November 2023: a mode has to earn there too, and a near miss gets a second chance with a higher limit | **Complete**; a test, then PAPER |
| Step 4j | A purchase or a futures trade can name the signal it follows: stop, targets and time limit are then worked out from your own entry, with one message per event | **Complete**; advice only, nothing is sold for you |
| Step 6a | A guard that says on Telegram when something has stopped, a call to a service outside for when the server is down, and an encrypted backup copy with a tested restore | **Complete**; the last two are switched on by hand ([DEPLOYMENT_GUIDE.md](docs/DEPLOYMENT_GUIDE.md)) |
| Step 5a | Ringkasan as home page: what to do now, your money, what you hold, and what is still missing before real money | **Complete** |
| Step 5b | The AI as explainer: a button that puts a decision into plain words; an answer with a number, promise or advice that is not in the engine's data is refused | **Complete**; needs your own AI key |
| Step 5c | Clearer pages: one sheet per subject, larger text, explanations folded away, a price line for every trade, and a phone layout of its own | **Complete** |
| Step 5d | Telegram messages that read well on a phone, and a recap every Monday morning: the market, the PAPER trades, what is still missing before real money, and what the portfolio did | **Complete** |
| Step 5e | A PAPER trial of the buys that the BTC filter holds back, apart from the modes and never counted for real money, to judge the filter on new days | **Complete** |
| Step 5f | Buy orders for the morning: a list at 07:00 WIB with the price to put them at, a message when one is hit, also for who did not place it, and the hourly signals for all other coins | **Complete**; starts once it has passed its test on the server ([TRADING_MODES.md](docs/TRADING_MODES.md)) |
| Step 5g | BTC and ETH futures, long and short, by three daily averages: one card per coin with what to do now, in any market; every mode's result after tax | **Complete**; starts once it has passed its test on the server ([TRADING_MODES.md](docs/TRADING_MODES.md)) |
| Step 5h | A shorter menu: the pages for trading, and one entry for research; what has not shown a profit is folded away, nothing is removed | **Complete** |
| Step 5i | BTC and ETH futures run on PAPER although their test missed one condition, the one on their own profit figures; those are left out, and they are marked as not passed | **Complete**; PAPER only |
| Step 6 | What each coin in the portfolio is held for: short term, long term or to keep. A rule of its own for the long term, a tested price range for 3 to 12 months, and the fundamentals of a coin | **Complete**; the rule gives advice to sell only once it passed its test on the server ([LONG_TERM.md](docs/LONG_TERM.md)) |
| Step 3c | Naik or turun for every horizon on the coin chart, with how often such answers were right on unseen data and whether that is proven; not a trading signal | **Complete**; appears after the next weekly training ([FORECASTS.md](docs/FORECASTS.md)) |
| Step 7a | Opportunity tracking: every setup the strategies find, refused ones with every reason, followed to its end by the rules of the history test; the market regime of each day. A process of its own that PAPER cannot notice | **Built**, off until switched on with `deploy/vps/opportunities.sh on` ([OPPORTUNITIES.md](docs/OPPORTUNITIES.md)) |
| Step 7b | Risk Engine: a live signal is only sent while your own positions still allow it (3% of the capital at risk per direction, the daily loss, the exposure). Held ones are written down with the reason and followed to their end; PAPER is not touched | **Built**, off until switched on with `deploy/vps/risk-engine.sh on` ([RISK_MANAGEMENT.md](docs/RISK_MANAGEMENT.md)) |
| Step 7c | Which strategy earned in which kind of market, by conditions fixed beforehand, and the test of a short mode for a weak BTC. Measured only: no signal reads it | **Built**, off until switched on with `deploy/vps/regime-tests.sh on` ([REGIMES.md](docs/REGIMES.md)) |
| Step 7d | Signal categories: a setup whose strategy earned in the market of now goes to Telegram as OPPORTUNITY, labelled not proven; HIGH CONVICTION needs every condition of the tests and of PAPER; a watchlist twice a day | **Built**, off until switched on with `deploy/vps/categories.sh on` ([CATEGORIES.md](docs/CATEGORIES.md)) |
| Step 7e | The tab Peluang on the page Sinyal: what became of every opportunity, refused or not, and per filter whether it is too strict, by conditions fixed beforehand. It only reads | **Built** ([EVALUATION.md](docs/EVALUATION.md)) |
| Step 7f | Detectors for levels and for a sideways market: ten ideas tested on years they were not chosen on, three recorded, one of them a candidate. Nothing trades or reports them until the weekly test has proven them | **Built** ([DETECTORS.md](docs/DETECTORS.md)) |
| Next | 14 days of paper trading, hardening | Planned, one pull request per step |
| Later | One app with the Porto portfolio dashboard | Not scheduled |

Why this order, and the verification for each phase: [IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md).

The system has not yet run against live Binance, data.binance.vision, OpenAI, Anthropic or Telegram: the build
environment had no network access to them. Run the live test suite (below) from a permitted location first,
and your first real backtest and AI request from the server.

## How it fits together

```
Binance (read-only) ──▶ worker ──▶ PostgreSQL ◀── API ◀── Next.js dashboard ◀── you
                         │                        ▲
                         └─ scan every 5 min      └─ WebSocket (signed ticket) from the browser
```
Only the worker talks to Binance, so scanning continues when nobody has the dashboard open. The worker also runs
queued backtests, turns each closed 15m candle into live signals and paper trades, sends Telegram alerts and
scores AI predictions; the API calls the AI provider when you ask. Defaults: 30 most liquid
USDT pairs; 15m, 1H, 4H and 1D candles (1m is the base stream, kept two days).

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
With no tokens set (local development), the dashboard can read and edit without logging in. Set your capital on
Pengaturan › Modal & risiko before using the calculator.

To stop or start the scanner, set `API_ADMIN_TOKEN` in `services/engine/.env`, restart the API, then:
```bash
curl -X POST -H "Authorization: Bearer $API_ADMIN_TOKEN" localhost:8000/api/scanner/stop
```

## Deploy

For one person the simplest setup is a single small Ubuntu VPS in Singapore. Upload the zip, then:
```bash
bash valtrixo/deploy/vps/install.sh --domain trade.yourdomain.com    # or --domain auto without a domain
```
It installs everything, generates the secrets, sets up HTTPS and daily backups, and prints your login. Run it
again after uploading a new version. Render + Supabase + Vercel is also documented:
[DEPLOYMENT_GUIDE.md](docs/DEPLOYMENT_GUIDE.md).

## Checks

```bash
make check                       # ruff, mypy, eslint, tsc, pytest, node tests, next build
cd services/engine && VALTRIXO_LIVE_TESTS=1 .venv/bin/pytest tests/live -v   # real Binance, permitted network only
```
Integration tests need a disposable PostgreSQL database (`TEST_DATABASE_URL`, default `valtrixo_test` on
localhost); they are skipped if it is unreachable.

## Documentation

- [ARCHITECTURE.md](docs/ARCHITECTURE.md): assessment, risks, system context, module boundaries
- [TECHNICAL_DESIGN.md](docs/TECHNICAL_DESIGN.md): rate limits, streams, candle processing, freshness, security
- [IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md): direction, phases, verification, known limitations
- [RISK_MANAGEMENT.md](docs/RISK_MANAGEMENT.md): position sizing and journal formulas with worked examples, and what the Risk Engine holds back
- [DATABASE_SCHEMA.md](docs/DATABASE_SCHEMA.md): tables, constraints, retention, capacity
- [API_DOCUMENTATION.md](docs/API_DOCUMENTATION.md): endpoints, roles, errors, WebSocket protocol
- [SIGNAL_ENGINE.md](docs/SIGNAL_ENGINE.md): indicators, strategies, exit plans, live signals, paper trading, alerts
- [DECISION_ENGINE.md](docs/DECISION_ENGINE.md): from setup to signal, score, records, advice for holdings, messages, results
- [TRADING_MODES.md](docs/TRADING_MODES.md): the test of short-term and long-term trading, its rules and conditions
- [OPPORTUNITIES.md](docs/OPPORTUNITIES.md): what the filters refuse and how it ended, market regimes, switching it on and off
- [CATEGORIES.md](docs/CATEGORIES.md): HIGH CONVICTION, OPPORTUNITY and WATCHLIST, their rules and messages
- [EVALUATION.md](docs/EVALUATION.md): what became of the opportunities, and when a filter counts as too strict
- [DETECTORS.md](docs/DETECTORS.md): setups at levels and in ranges, how they were tested, and why most were not installed
- [REGIMES.md](docs/REGIMES.md): strategies per kind of market, the short mode for a weak BTC, conditions and results
- [BACKTESTING_METHODOLOGY.md](docs/BACKTESTING_METHODOLOGY.md): data, fill rules, choosing percentages, metrics
- [AI_ANALYST.md](docs/AI_ANALYST.md): connecting OpenAI or Claude, what is sent, checks, scoring, security
- [DEPLOYMENT_GUIDE.md](docs/DEPLOYMENT_GUIDE.md): single VPS (recommended) or Render + Supabase + Vercel

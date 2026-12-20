# Deployment guide

Target: **Supabase** (PostgreSQL) · **Render** (API web service + scanner background worker) · **Vercel** (dashboard).

## 0. Before you start

- **Region matters.** Binance answers HTTP 451 to restricted locations, including the US. Deploy the API and
  worker in **Frankfurt or Singapore** (`render.yaml` pins Frankfurt). Pick the Supabase region close to it
  (for example `eu-central-1`).
- The worker must be always on: Render's free instances spin down after 15 minutes idle and background workers
  have no free instance type. Plan for a paid Starter worker.
- Generate three secrets of at least 32 characters (for example `openssl rand -hex 32`):
  `API_READ_TOKEN`, `API_ADMIN_TOKEN`, `API_WS_TICKET_SECRET`.

## 1. Supabase

1. Create a project in a European region.
2. **Connect → Session pooler**: copy the URI (port 5432, IPv4, supports prepared statements). Change the
   scheme to `postgresql+asyncpg://`.
   ```
   DATABASE_URL=postgresql+asyncpg://postgres.<ref>:<password>@aws-<n>-eu-central-1.pooler.supabase.com:5432/postgres
   DATABASE_POOLER_MODE=session
   ```
   The direct connection (`db.<ref>.supabase.co`) is IPv6-only unless you buy the IPv4 add-on. If you use the
   **transaction pooler** (port 6543) for the API, also set `DATABASE_POOLER_MODE=transaction` (prepared
   statements and the app-side pool are turned off). Keep the worker on the session pooler.
3. Size: check DATABASE_SCHEMA.md → Capacity planning. 100 pairs with default retention settle around 1.1 GB.

## 2. Render

1. Push the repository to GitHub, then **New → Blueprint** and select the repo. `render.yaml` creates
   `valtrixo-api` (web) and `valtrixo-worker` (worker), both in Frankfurt.
2. Fill in the `sync: false` variables on both services: `DATABASE_URL`, the three secrets and, on the API,
   `API_CORS_ORIGINS=https://<your-dashboard>.vercel.app`.
3. The API runs `alembic upgrade head` as its pre-deploy command, so migrations apply before each release.
   (Pre-deploy commands need a paid instance; on a free API instance, run `alembic upgrade head` once from
   your machine with the production `DATABASE_URL`.)
4. Check:
   ```bash
   curl https://valtrixo-api.onrender.com/api/health
   curl -H "Authorization: Bearer $API_READ_TOKEN" https://valtrixo-api.onrender.com/api/scanner/status
   ```
   The worker reports `starting` while it backfills (about 800 kline requests for 100 symbols × 8
   timeframes, typically a minute or two), then `running`. The first scan follows within a minute.
5. If status shows `BinanceRestrictedLocationError`, the service is not running in a permitted region:
   recreate it in Frankfurt or Singapore (Render regions cannot be changed after creation).

Python version: Render reads `services/engine/.python-version` (3.13). Set `PYTHON_VERSION` on the services if
you need to pin a specific patch release.

## 3. Vercel

1. **New Project** → import the repo → **Root Directory** `apps/web` (framework: Next.js, package manager: pnpm).
2. Environment variables:
   | Name | Value |
   | --- | --- |
   | `VALTRIXO_API_URL` | `https://valtrixo-api.onrender.com` |
   | `VALTRIXO_API_READ_TOKEN` | same as the API's `API_READ_TOKEN` |
   | `NEXT_PUBLIC_VALTRIXO_WS_URL` | `wss://valtrixo-api.onrender.com` (inlined at build time: redeploy after changing it) |
   | `DASHBOARD_BASIC_AUTH` | optional `user:password` |
3. Protect the deployment (Vercel Deployment Protection, or `DASHBOARD_BASIC_AUTH`). The dashboard has no user
   accounts yet.
4. Open the dashboard: the status bar should show the scanner state and, after the first scan, how many assets
   are current.

## 4. Operating

| Task | How |
| --- | --- |
| Stop / start scanning | `curl -X POST -H "Authorization: Bearer $API_ADMIN_TOKEN" https://<api>/api/scanner/stop` (or `/start`). Applied within 5 s. |
| Watch data quality | Dashboard → Settings (gaps, recovered minutes, rejected candles, reconciliation mismatches) and Render logs (`data.reconcile_mismatch`, `engine.exchange_gap`). |
| Rotate a secret | Update it on both Render services (and Vercel for the read token), then redeploy. Tickets expire within 60 s. |
| Roll back a migration | `alembic downgrade -1` from a machine with the production `DATABASE_URL`, then redeploy the previous release. |
| Live data check | From a permitted location: `VALTRIXO_LIVE_TESTS=1 pytest tests/live -v` in `services/engine`. |

## 5. Local development

```bash
# 1. Database (native PostgreSQL 16, or: docker compose up -d postgres)
# native: psql -U postgres -c "CREATE ROLE valtrixo LOGIN PASSWORD 'valtrixo' CREATEDB"
createdb -U valtrixo valtrixo; createdb -U valtrixo valtrixo_test

# 2. Backend
cd services/engine
python3.13 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
cp ../../.env.example .env            # adjust if needed; development defaults work locally
alembic upgrade head
python -m valtrixo.worker             # terminal 1: scanner (needs network access to Binance)
uvicorn valtrixo.api.main:app_factory --factory --reload --port 8000   # terminal 2

# 3. Dashboard
cd apps/web
pnpm install
cp ../../.env.example .env.local      # keep the dashboard section
pnpm dev                              # http://localhost:3000

# Checks (from the repository root)
make check
```

# Deployment guide

Two supported setups:

- **A. One VPS (recommended for personal use):** PostgreSQL, worker, API and dashboard on one small Linux
  server behind Caddy. One bill, one place to look, and the API never needs to be public.
- **B. Render + Supabase + Vercel:** managed services, more moving parts.

The templates in this repository (`deploy/vps/*`, `render.yaml`) have not been run in the build sandbox; treat
them as starting points and check each step's output.

## Before you start (both setups)

- **Region matters.** Binance answers HTTP 451 to restricted locations, including the US. Run the worker in a
  permitted region such as **Singapore** or **Frankfurt**. If the scanner status ever shows
  `BinanceRestrictedLocationError`, the server is in the wrong place.
- The worker must run continuously; it restarts itself after crashes and resumes from the database.
- Generate secrets of at least 32 characters, for example `openssl rand -hex 32`:
  `API_READ_TOKEN`, `API_WRITE_TOKEN`, `API_ADMIN_TOKEN`, `API_WS_TICKET_SECRET`, plus a dashboard password for
  `DASHBOARD_BASIC_AUTH`. For the AI analyst, also `AI_KEY_ENCRYPTION_SECRET` (`openssl rand -base64 48`); keep a
  copy somewhere safe, because changing it makes saved AI keys unreadable.
- The worker downloads backtest history from data.binance.vision into `VALTRIXO_DATA_DIR` (default `data` under
  `services/engine`). One year of 15m candles is about 1.5 MB per pair.
- The API (not the worker) calls OpenAI and Anthropic when you ask the AI analyst, so the server needs outbound
  HTTPS to `api.openai.com` and `api.anthropic.com`.

---

## A. One VPS

You need: Ubuntu 22.04 or 24.04, at least 1 GB RAM (2 GB is more comfortable), 20 GB disk, in Singapore or
another Binance-permitted region, and root (or sudo) access over SSH. For HTTPS you also need a domain or
subdomain whose DNS **A record** points to the server's IP. No domain? Use `--domain auto`, which gives you
`<server-ip>.sslip.io` with a real certificate.

### Install

1. **DNS** (skip with `--domain auto`): at your DNS provider, add an A record such as `trade` → the VPS IP.
   On Cloudflare, set it to "DNS only" (grey cloud).
2. **Upload** the project zip from your computer (macOS/Linux terminal, or PowerShell on Windows):
   ```bash
   scp valtrixo-phase3.zip root@<server-ip>:/root/
   ```
3. **Run the installer** on the server:
   ```bash
   ssh root@<server-ip>
   apt-get update && apt-get install -y unzip
   unzip -o valtrixo-phase3.zip
   bash valtrixo/deploy/vps/install.sh --domain trade.yourdomain.com     # or: --domain auto
   ```
   It takes 5–10 minutes and ends with the dashboard address, the login name and a generated password (also
   saved in `/root/valtrixo-credentials.txt`, readable by root only).
4. **Open the dashboard**, log in, set your capital on Risk management, and add your AI key on AI analyst. The
   worker starts collecting data straight away; the Overview fills in within a few minutes.

### Install from GitHub instead of a zip

With the code in a GitHub repository, the server pulls updates itself. For a **private** repository, give the
server a read-only deploy key first:
```bash
ssh root@<server-ip>
apt-get update && apt-get install -y git
ssh-keygen -t ed25519 -N "" -f /root/.ssh/valtrixo_deploy -C "valtrixo-vps"
cat /root/.ssh/valtrixo_deploy.pub
```
Copy the printed line into GitHub: repository → Settings → Deploy keys → Add deploy key (leave "Allow write
access" off). Then:
```bash
printf 'Host github.com\n  IdentityFile /root/.ssh/valtrixo_deploy\n  IdentitiesOnly yes\n' >> /root/.ssh/config
git clone git@github.com:<owner>/<repo>.git /root/valtrixo
bash /root/valtrixo/deploy/vps/install.sh --domain trade.yourdomain.com     # or: --domain auto
```
For a public repository, skip the key and clone with `git clone https://github.com/<owner>/<repo>.git
/root/valtrixo`. Keep the clone in `/root/valtrixo`; the installer copies the code to `/opt/valtrixo`.

### What the installer does

`deploy/vps/install.sh` is plain bash; read it to see every step. In order:

- installs PostgreSQL, Python 3.12 (deadsnakes PPA on 22.04), Node.js 22 (NodeSource), Caddy, git, rsync;
  adds 2 GB swap when the server has less than 2.5 GB RAM (the dashboard build needs it);
- creates a system user `valtrixo` (home `/var/lib/valtrixo`), copies the code to `/opt/valtrixo`;
- creates the `valtrixo` database with a random password;
- writes `services/engine/.env` and `apps/web/.env.local` with fresh random secrets (API tokens, WebSocket
  ticket secret, `AI_KEY_ENCRYPTION_SECRET`, dashboard password), mode 600; history is cached in
  `/var/lib/valtrixo/data`;
- installs the Python packages, runs the database migrations, installs and builds the dashboard;
- installs and starts `valtrixo-api`, `valtrixo-worker` and `valtrixo-web` (systemd) and the weekly
  `valtrixo-train.timer`, a check every five minutes (`valtrixo-guard.timer`), writes the Caddy config
  for your domain (HTTPS certificate obtained and renewed automatically), and a daily backup job;
- checks that the API and dashboard answer, that Binance and data.binance.vision are reachable from the
  server, and that your domain points at it.

Only ports 80 and 443 (Caddy) and SSH are exposed: PostgreSQL, the API and the dashboard listen on 127.0.0.1.
If you want a firewall as well and SSH uses port 22:
`ufw allow OpenSSH && ufw allow 80,443/tcp && ufw enable`.

### Updating

With a GitHub clone, one command pulls and re-runs the installer:
```bash
bash /root/valtrixo/deploy/vps/update.sh
```
Without a clone, upload the new zip, unzip it and run `bash valtrixo/deploy/vps/install.sh` (the domain is
remembered). Either way, secrets, the database, AI keys, the Telegram token and downloaded history are kept;
code is replaced, the dashboard is rebuilt and the services restart.

**An update never applies database migrations.** If the new version brings migrations the database has not run,
the installer stops before changing anything (exit code 2), lists them and leaves the running version and its
database as they were. Review them, then:
```bash
bash /root/valtrixo/deploy/vps/migrate.sh --status   # database revision, waiting migrations, recent releases
bash /root/valtrixo/deploy/vps/migrate.sh            # shows the migrations and their SQL, backs up, asks, installs
```
`migrate.sh` saves the SQL and a backup in `/var/backups/valtrixo/migrations/` (market candles are left out;
they are downloaded again), asks you to type `migrate`, then installs this version with its migrations. Every
finished install is recorded in `/var/lib/valtrixo/releases.log`.

To go back to an earlier release:
```bash
bash /root/valtrixo/deploy/vps/migrate.sh --rollback <commit>
```
It lists the migrations it will undo (tables and columns they added are dropped with their data), takes a
backup, asks you to type `rollback`, runs the downgrade with the installed version, then installs that commit.
The clone keeps the newer code, so the next `update.sh` stops at its migrations again until you apply them.
Restore a backup with `bash /root/valtrixo/deploy/vps/backup-copy.sh restore <file>.dump` (see Backups).

The first update to a version with this rule runs the old `update.sh`; it pulls the code and starts the new
installer, so the rule already applies to that update.

### Backups

`/etc/cron.daily/valtrixo-backup` writes `/var/backups/valtrixo/valtrixo-YYYY-MM-DD.dump` every day and keeps
14 days. It skips market candles (re-downloaded from Binance) and keeps everything you entered or produced:
journal, risk settings, AI keys (encrypted) and predictions, backtests. These files are on the same server, so they
do not help when the server itself is lost.

**A copy outside the server.** After

```bash
bash /root/valtrixo/deploy/vps/backup-copy.sh setup
```

an encrypted copy goes to your own Telegram chat every day, without a sound. `setup` shows a key once and asks for its
last four characters; keep the key somewhere else (a password manager, paper). Without it nobody can open a copy,
you included. The copy is locked with gpg (AES-256) before it leaves the server. It leaves out candles and past
forecasts (about 2 GB a year) so that it stays small; above 45 MB it is sent in parts. Yesterday's copy is deleted from the
chat when today's has arrived, that of every Sunday stays. `off` stops it, `send` sends one now, `key` shows the key.

**Restoring**, from a copy or from a file in `/var/backups/valtrixo`:

```bash
bash /root/valtrixo/deploy/vps/backup-copy.sh restore valtrixo-2026-12-23.dump.gpg   # all parts, when it has parts
```

It loads the backup into a new database, checks it against the installed version, shows what is in it and asks you to
type `restore`. The present database is renamed, not deleted, so it can be put back. On a new server: install Valtrixo
first, upload the file, run the command and enter the key; then enter the Telegram token and AI keys again, because the
secret that locks them is in the old server's `.env` and not in the copy.

### The guard

`valtrixo-guard.timer` checks every five minutes that the database answers, the worker reports, the signals are worked
out, the PAPER modes do not fail, the API and the dashboard answer, the disk has room, the daily backup was made and the
weekly run did not fail. What is wrong for two checks in a row goes to Telegram, once, with the command that shows more;
again after a day if it lasts, and when it is over. Restarts and updates say nothing. It is a program of its own
(`valtrixo/ops/guard.py`), because a worker that has stopped cannot report itself, and it remembers the encrypted
Telegram settings for when the database is what is down. The state is on Pengaturan › Sistem and with:

```bash
bash /root/valtrixo/deploy/vps/guard.sh
```

**When the server itself is down** nothing on it can warn you. A free service outside can, for example healthchecks.io:
make a check with a period of 5 minutes and a grace time of 15 minutes, connect Telegram or e-mail there, copy its ping
address and run

```bash
bash /root/valtrixo/deploy/vps/guard.sh outside https://hc-ping.com/your-address
```

The guard then calls it after every check. When the calls stop, the service warns. They also stop while there is a
problem that Telegram did not take. The address says nothing about your trades; only the time of each call is visible there.

### The opportunity tracker

A process of its own (`valtrixo-opportunities`) that writes down every setup the strategies find and how it ended
([OPPORTUNITIES.md](OPPORTUNITIES.md)). The installer copies its service but never starts it:

```bash
bash /root/valtrixo/deploy/vps/opportunities.sh on | off | status | verify
```

Updates restart it only when it was running, and `migrate.sh --rollback` switches it off before it undoes a migration.

### The regime tests

Which strategy earned in which kind of market, once a week after the evaluation ([REGIMES.md](REGIMES.md)). Off after an
update; needs migration `0020`, so install it with `migrate.sh`:

```bash
bash /root/valtrixo/deploy/vps/regime-tests.sh on | run | status | off
```

`run` starts it at once, in the background. Only the API is restarted, by `on` and `off`.

### Signal categories

HIGH CONVICTION, OPPORTUNITY and WATCHLIST on Telegram ([CATEGORIES.md](CATEGORIES.md)). Off after an update; needs migration
`0021`, so install it with `migrate.sh`:

```bash
bash /root/valtrixo/deploy/vps/categories.sh preview 14 | on | status | off
```

`preview` shows what would have come and sends nothing. `on` asks for a running opportunity tracker with 14 days of records and a
regime test of the last 15 days. Only the tracker and the API are restarted, never the worker.

### The Risk Engine

Holds back live signals that no longer fit your limits ([RISK_MANAGEMENT.md](RISK_MANAGEMENT.md)). Off after an update,
no migration:

```bash
bash /root/valtrixo/deploy/vps/risk-engine.sh on | off | status
```

`on` and `off` restart the worker and the API, a few seconds each. PAPER trades are not touched.

### If something is wrong

| Symptom | Check |
| --- | --- |
| Browser cannot reach the site or shows a certificate error | `journalctl -u caddy -n 50`; the domain's A record must point to this server and ports 80/443 must be open in the provider's firewall |
| Dashboard shows "Could not reach the Valtrixo API" | `systemctl status valtrixo-api`, `journalctl -u valtrixo-api -n 50` |
| Scanner status shows an error | `journalctl -u valtrixo-worker -n 50`; `BinanceRestrictedLocationError` means the server's region is blocked by Binance |
| The installer stops at the dashboard build | `/var/lib/valtrixo/last-build.log`; usually memory (the script adds swap on small servers) |
| `update.sh` stops with "Database migrations waiting for your review" | Expected: nothing was changed. Read the listed migrations, then run `migrate.sh` (see Updating) |
| You lost the dashboard password | `cat /root/valtrixo-credentials.txt`, or change `DASHBOARD_BASIC_AUTH` in `/opt/valtrixo/apps/web/.env.local` and `systemctl restart valtrixo-web` |

The installer was run end to end in an Ubuntu 24.04 sandbox except for the package-repository and systemd steps
(that sandbox cannot reach NodeSource, Caddy's repository or Binance and has no systemd); the services were
started by hand there with the generated settings and answered correctly.

---

## B. Render + Supabase + Vercel

### Supabase
1. Create a project in a European or Singapore region.
2. **Connect → Session pooler**: copy the URI (port 5432, IPv4, supports prepared statements) and change the
   scheme to `postgresql+asyncpg://`. Set `DATABASE_POOLER_MODE=session`. The direct connection is IPv6-only
   unless you buy the IPv4 add-on. If you use the transaction pooler (port 6543) for the API, set
   `DATABASE_POOLER_MODE=transaction` for it; keep the worker on the session pooler.

### Render
1. **New → Blueprint** with this repository. `render.yaml` creates `valtrixo-api` (web) and `valtrixo-worker`
   (background worker) in Frankfurt; change `region` to `singapore` if you prefer. Regions cannot be changed
   after creation. Background workers have no free instance type.
2. Fill in the `sync: false` variables: `DATABASE_URL`, `API_READ_TOKEN`, `API_WRITE_TOKEN` (API),
   `API_ADMIN_TOKEN`, `API_WS_TICKET_SECRET`, and on the API `API_CORS_ORIGINS=https://<dashboard>.vercel.app`.
3. The API runs `alembic upgrade head` before each deploy (on Render migrations are automatic; the review-first
   rule with `migrate.sh` is for the VPS). Check `https://<api>.onrender.com/api/health`.

### Vercel
1. Import the repository with **Root Directory** `apps/web`.
2. Environment variables: `VALTRIXO_API_URL=https://<api>.onrender.com`, `VALTRIXO_API_READ_TOKEN`,
   `VALTRIXO_API_WRITE_TOKEN`, `NEXT_PUBLIC_VALTRIXO_WS_URL=wss://<api>.onrender.com` (redeploy after changing
   it), and `DASHBOARD_BASIC_AUTH`. Without `DASHBOARD_BASIC_AUTH` the dashboard refuses journal and risk edits.

---

## Operating

| Task | How |
| --- | --- |
| Stop / start scanning | `curl -X POST -H "Authorization: Bearer $API_ADMIN_TOKEN" <api>/api/scanner/stop` (or `/start`); applied within 5 s. On the VPS, `<api>` is `http://127.0.0.1:8000`. |
| Watch data quality | Dashboard → Settings (gaps, recovered minutes, rejected candles, reconciliation mismatches) and the worker logs (`data.reconcile_mismatch`, `engine.exchange_gap`). |
| Rotate a secret | Update it in the backend `.env` (and the dashboard's for the read/write tokens), restart, rebuild the dashboard if a `NEXT_PUBLIC_` value changed. |
| Roll back a release | `bash /root/valtrixo/deploy/vps/migrate.sh --rollback <commit>`; recent releases and their commits are in `migrate.sh --status` (see Updating). |
| Run a backtest from the shell | `cd services/engine && .venv/bin/python -m valtrixo.backtest run --strategy pullback --mode walk_forward --symbols ETHUSDT,SOLUSDT --start 2024-06-01 --end 2025-11-30` (the dashboard does the same through the worker) |
| AI analyst | Dashboard → AI analyst: save a key, check it, ask. Failed requests show the provider's reason (invalid key, quota, timeout). Usage is billed to your provider account; the daily limit caps it. |
| Live signals | Dashboard → Riset › Strategi → *Dipantau live*: tick a strategy (it starts with the next closed 15m candle). The top of Sinyal shows the last processed candle and any error; the worker log has `signals.processed` and `signals.process_failed`. |
| Futures data and signals | Need the server to reach `fapi.binance.com` (the installer checks it). The worker keeps its own futures universe, candles and metrics while the scanner runs; Riset › Scanner › Futures shows them, any error and the backfill progress (about a minute for the universe, a few minutes for the history). Choose *Futures* for a strategy under Riset › Strategi; the leverage cap and futures fees are under Pengaturan › Modal & risiko. `FUTURES_ENABLED=false` in the backend `.env` (then `systemctl restart valtrixo-worker`) switches futures data off; futures signals then wait. |
| Forecasts | Off by default. Set `FORECAST_ENABLED=true` in `/opt/valtrixo/services/engine/.env`, then `systemctl restart valtrixo-worker valtrixo-api`. The first round appears a few minutes after the next full hour under Riset › Forecast; results under Riset › Performa. About 2 GB a year, 4.5 GB with the trained models. |
| Trained forecast models | Off by default. Needs forecasts on. Set `FORECAST_MODEL_ENABLED=true` in the same file, `systemctl restart valtrixo-worker valtrixo-api`, then start the first training with `systemctl start --no-block valtrixo-train`. Follow it on Riset › Performa or with `journalctl -u valtrixo-train -f`. After that it runs every Sunday 19:00 UTC. The server needs `data.binance.vision` and `s3-ap-northeast-1.amazonaws.com` for delisted coins (docs/FORECASTS.md). |
| Decision engine | Off by default. Set `DECISION_ENGINE_ENABLED=true` in the same file, `systemctl restart valtrixo-worker valtrixo-api`, then measure the strategies once with `systemctl start --no-block valtrixo-evaluate` (follow it on Riset › Performa › Sinyal or with `journalctl -u valtrixo-evaluate -f`). Without these records it gives no new signals. Afterwards it runs every week when the training ends. Everything it sends is labelled PAPER (docs/DECISION_ENGINE.md). The same command also tests the two trading modes (Riset › Performa › Uji dua mode, docs/TRADING_MODES.md). |
| Fundamentals of coins | The server must be able to reach `community-api.coinmetrics.io` (outbound HTTPS, no key). The worker asks once a day while the scanner runs. `ONCHAIN_ENABLED=false` in the backend `.env` and a restart of the worker switches it off. |
| Telegram alerts | Dashboard → Pengaturan › Telegram: paste the token from @BotFather, send your bot a message, press *Cari chat saya*, then *Kirim pesan tes*. The server must be able to reach `api.telegram.org` (outbound HTTPS). |
| Live data check | From the server: `cd services/engine && VALTRIXO_LIVE_TESTS=1 .venv/bin/pytest tests/live -v` (needs `pip install -e ".[dev]"`). |

## Local development

```bash
# Database: native PostgreSQL 16, or `docker compose up -d postgres`
# native: psql -U postgres -c "CREATE ROLE valtrixo LOGIN PASSWORD 'valtrixo' CREATEDB"
createdb -U valtrixo valtrixo; createdb -U valtrixo valtrixo_test

cd services/engine
python3.13 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
cp ../../.env.example .env            # development defaults work locally (no tokens = open API)
alembic upgrade head
python -m valtrixo.worker             # terminal 1 (needs network access to Binance)
uvicorn valtrixo.api.main:app_factory --factory --reload --port 8000   # terminal 2

cd apps/web
pnpm install
cp ../../.env.example .env.local      # keep the dashboard section
pnpm dev                              # http://localhost:3000

make check                            # from the repository root
```

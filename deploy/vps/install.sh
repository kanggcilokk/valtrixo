#!/usr/bin/env bash
# Valtrixo installer and updater for one Ubuntu VPS (22.04 or 24.04).
#
# First install (as root, from the unzipped project folder):
#   sudo bash deploy/vps/install.sh --domain trade.example.com   # your own domain or subdomain
#   sudo bash deploy/vps/install.sh --domain auto                # no domain: uses <server-ip>.sslip.io
#
# Update: upload the new version, unzip it, and run the same command again (or deploy/vps/update.sh from a git
# clone). Secrets, the database and downloaded history are kept; code is replaced, the dashboard is rebuilt,
# services restart. If the new version brings database migrations the database has not run, the script stops
# before changing anything; review them and apply them with deploy/vps/migrate.sh (backup, then confirmation).
#
# Installs: PostgreSQL, Python 3.12, Node.js 22, Caddy (automatic HTTPS), three systemd services
# (valtrixo-api, valtrixo-worker, valtrixo-web), a weekly timer (valtrixo-train, then valtrixo-evaluate), a check
# every five minutes (valtrixo-guard) and a daily database backup.
# Nothing else is exposed: the API and dashboard listen on 127.0.0.1 and Caddy serves them on ports 80/443.
set -euo pipefail

APP_DIR=/opt/valtrixo
APP_USER=valtrixo
APP_HOME=/var/lib/valtrixo
DATA_DIR=$APP_HOME/data
CRED_FILE=/root/valtrixo-credentials.txt
SRC_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
ENGINE=$APP_DIR/services/engine
WEB=$APP_DIR/apps/web
ENV_FILE=$ENGINE/.env
WEB_ENV=$WEB/.env.local

DOMAIN=""
DASH_USER=valtrixo
SKIP_PACKAGES=0
SKIP_SERVICES=0
APPLY_MIGRATIONS=0

log() { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }
ok() { printf '    \033[32mok\033[0m %s\n' "$*"; }
warn() { printf '    \033[1;33m!!\033[0m %s\n' "$*"; }
die() { printf '\n\033[1;31mxx %s\033[0m\n' "$*" >&2; exit 1; }

usage() {
	sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'
	cat <<'EOF'
Options:
  --domain NAME      domain for HTTPS, or "auto" for <server-ip>.sslip.io (remembered after the first run)
  --user NAME        dashboard login name (default: valtrixo)
  --skip-packages    do not install or upgrade system packages
  --skip-services    do not install systemd units, Caddy config or the backup job
  --apply-migrations run waiting database migrations (migrate.sh passes this after a backup and your confirmation)
EOF
}

while [ $# -gt 0 ]; do
	case "$1" in
	--domain) DOMAIN=${2:-}; shift 2 ;;
	--user) DASH_USER=${2:-}; shift 2 ;;
	--skip-packages) SKIP_PACKAGES=1; shift ;;
	--skip-services) SKIP_SERVICES=1; shift ;;
	--apply-migrations) APPLY_MIGRATIONS=1; shift ;;
	-h | --help) usage; exit 0 ;;
	*) die "unknown option: $1 (see --help)" ;;
	esac
done

[ "$(id -u)" -eq 0 ] || die "run as root: sudo bash $0 --domain ..."
[ -f "$SRC_DIR/services/engine/pyproject.toml" ] || die "run this script from the unzipped Valtrixo folder"
[[ "$DASH_USER" =~ ^[A-Za-z0-9._-]{3,32}$ ]] || die "--user: 3-32 letters, digits, dot, dash or underscore"

# Run a command as the app user with a clean environment (proxy and CA settings are passed through).
as_app() {
	local keep=() v
	for v in HTTP_PROXY HTTPS_PROXY NO_PROXY http_proxy https_proxy no_proxy SSL_CERT_FILE REQUESTS_CA_BUNDLE \
		PIP_CERT NODE_EXTRA_CA_CERTS; do
		[ -n "${!v:-}" ] && keep+=("$v=${!v}")
	done
	runuser -u "$APP_USER" -- env -i HOME="$APP_HOME" USER="$APP_USER" LANG=C.UTF-8 \
		PATH="$NODE_DIR:/usr/local/bin:/usr/bin:/bin" COREPACK_ENABLE_DOWNLOAD_PROMPT=0 \
		NEXT_TELEMETRY_DISABLED=1 PIP_DISABLE_PIP_VERSION_CHECK=1 "${keep[@]}" "$@"
}
as_postgres() { (cd /tmp && runuser -u postgres -- "$@"); }
get_kv() { [ -f "$1" ] && sed -n "s/^$2=//p" "$1" | tail -n1 || true; }
set_kv() { # file key value (values here never contain "|")
	if grep -q "^$2=" "$1"; then sed -i "s|^$2=.*|$2=$3|" "$1"; else printf '%s=%s\n' "$2" "$3" >>"$1"; fi
}
secret() { openssl rand -hex 32; }
public_ip() { curl -fsS4 --max-time 10 https://api.ipify.org 2>/dev/null || curl -fsS4 --max-time 10 https://ifconfig.me 2>/dev/null || true; }

# ---------------------------------------------------------------------------------------------- domain
if [ -z "$DOMAIN" ]; then
	DOMAIN=$(get_kv "$ENV_FILE" API_CORS_ORIGINS | sed 's|^https://||')
	[ -n "$DOMAIN" ] || die "pass --domain your.domain (or --domain auto if you have no domain)"
fi
if [ "$DOMAIN" = auto ]; then
	IP=$(public_ip)
	[ -n "$IP" ] || die "could not detect this server's public IP; pass --domain explicitly"
	DOMAIN="${IP//./-}.sslip.io"
fi
[[ "$DOMAIN" =~ ^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,}$ ]] || die "invalid domain: $DOMAIN"
log "Installing Valtrixo for https://$DOMAIN"

# ---------------------------------------------------------------------------------- migration check
# An existing installation never gets database migrations by surprise. When this version brings migrations the
# database has not run, stop here, before packages, code, settings or services change. migrate.sh shows them,
# takes a backup, asks for confirmation and runs this script again with --apply-migrations.
# A first install (no virtualenv or no migration history yet) creates its empty database as before.
db_revision() { # prints the database's migration revision, "-" for a database without history, "" for none
	as_postgres psql -d "$APP_USER" -tAc "SELECT CASE WHEN to_regclass('public.alembic_version') IS NULL THEN '-'
		ELSE (SELECT coalesce(max(version_num), '-') FROM alembic_version) END" 2>/dev/null || true
}
if [ $APPLY_MIGRATIONS -eq 0 ] && [ -x "$ENGINE/.venv/bin/python" ]; then
	systemctl start postgresql >/dev/null 2>&1 || true
	for _ in $(seq 1 30); do pg_isready -q && break; sleep 1; done
	pg_isready -q || die "PostgreSQL is not running, so waiting migrations cannot be checked: systemctl status postgresql"
	DB_REV=$(db_revision)
	if [ -n "$DB_REV" ] && [ "$DB_REV" != - ]; then
		PENDING=$("$ENGINE/.venv/bin/python" -I "$SRC_DIR/deploy/vps/migrations.py" pending \
			"$SRC_DIR/services/engine/valtrixo/db/migrations" "$DB_REV") ||
			die "could not compare this version's migrations with the database (revision $DB_REV); nothing was changed"
		if [ -n "$PENDING" ]; then
			log "Database migrations waiting for your review"
			printf '%s\n' "$PENDING" | sed 's/^/    /'
			warn "nothing was changed: the running version and its database are as they were"
			printf '    Review them, then apply them (backup first, asks for confirmation):\n'
			printf '      bash %s/deploy/vps/migrate.sh\n' "$SRC_DIR"
			exit 2
		fi
		ok "no waiting database migrations (database at $DB_REV)"
	fi
fi

# -------------------------------------------------------------------------------------------- packages
install_packages() {
	. /etc/os-release
	[ "${ID:-}" = ubuntu ] || die "this installer supports Ubuntu 22.04 or 24.04 (found ${PRETTY_NAME:-unknown})"
	export DEBIAN_FRONTEND=noninteractive
	log "System packages"
	apt-get update -q
	# libgomp1: OpenMP, which LightGBM (forecast models) needs
	apt-get install -y -q ca-certificates curl gnupg git rsync openssl postgresql libgomp1 \
		debian-keyring debian-archive-keyring apt-transport-https >/dev/null
	ok "postgresql $(psql --version | awk '{print $3}')"

	if ! command -v python3.12 >/dev/null; then
		if [ "${VERSION_ID:-}" = "22.04" ]; then
			apt-get install -y -q software-properties-common >/dev/null
			add-apt-repository -y ppa:deadsnakes/ppa >/dev/null
			apt-get update -q
		fi
		apt-get install -y -q python3.12 >/dev/null
	fi
	apt-get install -y -q python3.12-venv >/dev/null
	ok "$(python3.12 --version)"

	local node_ok=0
	if command -v node >/dev/null; then
		node -e 'const [a,b]=process.versions.node.split(".").map(Number); process.exit(a>22||(a===22&&b>=18)?0:1)' && node_ok=1
	fi
	if [ $node_ok -eq 0 ]; then
		curl -fsSL https://deb.nodesource.com/setup_22.x | bash - >/dev/null
		apt-get install -y -q nodejs >/dev/null
	fi
	corepack enable
	ok "node $(node -v), pnpm through corepack"

	if ! command -v caddy >/dev/null; then
		curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key |
			gpg --batch --yes --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
		curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt >/etc/apt/sources.list.d/caddy-stable.list
		chmod o+r /usr/share/keyrings/caddy-stable-archive-keyring.gpg /etc/apt/sources.list.d/caddy-stable.list
		apt-get update -q
		apt-get install -y -q caddy >/dev/null
	fi
	ok "$(caddy version | awk '{print "caddy " $1}')"

	# Building the dashboard needs about 1.5 GB of memory; add swap on small servers.
	local mem_kb
	mem_kb=$(awk '/MemTotal/ {print $2}' /proc/meminfo)
	if [ "$mem_kb" -lt 2500000 ] && [ -z "$(swapon --show --noheadings)" ]; then
		fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile
		grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >>/etc/fstab
		ok "added 2 GB swap (server has $((mem_kb / 1024)) MB RAM)"
	fi
	systemctl enable postgresql >/dev/null 2>&1 || true
}
[ $SKIP_PACKAGES -eq 1 ] || install_packages
PY=$(command -v python3.12 || command -v python3)
NODE=$(command -v node) || die "Node.js 22.18+ is required"
NODE_DIR=$(dirname "$NODE")
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)' || die "Python 3.12+ is required"

# ------------------------------------------------------------------------------------- user and code
log "App user and code"
id -u "$APP_USER" >/dev/null 2>&1 || useradd --system --home-dir "$APP_HOME" --create-home --shell /usr/sbin/nologin "$APP_USER"
mkdir -p "$APP_DIR" "$APP_HOME" "$DATA_DIR"
if [ "$SRC_DIR" != "$APP_DIR" ]; then
	rsync -a --delete \
		--exclude '.git' --exclude 'services/engine/.env' --exclude 'services/engine/.venv/' \
		--exclude 'services/engine/data/' --exclude 'apps/web/.env.local' --exclude 'apps/web/node_modules/' \
		--exclude 'apps/web/.next/' --exclude '__pycache__/' \
		"$SRC_DIR/" "$APP_DIR/"
	ok "code copied to $APP_DIR"
fi
touch "$DATA_DIR/guard.pause" # the guard waits while services are replaced, for 45 minutes at most
chown -R "$APP_USER:$APP_USER" "$APP_DIR" "$APP_HOME"

# -------------------------------------------------------------------------------------------- database
log "Database"
systemctl start postgresql >/dev/null 2>&1 || true
for _ in $(seq 1 30); do pg_isready -q && break; sleep 1; done
pg_isready -q || die "PostgreSQL is not running: systemctl status postgresql"
DB_PASS=$(get_kv "$ENV_FILE" DATABASE_URL | sed -n 's|^postgresql+asyncpg://[^:]*:\([^@]*\)@.*|\1|p')
[ -n "$DB_PASS" ] || DB_PASS=$(openssl rand -hex 24)
as_postgres psql -v ON_ERROR_STOP=1 -q -c "DO \$\$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '$APP_USER') THEN
    CREATE ROLE $APP_USER LOGIN PASSWORD '$DB_PASS';
  ELSE
    ALTER ROLE $APP_USER WITH LOGIN PASSWORD '$DB_PASS';
  END IF;
END \$\$;"
if ! as_postgres psql -tAc "SELECT 1 FROM pg_database WHERE datname = '$APP_USER'" | grep -q 1; then
	as_postgres createdb -O "$APP_USER" "$APP_USER"
fi
ok "database $APP_USER on localhost (password stored in $ENV_FILE)"

# ------------------------------------------------------------------------------------------- settings
log "Settings and secrets"
if [ ! -f "$ENV_FILE" ]; then
	cat >"$ENV_FILE" <<EOF
# Generated by deploy/vps/install.sh. Every option is documented in .env.example.
VALTRIXO_ENV=production
LOG_LEVEL=INFO
DATABASE_URL=postgresql+asyncpg://$APP_USER:$DB_PASS@localhost:5432/$APP_USER
API_READ_TOKEN=$(secret)
API_WRITE_TOKEN=$(secret)
API_ADMIN_TOKEN=$(secret)
API_WS_TICKET_SECRET=$(secret)
API_CORS_ORIGINS=https://$DOMAIN
AI_KEY_ENCRYPTION_SECRET=$(secret)
VALTRIXO_DATA_DIR=$DATA_DIR
EOF
	ok "created $ENV_FILE with new secrets"
else
	set_kv "$ENV_FILE" API_CORS_ORIGINS "https://$DOMAIN"
	[ -n "$(get_kv "$ENV_FILE" API_WRITE_TOKEN)" ] || set_kv "$ENV_FILE" API_WRITE_TOKEN "$(secret)"
	[ -n "$(get_kv "$ENV_FILE" AI_KEY_ENCRYPTION_SECRET)" ] || set_kv "$ENV_FILE" AI_KEY_ENCRYPTION_SECRET "$(secret)"
	[ -n "$(get_kv "$ENV_FILE" VALTRIXO_DATA_DIR)" ] || set_kv "$ENV_FILE" VALTRIXO_DATA_DIR "$DATA_DIR"
	ok "kept existing $ENV_FILE"
fi

if [ ! -f "$WEB_ENV" ]; then
	DASH_PASS=$(openssl rand -hex 12)
	cat >"$WEB_ENV" <<EOF
# Generated by deploy/vps/install.sh. Server-side values; only NEXT_PUBLIC_* reaches the browser.
VALTRIXO_API_URL=http://127.0.0.1:8000
VALTRIXO_API_READ_TOKEN=$(get_kv "$ENV_FILE" API_READ_TOKEN)
VALTRIXO_API_WRITE_TOKEN=$(get_kv "$ENV_FILE" API_WRITE_TOKEN)
NEXT_PUBLIC_VALTRIXO_WS_URL=wss://$DOMAIN
DASHBOARD_BASIC_AUTH=$DASH_USER:$DASH_PASS
EOF
	ok "created $WEB_ENV"
else
	set_kv "$WEB_ENV" NEXT_PUBLIC_VALTRIXO_WS_URL "wss://$DOMAIN"
	set_kv "$WEB_ENV" VALTRIXO_API_READ_TOKEN "$(get_kv "$ENV_FILE" API_READ_TOKEN)"
	set_kv "$WEB_ENV" VALTRIXO_API_WRITE_TOKEN "$(get_kv "$ENV_FILE" API_WRITE_TOKEN)"
	ok "kept existing $WEB_ENV"
fi
chown "$APP_USER:$APP_USER" "$ENV_FILE" "$WEB_ENV"
chmod 600 "$ENV_FILE" "$WEB_ENV"

# ------------------------------------------------------------------------------------------------ build
log "Backend (Python packages, database migrations)"
[ -x "$ENGINE/.venv/bin/python" ] || as_app "$PY" -m venv "$ENGINE/.venv"
as_app "$ENGINE/.venv/bin/pip" install --quiet --upgrade pip
as_app "$ENGINE/.venv/bin/pip" install --quiet "$ENGINE"
as_app bash -c "cd '$ENGINE' && .venv/bin/alembic upgrade head" 2>&1 | grep -v '^INFO ' || true
as_app bash -c "cd '$ENGINE' && .venv/bin/alembic current 2>/dev/null" | grep -q '(head)' || die "database migrations did not reach head"
ok "migrations at head"

log "Dashboard (packages and production build; takes a few minutes)"
# pnpm runs through corepack (bundled with Node), pinned by "packageManager" in package.json.
as_app bash -c "cd '$WEB' && corepack pnpm install --frozen-lockfile --reporter=silent"
as_app bash -c "cd '$WEB' && set -a && . ./.env.local && set +a && corepack pnpm build" >"$APP_HOME/last-build.log" 2>&1 ||
	die "dashboard build failed; see $APP_HOME/last-build.log"
ok "dashboard built (log: $APP_HOME/last-build.log)"

# --------------------------------------------------------------------------------------------- services
if [ $SKIP_SERVICES -eq 0 ]; then
	log "Services, HTTPS and backups"
	for unit in "$APP_DIR"/deploy/vps/valtrixo-*.service; do
		sed "s|/usr/bin/node |$NODE |" "$unit" >"/etc/systemd/system/$(basename "$unit")"
	done
	install -m 644 "$APP_DIR"/deploy/vps/valtrixo-*.timer /etc/systemd/system/
	systemctl daemon-reload
	systemctl enable valtrixo-api valtrixo-worker valtrixo-web >/dev/null 2>&1
	systemctl enable --now valtrixo-train.timer valtrixo-guard.timer >/dev/null 2>&1
	systemctl restart valtrixo-api valtrixo-worker valtrixo-web
	ok "valtrixo-api, valtrixo-worker, valtrixo-web running"
	systemctl try-restart valtrixo-opportunities >/dev/null 2>&1 || true # new code, only if it was switched on
	ok "forecast model training scheduled for Sundays 19:00 UTC (does nothing unless FORECAST_MODEL_ENABLED=true)"
	ok "decision engine evaluation runs after it (does nothing unless DECISION_ENGINE_ENABLED=true)"
	ok "regime tests run after that (do nothing unless switched on: deploy/vps/regime-tests.sh on)"
	ok "guard checks every five minutes and warns on Telegram (deploy/vps/guard.sh)"

	sed "s/app\.example\.com/$DOMAIN/" "$APP_DIR/deploy/vps/Caddyfile" >/etc/caddy/Caddyfile
	caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1 || die "Caddyfile is invalid"
	systemctl enable caddy >/dev/null 2>&1
	systemctl reload-or-restart caddy
	ok "Caddy serving https://$DOMAIN"

	install -D -m 755 -o root -g root "$SRC_DIR/deploy/vps/backup-copy.sh" /usr/local/lib/valtrixo/backup-copy.sh
	install -m 755 -o root -g root "$SRC_DIR/deploy/vps/backup.sh" /etc/cron.daily/valtrixo-backup
	ok "daily backup to /var/backups/valtrixo (journal, settings, AI log, backtests; 14 days kept)"
fi

# ------------------------------------------------------------------------------------------------ checks
log "Checks"
API_UP=0
for _ in $(seq 1 30); do
	if curl -fsS --max-time 3 http://127.0.0.1:8000/api/health >/dev/null 2>&1; then API_UP=1; break; fi
	sleep 2
done
[ $API_UP -eq 1 ] && ok "API answers on 127.0.0.1:8000" || warn "API not answering yet: journalctl -u valtrixo-api -n 50"
code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 http://127.0.0.1:3000/ || true)
[ "$code" = 401 ] && ok "dashboard up and password-protected" || warn "dashboard returned HTTP $code: journalctl -u valtrixo-web -n 50"
code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 https://data-api.binance.vision/api/v3/ping || true)
case "$code" in
200) ok "Binance market data reachable from this server" ;;
451) warn "Binance refuses this server's location (HTTP 451). Use a VPS in Singapore or another permitted region." ;;
*) warn "Binance check returned HTTP $code; the worker will retry and show the cause on the Settings page." ;;
esac
code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 https://data.binance.vision/ || true)
[ "$code" = 200 ] && ok "history archive reachable (for backtests)" || warn "data.binance.vision returned HTTP $code"
code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 https://fapi.binance.com/fapi/v1/ping || true)
case "$code" in
200) ok "Binance Futures market data reachable (for futures signals)" ;;
451) warn "Binance Futures refuses this server's location (HTTP 451): futures signals will not work here; Spot still does." ;;
*) warn "Binance Futures check returned HTTP $code; futures signals show the cause on the Trading signals page." ;;
esac
IP=$(public_ip)
RESOLVED=$(getent ahostsv4 "$DOMAIN" 2>/dev/null | awk 'NR==1 {print $1}' || true)
if [ -z "$IP" ]; then
	warn "could not detect this server's public IP, so the DNS record for $DOMAIN was not checked"
elif [ "$RESOLVED" != "$IP" ]; then
	warn "$DOMAIN points to '${RESOLVED:-nothing}', not this server ($IP). Fix the DNS A record; HTTPS starts once it matches."
else
	ok "$DOMAIN points to this server ($IP)"
fi

rm -f /var/lib/valtrixo/data/guard.pause

# --------------------------------------------------------------------------------------------- summary
DASH=$(get_kv "$WEB_ENV" DASHBOARD_BASIC_AUTH)
umask 077
cat >"$CRED_FILE" <<EOF
Valtrixo ($(date -u '+%Y-%m-%d %H:%M UTC'))
Dashboard:       https://$DOMAIN
Login:           ${DASH%%:*}
Password:        ${DASH#*:}
Admin token:     $(get_kv "$ENV_FILE" API_ADMIN_TOKEN)   (scanner start/stop from this server)
Backend config:  $ENV_FILE
Dashboard config: $WEB_ENV
Keep a private copy of AI_KEY_ENCRYPTION_SECRET from $ENV_FILE: without it, saved AI keys cannot be read.
EOF
# Every finished install is recorded, so migrate.sh --status can show what ran when and --rollback has a target.
COMMIT=$(git -C "$SRC_DIR" rev-parse --short=12 HEAD 2>/dev/null || echo unknown)
NOTE=""
[ $APPLY_MIGRATIONS -eq 0 ] || NOTE=" migrations-applied"
printf '%s commit=%s database=%s%s\n' "$(date -u +%FT%TZ)" "$COMMIT" "$(db_revision)" "$NOTE" >>"$APP_HOME/releases.log"

log "Done"
cat <<EOF
    Dashboard:  https://$DOMAIN
    Login:      ${DASH%%:*}
    Password:   ${DASH#*:}
    (saved in $CRED_FILE, readable by root only)

    Next: open the dashboard, set your capital on Risk management, then add your AI key on AI analyst.
    Logs:   journalctl -u valtrixo-worker -f     (also valtrixo-api, valtrixo-web, caddy)
    Update: bash /root/valtrixo/deploy/vps/update.sh (git clone), or unzip and run this script again.
            New database migrations are never applied by surprise: migrate.sh applies them after a backup.
EOF

#!/usr/bin/env bash
# Database migrations after review, and rollback to an earlier release. Run as root.
#
#   bash /root/valtrixo/deploy/vps/migrate.sh --status            database revision, waiting migrations, releases
#   bash /root/valtrixo/deploy/vps/migrate.sh                     show the migrations and their SQL, back up,
#                                                                 confirm, then install this folder's version
#   bash /root/valtrixo/deploy/vps/migrate.sh --rollback COMMIT   back up, confirm, undo the migrations newer
#                                                                 than that release, then install it
#
# update.sh stops before changing anything when a new version brings migrations; this script is the next step.
# Other options (for example --skip-packages) are passed on to install.sh.
set -euo pipefail

SRC_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
APP_DIR=/opt/valtrixo
APP_USER=valtrixo
APP_HOME=/var/lib/valtrixo
ENGINE=$APP_DIR/services/engine
PYTHON=$ENGINE/.venv/bin/python
HELPER=$SRC_DIR/deploy/vps/migrations.py
SRC_MIGRATIONS=$SRC_DIR/services/engine/valtrixo/db/migrations
APP_MIGRATIONS=$ENGINE/valtrixo/db/migrations
BACKUP_DIR=/var/backups/valtrixo/migrations
RELEASES=$APP_HOME/releases.log

log() { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }
ok() { printf '    \033[32mok\033[0m %s\n' "$*"; }
warn() { printf '    \033[1;33m!!\033[0m %s\n' "$*"; }
die() { printf '\n\033[1;31mxx %s\033[0m\n' "$*" >&2; exit 1; }
indent() { sed "s/^/${1:-    }/"; }

MODE=apply
TARGET=""
TMP=""
PASS=()
while [ $# -gt 0 ]; do
	case "$1" in
	--status) MODE=status; shift ;;
	--rollback)
		[ -n "${2:-}" ] || die "--rollback needs a commit; see the releases in: bash $0 --status"
		MODE=rollback; TARGET=$2; shift 2 ;;
	-h | --help) sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
	--apply-migrations) die "--apply-migrations is added by this script itself" ;;
	*) PASS+=("$1"); shift ;;
	esac
done

[ "$(id -u)" -eq 0 ] || die "run as root: sudo bash $0"
[ -x "$PYTHON" ] || die "Valtrixo is not installed here yet; a first install runs deploy/vps/install.sh"
systemctl start postgresql >/dev/null 2>&1 || true
for _ in $(seq 1 30); do pg_isready -q && break; sleep 1; done
pg_isready -q || die "PostgreSQL is not running: systemctl status postgresql"

as_app() { runuser -u "$APP_USER" -- env -i HOME="$APP_HOME" USER="$APP_USER" LANG=C.UTF-8 PATH=/usr/local/bin:/usr/bin:/bin "$@"; }
db_revision() {
	(cd /tmp && runuser -u postgres -- psql -d "$APP_USER" -tAc "SELECT version_num FROM alembic_version") 2>/dev/null |
		head -n1 || true
}
helper() { "$PYTHON" -I "$HELPER" "$@"; }
describe() { git -C "$SRC_DIR" log -1 --format='%h %ad %s' --date=short "$@" 2>/dev/null || echo unknown; }

confirm() { # the word to type
	local answer=""
	printf '\n    Type %s to continue (anything else cancels): ' "$1"
	read -r answer || true
	[ "$answer" = "$1" ] || die "cancelled; nothing was changed"
}

backup() { # label
	local file
	file="$BACKUP_DIR/valtrixo-$(date -u +%Y%m%dT%H%M%SZ)-$1.dump"
	mkdir -p "$BACKUP_DIR"
	chmod 700 "$BACKUP_DIR"
	sh "$SRC_DIR/deploy/vps/backup.sh" "$file" || die "backup failed; nothing was changed"
	ok "backup $file ($(du -h "$file" | cut -f1); market candles are left out, they are downloaded again)"
	printf '    restore with: sudo -u postgres pg_restore --clean --if-exists -d valtrixo %s\n' "$file"
}

status() {
	local rev waiting
	rev=$(db_revision)
	log "Database"
	echo "    revision: ${rev:-none}"
	log "Code in $SRC_DIR"
	echo "    $(describe)"
	if waiting=$(helper pending "$SRC_MIGRATIONS" "$rev"); then
		if [ -n "$waiting" ]; then
			echo "    migrations waiting (apply with: bash $0):"
			printf '%s\n' "$waiting" | indent '      '
		else
			ok "no migrations waiting"
		fi
	else
		warn "this folder's code does not match the database (see above)"
	fi
	log "Recent releases ($RELEASES)"
	if [ -s "$RELEASES" ]; then tail -n 10 "$RELEASES" | indent; else echo "    none recorded yet"; fi
	echo "    roll back with: bash $0 --rollback <commit>"
}

apply() {
	local rev waiting newest sql_file
	rev=$(db_revision)
	[ -n "$rev" ] || die "the database has no migration history; a first install runs deploy/vps/install.sh"
	waiting=$(helper pending "$SRC_MIGRATIONS" "$rev") || die "cannot compare this folder's migrations with the database"
	if [ -z "$waiting" ]; then
		ok "no migrations waiting (database at $rev); update with: bash $SRC_DIR/deploy/vps/update.sh"
		exit 0
	fi
	newest=$(helper head "$SRC_MIGRATIONS")
	log "Migrations to apply: database $rev -> $newest, code $(describe)"
	printf '%s\n' "$waiting" | indent
	log "SQL they run"
	mkdir -p "$BACKUP_DIR"
	chmod 700 "$BACKUP_DIR"
	sql_file="$BACKUP_DIR/upgrade-$rev-to-$newest.sql"
	if helper sql "$SRC_MIGRATIONS" "$rev" >"$sql_file" 2>/dev/null; then
		indent <"$sql_file"
		ok "also saved to $sql_file"
	else
		rm -f "$sql_file"
		warn "SQL preview unavailable; read services/engine/valtrixo/db/migrations/versions in this folder"
	fi
	confirm migrate
	log "Backup"
	backup "before-$newest"
	log "Installing $(describe) with its migrations"
	exec bash "$SRC_DIR/deploy/vps/install.sh" --apply-migrations "${PASS[@]}"
}

rollback() {
	local commit rev target removing
	commit=$(git -C "$SRC_DIR" rev-parse --verify --quiet "$TARGET^{commit}") ||
		die "unknown commit: $TARGET (bash $0 --status lists recent releases)"
	rev=$(db_revision)
	[ -n "$rev" ] || die "the database has no migration history"
	TMP=$(mktemp -d)
	trap 'git -C "$SRC_DIR" worktree remove --force "$TMP/release" >/dev/null 2>&1 || true; rm -rf "$TMP"' EXIT
	git -C "$SRC_DIR" archive "$commit" services/engine/valtrixo/db/migrations | tar -x -C "$TMP"
	target=$(helper head "$TMP/services/engine/valtrixo/db/migrations") || die "cannot read the migrations of $TARGET"
	removing=$(helper undo "$APP_MIGRATIONS" "$rev" "$target") ||
		die "the installed version cannot take the database from $rev back to $target; nothing was changed"
	log "Rolling back to $(describe "$commit")"
	if [ -n "$removing" ]; then
		echo "    migrations to undo, database $rev -> $target, newest first:"
		printf '%s\n' "$removing" | indent '      '
		warn "tables and columns these migrations added are dropped with their data; the backup keeps a copy"
	else
		ok "the database is already at $target; only the code changes"
	fi
	confirm rollback
	log "Backup"
	backup "before-rollback-to-$target"
	if [ -n "$removing" ]; then
		log "Undoing migrations"
		systemctl stop valtrixo-worker valtrixo-api >/dev/null 2>&1 || true
		systemctl disable --now valtrixo-opportunities >/dev/null 2>&1 || true # switched on again by hand
		as_app bash -c "cd '$ENGINE' && .venv/bin/alembic downgrade '$target'" 2>&1 | grep -v '^INFO ' || true
		[ "$(db_revision)" = "$target" ] || die "downgrade did not reach $target; restore the backup above, then ask for help"
		ok "database at $target"
	fi
	log "Installing $(describe "$commit")"
	git -C "$SRC_DIR" worktree add --detach "$TMP/release" "$commit" >/dev/null 2>&1
	bash "$TMP/release/deploy/vps/install.sh" "${PASS[@]}"
	printf '%s commit=%s database=%s rollback\n' "$(date -u +%FT%TZ)" "$(git -C "$SRC_DIR" rev-parse --short=12 "$commit")" \
		"$(db_revision)" >>"$RELEASES"
	log "Rolled back"
	echo "    $SRC_DIR still holds $(describe). update.sh will stop at its migrations again until you apply them."
}

case "$MODE" in
status) status ;;
apply) apply ;;
rollback) rollback ;;
esac

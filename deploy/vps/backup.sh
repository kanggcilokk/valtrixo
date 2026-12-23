#!/bin/sh
# Database backup. Daily: installed as /etc/cron.daily/valtrixo-backup by install.sh, 14 days are retained.
# With a file name it writes one backup there and keeps it (migrate.sh does this before every migration).
# Candles (Spot and futures) and snapshots are skipped: they are re-downloaded from Binance. Everything you
# entered or produced (journal, risk settings, AI keys and predictions, backtests, forecasts) is kept.
# Restore: bash /root/valtrixo/deploy/vps/backup-copy.sh restore /var/backups/valtrixo/valtrixo-YYYY-MM-DD.dump
#   sh backup.sh                                   # daily backup
#   sh backup.sh /var/backups/valtrixo/x.dump      # one named backup, not rotated
set -eu
umask 077
DIR=/var/backups/valtrixo
mkdir -p "$DIR"
chmod 700 "$DIR"
OUT=${1:-}
TARGET=${OUT:-$DIR/valtrixo-$(date +%F).dump}
mkdir -p "$(dirname "$TARGET")"
cd /tmp
runuser -u postgres -- pg_dump -Fc \
	--exclude-table-data=market_candles \
	--exclude-table-data=market_candles_forming \
	--exclude-table-data=market_snapshots \
	--exclude-table-data=futures_candles \
	valtrixo >"$TARGET.part"
mv "$TARGET.part" "$TARGET"
if [ -z "$OUT" ]; then
	find "$DIR" -maxdepth 1 -name 'valtrixo-*.dump' -mtime +14 -delete
	# tells the guard that there is a backup and, once set up, sends an encrypted copy to Telegram. The copy
	# installed by install.sh is used: root must not run files that the app's own user can change
	COPY=/usr/local/lib/valtrixo/backup-copy.sh
	if [ -f "$COPY" ]; then bash "$COPY" after "$TARGET" || echo "backup copy failed" >&2; fi
fi

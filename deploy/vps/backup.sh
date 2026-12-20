#!/bin/sh
# Daily database backup (installed as /etc/cron.daily/valtrixo-backup by install.sh).
# Market candles and snapshots are skipped: they are re-downloaded from Binance. Everything you entered or
# produced (journal, risk settings, AI keys and predictions, backtests) is kept. 14 days are retained.
# Restore: sudo -u postgres pg_restore --clean --if-exists -d valtrixo /var/backups/valtrixo/valtrixo-YYYY-MM-DD.dump
set -eu
umask 077
DIR=/var/backups/valtrixo
mkdir -p "$DIR"
chmod 700 "$DIR"
cd /tmp
runuser -u postgres -- pg_dump -Fc \
	--exclude-table-data=market_candles \
	--exclude-table-data=market_candles_forming \
	--exclude-table-data=market_snapshots \
	valtrixo >"$DIR/valtrixo-$(date +%F).dump.part"
mv "$DIR/valtrixo-$(date +%F).dump.part" "$DIR/valtrixo-$(date +%F).dump"
find "$DIR" -name 'valtrixo-*.dump' -mtime +14 -delete

#!/usr/bin/env bash
# An encrypted copy of the daily backup in your own Telegram chat, and restoring from it. Run as root.
#   bash /root/valtrixo/deploy/vps/backup-copy.sh setup             # make a key, show it once, send the first copy
#   bash /root/valtrixo/deploy/vps/backup-copy.sh send              # send a copy now
#   bash /root/valtrixo/deploy/vps/backup-copy.sh restore FILE...   # put a copy back (all parts, when it has parts)
#   bash /root/valtrixo/deploy/vps/backup-copy.sh key | off         # show the key again | stop sending
#
# The copy holds everything you entered or produced (portfolio, journal, settings, PAPER results), not the market
# candles and not the past forecasts, which grow by about 2 GB a year; the backups on this server keep those.
# It is locked with gpg (AES-256) before it leaves this server; only the key opens it. The secrets in .env are not
# in it, so after a move to another server the Telegram and AI keys have to be entered again.
set -euo pipefail
umask 077

DB=valtrixo
ENGINE=/opt/valtrixo/services/engine
STATUS=/var/lib/valtrixo/data/backup.json
KEY=/etc/valtrixo/backup.key
LARGEST=47185920 # 45 MB; Telegram takes files up to 50 MB from a bot
MAX_PARTS=6
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

# Two fixed folders, emptied before and after use: one only root can read, and one for locked files on their way
# out. They are written in full wherever something is removed, so nothing else can ever be.
WORK=/var/backups/valtrixo/work
OUTBOX=/var/lib/valtrixo/outbox
tidy() { rm -rf /var/backups/valtrixo/work /var/lib/valtrixo/outbox; }

log() { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }
ok() { printf '    \033[32mok\033[0m %s\n' "$*"; }
warn() { printf '    \033[1;33m!!\033[0m %s\n' "$*"; }
die() { printf '\n\033[1;31mxx %s\033[0m\n' "$*" >&2; exit 1; }
as_postgres() { (cd /tmp && runuser -u postgres -- "$@"); }
note() { # runs valtrixo.ops.backup as the app's user, with the settings in .env
	(cd "$ENGINE" && runuser -u valtrixo -- env -i HOME=/var/lib/valtrixo LANG=C.UTF-8 PATH=/usr/local/bin:/usr/bin:/bin \
		${HTTPS_PROXY:+HTTPS_PROXY="$HTTPS_PROXY"} ${SSL_CERT_FILE:+SSL_CERT_FILE="$SSL_CERT_FILE"} \
		.venv/bin/python -m valtrixo.ops.backup "$@")
}
locked() { # gpg with a keyring of its own, which it does not use
	local status=0
	mkdir -p "$WORK/gpg"
	gpg --homedir "$WORK/gpg" --batch --yes --quiet --no-tty --pinentry-mode loopback "$@" || status=$?
	gpgconf --homedir "$WORK/gpg" --kill all >/dev/null 2>&1 || true
	return $status
}
status() { # one field of the status file, empty when there is none
	python3 -c 'import json, sys; print(json.load(open(sys.argv[1])).get(sys.argv[2]) or "")' "$STATUS" "$1" 2>/dev/null || true
}

send() {
	local name day parts
	day=$(date +%F)
	name=valtrixo-$day.dump
	tidy
	trap tidy EXIT
	mkdir -p "$WORK" "$OUTBOX"
	if ! as_postgres pg_dump -Fc --exclude-table-data=market_candles --exclude-table-data=market_candles_forming \
		--exclude-table-data=market_snapshots --exclude-table-data=futures_candles --exclude-table-data=forecasts \
		$DB >"$WORK/backup.dump"; then
		note failed "database tidak bisa disalin"
		return 1
	fi
	if ! locked --symmetric --cipher-algo AES256 --s2k-digest-algo SHA512 --s2k-count 65011712 \
		--passphrase-file "$KEY" -o "$WORK/locked.gpg" "$WORK/backup.dump"; then
		note failed "tidak bisa dikunci dengan gpg"
		return 1
	fi
	if [ "$(stat -c %s "$WORK/locked.gpg")" -gt $LARGEST ]; then
		split -b $LARGEST -d -a 2 "$WORK/locked.gpg" "$OUTBOX/$name.gpg.part"
	else
		cp "$WORK/locked.gpg" "$OUTBOX/$name.gpg"
	fi
	parts=("$OUTBOX"/*)
	if [ ${#parts[@]} -gt $MAX_PARTS ]; then
		note failed "filenya terlalu besar untuk Telegram (${#parts[@]} bagian)"
		return 1
	fi
	chown -R valtrixo:valtrixo "$OUTBOX"
	note send --day "$day" "${parts[@]}" || {
		[ -n "$(status copy_error)" ] || note failed "pengirimnya berhenti di tengah jalan" || true
		return 1
	}
}

setup() {
	local shown typed="" failed reason
	[ -f "$ENGINE/valtrixo/ops/backup.py" ] || die "versi yang terpasang belum punya fitur ini; jalankan update.sh dulu"
	[ -f /usr/local/lib/valtrixo/backup-copy.sh ] || die "belum terpasang; jalankan update.sh dulu"
	command -v gpg >/dev/null || die "gpg belum terpasang: apt-get install -y gnupg"
	reason=$(note ready 2>&1) || die "belum bisa diaktifkan: $reason"
	mkdir -p "$(dirname "$KEY")"
	if [ ! -s "$KEY" ] && [ -s "$KEY.off" ]; then mv "$KEY.off" "$KEY"; fi
	# a key that was shown before stays the same until it is confirmed
	[ -s "$KEY" ] || [ -s "$KEY.new" ] || openssl rand -hex 16 >"$KEY.new"
	shown=$(cat "$KEY" 2>/dev/null || cat "$KEY.new")
	log "Kode backup kamu"
	printf '\n        %s\n\n' "$shown"
	cat <<'EOF'
    Simpan di luar VPS ini, misalnya di password manager atau ditulis di kertas.
    Tanpa kode ini salinan backup tidak bisa dibuka lagi oleh siapa pun.
    Jangan dikirim ke siapa pun, jangan di-paste ke chat mana pun (termasuk chat AI dan bot Telegram-nya).
EOF
	for _ in 1 2 3; do
		read -r -p "    Kalau sudah disimpan, ketik 4 huruf terakhir kodenya: " typed || die "dibatalkan"
		[ "$typed" != "${shown: -4}" ] || break
		warn "belum cocok"
	done
	[ "$typed" = "${shown: -4}" ] || die "belum cocok; jalankan lagi kalau kodenya sudah disimpan"
	[ -s "$KEY" ] || mv "$KEY.new" "$KEY" # from here on copies are sent
	note copies on
	log "Salinan pertama"
	sh "$HERE/backup.sh" # writes today's backup, which now also sends the copy
	failed=$(status copy_error)
	[ -z "$failed" ] || die "salinan pertama gagal dikirim: $failed. Coba lagi: bash $0 send"
	[ -n "$(status copy_at)" ] || die "salinan pertama tidak terkirim. Coba lagi: bash $0 send"
	ok "terkirim; cek chat Telegram bot kamu. Mulai sekarang dikirim tiap hari, tanpa bunyi."
}

restore() {
	local file typed="" revision waiting old
	[ $# -gt 0 ] || die "sebutkan filenya: bash $0 restore valtrixo-2026-12-23.dump.gpg"
	for file in "$@"; do [ -s "$file" ] || die "file tidak ada: $file"; done
	tidy
	trap tidy EXIT
	mkdir -p "$WORK"
	if [ $# -eq 1 ] && [[ "$1" == *.dump ]]; then
		cp "$1" "$WORK/backup.dump"
	else
		printf '%s\0' "$@" | sort -z | xargs -0 cat >"$WORK/locked.gpg"
		if [ ! -s "$KEY" ] || ! locked --passphrase-file "$KEY" -d -o "$WORK/backup.dump" "$WORK/locked.gpg" 2>/dev/null; then
			read -r -s -p "    Kode backup: " typed || die "dibatalkan"
			echo
			locked --passphrase-fd 3 -d -o "$WORK/backup.dump" "$WORK/locked.gpg" 3<<<"$typed" 2>/dev/null ||
				die "tidak bisa dibuka: kodenya salah, atau filenya tidak lengkap. Tidak ada yang diubah."
		fi
	fi
	log "Memeriksa isi backup"
	as_postgres dropdb --if-exists valtrixo_restore 2>/dev/null
	as_postgres createdb -O valtrixo valtrixo_restore
	as_postgres pg_restore --exit-on-error -d valtrixo_restore <"$WORK/backup.dump" || {
		as_postgres dropdb --if-exists valtrixo_restore
		die "isi backup rusak. Database yang sekarang tidak diubah."
	}
	revision=$(as_postgres psql -d valtrixo_restore -tAc "SELECT max(version_num) FROM alembic_version")
	waiting=$("$ENGINE/.venv/bin/python" -I "$HERE/migrations.py" pending "$ENGINE/valtrixo/db/migrations" "$revision") || {
		as_postgres dropdb --if-exists valtrixo_restore
		die "backup ini dari versi yang lebih baru dari yang terpasang. Jalankan update.sh dulu. Tidak ada yang diubah."
	}
	as_postgres psql -d valtrixo_restore -tAF ': ' -c "
		SELECT '    transaksi portfolio', count(*) FROM portfolio_transactions UNION ALL
		SELECT '    trade di Jurnal', count(*) FROM trading_journal UNION ALL
		SELECT '    pesan Telegram', count(*) FROM notification_log"
	warn "database yang sekarang disimpan dengan nama lain, tidak dihapus"
	read -r -p "    Ketik 'restore' untuk memakai backup ini: " typed || typed=""
	if [ "$typed" != restore ]; then
		as_postgres dropdb --if-exists valtrixo_restore
		die "dibatalkan, tidak ada yang diubah"
	fi
	log "Mengganti database"
	systemctl stop valtrixo-guard.timer valtrixo-worker valtrixo-api valtrixo-train valtrixo-evaluate >/dev/null 2>&1 || true
	old="${DB}_lama_$(date -u +%Y%m%d%H%M%S)"
	as_postgres psql -v ON_ERROR_STOP=1 -q -d postgres -c \
		"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname IN ('$DB', 'valtrixo_restore')" >/dev/null
	as_postgres psql -v ON_ERROR_STOP=1 -q -d postgres -c "ALTER DATABASE $DB RENAME TO $old"
	as_postgres psql -v ON_ERROR_STOP=1 -q -d postgres -c "ALTER DATABASE valtrixo_restore RENAME TO $DB" || {
		as_postgres psql -q -d postgres -c "ALTER DATABASE $old RENAME TO $DB"
		systemctl start valtrixo-api valtrixo-worker valtrixo-guard.timer || true
		die "gagal mengganti; database yang lama dipakai lagi"
	}
	ok "backup terpasang; database sebelumnya bernama $old"
	if [ -n "$waiting" ]; then
		warn "backup ini lebih lama dari versi yang terpasang. Lanjutkan dengan: bash /root/valtrixo/deploy/vps/migrate.sh"
	else
		systemctl start valtrixo-api valtrixo-worker valtrixo-guard.timer
		ok "app jalan lagi; candle diunduh ulang dari Binance, catatan forecast mulai dari nol"
	fi
	echo "    Di server baru: masukkan lagi token Telegram dan AI key di Pengaturan."
	echo "    Kalau semuanya sudah benar, database lama bisa dihapus: sudo -u postgres dropdb $old"
}

[ "$(id -u)" -eq 0 ] || die "jalankan sebagai root"
case "${1:-}" in
setup) setup ;;
after) # called by backup.sh with the daily backup it has just written
	note made --bytes "$(stat -c %s "$2")"
	[ ! -s "$KEY" ] || send
	;;
send)
	[ -s "$KEY" ] || die "belum diaktifkan: bash $0 setup"
	send || die "gagal dikirim: $(status copy_error)"
	ok "salinan terkirim ke Telegram"
	;;
restore) shift; restore "$@" ;;
key) if [ -s "$KEY" ]; then cat "$KEY"; else die "belum diaktifkan: bash $0 setup"; fi ;;
off)
	[ ! -s "$KEY" ] || mv "$KEY" "$KEY.off"
	note copies off
	ok "salinan tidak dikirim lagi; kodenya tetap disimpan di $KEY.off"
	;;
*) sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 1 ;;
esac

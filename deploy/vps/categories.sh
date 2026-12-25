#!/usr/bin/env bash
# Signal categories: HIGH CONVICTION, OPPORTUNITY and WATCHLIST on Telegram. Off until switched on here. Run as root.
#   bash /root/valtrixo/deploy/vps/categories.sh status         # on or off, what may be sent now, the last seven days
#   bash /root/valtrixo/deploy/vps/categories.sh preview [14]   # what would have come in the last 14 days; sends nothing
#   bash /root/valtrixo/deploy/vps/categories.sh on             # CATEGORIES_ENABLED=true
#   bash /root/valtrixo/deploy/vps/categories.sh off            # CATEGORIES_ENABLED=false; keeps what was written
# It restarts the opportunity tracker and the API only, never the worker: PAPER and its messages go on as they are.
set -euo pipefail
ENGINE=/opt/valtrixo/services/engine
ENV_FILE=$ENGINE/.env
UNITS=(valtrixo-opportunities valtrixo-api)
DB=valtrixo
DAYS=14 # the tracker's records have to be this old: the condition of its first phase

ok() { printf '    \033[32mok\033[0m %s\n' "$*"; }
die() { printf '\n\033[1;31mxx %s\033[0m\n' "$*" >&2; exit 1; }
usage() { sed -n '2,7p' "$0" | sed 's/^# \{0,1\}//'; }
[ "$(id -u)" -eq 0 ] || die "jalankan sebagai root"

query() { (cd /tmp && runuser -u postgres -- psql -d "$DB" -v ON_ERROR_STOP=1 "$@"); }
installed() {
	[ -f "$ENGINE/valtrixo/categories/status.py" ] || die "versi yang terpasang belum punya kategori sinyal; jalankan migrate.sh dulu"
	[ "$(query -tAc "SELECT to_regclass('public.category_state') IS NOT NULL")" = t ] ||
		die "tabelnya belum ada: jalankan migrate.sh dulu (backup, lalu konfirmasi)"
}
flag() { sed -n "s/^$1=//p" "$ENV_FILE" | tail -n1; }
set_flag() { # true or false
	if grep -q '^CATEGORIES_ENABLED=' "$ENV_FILE"; then
		sed -i "s|^CATEGORIES_ENABLED=.*|CATEGORIES_ENABLED=$1|" "$ENV_FILE"
	else
		printf 'CATEGORIES_ENABLED=%s\n' "$1" >>"$ENV_FILE"
	fi
}
restart() {
	systemctl restart "$@"
	sleep 5
	local u
	for u in "$@"; do
		systemctl is-active --quiet "$u" || die "$u tidak mau jalan: journalctl -u $u -n 50 --no-pager"
	done
}
engine() {
	cd "$ENGINE"
	runuser -u valtrixo -- env -i HOME=/var/lib/valtrixo LANG=C.UTF-8 PATH=/usr/local/bin:/usr/bin:/bin \
		.venv/bin/python -m valtrixo.categories.status "$@"
}

case "${1:-status}" in
status) installed; engine ;;
preview)
	installed
	[[ "${2:-14}" =~ ^[0-9]+$ ]] || die "jumlah harinya angka, misalnya: bash $0 preview 14"
	engine --preview "${2:-14}"
	;;
on)
	installed
	[ "$(flag CATEGORIES_ENABLED)" = true ] && { ok "sudah nyala, tidak ada yang diubah"; exit 0; }
	[ "$(flag OPPORTUNITIES_ENABLED)" = true ] || die "pelacak peluang masih mati; jalankan: bash $(dirname "$0")/opportunities.sh on"
	[ "$(query -tAc "SELECT count(*) > 0 FROM strategy_permits WHERE period = 'recent' AND created_at > now() - interval '15 days'")" = t ] ||
		die "uji strategi per kondisi pasar belum ada atau sudah lama; jalankan: bash $(dirname "$0")/regime-tests.sh run"
	old=$(query -tAc "SELECT coalesce(floor(extract(epoch FROM now() - min(created_at)) / 86400), 0) FROM opportunities")
	if [ "$old" -lt "$DAYS" ] && [ "${2:-}" != sekarang ]; then
		die "catatan pelacak peluang baru $old hari, syaratnya $DAYS hari dan verify bersih. Kalau tetap mau: bash $0 on sekarang"
	fi
	set_flag true
	restart "${UNITS[@]}"
	ok "kategori sinyal nyala mulai jam berikutnya. Saklar per kategori ada di Pengaturan > Telegram"
	;;
off)
	set_flag false
	if systemctl is-active --quiet valtrixo-opportunities; then restart "${UNITS[@]}"; else restart valtrixo-api; fi
	ok "kategori sinyal mati. Pelacak peluang dan PAPER tetap jalan, catatannya tetap ada"
	;;
*) usage; exit 1 ;;
esac

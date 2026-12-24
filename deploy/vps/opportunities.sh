#!/usr/bin/env bash
# The opportunity tracker: a process of its own, off until switched on here. Run as root.
#   bash /root/valtrixo/deploy/vps/opportunities.sh status    # is it running, and what has it written
#   bash /root/valtrixo/deploy/vps/opportunities.sh on        # OPPORTUNITIES_ENABLED=true, and start it
#   bash /root/valtrixo/deploy/vps/opportunities.sh off       # stop it, OPPORTUNITIES_ENABLED=false; keeps the data
#   bash /root/valtrixo/deploy/vps/opportunities.sh verify    # check what it wrote against the candles (read-only)
# It never restarts valtrixo-worker, valtrixo-api or valtrixo-web.
set -euo pipefail
ENGINE=/opt/valtrixo/services/engine
ENV_FILE=$ENGINE/.env
UNIT=valtrixo-opportunities
DB=valtrixo

ok() { printf '    \033[32mok\033[0m %s\n' "$*"; }
die() { printf '\n\033[1;31mxx %s\033[0m\n' "$*" >&2; exit 1; }
usage() { sed -n '2,7p' "$0" | sed 's/^# \{0,1\}//'; }
[ "$(id -u)" -eq 0 ] || die "jalankan sebagai root"

query() { (cd /tmp && runuser -u postgres -- psql -d "$DB" -v ON_ERROR_STOP=1 "$@"); }
installed() {
	[ -f "$ENGINE/valtrixo/opportunity/worker.py" ] && [ -f "/etc/systemd/system/$UNIT.service" ] ||
		die "versi yang terpasang belum punya pelacak peluang; jalankan migrate.sh dulu"
}
migrated() { [ "$(query -tAc "SELECT to_regclass('public.opportunity_state') IS NOT NULL")" = t ]; }
set_flag() { # true or false
	if grep -q '^OPPORTUNITIES_ENABLED=' "$ENV_FILE"; then
		sed -i "s|^OPPORTUNITIES_ENABLED=.*|OPPORTUNITIES_ENABLED=$1|" "$ENV_FILE"
	else
		printf 'OPPORTUNITIES_ENABLED=%s\n' "$1" >>"$ENV_FILE"
	fi
}

status() {
	local flag
	flag=$(sed -n 's/^OPPORTUNITIES_ENABLED=//p' "$ENV_FILE" | tail -n1)
	printf 'Saklar      : %s\n' "${flag:-false (belum diatur)}"
	printf 'Proses      : %s\n' "$(systemctl is-active $UNIT 2>/dev/null || true)"
	migrated || { printf 'Tabel       : belum ada (jalankan migrate.sh dulu)\n'; return; }
	query -tA -F ' ' <<'SQL'
SELECT 'Siklus akhir: ' || coalesce((SELECT to_char(at AT TIME ZONE 'Asia/Jakarta', 'DD Mon YYYY HH24:MI') || ' WIB, '
  || coalesce(details->>'seconds', '?') || ' detik, gagal di '
  || (SELECT count(*) FROM jsonb_object_keys(coalesce(details->'failed', '{}'::jsonb))) || ' pair'
  FROM opportunity_state WHERE key = 'worker'), 'belum pernah');
SELECT 'Binance     : tidak ditanya dulu sampai '
  || to_char(to_timestamp((details->>'binance_rests_until')::bigint / 1000) AT TIME ZONE 'Asia/Jakarta', 'DD Mon YYYY HH24:MI')
  || ' WIB, karena sedang menolak permintaan'
  FROM opportunity_state WHERE key = 'worker' AND (details->>'binance_rests_until')::bigint > extract(epoch FROM now()) * 1000;
SELECT 'Peluang     : ' || count(*) || ' (' || count(*) FILTER (WHERE verdict = 'issued') || ' jadi sinyal, '
  || count(*) FILTER (WHERE verdict = 'rejected') || ' ditolak, '
  || count(*) FILTER (WHERE state IN ('waiting','open')) || ' masih jalan)' FROM opportunities;
SELECT 'Regime ' || rpad(market, 5) || ': ' || upper(trend) || ', volatilitas ' || volatility
  || ' (sampai ' || to_char(closes_at, 'DD Mon YYYY') || ')'
  FROM (SELECT DISTINCT ON (market) * FROM market_regimes ORDER BY market, closes_at DESC) r;
SQL
}

case "${1:-status}" in
status) installed; status ;;
on)
	installed
	migrated || die "tabelnya belum ada: jalankan migrate.sh dulu (backup, lalu konfirmasi)"
	set_flag true
	systemctl enable $UNIT >/dev/null 2>&1
	systemctl restart $UNIT
	sleep 3
	systemctl is-active --quiet $UNIT || die "tidak mau jalan: journalctl -u $UNIT -n 50 --no-pager"
	ok "pelacak peluang jalan. Peluang pertama dicatat setelah jam berikutnya tutup"
	;;
off)
	set_flag false
	systemctl disable --now $UNIT >/dev/null 2>&1 || true
	ok "pelacak peluang mati. Data yang sudah tercatat tetap ada, worker utama tidak disentuh"
	;;
verify)
	installed
	shift
	cd "$ENGINE"
	runuser -u valtrixo -- env -i HOME=/var/lib/valtrixo LANG=C.UTF-8 PATH=/usr/local/bin:/usr/bin:/bin \
		.venv/bin/python -m valtrixo.opportunity.verify "$@"
	;;
*) usage; exit 1 ;;
esac

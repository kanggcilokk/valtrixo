#!/usr/bin/env bash
# The regime tests: which strategy earned in which kind of market, and the test of the short mode for a weak BTC.
#   bash /root/valtrixo/deploy/vps/regime-tests.sh status    # on or off, running or not, and the newest results
#   bash /root/valtrixo/deploy/vps/regime-tests.sh on        # REGIME_TESTS_ENABLED=true: every week after the evaluation
#   bash /root/valtrixo/deploy/vps/regime-tests.sh run       # do it now, in the background (needs "on")
#   bash /root/valtrixo/deploy/vps/regime-tests.sh off       # REGIME_TESTS_ENABLED=false; keeps the results
# Run as root. It never restarts the worker or the web pages; no live signal and no PAPER trade reads the results;
# the signal categories do (categories.sh).
set -euo pipefail
ENGINE=/opt/valtrixo/services/engine
ENV_FILE=$ENGINE/.env
UNIT=valtrixo-regimes
DB=valtrixo

ok() { printf '    \033[32mok\033[0m %s\n' "$*"; }
die() { printf '\n\033[1;31mxx %s\033[0m\n' "$*" >&2; exit 1; }
usage() { sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'; }
[ "$(id -u)" -eq 0 ] || die "jalankan sebagai root"

query() { (cd /tmp && runuser -u postgres -- psql -d "$DB" -v ON_ERROR_STOP=1 "$@"); }
installed() {
	[ -f "$ENGINE/valtrixo/decision/regimes.py" ] && [ -f "/etc/systemd/system/$UNIT.service" ] ||
		die "versi yang terpasang belum punya uji kondisi pasar; jalankan migrate.sh dulu"
}
migrated() { [ "$(query -tAc "SELECT to_regclass('public.strategy_permits') IS NOT NULL")" = t ]; }
flag() { sed -n 's/^REGIME_TESTS_ENABLED=//p' "$ENV_FILE" | tail -n1; }
data_dir() { # where the engine keeps its files; a relative path starts at the engine
	local dir
	dir=$(sed -n 's/^VALTRIXO_DATA_DIR=//p' "$ENV_FILE" | tail -n1)
	case "${dir:=data}" in /*) echo "$dir" ;; *) echo "$ENGINE/$dir" ;; esac
}
set_flag() { # true or false
	if grep -q '^REGIME_TESTS_ENABLED=' "$ENV_FILE"; then
		sed -i "s|^REGIME_TESTS_ENABLED=.*|REGIME_TESTS_ENABLED=$1|" "$ENV_FILE"
	else
		printf 'REGIME_TESTS_ENABLED=%s\n' "$1" >>"$ENV_FILE"
	fi
	systemctl restart valtrixo-api # the page says whether it is on
}

status() {
	local file state
	file=$(data_dir)/forecast/regimes.json
	state=$(systemctl is-active $UNIT 2>/dev/null || true)
	case $state in
	activating | active) state="sedang menghitung" ;;
	inactive) state="tidak sedang menghitung" ;;
	failed) state="berhenti karena gagal; lihat: journalctl -u $UNIT -n 30" ;;
	esac
	printf 'Saklar     : %s\n' "$(flag | grep . || echo 'false (belum diatur)')"
	printf 'Proses     : %s\n' "$state"
	if [ -f "$file" ]; then
		python3 - "$file" <<'PY'
import json, sys
from datetime import datetime, timedelta, timezone
d = json.load(open(sys.argv[1]))
words = {"running": "sedang dihitung", "done": "selesai", "failed": "gagal"}
at = datetime.fromisoformat(d["updated_at"]).astimezone(timezone(timedelta(hours=7)))
print("Terakhir   :", words.get(d.get("state"), d.get("state")) + ",", d.get("error") or d.get("stage"), at.strftime("(%d %b %Y %H:%M WIB)"))
PY
	fi
	migrated || { printf 'Tabel      : belum ada (jalankan migrate.sh dulu)\n'; return; }
	query -tA -F ' ' <<'SQL'
WITH newest AS (
  SELECT DISTINCT ON (market, strategy_key, kind, regime) * FROM strategy_permits WHERE period = 'recent'
  ORDER BY market, strategy_key, kind, regime, id DESC)
SELECT CASE WHEN count(*) = 0 THEN 'Hasil      : belum ada, baru muncul setelah satu pasar selesai dihitung' ELSE
  'Hasil      : ' || count(*) || ' kombinasi (' || count(*) FILTER (WHERE verdict = 'passed') || ' lolos, '
  || count(*) FILTER (WHERE verdict = 'candidate') || ' untung tapi belum terbukti, '
  || count(*) FILTER (WHERE verdict = 'failed') || ' tidak lolos, '
  || count(*) FILTER (WHERE verdict = 'few') || ' contohnya kurang), dihitung '
  || to_char(max(created_at) AT TIME ZONE 'Asia/Jakarta', 'DD Mon YYYY HH24:MI') || ' WIB' END FROM newest;
WITH newest AS (
  SELECT DISTINCT ON (market, strategy_key, kind, regime) * FROM strategy_permits WHERE period = 'recent'
  ORDER BY market, strategy_key, kind, regime, id DESC)
SELECT '  ' || market || ' ' || strategy_key || ' saat ' || regime || ': '
  || CASE verdict WHEN 'passed' THEN 'LOLOS' ELSE 'untung, belum terbukti' END || ', ' || trades || ' trade, rata-rata '
  || to_char(mean_r, 'FMSG0.00') || 'R' FROM newest WHERE verdict IN ('passed','candidate') ORDER BY market, strategy_key, kind, regime;
SELECT 'Mode SHORT : ' || CASE details->>'verdict' WHEN 'failed' THEN 'tidak lolos' ELSE 'lolos uji histori' END || ', ' || trades || ' trade, hasil akun '
  || to_char((details->'account'->>'return_pct')::float, 'FMSG9990.0') || '% dalam tiga tahun'
  FROM setup_records WHERE strategy_key = 'mode:futures_weak_short' ORDER BY id DESC LIMIT 1;
SQL
}

case "${1:-status}" in
status) installed; status ;;
on)
	installed
	migrated || die "tabelnya belum ada: jalankan migrate.sh dulu (backup, lalu konfirmasi)"
	set_flag true
	ok "nyala. Dihitung tiap minggu setelah uji mingguan; mau sekarang: bash $0 run"
	;;
run)
	installed
	migrated || die "tabelnya belum ada: jalankan migrate.sh dulu (backup, lalu konfirmasi)"
	[ "$(flag)" = true ] || die "saklarnya masih mati; jalankan: bash $0 on"
	systemctl start --no-block $UNIT
	ok "mulai dihitung. Yang pertama lama karena mengunduh harga 2020-2023. Ikuti: journalctl -u $UNIT -f"
	;;
off)
	set_flag false
	systemctl stop $UNIT >/dev/null 2>&1 || true
	ok "mati. Hasil yang sudah ada tetap tersimpan"
	;;
*) usage; exit 1 ;;
esac

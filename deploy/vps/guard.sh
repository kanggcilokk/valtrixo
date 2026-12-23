#!/usr/bin/env bash
# The guard: what it found, and the warning for when this server itself is down. Run as root.
#   bash /root/valtrixo/deploy/vps/guard.sh                    # check now and show the result
#   bash /root/valtrixo/deploy/vps/guard.sh outside URL        # call this https address after every check
#   bash /root/valtrixo/deploy/vps/guard.sh outside off
# The address comes from a service outside this server, such as healthchecks.io: it warns when the calls stop.
set -euo pipefail
ENGINE=/opt/valtrixo/services/engine
ENV_FILE=$ENGINE/.env

die() { printf '\n\033[1;31mxx %s\033[0m\n' "$*" >&2; exit 1; }
[ "$(id -u)" -eq 0 ] || die "jalankan sebagai root"
[ -f "$ENGINE/valtrixo/ops/guard.py" ] || die "versi yang terpasang belum punya penjaga; jalankan update.sh dulu"

if [ "${1:-}" = outside ]; then
	url=${2:-}
	[ "$url" != off ] || url=""
	[ -z "$url" ] || [[ "$url" =~ ^https://[A-Za-z0-9._~/-]+$ ]] || die "alamatnya harus seperti https://hc-ping.com/xxxx-xxxx"
	if grep -q '^HEARTBEAT_URL=' "$ENV_FILE"; then
		sed -i "s|^HEARTBEAT_URL=.*|HEARTBEAT_URL=$url|" "$ENV_FILE"
	else
		printf 'HEARTBEAT_URL=%s\n' "$url" >>"$ENV_FILE"
	fi
elif [ $# -gt 0 ]; then
	sed -n '2,6p' "$0" | sed 's/^# \{0,1\}//'
	exit 1
fi

systemctl start valtrixo-guard.service || die "penjaga gagal jalan: journalctl -u valtrixo-guard -n 50 --no-pager"
python3 - /var/lib/valtrixo/data/guard.json <<'PY'
import json, sys
s = json.load(open(sys.argv[1]))
bad = [p["text"] for p in (s.get("problems") or {}).values() if not p["good"]]
out = s.get("outside")
print("Hasil cek :", "; ".join(bad) or "semua normal")
print("Telegram  :", "tersambung" if s.get("greeted") else "belum bisa kirim; sambungkan di Pengaturan > Telegram")
print("VPS mati  :", "belum diaktifkan" if not out else "aktif" if not out["error"] else f"alamatnya gagal dipanggil ({out['error']})")
PY

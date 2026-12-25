#!/usr/bin/env bash
# The Risk Engine: holds back live signals that no longer fit the owner's limits. Off until switched on here.
#   bash /root/valtrixo/deploy/vps/risk-engine.sh status    # on or off, what it sees now, what it held back
#   bash /root/valtrixo/deploy/vps/risk-engine.sh on        # RISK_ENGINE_ENABLED=true, restarts the worker and the API
#   bash /root/valtrixo/deploy/vps/risk-engine.sh off       # RISK_ENGINE_ENABLED=false, restarts the worker and the API
# Run as root. It changes no table and no PAPER trade; what was held back stays on record after "off".
set -euo pipefail
ENGINE=/opt/valtrixo/services/engine
ENV_FILE=$ENGINE/.env
UNITS=(valtrixo-worker valtrixo-api)

ok() { printf '    \033[32mok\033[0m %s\n' "$*"; }
die() { printf '\n\033[1;31mxx %s\033[0m\n' "$*" >&2; exit 1; }
usage() { sed -n '2,6p' "$0" | sed 's/^# \{0,1\}//'; }
[ "$(id -u)" -eq 0 ] || die "jalankan sebagai root"

installed() { [ -f "$ENGINE/valtrixo/risk/status.py" ] || die "versi yang terpasang belum punya Risk Engine; jalankan update.sh dulu"; }
flag() { sed -n 's/^RISK_ENGINE_ENABLED=//p' "$ENV_FILE" | tail -n1; }
set_flag() { # true or false
	if grep -q '^RISK_ENGINE_ENABLED=' "$ENV_FILE"; then
		sed -i "s|^RISK_ENGINE_ENABLED=.*|RISK_ENGINE_ENABLED=$1|" "$ENV_FILE"
	else
		printf 'RISK_ENGINE_ENABLED=%s\n' "$1" >>"$ENV_FILE"
	fi
}
switch() { # true or false
	[ "$(flag)" = "$1" ] && { ok "sudah begitu, tidak ada yang diubah"; return; }
	set_flag "$1"
	systemctl restart "${UNITS[@]}"
	sleep 5
	for u in "${UNITS[@]}"; do
		systemctl is-active --quiet "$u" || die "$u tidak mau jalan: journalctl -u $u -n 50 --no-pager"
	done
}

case "${1:-status}" in
status)
	installed
	cd "$ENGINE"
	runuser -u valtrixo -- env -i HOME=/var/lib/valtrixo LANG=C.UTF-8 PATH=/usr/local/bin:/usr/bin:/bin \
		.venv/bin/python -m valtrixo.risk.status
	;;
on)
	installed
	switch true
	ok "Risk Engine nyala. Cek: bash $0 status"
	;;
off)
	switch false
	ok "Risk Engine mati. Sinyal live dikirim seperti sebelumnya, yang sudah tertahan tetap diikuti diam-diam"
	;;
*) usage; exit 1 ;;
esac

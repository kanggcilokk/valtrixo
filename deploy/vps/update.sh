#!/usr/bin/env bash
# Update from GitHub: pull the latest code into this clone, then re-run the installer, which keeps secrets,
# the database, AI keys and downloaded history, runs migrations, rebuilds and restarts. Run as root:
#   bash /root/valtrixo/deploy/vps/update.sh
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
[ -d .git ] || { echo "Not a git clone. Clone the repository first (docs/DEPLOYMENT_GUIDE.md)." >&2; exit 1; }
git pull --ff-only
exec bash deploy/vps/install.sh "$@"

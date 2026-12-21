#!/usr/bin/env bash
# Update from GitHub: pull the latest code into this clone, then re-run the installer, which keeps secrets,
# the database, AI keys and downloaded history, rebuilds and restarts. Run as root:
#   bash /root/valtrixo/deploy/vps/update.sh
# If the new version brings database migrations, the installer stops before changing the running version and
# lists them. Review them, then apply them with deploy/vps/migrate.sh (it takes a backup and asks first).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
[ -d .git ] || { echo "Not a git clone. Clone the repository first (docs/DEPLOYMENT_GUIDE.md)." >&2; exit 1; }
before=$(git rev-parse --short HEAD)
git pull --ff-only
after=$(git rev-parse --short HEAD)
if [ "$before" != "$after" ]; then
	echo "Changes $before..$after:"
	git log --format='  %h %s' "$before..$after"
fi
exec bash deploy/vps/install.sh "$@"

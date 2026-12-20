#!/usr/bin/env bash
# For a git checkout in /opt/valtrixo: pull the latest code, then re-run the installer, which keeps secrets,
# the database and downloaded history, migrates, rebuilds and restarts. Run as root:
#   sudo bash /opt/valtrixo/deploy/vps/update.sh
# (If you deploy from a zip instead, unzip the new version and run install.sh from it.)
set -euo pipefail
cd /opt/valtrixo
runuser -u valtrixo -- git pull --ff-only
exec bash deploy/vps/install.sh "$@"

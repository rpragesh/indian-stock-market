#!/usr/bin/env bash
# Rebuild, seal and push the dashboard data; prints the commit to deploy.
#   NSE_DIR=/mnt/project-files/paper/nse DASH_KEY_FILE=/path/to/key dashboard/publish.sh
set -euo pipefail
cd "$(dirname "$0")/.."
python3 dashboard/build.py --full-days 0 >/dev/null
python3 dashboard/seal.py --key-file "${DASH_KEY_FILE:?set DASH_KEY_FILE}"
git add dashboard/data.enc
git diff --cached --quiet || git commit -q -m "Dashboard data $(TZ=Asia/Kolkata date +'%d %b %H:%M') IST"
git push -q origin HEAD
git rev-parse HEAD

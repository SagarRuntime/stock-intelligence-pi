#!/usr/bin/env bash
# Setup daily bhavcopy download cron (runs at 4:30pm IST on weekdays)
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
ok() { echo -e "\e[32m[ok]\e[0m   $*"; }

CRON_CMD="30 11 * * 1-5 $REPO_ROOT/scripts/pi/fetch_bhavcopy.sh >> /mnt/stockdata/logs/bhavcopy.log 2>&1"
crontab -l 2>/dev/null | grep -v "fetch_bhavcopy" | crontab - 2>/dev/null || true
(crontab -l 2>/dev/null; echo "$CRON_CMD") | crontab -
ok "Bhavcopy cron added: runs Mon-Fri at 4:30pm IST (11:30 UTC)"
echo "Run now: $REPO_ROOT/scripts/pi/fetch_bhavcopy.sh"

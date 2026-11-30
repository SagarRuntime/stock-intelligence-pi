#!/usr/bin/env bash
# ============================================================
# Setup Screener.in hourly cron (4-5 downloads/hour)
# Run once on the Pi or your PC:
#   chmod +x scripts/setup_screener_cron.sh
#   ./scripts/setup_screener_cron.sh
# ============================================================
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
ok()   { echo -e "\e[32m[ok]\e[0m   $*"; }
info() { echo -e "\e[36m[..]\e[0m   $*"; }
warn() { echo -e "\e[33m[warn]\e[0m $*"; }

# Load .env
[ -f "$REPO_ROOT/.env" ] && { set -a; . "$REPO_ROOT/.env"; set +a; }

# Check credentials
if [ -z "${SCREENER_EMAIL:-}" ] || [ -z "${SCREENER_PASSWORD:-}" ]; then
    echo ""
    echo "  Add these to your .env first:"
    echo "    SCREENER_EMAIL=your@email.com"
    echo "    SCREENER_PASSWORD=yourpassword"
    echo ""
    exit 1
fi

# Detect Python
PY=$(command -v python3 || command -v python || echo "")
[ -z "$PY" ] && { echo "Python not found"; exit 1; }

# Install playwright if needed
if ! $PY -c "import playwright" 2>/dev/null; then
    info "Installing playwright..."
    $PY -m pip install -q playwright
    $PY -m playwright install chromium --with-deps 2>&1 | tail -3
    ok "playwright installed"
fi

# Add cron job (runs every hour at minute 15)
CRON_CMD="15 * * * * cd $REPO_ROOT && $PY scripts/screener_scheduled_download.py --batch-only >> /mnt/stockdata/logs/screener_download.log 2>&1"

# Check if already in crontab
if crontab -l 2>/dev/null | grep -q "screener_scheduled_download"; then
    warn "Cron job already exists. Removing old one first..."
    crontab -l 2>/dev/null | grep -v "screener_scheduled_download" | crontab -
fi

# Add new cron job
(crontab -l 2>/dev/null; echo "$CRON_CMD") | crontab -
ok "Cron job added: runs every hour at :15"

# Show current crontab
echo ""
echo "Current crontab:"
crontab -l | grep -v "^#" | grep -v "^$"
echo ""

# Show initial status
info "Checking current progress..."
$PY "$REPO_ROOT/scripts/screener_scheduled_download.py" --status

echo ""
echo "════════════════════════════════════════════════════════"
echo "  Setup complete!"
echo ""
echo "  The script will run every hour at :15 and download"
echo "  4-5 stocks per hour automatically."
echo ""
echo "  Monitor progress:"
echo "    python3 scripts/screener_scheduled_download.py --status"
echo "    tail -f /mnt/stockdata/logs/screener_download.log"
echo ""
echo "  Run a batch right now (don't wait for cron):"
echo "    python3 scripts/screener_scheduled_download.py --batch-only"
echo ""
echo "  Reset and start over:"
echo "    python3 scripts/screener_scheduled_download.py --reset"
echo "════════════════════════════════════════════════════════"

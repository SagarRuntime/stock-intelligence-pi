#!/usr/bin/env bash
# ============================================================
# Setup Screener.in hourly cron (4-5 downloads/hour)
# Run once on the Pi:
#   chmod +x scripts/setup_screener_cron.sh
#   ./scripts/setup_screener_cron.sh
# ============================================================
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
VENV_DIR="$REPO_ROOT/.screener-venv"

ok()   { echo -e "\e[32m[ok]\e[0m   $*"; }
info() { echo -e "\e[36m[..]\e[0m   $*"; }
warn() { echo -e "\e[33m[warn]\e[0m $*"; }
fail() { echo -e "\e[31m[FAIL]\e[0m $*" >&2; exit 1; }

# ── Load .env ─────────────────────────────────────────────────────────────────
[ -f "$REPO_ROOT/.env" ] && { set -a; . "$REPO_ROOT/.env"; set +a; }

# ── Check credentials ─────────────────────────────────────────────────────────
if [ -z "${SCREENER_EMAIL:-}" ] || [ -z "${SCREENER_PASSWORD:-}" ]; then
    echo ""
    echo "  Add these to your .env first:"
    echo "    SCREENER_EMAIL=your@email.com"
    echo "    SCREENER_PASSWORD=yourpassword"
    echo ""
    echo "  Then re-run this script."
    exit 1
fi

# ── Create a dedicated venv (avoids externally-managed-environment error) ─────
if [ ! -f "$VENV_DIR/bin/python" ]; then
    info "Creating Python venv at $VENV_DIR ..."
    python3 -m venv "$VENV_DIR"
    ok "venv created"
else
    ok "venv already exists at $VENV_DIR"
fi

PY="$VENV_DIR/bin/python"
PIP="$VENV_DIR/bin/pip"

# ── Install dependencies into the venv ────────────────────────────────────────
info "Installing playwright and requests into venv..."
$PIP install -q --upgrade pip
$PIP install -q playwright requests openpyxl
ok "packages installed"

# ── Install Chromium browser ──────────────────────────────────────────────────
info "Installing Chromium for Playwright..."
# On Pi OS Bookworm, playwright needs system deps
sudo apt-get install -y --no-install-recommends \
    libnss3 libnspr4 libatk1.0-0 libatk-bridge2.0-0 \
    libcups2 libdrm2 libxkbcommon0 libxcomposite1 \
    libxdamage1 libxfixes3 libxrandr2 libgbm1 libasound2 \
    libpango-1.0-0 libcairo2 libatspi2.0-0 2>/dev/null || true
$VENV_DIR/bin/playwright install chromium 2>&1 | tail -3
ok "Chromium installed"

# ── Create required directories ───────────────────────────────────────────────
DATA_ROOT="${SIP_HOST_DATA_ROOT:-/mnt/stockdata}"
LOG_DIR="$DATA_ROOT/logs"
SCREENER_DIR="${SIP_SCREENER_DIR:-$DATA_ROOT/market-data/screener}"

# Create dirs if missing (use sudo only if needed)
for dir in "$LOG_DIR" "$SCREENER_DIR"; do
    if [ ! -d "$dir" ]; then
        if sudo mkdir -p "$dir" 2>/dev/null; then
            sudo chown "$(id -u):$(id -g)" "$dir"
            ok "Created $dir"
        else
            mkdir -p "$dir" || warn "Could not create $dir — run: sudo mkdir -p $dir && sudo chown $USER:$USER $dir"
        fi
    fi
done

# ── Add cron job (every hour at :15) ─────────────────────────────────────────
CRON_CMD="15 * * * * cd $REPO_ROOT && $PY scripts/screener_scheduled_download.py --batch-only >> $LOG_DIR/screener_download.log 2>&1"

# Remove old entry if exists
crontab -l 2>/dev/null | grep -v "screener_scheduled_download" | crontab - 2>/dev/null || true

# Add new entry
(crontab -l 2>/dev/null; echo "$CRON_CMD") | crontab -
ok "Cron job added (runs every hour at :15)"

# ── Show current crontab ──────────────────────────────────────────────────────
echo ""
echo "Current crontab:"
crontab -l | grep -v "^#" | grep -v "^$" || echo "  (empty)"
echo ""

# ── Show initial status ───────────────────────────────────────────────────────
info "Current download progress:"
$PY "$REPO_ROOT/scripts/screener_scheduled_download.py" --status

echo ""
echo "════════════════════════════════════════════════════════"
echo "  Setup complete!"
echo ""
echo "  Downloads 4-5 stocks every hour at :15 past the hour."
echo ""
echo "  Commands:"
echo "    # Check progress"
echo "    $PY scripts/screener_scheduled_download.py --status"
echo ""
echo "    # Run a batch right now"
echo "    $PY scripts/screener_scheduled_download.py --batch-only"
echo ""
echo "    # Watch the log"
echo "    tail -f $LOG_DIR/screener_download.log"
echo ""
echo "    # Download specific stocks now"
echo "    $PY scripts/screener_scheduled_download.py --symbols TCS,RELIANCE --batch-only"
echo ""
echo "    # Reset and start over (run quarterly)"
echo "    $PY scripts/screener_scheduled_download.py --reset"
echo "════════════════════════════════════════════════════════"

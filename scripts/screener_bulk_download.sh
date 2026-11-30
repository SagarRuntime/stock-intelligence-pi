#!/usr/bin/env bash
# ============================================================
# Screener.in Bulk Download — Monthly runner
# ============================================================
# Run this once a month (ideally after quarterly results):
#   Jan, Apr, Jul, Oct — after results season
#
# Usage:
#   ./scripts/screener_bulk_download.sh
#   ./scripts/screener_bulk_download.sh --force        # re-download all
#   ./scripts/screener_bulk_download.sh --dry-run      # see what would download
#   ./scripts/screener_bulk_download.sh --symbols TCS,RELIANCE,HDFCBANK
#
# Set credentials in .env or export before running:
#   export SCREENER_EMAIL=your@email.com
#   export SCREENER_PASSWORD=yourpassword
# ============================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

ok()   { echo -e "\e[32m[ok]\e[0m   $*"; }
info() { echo -e "\e[36m[..]\e[0m   $*"; }
warn() { echo -e "\e[33m[warn]\e[0m $*"; }
fail() { echo -e "\e[31m[FAIL]\e[0m $*" >&2; exit 1; }

# ── Load .env ─────────────────────────────────────────────────────────────────
if [ -f "$REPO_ROOT/.env" ]; then
    set -a; . "$REPO_ROOT/.env"; set +a
fi

# ── Check credentials ─────────────────────────────────────────────────────────
if [ -z "${SCREENER_EMAIL:-}" ] || [ -z "${SCREENER_PASSWORD:-}" ]; then
    echo ""
    echo "  Screener.in credentials not set."
    echo ""
    echo "  Option 1 — add to .env:"
    echo "    SCREENER_EMAIL=your@email.com"
    echo "    SCREENER_PASSWORD=yourpassword"
    echo ""
    echo "  Option 2 — export before running:"
    echo "    export SCREENER_EMAIL=your@email.com"
    echo "    export SCREENER_PASSWORD=yourpassword"
    echo "    ./scripts/screener_bulk_download.sh"
    echo ""
    echo "  Sign up free at: https://www.screener.in/register/"
    echo ""
    exit 1
fi

# ── Output directory ──────────────────────────────────────────────────────────
OUTPUT_DIR="${SIP_SCREENER_DIR:-/mnt/stockdata/market-data/screener}"
mkdir -p "$OUTPUT_DIR"

# ── Detect environment ────────────────────────────────────────────────────────
IN_DOCKER=0
ON_PI=0
[ -f /.dockerenv ] && IN_DOCKER=1
[ "$(uname -m)" = "aarch64" ] && ON_PI=1

info "Output directory: $OUTPUT_DIR"
info "Platform: $(uname -m) | Docker: $IN_DOCKER | Pi: $ON_PI"

# ── Install dependencies ──────────────────────────────────────────────────────
info "Checking Python dependencies..."

# Detect Python
if command -v python3 >/dev/null 2>&1; then
    PY=python3
elif command -v python >/dev/null 2>&1; then
    PY=python
else
    fail "Python not found. Install python3."
fi

# Install playwright if not present
if ! $PY -c "import playwright" 2>/dev/null; then
    info "Installing playwright..."
    $PY -m pip install -q playwright requests
    $PY -m playwright install chromium --with-deps 2>&1 | tail -5
    ok "playwright installed"
else
    ok "playwright already installed"
fi

# ── Run the download ──────────────────────────────────────────────────────────
echo ""
echo "════════════════════════════════════════════════════════"
echo "  Starting Screener.in bulk download"
echo "  $(date '+%Y-%m-%d %H:%M:%S')"
echo "════════════════════════════════════════════════════════"
echo ""

$PY "$SCRIPT_DIR/screener_bulk_download.py" \
    --output "$OUTPUT_DIR" \
    "$@"

# ── Update .env if needed ─────────────────────────────────────────────────────
if ! grep -q "SIP_SCREENER_DIR" "$REPO_ROOT/.env" 2>/dev/null; then
    echo "SIP_SCREENER_DIR=$OUTPUT_DIR" >> "$REPO_ROOT/.env"
    ok "Added SIP_SCREENER_DIR to .env"
fi

# ── Trigger re-ingestion on the Pi ───────────────────────────────────────────
echo ""
info "Triggering fundamentals re-ingestion..."
if command -v docker >/dev/null 2>&1 && docker compose -f "$REPO_ROOT/docker-compose.pi.yml" ps 2>/dev/null | grep -q "running"; then
    # Queue financial_result_sync jobs for all instruments
    docker compose -f "$REPO_ROOT/docker-compose.pi.yml" --env-file "$REPO_ROOT/.env" \
        exec -T backend python3 - <<'PY' 2>/dev/null || warn "Could not queue jobs (API may not be running)"
import sys; sys.path.insert(0, '/app')
from database.session import make_engine, session_factory
from backend.services.jobs import enqueue
from sqlalchemy import text
engine = make_engine()
S = session_factory(engine)
with S() as s:
    ids = [r[0] for r in s.execute(text("SELECT id FROM instruments WHERE listing_status='LISTED' AND instrument_type='EQUITY'"))]
    n = 0
    for iid in ids:
        if enqueue(s, 'financial_result_sync', entity_id=iid, priority=200, dedupe_key=f'screener:{iid}'):
            n += 1
    s.commit()
    print(f"Queued {n} financial_result_sync jobs")
PY
    ok "Ingestion jobs queued — check dashboard Job monitor"
else
    warn "Docker not running — start the Pi stack first, then the data will be ingested automatically"
fi

echo ""
echo "════════════════════════════════════════════════════════"
echo "  Done! Files saved to: $OUTPUT_DIR"
echo "  Run again next month after quarterly results."
echo "  Suggested schedule: Jan 15, Apr 15, Jul 15, Oct 15"
echo "════════════════════════════════════════════════════════"
echo ""

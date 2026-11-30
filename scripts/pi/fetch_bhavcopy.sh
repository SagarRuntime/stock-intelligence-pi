#!/usr/bin/env bash
# ============================================================
# Fetch NSE + BSE bhavcopy directly on the Pi (not in Docker)
# Runs as a cron job, saves CSVs, then tells the worker to ingest
#
# Cron (add via: crontab -e):
#   30 16 * * 1-5  ~/stock-intelligence-pi/scripts/pi/fetch_bhavcopy.sh
# ============================================================
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
[ -f "$REPO_ROOT/.env" ] && { set -a; . "$REPO_ROOT/.env"; set +a; }

DATA_ROOT="${SIP_HOST_DATA_ROOT:-/mnt/stockdata}"
CACHE_DIR="$DATA_ROOT/cache/bhavcopy"
mkdir -p "$CACHE_DIR"

DATE="${1:-$(date +%Y%m%d)}"
YEAR="${DATE:0:4}"
MONTH="${DATE:4:2}"
DAY="${DATE:6:2}"

# Month name for NSE URL
MONTHS=(JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC)
MON="${MONTHS[$((10#$MONTH - 1))]}"

ok()   { echo "[ok]   $*"; }
info() { echo "[..]   $*"; }
warn() { echo "[warn] $*"; }

# ── NSE Bhavcopy ──────────────────────────────────────────────────────────────
NSE_FILE="$CACHE_DIR/NSE_${DATE}.csv"
if [ ! -f "$NSE_FILE" ]; then
    info "Downloading NSE bhavcopy for $DATE..."
    # Try multiple URL formats
    URLS=(
        "https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_${DATE}_F_0000.csv.zip"
        "https://nsearchives.nseindia.com/archives/equities/bhavcopy/cm${DAY}${MON}${YEAR}bhav.csv.zip"
        "https://www1.nseindia.com/content/historical/EQUITIES/${YEAR}/${MON}/cm${DAY}${MON}${YEAR}bhav.csv.zip"
    )
    DOWNLOADED=0
    for URL in "${URLS[@]}"; do
        if curl -fsSL \
            -H "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36" \
            -H "Referer: https://www.nseindia.com/" \
            -H "Accept: text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8" \
            --connect-timeout 15 --max-time 60 \
            -o "/tmp/nse_bhav_${DATE}.zip" "$URL" 2>/dev/null; then
            # Extract CSV
            if unzip -p "/tmp/nse_bhav_${DATE}.zip" "*.csv" > "$NSE_FILE" 2>/dev/null || \
               unzip -p "/tmp/nse_bhav_${DATE}.zip" > "$NSE_FILE" 2>/dev/null; then
                SIZE=$(wc -l < "$NSE_FILE")
                ok "NSE bhavcopy: $SIZE rows saved to $NSE_FILE"
                rm -f "/tmp/nse_bhav_${DATE}.zip"
                DOWNLOADED=1
                break
            fi
        fi
    done
    [ $DOWNLOADED -eq 0 ] && warn "NSE bhavcopy not available for $DATE (holiday or weekend?)"
else
    ok "NSE bhavcopy already cached: $NSE_FILE"
fi

# ── BSE Bhavcopy ──────────────────────────────────────────────────────────────
BSE_FILE="$CACHE_DIR/BSE_${DATE}.csv"
if [ ! -f "$BSE_FILE" ]; then
    info "Downloading BSE bhavcopy for $DATE..."
    BSE_DATE="${DAY}${MONTH}${YEAR:2:2}"
    BSE_URL="https://www.bseindia.com/download/BhavCopy/Equity/EQ${BSE_DATE}_CSV.ZIP"
    if curl -fsSL \
        -H "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36" \
        -H "Referer: https://www.bseindia.com/" \
        --connect-timeout 15 --max-time 60 \
        -o "/tmp/bse_bhav_${DATE}.zip" "$BSE_URL" 2>/dev/null; then
        if unzip -p "/tmp/bse_bhav_${DATE}.zip" "*.csv" > "$BSE_FILE" 2>/dev/null || \
           unzip -p "/tmp/bse_bhav_${DATE}.zip" > "$BSE_FILE" 2>/dev/null; then
            SIZE=$(wc -l < "$BSE_FILE")
            ok "BSE bhavcopy: $SIZE rows saved to $BSE_FILE"
            rm -f "/tmp/bse_bhav_${DATE}.zip"
        fi
    else
        warn "BSE bhavcopy not available for $DATE"
    fi
else
    ok "BSE bhavcopy already cached: $BSE_FILE"
fi

# ── NSE Delivery Data ─────────────────────────────────────────────────────────
MTO_FILE="$CACHE_DIR/NSE_MTO_${DATE}.dat"
if [ ! -f "$MTO_FILE" ]; then
    info "Downloading NSE delivery data for $DATE..."
    MTO_URL="https://nsearchives.nseindia.com/archives/equities/mto/MTO_${DAY}${MONTH}${YEAR}.DAT"
    if curl -fsSL \
        -H "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36" \
        -H "Referer: https://www.nseindia.com/" \
        --connect-timeout 15 --max-time 30 \
        -o "$MTO_FILE" "$MTO_URL" 2>/dev/null; then
        SIZE=$(wc -l < "$MTO_FILE")
        ok "NSE delivery data: $SIZE rows"
    else
        warn "NSE delivery data not available for $DATE"
    fi
fi

# ── Tell the Pi worker to ingest ──────────────────────────────────────────────
if [ -f "$NSE_FILE" ] || [ -f "$BSE_FILE" ]; then
    info "Triggering bhavcopy ingestion..."
    curl -s -X POST http://localhost:8000/api/jobs \
        -H "Content-Type: application/json" \
        -d "{\"job_type\":\"bhavcopy_ingest\",\"priority\":10,\"input_ref\":{\"date\":\"$DATE\",\"nse_file\":\"$NSE_FILE\",\"bse_file\":\"$BSE_FILE\",\"mto_file\":\"$MTO_FILE\"}}" \
        2>/dev/null && ok "Ingestion job queued" || warn "Could not queue job (API not running?)"
fi

echo ""
echo "Done: $(date)"
echo "Files in cache: $(ls $CACHE_DIR | wc -l)"

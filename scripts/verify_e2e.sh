#!/usr/bin/env bash
# Stock Intelligence Pi — end-to-end verification script.
# Run on the Pi after setup:  ./scripts/verify_e2e.sh
#
# Checks the full stack and prints PASS/FAIL for each item.
# Exits 0 if all checks pass, 1 if any fail.

set -euo pipefail

COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.pi.yml}"
ENV_FILE="${ENV_FILE:-.env}"
PASS=0
FAIL=0

GREEN='\033[0;32m'; RED='\033[0;31m'; YELLOW='\033[1;33m'; CYAN='\033[0;36m'; NC='\033[0m'

check_pass() { echo -e "  ${GREEN}[PASS]${NC} $1"; ((PASS++)); }
check_fail() { echo -e "  ${RED}[FAIL]${NC} $1"; ((FAIL++)); }
check_warn() { echo -e "  ${YELLOW}[WARN]${NC} $1"; }
section()    { echo -e "\n${CYAN}── $1 ──${NC}"; }

# Load .env for SIP_SCREENER_DIR etc.
if [ -f "$ENV_FILE" ]; then
    set -a; source "$ENV_FILE" 2>/dev/null || true; set +a
fi

POSTGRES_DB="${POSTGRES_DB:-stockintel}"
API_PORT="${SIP_API_PORT:-8000}"
API_URL="http://localhost:${API_PORT}"

echo ""
echo -e "${CYAN}╔══════════════════════════════════════════════════════════╗${NC}"
echo -e "${CYAN}║   Stock Intelligence Pi — End-to-End Verification       ║${NC}"
echo -e "${CYAN}╚══════════════════════════════════════════════════════════╝${NC}"
echo ""

# ── 1. PostgreSQL healthy ─────────────────────────────────────────────────────
section "1. PostgreSQL"
if docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" exec -T postgres \
    pg_isready -U postgres -d "$POSTGRES_DB" -q 2>/dev/null; then
    check_pass "PostgreSQL is healthy"
else
    check_fail "PostgreSQL is not ready (check: docker compose logs postgres)"
fi

# ── 2. Backend API responding ─────────────────────────────────────────────────
section "2. Backend API"
HTTP_CODE=$(curl -s -o /dev/null -w "%{http_code}" "${API_URL}/api/health" 2>/dev/null || echo "000")
if [ "$HTTP_CODE" = "200" ]; then
    check_pass "Backend API responding at ${API_URL}"
else
    check_fail "Backend API not responding (HTTP $HTTP_CODE) — check: docker compose logs backend"
fi

# ── 3. Pi worker running + heartbeat recent ───────────────────────────────────
section "3. Pi Worker"
WORKER_RUNNING=$(docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" ps --status running pi-worker 2>/dev/null | grep -c "pi-worker" || echo "0")
if [ "$WORKER_RUNNING" -gt 0 ]; then
    check_pass "Pi worker container is running"
else
    check_fail "Pi worker container is not running — check: docker compose logs pi-worker"
fi

# Check heartbeat in DB (worker_heartbeats table, last seen < 5 min)
HEARTBEAT=$(docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" exec -T postgres \
    psql -U postgres -d "$POSTGRES_DB" -tAc \
    "SELECT count(*) FROM worker_heartbeats WHERE last_seen > now() - interval '5 minutes'" \
    2>/dev/null || echo "0")
HEARTBEAT=$(echo "$HEARTBEAT" | tr -d '[:space:]')
if [ "${HEARTBEAT:-0}" -gt 0 ]; then
    check_pass "Worker heartbeat is recent (last < 5 min)"
else
    check_warn "No recent worker heartbeat — worker may still be starting up"
fi

# ── 4. At least 1 instrument in DB ───────────────────────────────────────────
section "4. Instruments"
INST_COUNT=$(docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" exec -T postgres \
    psql -U postgres -d "$POSTGRES_DB" -tAc \
    "SELECT count(*) FROM instruments WHERE listing_status='LISTED'" \
    2>/dev/null || echo "0")
INST_COUNT=$(echo "$INST_COUNT" | tr -d '[:space:]')
if [ "${INST_COUNT:-0}" -gt 0 ]; then
    check_pass "Instruments in DB: $INST_COUNT"
else
    check_fail "No instruments found — run instrument_sync job"
fi

# ── 5. At least 1 candle in DB ───────────────────────────────────────────────
section "5. Price Data"
CANDLE_COUNT=$(docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" exec -T postgres \
    psql -U postgres -d "$POSTGRES_DB" -tAc \
    "SELECT count(*) FROM candles WHERE timeframe='1d'" \
    2>/dev/null || echo "0")
CANDLE_COUNT=$(echo "$CANDLE_COUNT" | tr -d '[:space:]')
if [ "${CANDLE_COUNT:-0}" -gt 0 ]; then
    check_pass "Daily candles in DB: $CANDLE_COUNT"
else
    check_fail "No candles found — run historical_price_download jobs"
fi

# ── 6. At least 1 zone computed ──────────────────────────────────────────────
section "6. Analysis (S/R Zones)"
ZONE_COUNT=$(docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" exec -T postgres \
    psql -U postgres -d "$POSTGRES_DB" -tAc \
    "SELECT count(*) FROM sr_zones" \
    2>/dev/null || echo "0")
ZONE_COUNT=$(echo "$ZONE_COUNT" | tr -d '[:space:]')
if [ "${ZONE_COUNT:-0}" -gt 0 ]; then
    check_pass "S/R zones computed: $ZONE_COUNT"
else
    check_fail "No S/R zones found — run support_calculation jobs"
fi

# ── 7. Screener files ─────────────────────────────────────────────────────────
section "7. Screener Files"
SCREENER_DIR="${SIP_SCREENER_DIR:-/data/market-data/screener}"
# Check inside the container
SCREENER_FILES=$(docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" exec -T pi-worker \
    sh -c "ls ${SCREENER_DIR}/*.xlsx ${SCREENER_DIR}/*.xls 2>/dev/null | wc -l" \
    2>/dev/null || echo "0")
SCREENER_FILES=$(echo "$SCREENER_FILES" | tr -d '[:space:]')
if [ "${SCREENER_FILES:-0}" -gt 0 ]; then
    check_pass "Screener Excel files found: $SCREENER_FILES in $SCREENER_DIR"
else
    check_warn "No Screener Excel files in $SCREENER_DIR (optional — copy .xlsx files to enable fundamentals)"
fi

# ── 8. News fetch working ─────────────────────────────────────────────────────
section "8. News"
NEWS_COUNT=$(docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" exec -T postgres \
    psql -U postgres -d "$POSTGRES_DB" -tAc \
    "SELECT count(*) FROM news_items WHERE published_at > now() - interval '7 days'" \
    2>/dev/null || echo "0")
NEWS_COUNT=$(echo "$NEWS_COUNT" | tr -d '[:space:]')
if [ "${NEWS_COUNT:-0}" -gt 0 ]; then
    check_pass "Recent news items (last 7d): $NEWS_COUNT"
else
    check_warn "No recent news — news_fetch may not have run yet (runs every 30 min)"
fi

# ── 9. Bhavcopy cache ────────────────────────────────────────────────────────
section "9. Bhavcopy Cache"
BHAVCOPY_FILES=$(docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" exec -T pi-worker \
    sh -c "ls /data/bhavcopy/*.zip /data/bhavcopy/*.csv 2>/dev/null | wc -l" \
    2>/dev/null || echo "0")
BHAVCOPY_FILES=$(echo "$BHAVCOPY_FILES" | tr -d '[:space:]')
if [ "${BHAVCOPY_FILES:-0}" -gt 0 ]; then
    check_pass "Bhavcopy cache files: $BHAVCOPY_FILES"
else
    check_warn "No bhavcopy cache files yet (populated after first EOD run)"
fi

# ── 10. Disk space ────────────────────────────────────────────────────────────
section "10. Disk Space"
DATA_ROOT="${SIP_HOST_DATA_ROOT:-/mnt/stockdata}"
if [ -d "$DATA_ROOT" ]; then
    FREE_GB=$(df -BG "$DATA_ROOT" | awk 'NR==2 {gsub("G",""); print $4}')
    USED_PCT=$(df "$DATA_ROOT" | awk 'NR==2 {print $5}' | tr -d '%')
    if [ "${FREE_GB:-0}" -ge 5 ]; then
        check_pass "Disk space OK: ${FREE_GB}GB free (${USED_PCT}% used) on $DATA_ROOT"
    else
        check_fail "Low disk space: only ${FREE_GB}GB free on $DATA_ROOT (need ≥5GB)"
    fi
else
    check_warn "Data root $DATA_ROOT not found — check SIP_HOST_DATA_ROOT in .env"
fi

# ── Summary ───────────────────────────────────────────────────────────────────
echo ""
echo -e "${CYAN}══════════════════════════════════════════════════════════${NC}"
TOTAL=$((PASS + FAIL))
echo -e "  Results: ${GREEN}${PASS} PASS${NC} / ${RED}${FAIL} FAIL${NC} (out of $TOTAL checks)"
echo ""
if [ "$FAIL" -eq 0 ]; then
    echo -e "  ${GREEN}✓ READY${NC} — Stack is fully operational"
    echo ""
    exit 0
else
    echo -e "  ${RED}✗ NOT READY${NC} — $FAIL check(s) failed. See details above."
    echo ""
    echo "  Troubleshoot:"
    echo "    docker compose -f $COMPOSE_FILE logs --tail=50"
    echo "    docker compose -f $COMPOSE_FILE ps"
    echo ""
    exit 1
fi

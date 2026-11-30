#!/usr/bin/env bash
# =============================================================================
# scripts/update_data_sources.sh
# Updates Stock Intelligence Pi to use maximum real-world data sources.
#
# Run on the Raspberry Pi (or any Docker host):
#   chmod +x scripts/update_data_sources.sh
#   ./scripts/update_data_sources.sh
#
# What it does:
#   1. Detects Pi vs PC environment
#   2. Pulls latest git changes
#   3. Adds new .env variables (never overwrites existing values)
#   4. pip-installs yfinance inside the running backend container
#   5. Rebuilds Docker images only if needed
#   6. Runs database migrations
#   7. Restarts services
#   8. Shows a summary of active data sources
# =============================================================================
set -euo pipefail

# --------------------------------------------------------------------------- colours
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; CYAN='\033[0;36m'; NC='\033[0m'
info()    { echo -e "${CYAN}[INFO]${NC}  $*"; }
ok()      { echo -e "${GREEN}[OK]${NC}    $*"; }
warn()    { echo -e "${YELLOW}[WARN]${NC}  $*"; }
error()   { echo -e "${RED}[ERROR]${NC} $*" >&2; }
die()     { error "$*"; exit 1; }

# --------------------------------------------------------------------------- detect environment
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${PROJECT_ROOT}"

IS_PI=false
COMPOSE_FILE="docker-compose.pi.yml"
if grep -qiE "raspberry|bcm2|armv[78]" /proc/cpuinfo 2>/dev/null || \
   [[ "$(uname -m)" =~ ^(armv7l|aarch64)$ ]]; then
    IS_PI=true
    info "Detected: Raspberry Pi"
else
    COMPOSE_FILE="docker-compose.tower.yml"
    info "Detected: PC / Tower (using ${COMPOSE_FILE})"
fi

# Use override compose file if it exists
if [[ -f "docker-compose.override.yml" ]]; then
    COMPOSE_ARGS="-f ${COMPOSE_FILE} -f docker-compose.override.yml"
else
    COMPOSE_ARGS="-f ${COMPOSE_FILE}"
fi

DOCKER_COMPOSE="docker compose ${COMPOSE_ARGS}"

# --------------------------------------------------------------------------- 1. git pull
info "Step 1/8 – Pulling latest code from git..."
if git remote get-url origin &>/dev/null; then
    git fetch --quiet origin
    LOCAL=$(git rev-parse HEAD)
    REMOTE=$(git rev-parse @{u} 2>/dev/null || echo "")
    if [[ -n "${REMOTE}" && "${LOCAL}" != "${REMOTE}" ]]; then
        git pull --rebase --quiet origin "$(git branch --show-current)"
        ok "Code updated to $(git rev-parse --short HEAD)"
    else
        ok "Already up to date ($(git rev-parse --short HEAD))"
    fi
else
    warn "No git remote configured – skipping pull"
fi

# --------------------------------------------------------------------------- 2. .env setup
ENV_FILE="${PROJECT_ROOT}/.env"
ENV_EXAMPLE="${PROJECT_ROOT}/.env.example"

if [[ ! -f "${ENV_FILE}" ]]; then
    warn ".env not found – creating from .env.example"
    cp "${ENV_EXAMPLE}" "${ENV_FILE}"
    chmod 600 "${ENV_FILE}"
    ok "Created .env (review and fill in secrets before production use)"
fi

info "Step 2/8 – Adding new .env variables (existing values preserved)..."

# Helper: add a variable to .env only if it is not already present
add_env_var() {
    local key="$1"
    local default_val="$2"
    local comment="$3"
    if ! grep -qE "^${key}=" "${ENV_FILE}" 2>/dev/null; then
        echo "" >> "${ENV_FILE}"
        [[ -n "${comment}" ]] && echo "# ${comment}" >> "${ENV_FILE}"
        echo "${key}=${default_val}" >> "${ENV_FILE}"
        info "  Added: ${key}=${default_val}"
    fi
}

add_env_var "SIP_USE_MULTI_SOURCE"      "true"  "Combine all free providers (NSE+BSE+yfinance)"
add_env_var "SIP_YFINANCE_ENABLED"      "true"  "Use yfinance as EOD fallback (pip install yfinance)"
add_env_var "SIP_NSE_OFFICIAL_ENABLED"  "true"  "Use NSE official bhavcopy+delivery+index endpoints"
add_env_var "SIP_BSE_OFFICIAL_ENABLED"  "true"  "Use BSE official bhavcopy+corporate actions"
add_env_var "SIP_SCREENER_EXCEL_DIR"    "/data/market-data/screener" \
    "Screener.in Excel exports dir (one .xlsx per company)"

ok ".env variables up to date"

# --------------------------------------------------------------------------- 3. install Python packages
info "Step 3/8 – Installing/upgrading Python packages..."

# Install yfinance inside the running backend container (non-blocking if container not up)
BACKEND_CONTAINER=$(${DOCKER_COMPOSE} ps -q backend 2>/dev/null | head -1 || true)
if [[ -n "${BACKEND_CONTAINER}" ]]; then
    info "  Installing yfinance inside backend container..."
    docker exec "${BACKEND_CONTAINER}" pip install --quiet --upgrade yfinance || \
        warn "  yfinance install failed inside container (will retry on next rebuild)"
else
    warn "  Backend container not running – yfinance will be installed on next build"
fi

# Also install locally if we're in a venv
if [[ -n "${VIRTUAL_ENV:-}" ]]; then
    pip install --quiet --upgrade yfinance
    ok "  yfinance installed in local venv"
fi

# --------------------------------------------------------------------------- 4. check if rebuild needed
info "Step 4/8 – Checking if Docker images need rebuilding..."

NEEDS_REBUILD=false
# Rebuild if requirements.txt changed since last image build
if git diff --name-only HEAD~1 HEAD 2>/dev/null | grep -qE "requirements.*\.txt|Dockerfile|docker/"; then
    NEEDS_REBUILD=true
    info "  requirements.txt or Dockerfile changed – rebuild needed"
fi

REBUILD_FLAG="${1:-}"  # pass --rebuild to force
if [[ "${REBUILD_FLAG}" == "--rebuild" || "${REBUILD_FLAG}" == "--no-cache" ]]; then
    NEEDS_REBUILD=true
    info "  --rebuild flag passed – forcing rebuild"
fi

if [[ "${NEEDS_REBUILD}" == "true" ]]; then
    info "  Rebuilding Docker images..."
    if [[ "${REBUILD_FLAG}" == "--no-cache" ]]; then
        ${DOCKER_COMPOSE} build --no-cache --pull
    else
        ${DOCKER_COMPOSE} build --pull
    fi
    ok "Docker images rebuilt"
else
    ok "Docker images up to date (pass --rebuild to force)"
fi

# --------------------------------------------------------------------------- 5. run migrations
info "Step 5/8 – Running database migrations..."
if ${DOCKER_COMPOSE} ps postgres 2>/dev/null | grep -q "running\|Up"; then
    ${DOCKER_COMPOSE} run --rm --no-deps backend \
        python -m alembic upgrade head 2>&1 | tail -5 || \
        warn "Migration failed or already at head"
    ok "Migrations complete"
else
    warn "PostgreSQL not running – skipping migrations (run manually after starting services)"
fi

# --------------------------------------------------------------------------- 6. restart services
info "Step 6/8 – Restarting services..."
${DOCKER_COMPOSE} up -d --remove-orphans
ok "Services restarted"

# --------------------------------------------------------------------------- 7. wait for health
info "Step 7/8 – Waiting for backend to become healthy..."
MAX_WAIT=60
WAITED=0
while [[ ${WAITED} -lt ${MAX_WAIT} ]]; do
    STATUS=$(${DOCKER_COMPOSE} ps backend 2>/dev/null | grep -oE "healthy|unhealthy|starting" | head -1 || true)
    if [[ "${STATUS}" == "healthy" ]]; then
        ok "Backend is healthy"
        break
    fi
    sleep 3
    WAITED=$((WAITED + 3))
done
if [[ ${WAITED} -ge ${MAX_WAIT} ]]; then
    warn "Backend health check timed out – check logs: ${DOCKER_COMPOSE} logs backend"
fi

# --------------------------------------------------------------------------- 8. summary
info "Step 8/8 – Data source summary"
echo ""
echo -e "${CYAN}╔══════════════════════════════════════════════════════════╗${NC}"
echo -e "${CYAN}║         Stock Intelligence Pi – Data Sources Active      ║${NC}"
echo -e "${CYAN}╚══════════════════════════════════════════════════════════╝${NC}"

_env_val() { grep -E "^$1=" "${ENV_FILE}" 2>/dev/null | cut -d= -f2- | tr -d '"' || echo ""; }
_is_on()   { local v; v=$(_env_val "$1"); [[ "${v,,}" == "true" || "${v}" == "1" ]]; }
_is_set()  { local v; v=$(_env_val "$1"); [[ -n "${v}" && "${v}" != "CHANGE_ME" ]]; }

_status() {
    local label="$1"; local on="$2"
    if [[ "${on}" == "true" ]]; then
        echo -e "  ${GREEN}✔${NC}  ${label}"
    else
        echo -e "  ${RED}✘${NC}  ${label}"
    fi
}

PROVIDER=$(_env_val "SIP_PROVIDER")
echo -e "  Primary provider : ${YELLOW}${PROVIDER:-demo}${NC}"
echo ""

_is_on  "SIP_USE_MULTI_SOURCE"     && MS="true" || MS="false"
_is_on  "SIP_NSE_OFFICIAL_ENABLED" && NSE="true" || NSE="false"
_is_on  "SIP_BSE_OFFICIAL_ENABLED" && BSE="true" || BSE="false"
_is_on  "SIP_YFINANCE_ENABLED"     && YF="true"  || YF="false"
_is_set "SIP_ANGEL_API_KEY"        && AO="true"  || AO="false"
_is_set "SIP_UPSTOX_ACCESS_TOKEN"  && UP="true"  || UP="false"
_is_set "SIP_KITE_ACCESS_TOKEN"    && KT="true"  || KT="false"

_status "Multi-source aggregator (SIP_USE_MULTI_SOURCE)"  "${MS}"
_status "NSE Official – bhavcopy + delivery + index       (free)" "${NSE}"
_status "BSE Official – bhavcopy + corp actions           (free)" "${BSE}"
_status "yfinance – Yahoo Finance EOD fallback            (free)" "${YF}"
_status "Angel One SmartAPI                               (broker)" "${AO}"
_status "Upstox API v2                                    (broker)" "${UP}"
_status "Zerodha Kite Connect                             (broker)" "${KT}"

echo ""
SCREENER_DIR=$(_env_val "SIP_SCREENER_EXCEL_DIR")
if [[ -n "${SCREENER_DIR}" ]]; then
    XLSX_COUNT=$(find "${SCREENER_DIR}" -name "*.xlsx" 2>/dev/null | wc -l || echo 0)
    echo -e "  Screener.in Excel files : ${YELLOW}${XLSX_COUNT}${NC} in ${SCREENER_DIR}"
fi

echo ""
echo -e "${CYAN}Logs:${NC}  ${DOCKER_COMPOSE} logs -f backend"
echo -e "${CYAN}Shell:${NC} ${DOCKER_COMPOSE} exec backend bash"
echo ""
ok "Update complete!"

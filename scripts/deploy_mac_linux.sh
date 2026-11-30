#!/usr/bin/env bash
# ============================================================
# Stock Intelligence Pi - macOS / Linux Setup & Deploy Script
# ============================================================
# Prerequisites:
#   macOS : Docker Desktop  https://www.docker.com/products/docker-desktop/
#           git, python3    (brew install git python3)
#   Linux : Docker Engine   https://docs.docker.com/engine/install/
#           git, python3    (sudo apt install -y git python3)
#
# Usage:
#   chmod +x scripts/deploy_mac_linux.sh
#   ./scripts/deploy_mac_linux.sh              # localhost only
#   ./scripts/deploy_mac_linux.sh --lan        # bind on LAN IP too
# ============================================================
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DATA_DIR="${SIP_DATA_DIR:-$HOME/stockdata}"
BIND_ADDR="127.0.0.1"
LAN_ACCESS=0

for arg in "$@"; do
  case "$arg" in
    --lan) LAN_ACCESS=1; BIND_ADDR="0.0.0.0" ;;
    --data=*) DATA_DIR="${arg#--data=}" ;;
  esac
done

ok()   { echo -e "\e[32m[ok]\e[0m   $*"; }
info() { echo -e "\e[36m[..]\e[0m   $*"; }
warn() { echo -e "\e[33m[warn]\e[0m $*"; }
fail() { echo -e "\e[31m[FAIL]\e[0m $*" >&2; exit 1; }

cd "$REPO_ROOT"

# ------------------------------------------------------------------
# 1. Prerequisites
# ------------------------------------------------------------------
info "Checking prerequisites..."
command -v docker  >/dev/null || fail "Docker not installed. https://docs.docker.com/get-docker/"
docker info >/dev/null 2>&1   || fail "Docker is not running. Start Docker Desktop first."
command -v git     >/dev/null || fail "Git not installed. brew install git / sudo apt install git"
command -v python3 >/dev/null || fail "Python3 not installed. brew install python3 / sudo apt install python3"
ok "Docker, Git and Python3 found"

# ------------------------------------------------------------------
# 2. Data directories
# ------------------------------------------------------------------
info "Creating data directories at $DATA_DIR ..."
for d in postgres documents market-data backups/daily backups/weekly logs export cache; do
    mkdir -p "$DATA_DIR/$d"
done
ok "Data directories ready"

# ------------------------------------------------------------------
# 3. .env file
# ------------------------------------------------------------------
if [ ! -f .env ]; then
    cp .env.example .env
    # macOS sed needs '' after -i; Linux sed does not — use python3 for portability
    python3 - "$DATA_DIR" "$BIND_ADDR" <<'PY'
import sys, re
data, bind = sys.argv[1], sys.argv[2]
p = ".env"; out = []
subs = {
    "SIP_HOST_DATA_ROOT": data,
    "SIP_BIND_ADDR": "0.0.0.0",  # bind all interfaces
    "SIP_PI_RAM_PROFILE": "8gb",
    "SIP_PROVIDER": "demo",
    "SIP_REQUIRE_STORAGE_MARKER": "false",
}
for line in open(p):
    for k, v in subs.items():
        if line.startswith(k + "="):
            line = f"{k}={v}\n"
            break
    out.append(line)
open(p, "w").write("".join(out))
PY
    ok ".env created"
else
    ok ".env already exists - skipping (delete it to regenerate)"
fi

# ------------------------------------------------------------------
# 4. Generate secrets
# ------------------------------------------------------------------
info "Generating secrets..."
python3 - <<'PY'
import re, secrets
p = ".env"; out = []; generated = {}
for line in open(p):
    m = re.match(r"^([A-Z_]+)=CHANGE_ME(\s*#.*)?$", line.rstrip("\n"))
    if m:
        val = secrets.token_urlsafe(32)[:32]
        generated[m.group(1)] = val
        line = f"{m.group(1)}={val}{m.group(2) or ''}\n"
    out.append(line)
open(p, "w").write("".join(out))
if generated:
    print("  Generated: " + ", ".join(generated.keys()))
PY
ok "Secrets ready"

ADMIN_PW=$(grep "^SIP_ADMIN_PASSWORD=" .env | cut -d= -f2 | sed 's/ *#.*//')
echo ""
echo "  *** Admin password: $ADMIN_PW ***"
echo "  (saved in .env - keep this file private)"
echo ""

# ------------------------------------------------------------------
# 5. Build images
# ------------------------------------------------------------------
info "Building Docker images (first run takes 3-5 minutes)..."
docker compose -f docker-compose.pi.yml --env-file .env build
ok "Images built"

# ------------------------------------------------------------------
# 6. Start PostgreSQL and wait
# ------------------------------------------------------------------
info "Starting PostgreSQL..."
docker compose -f docker-compose.pi.yml --env-file .env up -d postgres
for i in $(seq 1 30); do
    PG_ID=$(docker compose -f docker-compose.pi.yml --env-file .env ps -q postgres 2>/dev/null || true)
    HEALTH=$(docker inspect --format='{{.State.Health.Status}}' "$PG_ID" 2>/dev/null || true)
    [ "$HEALTH" = "healthy" ] && break
    sleep 3
done
[ "${HEALTH:-}" = "healthy" ] || fail "PostgreSQL did not become healthy after 90s. Check: docker compose -f docker-compose.pi.yml logs postgres"
ok "PostgreSQL healthy"

# ------------------------------------------------------------------
# 7. Run migrations
# ------------------------------------------------------------------
info "Running database migrations..."
docker compose -f docker-compose.pi.yml --env-file .env run --rm migrate
ok "Migrations applied"

# ------------------------------------------------------------------
# 8. Start all services
# ------------------------------------------------------------------
info "Starting backend, dashboard and worker..."
docker compose -f docker-compose.pi.yml --env-file .env up -d backend dashboard pi-worker

info "Waiting for backend to be ready..."
for i in $(seq 1 20); do
    curl -fsS http://127.0.0.1:8000/api/health >/dev/null 2>&1 && break
    sleep 3
done
curl -fsS http://127.0.0.1:8000/api/health >/dev/null 2>&1 \
    && ok "Backend healthy" \
    || warn "Backend not responding yet. Check: docker compose -f docker-compose.pi.yml logs backend"

# ------------------------------------------------------------------
# 9. Done
# ------------------------------------------------------------------
LAN_IP=$(hostname -I 2>/dev/null | awk '{print $1}' || ipconfig getifaddr en0 2>/dev/null || echo "your-lan-ip")
echo ""
echo "============================================================"
echo "  Stock Intelligence Pi is running!"
echo "============================================================"
echo "  Dashboard  : http://127.0.0.1:8501"
[ $LAN_ACCESS -eq 1 ] && echo "  LAN access : http://${LAN_IP}:8501"
echo "  API health : http://127.0.0.1:8000/api/health"
echo "  Username   : admin"
echo "  Password   : $ADMIN_PW"
echo ""
echo "  Useful commands:"
echo "    docker compose -f docker-compose.pi.yml logs -f        # live logs"
echo "    docker compose -f docker-compose.pi.yml ps             # service status"
echo "    docker compose -f docker-compose.pi.yml down           # stop all"
echo "    docker compose -f docker-compose.pi.yml up -d          # restart all"
echo ""
command -v open    >/dev/null && open    http://127.0.0.1:8501 || true
command -v xdg-open>/dev/null && xdg-open http://127.0.0.1:8501 2>/dev/null || true

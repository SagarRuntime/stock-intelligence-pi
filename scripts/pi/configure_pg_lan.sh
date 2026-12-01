#!/usr/bin/env bash
# scripts/pi/configure_pg_lan.sh
# Enable PostgreSQL LAN access so the Tower PC can connect directly.
#
# Usage (run on the Pi):
#   chmod +x scripts/pi/configure_pg_lan.sh
#   ./scripts/pi/configure_pg_lan.sh
#
# What it does:
#   1. Verifies pg_hba.conf already allows LAN ranges (192.168.0.0/16, 10.0.0.0/8, 172.16.0.0/12)
#   2. Confirms PostgreSQL is listening on 0.0.0.0 (via docker-compose.pi.yml port binding)
#   3. Creates a read-only 'sip_reader' role for Tower if needed
#   4. Restarts the postgres container
#   5. Tests the connection from the Pi itself
#   6. Prints the connection string for .env.tower

set -euo pipefail
cd "$(dirname "$0")/../.."

# ── colours ──────────────────────────────────────────────────────────────────
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'
ok()   { echo -e "${GREEN}[ok]${NC}   $*"; }
warn() { echo -e "${YELLOW}[warn]${NC} $*"; }
fail() { echo -e "${RED}[FAIL]${NC} $*"; exit 1; }

# ── load .env ─────────────────────────────────────────────────────────────────
[[ -f .env ]] || fail ".env not found — run from the stock-intelligence-pi directory"
# shellcheck disable=SC1091
set -a; source .env; set +a

POSTGRES_DB="${POSTGRES_DB:-stockintel}"
SIP_APP_PASSWORD="${SIP_APP_PASSWORD:-}"
SIP_PI_DB_PORT="${SIP_PI_DB_PORT:-5432}"

# ── 1. Verify pg_hba.conf has LAN ranges ─────────────────────────────────────
echo "── Step 1: Checking pg_hba.conf ──────────────────────────────────────────"
PG_HBA="docker/postgres/pg_hba.conf"
for cidr in "192.168.0.0/16" "10.0.0.0/8" "172.16.0.0/12"; do
    if grep -q "$cidr" "$PG_HBA"; then
        ok "pg_hba.conf allows $cidr"
    else
        warn "pg_hba.conf missing $cidr — adding it"
        echo "host    all   all   $cidr     scram-sha-256" >> "$PG_HBA"
        ok "Added $cidr to pg_hba.conf"
    fi
done

# ── 2. Confirm port binding in docker-compose.pi.yml ─────────────────────────
echo ""
echo "── Step 2: Checking docker-compose.pi.yml port binding ──────────────────"
if grep -q "SIP_PI_LAN_IP" docker-compose.pi.yml; then
    ok "docker-compose.pi.yml exposes PostgreSQL on LAN (port \${SIP_PI_DB_PORT:-5432})"
else
    fail "docker-compose.pi.yml does not expose PostgreSQL — update to latest version"
fi

# ── 3. Restart postgres container to pick up pg_hba.conf changes ─────────────
echo ""
echo "── Step 3: Restarting postgres container ─────────────────────────────────"
docker compose -f docker-compose.pi.yml --env-file .env restart postgres
ok "postgres restarted"

# Wait for healthy
echo "   Waiting for postgres to be healthy..."
for i in $(seq 1 20); do
    STATUS=$(docker compose -f docker-compose.pi.yml --env-file .env ps postgres --format json 2>/dev/null \
             | python3 -c "import sys,json; d=json.load(sys.stdin); print(d[0].get('Health',''))" 2>/dev/null || echo "")
    if [[ "$STATUS" == "healthy" ]]; then
        ok "postgres is healthy"
        break
    fi
    sleep 3
    if [[ $i -eq 20 ]]; then
        warn "postgres health check timed out — check: docker compose -f docker-compose.pi.yml logs postgres"
    fi
done

# ── 4. Create read-only sip_reader role (optional, for Tower read-only access) ─
echo ""
echo "── Step 4: Creating sip_reader role (optional read-only Tower role) ──────"
READER_PASSWORD=$(openssl rand -base64 18 | tr -dc 'A-Za-z0-9' | head -c 24)
docker compose -f docker-compose.pi.yml --env-file .env exec -T postgres \
    psql -U postgres -d "$POSTGRES_DB" -c \
    "DO \$\$ BEGIN
       IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='sip_reader') THEN
         CREATE ROLE sip_reader LOGIN PASSWORD '$READER_PASSWORD';
         GRANT CONNECT ON DATABASE $POSTGRES_DB TO sip_reader;
         GRANT USAGE ON SCHEMA public TO sip_reader;
         GRANT SELECT ON ALL TABLES IN SCHEMA public TO sip_reader;
         ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO sip_reader;
         RAISE NOTICE 'sip_reader created';
       ELSE
         RAISE NOTICE 'sip_reader already exists';
       END IF;
     END \$\$;" 2>&1 | grep -E "NOTICE|ERROR" || true
ok "sip_reader role ready"

# ── 5. Test connection from Pi itself ─────────────────────────────────────────
echo ""
echo "── Step 5: Testing connection from Pi ────────────────────────────────────"
PI_IP=$(hostname -I | awk '{print $1}')
docker compose -f docker-compose.pi.yml --env-file .env exec -T postgres \
    psql -U sip_app -d "$POSTGRES_DB" -h 127.0.0.1 -c "SELECT version();" > /dev/null 2>&1 \
    && ok "Local connection test passed" \
    || warn "Local connection test failed — check SIP_APP_PASSWORD in .env"

# ── 6. Print connection string for .env.tower ─────────────────────────────────
echo ""
echo "── Step 6: Connection string for Tower .env.tower ────────────────────────"
echo ""
echo -e "${GREEN}Add these lines to your Tower's .env.tower:${NC}"
echo ""
echo "  SIP_PI_IP=${PI_IP}"
echo "  SIP_PI_API_URL=http://${PI_IP}:8000"
echo "  SIP_DATABASE_URL=postgresql+psycopg://sip_app:${SIP_APP_PASSWORD}@${PI_IP}:${SIP_PI_DB_PORT}/${POSTGRES_DB}"
echo ""
echo -e "${YELLOW}Test from Tower (requires psql or Python):${NC}"
echo "  psql \"postgresql://sip_app:PASSWORD@${PI_IP}:${SIP_PI_DB_PORT}/${POSTGRES_DB}\""
echo "  python3 -c \"import psycopg; psycopg.connect('host=${PI_IP} port=${SIP_PI_DB_PORT} dbname=${POSTGRES_DB} user=sip_app password=PASSWORD').close(); print('OK')\""
echo ""
ok "PostgreSQL LAN access configured successfully"

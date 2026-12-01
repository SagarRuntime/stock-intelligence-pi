#!/usr/bin/env bash
# Run on Pi to get a worker token for the Tower
# Usage: ./scripts/pi/get_worker_token.sh
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
[ -f "$REPO_ROOT/.env" ] && { set -a; . "$REPO_ROOT/.env"; set +a; }

ADMIN_PW=$(grep "^SIP_ADMIN_PASSWORD=" "$REPO_ROOT/.env" | cut -d= -f2)
API="http://localhost:${SIP_API_PORT:-8000}"

echo "Getting admin token..."
TOKEN=$(curl -s -X POST "$API/api/auth/login" \
  -H "Content-Type: application/json" \
  -d "{\"username\":\"admin\",\"password\":\"$ADMIN_PW\"}" \
  | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('token','ERROR: '+str(d)))")

if [[ "$TOKEN" == ERROR* ]]; then
  echo "Login failed: $TOKEN"
  exit 1
fi

echo "Creating tower worker token..."
WORKER_TOKEN=$(curl -s -X POST "$API/api/auth/tokens?name=tower" \
  -H "Authorization: Bearer $TOKEN" \
  | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('token','ERROR: '+str(d)))")

echo ""
echo "============================================"
echo "  Tower Worker Token (copy this):"
echo "  $WORKER_TOKEN"
echo "============================================"
echo ""
echo "Add to Tower .env.tower:"
echo "  SIP_WORKER_API_TOKEN=$WORKER_TOKEN"

#!/usr/bin/env bash
# Worker health on the tower: container running + Pi reachable.  Works for Linux/WSL.
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
[ -f "$ROOT/.env.tower" ] && . "$ROOT/.env.tower"
state=$(docker compose -f "$ROOT/docker-compose.tower.yml" --env-file "$ROOT/.env.tower" ps --format '{{.State}}' 2>/dev/null | head -1)
echo "container: ${state:-not running}"
curl -fsS --max-time 5 "${SIP_PI_API_URL:-http://raspberrypi.local:8000}/api/health" >/dev/null && echo "Pi API: reachable" || echo "Pi API: UNREACHABLE (worker keeps retrying; the Pi is unaffected)"
[ "$state" = "running" ]

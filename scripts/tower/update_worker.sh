#!/usr/bin/env bash
# Update the tower worker. Stops gracefully first so any running job is released back to the queue.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"; cd "$ROOT"
git pull --ff-only
docker compose -f docker-compose.tower.yml --env-file .env.tower stop
docker compose -f docker-compose.tower.yml --env-file .env.tower up -d --build
"$ROOT/scripts/tower/worker_health.sh"

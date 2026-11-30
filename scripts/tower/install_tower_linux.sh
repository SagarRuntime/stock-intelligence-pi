#!/usr/bin/env bash
# Linux tower: install worker as a Docker Compose service that starts at boot and is restarted if it dies.
#   SIP_PI_API_URL=http://raspberrypi.local:8000 SIP_WORKER_API_TOKEN=sip_xxx ./install_tower_linux.sh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
: "${SIP_PI_API_URL:?set SIP_PI_API_URL}"; : "${SIP_WORKER_API_TOKEN:?create a token on the Pi: POST /api/auth/tokens?name=tower (admin)}"
"$ROOT/scripts/tower/check_gpu.sh" || echo "WARNING: GPU validation failed - the worker will run CPU-only."
umask 077
cat > "$ROOT/.env.tower" <<ENV
SIP_PI_API_URL=$SIP_PI_API_URL
SIP_WORKER_API_TOKEN=$SIP_WORKER_API_TOKEN
SIP_WORKER_NAME=${SIP_WORKER_NAME:-$(hostname)}
ENV
sudo tee /etc/systemd/system/stockintel-tower.service >/dev/null <<UNIT
[Unit]
Description=Stock Intelligence Pi tower worker
Requires=docker.service
After=docker.service network-online.target
Wants=network-online.target
[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory=$ROOT
ExecStart=/usr/bin/docker compose -f $ROOT/docker-compose.tower.yml --env-file $ROOT/.env.tower up -d --build
ExecStop=/usr/bin/docker compose -f $ROOT/docker-compose.tower.yml --env-file $ROOT/.env.tower stop
TimeoutStopSec=90
[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload && sudo systemctl enable --now stockintel-tower.service
echo "Installed. Check: $ROOT/scripts/tower/worker_health.sh"

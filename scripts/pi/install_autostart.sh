#!/usr/bin/env bash
# Install/reinstall the systemd auto-start service for Stock Intelligence Pi
# Run this if the stack doesn't come up after reboot
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
ok()   { echo -e "\e[32m[ok]\e[0m   $*"; }
info() { echo -e "\e[36m[..]\e[0m   $*"; }

[ -f "$REPO_ROOT/.env" ] && { set -a; . "$REPO_ROOT/.env"; set +a; }
DATA_ROOT="${SIP_HOST_DATA_ROOT:-/mnt/stockdata}"
MARKER=".stockdata_marker"

# Detect docker compose command
if docker compose version >/dev/null 2>&1; then
    DC="docker compose"
elif docker-compose version >/dev/null 2>&1; then
    DC="docker-compose"
else
    echo "docker compose not found"; exit 1
fi

sudo tee /etc/systemd/system/stockintel.service >/dev/null <<UNIT
[Unit]
Description=Stock Intelligence Pi
Requires=docker.service
After=docker.service network-online.target
Wants=network-online.target
RequiresMountsFor=$DATA_ROOT
ConditionPathExists=$DATA_ROOT/$MARKER

[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory=$REPO_ROOT
EnvironmentFile=$REPO_ROOT/.env
ExecStartPre=/usr/bin/mountpoint -q $DATA_ROOT
ExecStartPre=/bin/bash -c 'test -f $DATA_ROOT/$MARKER'
ExecStart=$DC -f $REPO_ROOT/docker-compose.pi.yml --env-file $REPO_ROOT/.env up -d --remove-orphans
ExecStop=$DC -f $REPO_ROOT/docker-compose.pi.yml --env-file $REPO_ROOT/.env stop
TimeoutStartSec=300
TimeoutStopSec=120
Restart=on-failure
RestartSec=30

[Install]
WantedBy=multi-user.target
UNIT

sudo systemctl daemon-reload
sudo systemctl enable stockintel.service
ok "stockintel.service installed and enabled"

# Also ensure docker starts after HDD mount
sudo mkdir -p /etc/systemd/system/docker.service.d
sudo tee /etc/systemd/system/docker.service.d/10-stockdata-mount.conf >/dev/null <<CONF
[Unit]
RequiresMountsFor=$DATA_ROOT
CONF
sudo systemctl daemon-reload
ok "Docker configured to wait for HDD mount"

# Verify fstab has nofail
if grep -q "$DATA_ROOT" /etc/fstab; then
    if grep "$DATA_ROOT" /etc/fstab | grep -q "nofail"; then
        ok "fstab has nofail (Pi boots even if HDD missing)"
    else
        echo "WARNING: fstab entry for $DATA_ROOT is missing 'nofail'"
        echo "Edit /etc/fstab and add 'nofail' to the options"
    fi
fi

echo ""
echo "Auto-start status:"
sudo systemctl status stockintel.service --no-pager | head -10
echo ""
ok "Done. Stack will auto-start on next reboot."
echo ""
echo "Test it now:"
echo "  sudo systemctl start stockintel.service"
echo "  sudo systemctl status stockintel.service"

#!/usr/bin/env bash
# ============================================================
# Stock Intelligence Pi - Raspberry Pi 4 Deploy Script
# ============================================================
# Run this ON the Raspberry Pi after:
#   1. Flashing Raspberry Pi OS Lite 64-bit (Bookworm)
#   2. Connecting the USB HDD
#   3. SSH-ing in: ssh pi@raspberrypi.local
#
# Usage:
#   curl -fsSL https://raw.githubusercontent.com/SagarRuntime/stock-intelligence-pi/main/scripts/deploy_rpi.sh | bash
#   OR after cloning:
#   chmod +x scripts/deploy_rpi.sh && ./scripts/deploy_rpi.sh
# ============================================================
set -euo pipefail

ok()   { echo -e "\e[32m[ok]\e[0m   $*"; }
info() { echo -e "\e[36m[..]\e[0m   $*"; }
warn() { echo -e "\e[33m[warn]\e[0m $*"; }
fail() { echo -e "\e[31m[FAIL]\e[0m $*" >&2; exit 1; }
ask()  { read -r -p "$1 [y/N] " ans; [ "${ans,,}" = "y" ]; }

# ------------------------------------------------------------------
# 0. Must run on a Pi (arm64)
# ------------------------------------------------------------------
ARCH=$(uname -m)
[ "$ARCH" = "aarch64" ] || { warn "Not running on aarch64 (got $ARCH). This script is for Raspberry Pi OS 64-bit."; ask "Continue anyway?" || exit 1; }
[ "$(id -u)" -ne 0 ] || fail "Run as a normal user (pi), not root. sudo is used internally."

REPO_DIR="$HOME/stock-intelligence-pi"
DATA_ROOT="/mnt/stockdata"
MARKER=".stockdata_marker"

# ------------------------------------------------------------------
# 1. System update + packages
# ------------------------------------------------------------------
info "Updating system packages..."
sudo apt-get update -qq
sudo apt-get install -y --no-install-recommends \
    git curl rsync wget unzip python3 python3-pip smartmontools \
    ca-certificates gnupg lsb-release
ok "System packages ready"

# ------------------------------------------------------------------
# 2. Install Docker (skip if already installed)
# ------------------------------------------------------------------
if command -v docker >/dev/null && docker compose version >/dev/null 2>&1; then
    ok "Docker already installed: $(docker --version)"
else
    info "Installing Docker Engine..."
    sudo install -m 0755 -d /etc/apt/keyrings
    curl -fsSL https://download.docker.com/linux/debian/gpg \
        | sudo gpg --dearmor --yes -o /etc/apt/keyrings/docker.gpg
    sudo chmod a+r /etc/apt/keyrings/docker.gpg
    echo "deb [arch=arm64 signed-by=/etc/apt/keyrings/docker.gpg] \
https://download.docker.com/linux/debian $(lsb_release -cs) stable" \
        | sudo tee /etc/apt/sources.list.d/docker.list >/dev/null
    sudo apt-get update -qq
    sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
    sudo usermod -aG docker "$(id -un)"
    # Keep logs small on SD card
    echo '{"log-driver":"json-file","log-opts":{"max-size":"10m","max-file":"3"}}' \
        | sudo tee /etc/docker/daemon.json >/dev/null
    ok "Docker installed. NOTE: You may need to log out and back in for docker group to take effect."
    warn "If 'docker ps' fails after this script, run: newgrp docker"
fi

# ------------------------------------------------------------------
# 3. Clone or update repo
# ------------------------------------------------------------------
if [ -d "$REPO_DIR/.git" ]; then
    info "Repo exists at $REPO_DIR - pulling latest..."
    git -C "$REPO_DIR" pull --ff-only
else
    info "Cloning repository..."
    git clone https://github.com/SagarRuntime/stock-intelligence-pi.git "$REPO_DIR"
fi
cd "$REPO_DIR"
ok "Repository ready at $REPO_DIR"

# ------------------------------------------------------------------
# 4. USB HDD setup
# ------------------------------------------------------------------
echo ""
echo "========================================================"
echo "  USB HDD SETUP"
echo "========================================================"
echo "  Connect your 2.5\" USB HDD to the Pi's USB 3 (blue) port."
echo "  Use a good-quality short USB 3 cable."
echo "  If the drive needs its own power, connect that too."
echo ""

if mountpoint -q "$DATA_ROOT" 2>/dev/null; then
    ok "USB HDD already mounted at $DATA_ROOT"
else
    echo "  Available disks:"
    lsblk -o NAME,SIZE,TYPE,TRAN,MODEL,FSTYPE,MOUNTPOINTS
    echo ""
    echo "  Find your USB HDD above (look for TRAN=usb)."
    read -r -p "  Enter the disk device (e.g. /dev/sda, or SKIP to use SD card for now): " DISK

    if [ "${DISK,,}" = "skip" ]; then
        warn "Skipping HDD setup. Data will be stored on the SD card (NOT recommended for production)."
        DATA_ROOT="$HOME/stockdata"
        mkdir -p "$DATA_ROOT"
    else
        [ -b "$DISK" ] || fail "$DISK is not a block device"
        [[ "$DISK" == /dev/mmcblk* ]] && fail "That is the SD card! Use a USB disk."

        # Check if already formatted as ext4
        FSTYPE=$(lsblk -dno FSTYPE "${DISK}1" 2>/dev/null || lsblk -dno FSTYPE "$DISK" 2>/dev/null || true)
        if [ "$FSTYPE" = "ext4" ]; then
            ok "Disk already formatted as ext4"
            PART="${DISK}1"
        else
            warn "This will ERASE ALL DATA on $DISK"
            lsblk -o NAME,SIZE,MODEL "$DISK"
            ask "Format $DISK as ext4? (type y to confirm)" || fail "Aborted. No changes made."
            sudo parted -s "$DISK" mklabel gpt mkpart stockdata ext4 1MiB 100%
            sudo partprobe "$DISK"; sleep 2
            PART="${DISK}1"
            sudo mkfs.ext4 -F -m 1 -L stockdata -E lazy_itable_init=0 "$PART"
            ok "Formatted $PART as ext4"
        fi

        UUID=$(sudo blkid -s UUID -o value "$PART")
        [ -n "$UUID" ] || fail "Could not get UUID for $PART"

        # Mount
        sudo mkdir -p "$DATA_ROOT"
        if ! grep -q "$DATA_ROOT" /etc/fstab; then
            sudo cp /etc/fstab "/etc/fstab.bak.$(date +%Y%m%d%H%M%S)"
            echo "UUID=$UUID $DATA_ROOT ext4 defaults,noatime,nofail,x-systemd.automount,x-systemd.device-timeout=30 0 2" \
                | sudo tee -a /etc/fstab >/dev/null
            ok "fstab entry added (UUID=$UUID)"
        fi
        sudo systemctl daemon-reload
        sudo mount "$DATA_ROOT" 2>/dev/null || true
        mountpoint -q "$DATA_ROOT" || fail "$DATA_ROOT not mounted. Check cable/power and re-run."
        ok "USB HDD mounted at $DATA_ROOT"
    fi

    # Create directory layout
    for d in postgres documents market-data backups/daily backups/weekly logs export cache; do
        sudo mkdir -p "$DATA_ROOT/$d"
    done
    sudo chown -R "$(id -u):$(id -g)" "$DATA_ROOT"
    sudo chmod 700 "$DATA_ROOT/postgres"
    # PostgreSQL container runs as uid 999
    sudo chown 999:999 "$DATA_ROOT/postgres"
    echo "stockdata $(date -u +%FT%TZ)" > "$DATA_ROOT/$MARKER"
    ok "Directory layout created"
fi

# ------------------------------------------------------------------
# 5. .env file
# ------------------------------------------------------------------
LAN_IP=$(hostname -I | awk '{print $1}')
RAM_MB=$(awk '/MemTotal/ {printf "%d", $2/1024}' /proc/meminfo)
RAM_PROFILE="4gb"; [ "$RAM_MB" -ge 7000 ] && RAM_PROFILE="8gb"

if [ ! -f .env ]; then
    cp .env.example .env
    python3 - "$DATA_ROOT" "$LAN_IP" "$RAM_PROFILE" <<'PY'
import sys
data, ip, ram = sys.argv[1], sys.argv[2], sys.argv[3]
p = ".env"; out = []
subs = {
    "SIP_HOST_DATA_ROOT": data,
    "SIP_BIND_ADDR": "0.0.0.0",  # bind all interfaces so IP changes dont break startup
    "SIP_DASHBOARD_URL": f"http://{ip}:8501",
    "SIP_PI_RAM_PROFILE": ram,
    "SIP_PROVIDER": "demo",
    "SIP_REQUIRE_STORAGE_MARKER": "true",
}
for line in open(p):
    for k, v in subs.items():
        if line.startswith(k + "="):
            line = f"{k}={v}\n"
            break
    out.append(line)
open(p, "w").write("".join(out))
PY
    ok ".env created (bound to LAN IP $LAN_IP, RAM profile $RAM_PROFILE)"
else
    ok ".env already exists - skipping"
fi

# ------------------------------------------------------------------
# 6. Generate secrets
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
chmod 600 .env
ok "Secrets generated"

ADMIN_PW=$(grep "^SIP_ADMIN_PASSWORD=" .env | cut -d= -f2 | sed 's/ *#.*//')
echo ""
echo "  *** Admin password: $ADMIN_PW ***"
echo "  (saved in .env - keep this file private)"
echo ""

# ------------------------------------------------------------------
# 7. Docker: require HDD mount before starting
# ------------------------------------------------------------------
sudo mkdir -p /etc/systemd/system/docker.service.d
printf '[Unit]\nRequiresMountsFor=%s\n' "$DATA_ROOT" \
    | sudo tee /etc/systemd/system/docker.service.d/10-stockdata-mount.conf >/dev/null
sudo systemctl daemon-reload

# ------------------------------------------------------------------
# 8. Build + start
# ------------------------------------------------------------------
info "Building Docker images (first run: 10-20 min on Pi 4)..."
docker compose -f docker-compose.pi.yml --env-file .env build
ok "Images built"

info "Starting PostgreSQL..."
docker compose -f docker-compose.pi.yml --env-file .env up -d postgres
for i in $(seq 1 40); do
    PG_ID=$(docker compose -f docker-compose.pi.yml --env-file .env ps -q postgres 2>/dev/null || true)
    HEALTH=$(docker inspect --format='{{.State.Health.Status}}' "$PG_ID" 2>/dev/null || true)
    [ "$HEALTH" = "healthy" ] && break
    sleep 5
done
[ "${HEALTH:-}" = "healthy" ] || fail "PostgreSQL not healthy. Check: docker compose -f docker-compose.pi.yml logs postgres"
ok "PostgreSQL healthy"

info "Running migrations..."
docker compose -f docker-compose.pi.yml --env-file .env run --rm migrate
ok "Migrations applied"

info "Starting all services..."
docker compose -f docker-compose.pi.yml --env-file .env up -d backend dashboard pi-worker

info "Waiting for backend..."
for i in $(seq 1 30); do
    curl -fsS http://127.0.0.1:8000/api/health >/dev/null 2>&1 && break
    sleep 5
done
curl -fsS http://127.0.0.1:8000/api/health >/dev/null 2>&1 \
    && ok "Backend healthy" \
    || warn "Backend not responding yet. Check: docker compose -f docker-compose.pi.yml logs backend"

# ------------------------------------------------------------------
# 9. Auto-start on boot (systemd)
# ------------------------------------------------------------------
sudo tee /etc/systemd/system/stockintel.service >/dev/null <<UNIT
[Unit]
Description=Stock Intelligence Pi
Requires=docker.service
After=docker.service
RequiresMountsFor=$DATA_ROOT
ConditionPathExists=$DATA_ROOT/$MARKER

[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory=$REPO_DIR
ExecStartPre=/usr/bin/mountpoint -q $DATA_ROOT
ExecStart=/usr/bin/docker compose -f $REPO_DIR/docker-compose.pi.yml --env-file $REPO_DIR/.env up -d
ExecStop=/usr/bin/docker compose -f $REPO_DIR/docker-compose.pi.yml --env-file $REPO_DIR/.env stop
TimeoutStartSec=300
TimeoutStopSec=120

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload
sudo systemctl enable stockintel.service
ok "Auto-start on boot enabled (stockintel.service)"

# ------------------------------------------------------------------
# 10. Backup cron
# ------------------------------------------------------------------
CRON_FILE="/etc/cron.d/stockintel"
sudo tee "$CRON_FILE" >/dev/null <<CRON
# Stock Intelligence Pi backups and health checks
SHELL=/bin/bash
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
15 2 * * *  $(id -un)  cd $REPO_DIR && docker compose -f docker-compose.pi.yml --env-file .env exec -T postgres pg_dump -U postgres -d stockintel -Fc -Z 6 > $DATA_ROOT/backups/daily/backup_\$(date +\%Y\%m\%dT\%H\%M\%S).dump 2>> $DATA_ROOT/logs/backup.log
45 3 * * 0  $(id -un)  cd $REPO_DIR && docker compose -f docker-compose.pi.yml --env-file .env exec -T postgres pg_dump -U postgres -d stockintel -Fc -Z 6 > $DATA_ROOT/backups/weekly/backup_\$(date +\%Y\%m\%dT\%H\%M\%S).dump 2>> $DATA_ROOT/logs/backup.log
*/5 * * * *  $(id -un)  $REPO_DIR/scripts/pi/health_check.sh --quiet --record >> $DATA_ROOT/logs/health.log 2>&1
CRON
ok "Backup and health-check cron installed"

# ------------------------------------------------------------------
# 11. Done
# ------------------------------------------------------------------
echo ""
echo "============================================================"
echo "  Stock Intelligence Pi is running on your Raspberry Pi!"
echo "============================================================"
echo "  Dashboard  : http://${LAN_IP}:8501"
echo "  API health : http://${LAN_IP}:8000/api/health"
echo "  Username   : admin"
echo "  Password   : $ADMIN_PW"
echo ""
echo "  Access from your PC/Mac/phone on the same WiFi:"
echo "    http://${LAN_IP}:8501"
echo ""
echo "  To connect your Tower PC worker:"
echo "    See docs/TOWER_SETUP.md or README.md section 'PC <-> Pi Communication'"
echo ""
echo "  Useful commands (run on the Pi):"
echo "    docker compose -f $REPO_DIR/docker-compose.pi.yml logs -f"
echo "    docker compose -f $REPO_DIR/docker-compose.pi.yml ps"
echo "    $REPO_DIR/scripts/pi/health_check.sh"
echo ""

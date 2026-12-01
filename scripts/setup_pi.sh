#!/usr/bin/env bash
# Stock Intelligence Pi — one-command Pi setup.
# Run on a fresh Raspberry Pi OS Lite 64-bit:
#   curl -fsSL https://raw.githubusercontent.com/SagarRuntime/stock-intelligence-pi/main/scripts/setup_pi.sh | bash
#
# What this does:
#   1. apt update + install dependencies
#   2. Install Docker (official repo)
#   3. Add user to docker group
#   4. Clone repo
#   5. Configure storage (HDD if detected)
#   6. Create .env with safe defaults
#   7. Generate secrets
#   8. Build + start Pi stack
#   9. Run migrations
#  10. Setup bhavcopy cron
#  11. Setup screener cron
#  12. Install autostart systemd service
#  13. Print summary

set -euo pipefail

REPO_URL="https://github.com/SagarRuntime/stock-intelligence-pi.git"
INSTALL_DIR="${HOME}/stock-intelligence-pi"
LOG_FILE="/tmp/sip_setup.log"

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; CYAN='\033[0;36m'; NC='\033[0m'
info()    { echo -e "${CYAN}[SIP]${NC} $*"; }
success() { echo -e "${GREEN}[OK]${NC}  $*"; }
warn()    { echo -e "${YELLOW}[WARN]${NC} $*"; }
die()     { echo -e "${RED}[FAIL]${NC} $*" >&2; exit 1; }

exec > >(tee -a "$LOG_FILE") 2>&1
info "Stock Intelligence Pi setup started at $(date)"
info "Log: $LOG_FILE"

# ── 1. System packages ────────────────────────────────────────────────────────
info "Step 1/13: Installing system packages..."
sudo apt-get update -qq
sudo apt-get install -y -qq \
    git curl wget ca-certificates gnupg lsb-release \
    python3 python3-pip python3-venv \
    smartmontools unzip jq \
    2>/dev/null
success "System packages installed"

# ── 2. Docker ─────────────────────────────────────────────────────────────────
info "Step 2/13: Installing Docker..."
if command -v docker &>/dev/null; then
    warn "Docker already installed: $(docker --version)"
else
    curl -fsSL https://download.docker.com/linux/debian/gpg \
        | sudo gpg --dearmor -o /usr/share/keyrings/docker-archive-keyring.gpg
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/docker-archive-keyring.gpg] \
        https://download.docker.com/linux/debian $(lsb_release -cs) stable" \
        | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
    sudo apt-get update -qq
    sudo apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-compose-plugin
    sudo systemctl enable --now docker
    success "Docker installed"
fi

# ── 3. Docker group ───────────────────────────────────────────────────────────
info "Step 3/13: Adding ${USER} to docker group..."
if groups "$USER" | grep -q docker; then
    warn "${USER} already in docker group"
else
    sudo usermod -aG docker "$USER"
    success "Added ${USER} to docker group (re-login required for non-sudo docker)"
fi

# ── 4. Clone repo ─────────────────────────────────────────────────────────────
info "Step 4/13: Cloning repository..."
if [ -d "$INSTALL_DIR/.git" ]; then
    warn "Repo already exists at $INSTALL_DIR — pulling latest"
    git -C "$INSTALL_DIR" pull --ff-only
else
    git clone "$REPO_URL" "$INSTALL_DIR"
fi
cd "$INSTALL_DIR"
success "Repository ready at $INSTALL_DIR"

# ── 5. Storage ────────────────────────────────────────────────────────────────
info "Step 5/13: Checking storage..."
HDD_DETECTED=false
for dev in /dev/sda /dev/sdb /dev/sdc; do
    if [ -b "$dev" ]; then
        HDD_DETECTED=true
        info "External drive detected: $dev"
        if [ -f scripts/pi/configure_storage.sh ]; then
            info "Running configure_storage.sh for $dev..."
            bash scripts/pi/configure_storage.sh "$dev" || warn "configure_storage.sh failed — continuing"
        fi
        break
    fi
done
if [ "$HDD_DETECTED" = false ]; then
    warn "No external drive detected. Data will be stored on microSD (not recommended for production)."
    sudo mkdir -p /mnt/stockdata/postgres
    sudo chown -R "$USER:$USER" /mnt/stockdata
    touch /mnt/stockdata/.stockdata_marker
fi

# ── 6. Create .env ────────────────────────────────────────────────────────────
info "Step 6/13: Creating .env..."
if [ ! -f .env ]; then
    cp .env.example .env
    chmod 600 .env
fi

# Set Pi-specific defaults
_set_env() {
    local key="$1" val="$2"
    if grep -q "^${key}=" .env 2>/dev/null; then
        sed -i "s|^${key}=.*|${key}=${val}|" .env
    else
        echo "${key}=${val}" >> .env
    fi
}

_set_env "SIP_PI_RAM_PROFILE" "8gb"
_set_env "SIP_BIND_ADDR" "0.0.0.0"
_set_env "SIP_LOCAL_ACCESS" "true"
_set_env "SIP_PROVIDER" "demo"
_set_env "SIP_SCREENER_DIR" "/data/market-data/screener"

# Detect LAN IP
LAN_IP=$(ip route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src") print $(i+1)}' | head -1 || echo "")
if [ -n "$LAN_IP" ]; then
    _set_env "SIP_PI_LAN_IP" "$LAN_IP"
fi

success ".env configured"

# ── 7. Generate secrets ───────────────────────────────────────────────────────
info "Step 7/13: Generating secrets..."
_gen_secret() { python3 -c "import secrets; print(secrets.token_urlsafe(32))"; }

# Only set if still at default/empty
_maybe_set_secret() {
    local key="$1"
    local cur
    cur=$(grep "^${key}=" .env 2>/dev/null | cut -d= -f2- || echo "")
    if [ -z "$cur" ] || echo "$cur" | grep -qiE "^(change.me|changeme|replace.me|CHANGE_ME|)$"; then
        _set_env "$key" "$(_gen_secret)"
        info "  Generated $key"
    fi
}

_maybe_set_secret "POSTGRES_SUPERUSER_PASSWORD"
_maybe_set_secret "SIP_OWNER_PASSWORD"
_maybe_set_secret "SIP_APP_PASSWORD"
_maybe_set_secret "SIP_API_SECRET"
_maybe_set_secret "SIP_ADMIN_PASSWORD"

success "Secrets generated"

# ── 8. Build + start Pi stack ─────────────────────────────────────────────────
info "Step 8/13: Building Docker images (this takes a few minutes)..."
sudo docker compose -f docker-compose.pi.yml --env-file .env build --quiet
success "Images built"

info "Starting Pi stack..."
sudo docker compose -f docker-compose.pi.yml --env-file .env up -d postgres backend pi-worker
success "Pi stack started"

# ── 9. Run migrations ─────────────────────────────────────────────────────────
info "Step 9/13: Running database migrations..."
# Wait for postgres to be healthy
for i in $(seq 1 30); do
    if sudo docker compose -f docker-compose.pi.yml --env-file .env exec -T postgres \
        pg_isready -U postgres -q 2>/dev/null; then
        break
    fi
    sleep 2
done
sudo docker compose -f docker-compose.pi.yml --env-file .env run --rm migrate
success "Migrations complete"

# ── 10. Bhavcopy cron ─────────────────────────────────────────────────────────
info "Step 10/13: Setting up bhavcopy cron..."
BHAVCOPY_CRON="30 16 * * 1-5 cd ${INSTALL_DIR} && sudo docker compose -f docker-compose.pi.yml --env-file .env exec -T pi-worker python -m workers.pi_worker.main --once bhavcopy_ingest >> /var/log/sip_bhavcopy.log 2>&1"
( crontab -l 2>/dev/null | grep -v "bhavcopy"; echo "$BHAVCOPY_CRON" ) | crontab -
success "Bhavcopy cron set (Mon-Fri 16:30)"

# ── 11. Screener cron ─────────────────────────────────────────────────────────
info "Step 11/13: Setting up screener cron..."
SCREENER_CRON="0 2 * * 0 cd ${INSTALL_DIR} && sudo docker compose -f docker-compose.pi.yml --env-file .env exec -T pi-worker python -m workers.pi_worker.main --once screener_excel_sync >> /var/log/sip_screener.log 2>&1"
( crontab -l 2>/dev/null | grep -v "screener_excel_sync"; echo "$SCREENER_CRON" ) | crontab -
success "Screener cron set (Sunday 02:00)"

# ── 12. Autostart systemd service ─────────────────────────────────────────────
info "Step 12/13: Installing autostart service..."
sudo tee /etc/systemd/system/stockintel.service > /dev/null <<EOF
[Unit]
Description=Stock Intelligence Pi
Requires=docker.service
After=docker.service network-online.target
Wants=network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory=${INSTALL_DIR}
ExecStart=/usr/bin/docker compose -f docker-compose.pi.yml --env-file .env up -d
ExecStop=/usr/bin/docker compose -f docker-compose.pi.yml --env-file .env down
TimeoutStartSec=300
User=${USER}

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable stockintel.service
success "Autostart service installed"

# ── 13. Summary ───────────────────────────────────────────────────────────────
info "Step 13/13: Setup complete!"
echo ""
echo -e "${GREEN}╔══════════════════════════════════════════════════════════╗${NC}"
echo -e "${GREEN}║        Stock Intelligence Pi — Setup Complete!           ║${NC}"
echo -e "${GREEN}╚══════════════════════════════════════════════════════════╝${NC}"
echo ""
echo -e "  Pi IP:        ${CYAN}${LAN_IP:-<check with: hostname -I>}${NC}"
echo -e "  API:          ${CYAN}http://${LAN_IP:-PI_IP}:8000${NC}"
echo -e "  PostgreSQL:   ${CYAN}${LAN_IP:-PI_IP}:5432${NC}  (for Tower dashboard)"
echo ""
echo -e "  Admin password: $(grep '^SIP_ADMIN_PASSWORD=' .env | cut -d= -f2-)"
echo -e "  DB password:    $(grep '^SIP_APP_PASSWORD=' .env | cut -d= -f2-)"
echo ""
echo -e "${YELLOW}Next steps:${NC}"
echo "  1. Edit .env: set SIP_PROVIDER and credentials (Angel One / Kite / etc.)"
echo "  2. On Tower PC: run setup_tower_windows.ps1 with the Pi IP + DB password above"
echo "  3. Check status: docker compose -f docker-compose.pi.yml logs -f"
echo ""
echo -e "${YELLOW}NOTE:${NC} If this is your first login after setup, run: newgrp docker"
echo ""

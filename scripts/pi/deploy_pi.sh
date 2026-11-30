#!/usr/bin/env bash
# One-command deployment. Safe to re-run (idempotent).
. "$(dirname "$0")/lib.sh"
[ "$(id -u)" -ne 0 ] || die "Run as a normal user in the docker group."
[ -f "$SIP_ROOT/.env" ] || die ".env missing: cp .env.example .env"

# 1. fill CHANGE_ME placeholders with strong random secrets (never overwrites values you set)
if grep -q "CHANGE_ME" "$SIP_ROOT/.env"; then
  cp "$SIP_ROOT/.env" "$SIP_ROOT/.env.bak"; chmod 600 "$SIP_ROOT/.env.bak"
  python3 - "$SIP_ROOT/.env" <<'PY'
import re, secrets, sys
p = sys.argv[1]; out = []; generated = {}
for line in open(p):
    m = re.match(r"^([A-Z_]+)=CHANGE_ME(\s*#.*)?$", line.rstrip("\n"))
    if m:
        n = 40 if m.group(1) == "SIP_API_SECRET" else 24
        val = secrets.token_urlsafe(n)[:n].replace("-", "x").replace("_", "y")
        generated[m.group(1)] = val
        line = f"{m.group(1)}={val}{m.group(2) or ''}\n"
    out.append(line)
open(p, "w").write("".join(out))
if "SIP_ADMIN_PASSWORD" in generated:
    print("\n  Generated admin password (shown once, also stored in .env):  " + generated["SIP_ADMIN_PASSWORD"] + "\n")
PY
fi
chmod 600 "$SIP_ROOT/.env"
load_env
grep -q "CHANGE_ME" "$SIP_ROOT/.env" && die "unresolved CHANGE_ME in .env"

# 2. storage must be the real HDD
assert_storage_mounted; info "USB HDD mounted at $DATA_ROOT"
free_gb=$(df -BG --output=avail "$DATA_ROOT" | tail -1 | tr -dc '0-9'); [ "$free_gb" -ge 5 ] || die "only ${free_gb} GB free on HDD"
command -v docker >/dev/null || die "docker missing: scripts/pi/install_docker.sh"
docker info >/dev/null 2>&1 || die "cannot talk to docker (are you in the docker group? re-login)"

# 3. warn if hardware is unhealthy
if command -v vcgencmd >/dev/null; then t=$(vcgencmd get_throttled | cut -d= -f2); [ "$t" = "0x0" ] || warn "Pi reports under-voltage/throttling ($t). Check the PSU and the HDD power."; fi
[ "${SIP_PROVIDER:-demo}" = "demo" ] && warn "DEMO MODE: synthetic data only (set SIP_PROVIDER + credentials for real data)"
[ -z "${SIP_TELEGRAM_BOT_TOKEN:-}" ] && warn "Telegram not configured: alerts are stored and shown in the dashboard, but not pushed"

# 4. build, migrate, start
compose build
compose up -d postgres
compose up -d --wait postgres
compose run --rm migrate
compose up -d backend dashboard pi-worker
compose up -d --wait backend dashboard

# 5. install timers (backups, health) via cron.d
sudo tee /etc/cron.d/stockintel >/dev/null <<CRON
# Stock Intelligence Pi - managed by deploy_pi.sh
SHELL=/bin/bash
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
15 2 * * *   $(id -un) $SIP_ROOT/scripts/backup/backup_database.sh daily  >> $DATA_ROOT/logs/backup.log 2>&1
45 3 * * 0   $(id -un) $SIP_ROOT/scripts/backup/backup_database.sh weekly >> $DATA_ROOT/logs/backup.log 2>&1
*/5 * * * *  $(id -un) $SIP_ROOT/scripts/pi/health_check.sh --quiet --record >> $DATA_ROOT/logs/health.log 2>&1
CRON

IP=$(hostname -I | awk '{print $1}')
echo
info "Deployed. Dashboard: http://${IP}:${SIP_DASHBOARD_PORT:-8501}   (SIP_BIND_ADDR=${SIP_BIND_ADDR})"
[ "${SIP_BIND_ADDR}" = "127.0.0.1" ] && warn "SIP_BIND_ADDR=127.0.0.1 -> only reachable from the Pi itself. Set it to $IP (LAN) or your Tailscale IP in .env and re-run."
echo "Verify:  scripts/pi/health_check.sh"

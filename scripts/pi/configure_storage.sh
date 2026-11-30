#!/usr/bin/env bash
# Mounts the prepared HDD at /mnt/stockdata (by UUID), makes boot safe, creates the directory layout.
#   scripts/pi/configure_storage.sh <UUID>
#
# Safety design:
#  1. fstab uses UUID (device names like /dev/sda change between boots) with  nofail  so a missing disk
#     never blocks boot, plus  x-systemd.automount  + device-timeout.
#  2. The EMPTY mount-point directory on the SD card is made immutable (chattr +i). While the HDD is
#     unmounted nothing can create files under /mnt/stockdata, so a stray container/script can never
#     silently fill the SD card.
#  3. A marker file on the HDD + `mountpoint` check (lib.sh assert_storage_mounted) gate PostgreSQL start.
#  4. docker.service has RequiresMountsFor=/mnt/stockdata; compose bind mounts use create_host_path:false.
. "$(dirname "$0")/lib.sh"
[ "$(id -u)" -ne 0 ] || die "Run as a normal user; sudo is used internally."
UUID="${1:-}"; [ -n "$UUID" ] || die "usage: $0 <partition-UUID>   (find it with: lsblk -o NAME,UUID,FSTYPE)"
[[ "$UUID" =~ ^[0-9a-fA-F-]{8,40}$ ]] || die "UUID looks invalid: $UUID"
DEV=$(sudo blkid -U "$UUID" || true); [ -n "$DEV" ] || die "no device with UUID $UUID (is the disk connected?)"
[ "$(sudo blkid -s TYPE -o value "$DEV")" = "ext4" ] || die "$DEV is not ext4 - run prepare_usb_hdd.sh first"

if ! mountpoint -q "$DATA_ROOT"; then
  sudo mkdir -p "$DATA_ROOT"
  if [ -n "$(ls -A "$DATA_ROOT" 2>/dev/null)" ]; then die "$DATA_ROOT is not empty while unmounted (data on the SD card?). Inspect/clean it first."; fi
fi

LINE="UUID=$UUID $DATA_ROOT ext4 defaults,noatime,nofail,x-systemd.automount,x-systemd.device-timeout=30,x-systemd.idle-timeout=0 0 2"
if grep -q "$DATA_ROOT" /etc/fstab; then
  warn "/etc/fstab already has an entry for $DATA_ROOT - leaving it (verify it uses UUID=$UUID):"; grep "$DATA_ROOT" /etc/fstab
else
  sudo cp /etc/fstab "/etc/fstab.bak.$(date +%Y%m%d%H%M%S)"
  echo "$LINE" | sudo tee -a /etc/fstab >/dev/null
  info "fstab entry added (backup saved)"
fi
sudo systemctl daemon-reload
mountpoint -q "$DATA_ROOT" || sudo mount "$DATA_ROOT" || die "mount failed - check cable/power (dmesg | tail)"
mountpoint -q "$DATA_ROOT" || { ls "$DATA_ROOT" >/dev/null 2>&1; sleep 2; }   # triggers the automount
mountpoint -q "$DATA_ROOT" || die "$DATA_ROOT still not mounted"

sudo chown "$(id -u):$(id -g)" "$DATA_ROOT"
for d in postgres documents market-data backups backups/daily backups/weekly logs export cache; do mkdir -p "$DATA_ROOT/$d"; done
chmod 755 "$DATA_ROOT"/{documents,market-data,logs,export,cache}
chmod 700 "$DATA_ROOT/backups"
# PostgreSQL in the official image runs as uid 999
sudo chown 999:999 "$DATA_ROOT/postgres"; sudo chmod 700 "$DATA_ROOT/postgres"
# the app container user (uid 10001) writes documents/market-data/cache/logs/export
sudo chown -R 10001:10001 "$DATA_ROOT"/{documents,market-data,logs,export,cache}
# Also give the current Pi user write access to market-data and logs
# (needed for screener download scripts that run as the pi user, not in Docker)
sudo chmod -R a+rwX "$DATA_ROOT/market-data"
sudo chmod -R a+rwX "$DATA_ROOT/logs"
sudo chmod -R a+rwX "$DATA_ROOT/export"
echo "stockdata $(date -u +%FT%TZ) uuid=$UUID" > "$DATA_ROOT/$MARKER"
info "directory layout + marker created on the HDD"

# Immutable flag on the UNDERLYING mount-point dir (applies only when nothing is mounted over it).
if command -v chattr >/dev/null; then
  sudo umount "$DATA_ROOT" 2>/dev/null && { sudo chattr +i "$DATA_ROOT" && info "mount point protected with chattr +i"; sudo mount "$DATA_ROOT"; } || warn "could not toggle immutable flag (disk busy) - optional hardening skipped"
fi
mountpoint -q "$DATA_ROOT" || ls "$DATA_ROOT" >/dev/null
mountpoint -q "$DATA_ROOT" || die "remount failed"

# systemd unit that starts the stack ONLY if the HDD is mounted and healthy
sudo tee /etc/systemd/system/stockintel.service >/dev/null <<UNIT
[Unit]
Description=Stock Intelligence Pi (docker compose)
Requires=docker.service
After=docker.service
RequiresMountsFor=$DATA_ROOT
ConditionPathExists=$DATA_ROOT/$MARKER

[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory=$SIP_ROOT
ExecStartPre=/usr/bin/mountpoint -q $DATA_ROOT
ExecStart=/usr/bin/docker compose -f $SIP_ROOT/docker-compose.pi.yml --env-file $SIP_ROOT/.env up -d
ExecStop=/usr/bin/docker compose -f $SIP_ROOT/docker-compose.pi.yml --env-file $SIP_ROOT/.env stop
TimeoutStartSec=300
TimeoutStopSec=120

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload && sudo systemctl enable stockintel.service >/dev/null
info "stockintel.service enabled (won't start without the HDD)"

df -h "$DATA_ROOT"; df -i "$DATA_ROOT" | tail -1
if command -v smartctl >/dev/null; then
  PARENT="/dev/$(lsblk -no PKNAME "$DEV")"
  sudo smartctl -H -d sat "$PARENT" 2>/dev/null | grep -i -E "result|overall" || warn "SMART not readable through this USB bridge (try: smartctl -d sat / -d usbjmicron). Health will show 'unavailable'."
fi
info "Storage ready. Next: cp .env.example .env ; edit ; scripts/pi/deploy_pi.sh"

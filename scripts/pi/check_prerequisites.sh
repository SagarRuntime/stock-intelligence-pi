#!/usr/bin/env bash
# Validates the Raspberry Pi before installation. Read-only: changes nothing.
. "$(dirname "$0")/lib.sh"
fail=0
chk() { if eval "$2" >/dev/null 2>&1; then info "$1"; else warn "MISSING: $1  ->  $3"; fail=1; fi; }

echo "== Stock Intelligence Pi: prerequisite check =="
[ "$(uname -m)" = "aarch64" ] && info "64-bit ARM (aarch64)" || { warn "Not aarch64 ($(uname -m)). Install Raspberry Pi OS Lite 64-bit."; fail=1; }
. /etc/os-release 2>/dev/null && info "OS: ${PRETTY_NAME:-unknown}"
[ "$(id -u)" -ne 0 ] && info "running as non-root user $(id -un) (sudo will be used where needed)" || warn "running as root; a normal user in the docker group is recommended"

mem_mb=$(awk '/MemTotal/ {printf "%d", $2/1024}' /proc/meminfo)
if   [ "$mem_mb" -ge 7000 ]; then info "RAM ${mem_mb} MB -> use SIP_PI_RAM_PROFILE=8gb"
elif [ "$mem_mb" -ge 3500 ]; then info "RAM ${mem_mb} MB -> use SIP_PI_RAM_PROFILE=4gb"
else warn "RAM ${mem_mb} MB is below 4 GB - not supported"; fail=1; fi

sd_free_gb=$(df -BG --output=avail / | tail -1 | tr -dc '0-9')
[ "$sd_free_gb" -ge 6 ] && info "microSD free: ${sd_free_gb} GB" || { warn "microSD has only ${sd_free_gb} GB free (need >= 6 GB for Docker images)"; fail=1; }

chk "git"            "command -v git"            "sudo apt install -y git"
chk "curl"           "command -v curl"           "sudo apt install -y curl"
chk "docker"         "command -v docker"         "scripts/pi/install_docker.sh"
chk "docker compose" "docker compose version"    "scripts/pi/install_docker.sh"
chk "smartmontools"  "command -v smartctl"       "sudo apt install -y smartmontools"
chk "rsync"          "command -v rsync"          "sudo apt install -y rsync"
chk "chrony/NTP sync (correct clock matters for IST market hours)" "timedatectl show -p NTPSynchronized --value | grep -q yes" "sudo timedatectl set-ntp true"

if command -v vcgencmd >/dev/null; then
  t=$(vcgencmd get_throttled | cut -d= -f2)
  [ "$t" = "0x0" ] && info "no under-voltage/throttling events" || warn "throttling/under-voltage flags $t - use the official 5.1V/3A supply (USB HDDs draw a lot)"
fi
if mountpoint -q "$DATA_ROOT"; then info "$DATA_ROOT is mounted"; else warn "$DATA_ROOT not mounted yet -> scripts/pi/prepare_usb_hdd.sh then configure_storage.sh"; fi

echo; [ $fail -eq 0 ] && info "All prerequisites satisfied." || { echo "${RED}Some prerequisites are missing (see warnings).${RST}"; exit 1; }

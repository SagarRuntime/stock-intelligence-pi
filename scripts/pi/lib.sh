#!/usr/bin/env bash
# Shared helpers for Raspberry Pi scripts. Source it:  . "$(dirname "$0")/lib.sh"
set -euo pipefail

SIP_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DATA_ROOT="${SIP_HOST_DATA_ROOT:-/mnt/stockdata}"
MARKER=".stockdata_marker"

if [ -t 1 ]; then RED=$'\e[31m'; GRN=$'\e[32m'; YEL=$'\e[33m'; RST=$'\e[0m'; else RED=""; GRN=""; YEL=""; RST=""; fi
info() { echo "${GRN}[ok]${RST}   $*"; }
warn() { echo "${YEL}[warn]${RST} $*" >&2; }
die()  { echo "${RED}[FAIL]${RST} $*" >&2; exit 1; }

load_env() {
  [ -f "$SIP_ROOT/.env" ] || die ".env not found. Run: cp .env.example .env && edit it (see docs/INSTALL.md)"
  set -a; . "$SIP_ROOT/.env"; set +a
  DATA_ROOT="${SIP_HOST_DATA_ROOT:-$DATA_ROOT}"
}

# The central safety check: the HDD must really be mounted (not just an empty directory on the SD card).
assert_storage_mounted() {
  mountpoint -q "$DATA_ROOT" || die "$DATA_ROOT is NOT a mount point - the USB HDD is not mounted. Refusing to continue (data would land on the SD card)."
  [ -f "$DATA_ROOT/$MARKER" ] || die "Marker $DATA_ROOT/$MARKER missing - wrong or unprepared disk mounted. Run scripts/pi/configure_storage.sh"
  local probe="$DATA_ROOT/.write_probe.$$"
  ( : > "$probe" ) 2>/dev/null || die "$DATA_ROOT is not writable (read-only after disk error?)"
  rm -f "$probe"
}

compose() { docker compose -f "$SIP_ROOT/docker-compose.pi.yml" --env-file "$SIP_ROOT/.env" "$@"; }

rand() { head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c "${1:-32}"; }

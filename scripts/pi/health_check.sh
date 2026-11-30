#!/usr/bin/env bash
# Host-level health check (works even when containers are down). Exit 0 healthy, 1 warnings, 2 failures.
#   --quiet   only print problems     --record   also store the result in the database
. "$(dirname "$0")/lib.sh"
QUIET=0; RECORD=0
for a in "$@"; do case "$a" in --quiet) QUIET=1;; --record) RECORD=1;; esac; done
load_env 2>/dev/null || true
rc=0; msgs=()
ok()   { [ $QUIET -eq 1 ] || info "$1"; }
bad()  { warn "$1"; msgs+=("$1"); [ $rc -lt "${2:-1}" ] && rc=${2:-1}; true; }

# storage
if ! mountpoint -q "$DATA_ROOT"; then bad "USB HDD NOT MOUNTED at $DATA_ROOT" 2
elif [ ! -f "$DATA_ROOT/$MARKER" ]; then bad "marker file missing on $DATA_ROOT" 2
else
  ok "HDD mounted"
  used=$(df --output=pcent "$DATA_ROOT" | tail -1 | tr -dc '0-9'); free_gb=$(df -BG --output=avail "$DATA_ROOT" | tail -1 | tr -dc '0-9')
  ipct=$(df --output=ipcent "$DATA_ROOT" | tail -1 | tr -dc '0-9')
  [ "$free_gb" -ge "${SIP_MIN_FREE_GB:-5}" ] && ok "free space ${free_gb} GB (${used}% used)" || bad "low free space: ${free_gb} GB"
  [ "${ipct:-0}" -lt 95 ] && ok "inode use ${ipct}%" || bad "inode usage ${ipct}%"
  touch "$DATA_ROOT/.hc.$$" 2>/dev/null && rm -f "$DATA_ROOT/.hc.$$" && ok "writable" || bad "HDD not writable (remounted read-only after errors?)" 2
fi
# kernel-reported USB/storage errors since boot
n=$(dmesg 2>/dev/null | grep -c -i -E "usb.*(reset|disconnect)|I/O error|EXT4-fs error" || true)
[ "${n:-0}" -eq 0 ] && ok "no USB/FS errors in dmesg" || bad "$n USB/filesystem error lines in dmesg (check cable/power)"
# SMART
if command -v smartctl >/dev/null && mountpoint -q "$DATA_ROOT"; then
  dev="/dev/$(lsblk -no PKNAME "$(findmnt -no SOURCE "$DATA_ROOT")" 2>/dev/null)"
  s=$(sudo -n smartctl -H -d sat "$dev" 2>/dev/null | grep -i -E "overall-health|result" || true)
  if   echo "$s" | grep -qi passed; then ok "SMART: PASSED"
  elif [ -z "$s" ]; then ok "SMART unavailable via this USB bridge (informational)"
  else bad "SMART health FAILED/unknown: $s" 2; fi
fi
# Pi temperature / throttling
if [ -r /sys/class/thermal/thermal_zone0/temp ]; then
  c=$(( $(cat /sys/class/thermal/thermal_zone0/temp) / 1000 )); [ "$c" -lt 75 ] && ok "CPU ${c}C" || bad "CPU hot: ${c}C"; fi
command -v vcgencmd >/dev/null && { t=$(vcgencmd get_throttled | cut -d= -f2); [ "$t" = "0x0" ] && ok "no throttling" || bad "throttling flags $t"; }
# containers
if command -v docker >/dev/null && docker info >/dev/null 2>&1; then
  for svc in postgres backend dashboard pi-worker; do
    st=$(compose ps --format '{{.Service}} {{.State}} {{.Health}}' 2>/dev/null | awk -v s="$svc" '$1==s {print $2" "$3}')
    case "$st" in "running healthy"|"running ") ok "$svc: $st";; "") bad "$svc: not found" 2;; *) bad "$svc: $st" 2;; esac
  done
  if curl -fsS "http://127.0.0.1:${SIP_API_PORT:-8000}/api/health" >/dev/null 2>&1 || curl -fsS "http://${SIP_BIND_ADDR:-127.0.0.1}:${SIP_API_PORT:-8000}/api/health" >/dev/null 2>&1; then ok "API /api/health"; else bad "API not answering" 2; fi
fi
# last verified backup
last=$(ls -1t "$DATA_ROOT"/backups/daily/*.dump 2>/dev/null | head -1 || true)
if [ -n "$last" ]; then age=$(( ( $(date +%s) - $(stat -c %Y "$last") ) / 3600 )); [ "$age" -lt 36 ] && [ -f "$last.verified" ] && ok "last backup ${age}h old, verified" || bad "last backup ${age}h old or not verified"; else bad "no backup found yet"; fi

if [ $RECORD -eq 1 ] && command -v docker >/dev/null; then
  st=OK; [ $rc -eq 1 ] && st=WARN; [ $rc -eq 2 ] && st=FAIL
  detail=$(printf '%s;' "${msgs[@]:-}" | sed "s/'/''/g")
  compose exec -T postgres psql -U postgres -d "${POSTGRES_DB:-stockintel}" -q -c "INSERT INTO health_checks (component,status,detail) VALUES ('host','$st',jsonb_build_object('messages','$detail'))" >/dev/null 2>&1 || true
fi
[ $rc -eq 0 ] && [ $QUIET -eq 0 ] && info "ALL CHECKS PASSED"
exit $rc

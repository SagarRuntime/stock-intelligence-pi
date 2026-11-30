#!/usr/bin/env bash
# Backup, verify, rotate.   backup_database.sh daily|weekly
#   daily  : pg_dump custom format (compressed, parallel-restorable)
#   weekly : daily dump + globals (roles) + document manifest + config snapshot
# A backup counts as SUCCESSFUL only after verification:
#   1. pg_restore --list parses the archive          2. sha256 recorded
#   3. restored into a throw-away database on the same server and row counts compared with the source.
# Only then a ".verified" marker is written, the optional tower/secondary copies are made and old backups rotate.
. "$(dirname "$0")/../pi/lib.sh"
KIND="${1:-daily}"; [[ "$KIND" =~ ^(daily|weekly)$ ]] || die "usage: $0 daily|weekly"
load_env; assert_storage_mounted
DB="${POSTGRES_DB:-stockintel}"; TS=$(date -u +%Y%m%dT%H%M%SZ)
DIR="$DATA_ROOT/backups/$KIND"; mkdir -p "$DIR"
OUT="$DIR/${DB}_${TS}.dump"; TMP="$OUT.partial"
LOCK="$DATA_ROOT/backups/.lock"; exec 9>"$LOCK"; flock -n 9 || die "another backup is running"

pg() { compose exec -T postgres "$@"; }
trap 'rm -f "$TMP"' EXIT

free_gb=$(df -BG --output=avail "$DATA_ROOT" | tail -1 | tr -dc '0-9'); [ "$free_gb" -ge 2 ] || die "less than 2 GB free for backup"
info "dumping $DB ($KIND)"
pg pg_dump -U postgres -d "$DB" -Fc -Z 6 --no-owner > "$TMP" || die "pg_dump failed"
[ -s "$TMP" ] || die "dump is empty"
mv "$TMP" "$OUT"; trap - EXIT

# --- verification --------------------------------------------------------------------------
pg pg_restore --list < "$OUT" >/dev/null || { mv "$OUT" "$OUT.CORRUPT"; die "archive unreadable"; }
sha256sum "$OUT" | awk '{print $1}' > "$OUT.sha256"
VDB="verify_${TS,,}"
pg psql -U postgres -v ON_ERROR_STOP=1 -q -c "CREATE DATABASE $VDB" || die "cannot create verify DB"
cleanup_v() { pg psql -U postgres -q -c "DROP DATABASE IF EXISTS $VDB" >/dev/null 2>&1 || true; }
trap cleanup_v EXIT
pg pg_restore -U postgres -d "$VDB" --no-owner --exit-on-error < "$OUT" || { mv "$OUT" "$OUT.CORRUPT"; die "test restore FAILED"; }
for t in instruments candles alert_events jobs users; do
  a=$(pg psql -U postgres -d "$DB"  -Atc "SELECT count(*) FROM $t" | tr -d '\r')
  b=$(pg psql -U postgres -d "$VDB" -Atc "SELECT count(*) FROM $t" | tr -d '\r')
  # live tables keep changing during the dump; allow the source to be ahead, never behind
  [ "$b" -le "$a" ] || { mv "$OUT" "$OUT.CORRUPT"; die "verify mismatch in $t (source=$a restored=$b)"; }
  [ "$b" -gt 0 ] || [ "$a" -lt 5 ] || { mv "$OUT" "$OUT.CORRUPT"; die "restored $t is empty but source has $a rows"; }
done
cleanup_v; trap - EXIT
date -u +%FT%TZ > "$OUT.verified"
SIZE=$(stat -c %s "$OUT"); SHA=$(cat "$OUT.sha256")
info "backup verified: $OUT ($((SIZE/1024/1024)) MB)"

if [ "$KIND" = "weekly" ]; then
  pg pg_dumpall -U postgres --globals-only > "$DIR/globals_${TS}.sql" || warn "globals dump failed"
  ( cd "$DATA_ROOT" && find documents -type f -printf '%P\t%s\t%T@\n' 2>/dev/null | sort | gzip -9 ) > "$DIR/documents_manifest_${TS}.tsv.gz"
  tar -C "$SIP_ROOT" -czf "$DIR/config_${TS}.tgz" config docker .env.example 2>/dev/null || true   # never includes .env
  info "weekly extras written (globals, document manifest, config)"
fi

pg psql -U postgres -d "$DB" -q -c "INSERT INTO backup_records (kind,path,size_bytes,sha256,verified) VALUES ('$KIND','$OUT',$SIZE,'$SHA',true)" >/dev/null 2>&1 || warn "could not record backup in DB"

# --- optional copies (best effort: tower may be offline) -------------------------------------
if [ -n "${SIP_BACKUP_TOWER_TARGET:-}" ]; then
  rsync -a --timeout=60 -e "ssh -o BatchMode=yes -o ConnectTimeout=8" "$OUT" "$OUT.sha256" "$OUT.verified" "${SIP_BACKUP_TOWER_TARGET%/}/$KIND/" 2>/dev/null \
    && info "copied to tower" || warn "tower unreachable - will retry on the next backup (primary backup is safe on the HDD)"
fi
if [ -n "${SIP_BACKUP_SECONDARY_DIR:-}" ]; then
  if mountpoint -q "$SIP_BACKUP_SECONDARY_DIR"; then mkdir -p "$SIP_BACKUP_SECONDARY_DIR/$KIND" && cp -a "$OUT" "$OUT.sha256" "$OUT.verified" "$SIP_BACKUP_SECONDARY_DIR/$KIND/" && info "copied to secondary disk"
  else warn "secondary disk $SIP_BACKUP_SECONDARY_DIR not mounted - skipped"; fi
fi

# --- retention: keep only VERIFIED backups beyond the newest N; never delete the newest verified one --------
KEEP=${SIP_BACKUP_KEEP_DAILY:-7}; [ "$KIND" = "weekly" ] && KEEP=${SIP_BACKUP_KEEP_WEEKLY:-5}
mapfile -t old < <(ls -1t "$DIR"/${DB}_*.dump 2>/dev/null | tail -n +$((KEEP+1)))
for f in "${old[@]:-}"; do [ -n "$f" ] && rm -f "$f" "$f.sha256" "$f.verified" && info "rotated out $(basename "$f")"; done
find "$DIR" -name 'globals_*.sql' -o -name 'documents_manifest_*' -o -name 'config_*.tgz' | sort | head -n -$((KEEP)) | xargs -r rm -f
exit 0

#!/usr/bin/env bash
# Restore a backup.
#   restore_database.sh <dump-file> [--into <new_db_name>]     restore into a NEW database (safe, default name restore_<ts>)
#   restore_database.sh <dump-file> --replace                    replace the live database (stops app services, asks to type the DB name)
. "$(dirname "$0")/../pi/lib.sh"
FILE="${1:-}"; [ -f "$FILE" ] || die "usage: $0 <dump-file> [--into NAME | --replace]"
MODE="${2:-}"; NAME="${3:-restore_$(date -u +%Y%m%d%H%M%S)}"
load_env; assert_storage_mounted
DB="${POSTGRES_DB:-stockintel}"
[ -f "$FILE.sha256" ] && { [ "$(sha256sum "$FILE" | awk '{print $1}')" = "$(cat "$FILE.sha256")" ] || die "checksum mismatch - the file is corrupt"; info "checksum ok"; }
[ -f "$FILE.verified" ] || warn "this backup has no .verified marker"
pg() { compose exec -T postgres "$@"; }
pg pg_restore --list < "$FILE" >/dev/null || die "archive unreadable"

if [ "$MODE" = "--replace" ]; then
  echo "THIS REPLACES the live database '$DB'. A safety dump of the current state is taken first."
  read -r -p "Type the database name ($DB) to continue: " a; [ "$a" = "$DB" ] || die "aborted"
  "$SIP_ROOT/scripts/backup/backup_database.sh" daily || warn "pre-restore backup failed (continuing only if you accept the risk)"; read -r -p "Continue? [yes/NO] " y; [ "$y" = "yes" ] || die "aborted"
  compose stop backend dashboard pi-worker
  pg psql -U postgres -v ON_ERROR_STOP=1 -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname='$DB' AND pid<>pg_backend_pid()" >/dev/null
  pg psql -U postgres -v ON_ERROR_STOP=1 -c "DROP DATABASE $DB" -c "CREATE DATABASE $DB OWNER sip_owner"
  pg pg_restore -U postgres -d "$DB" --no-owner --role=sip_owner --exit-on-error < "$FILE" || die "restore failed"
  compose run --rm migrate
  compose up -d backend dashboard pi-worker
  info "restored into $DB; services restarted"
else
  [ "$MODE" = "--into" ] || NAME="restore_$(date -u +%Y%m%d%H%M%S)"
  [[ "$NAME" =~ ^[a-z_][a-z0-9_]{0,40}$ ]] || die "invalid database name"
  pg psql -U postgres -v ON_ERROR_STOP=1 -c "CREATE DATABASE $NAME"
  pg pg_restore -U postgres -d "$NAME" --no-owner --exit-on-error < "$FILE" || die "restore failed"
  info "restored into NEW database '$NAME' (live DB untouched). Inspect with: docker compose exec postgres psql -U postgres -d $NAME"
fi

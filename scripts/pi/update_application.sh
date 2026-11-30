#!/usr/bin/env bash
# Safe upgrade: verified backup first, then pull/build/migrate. Rolls code back if migration fails.
. "$(dirname "$0")/lib.sh"
load_env; assert_storage_mounted
cd "$SIP_ROOT"
git diff --quiet || die "uncommitted local changes in the repo - commit or stash them first"
OLD=$(git rev-parse HEAD)
info "Pre-upgrade backup (must verify)..."
"$SIP_ROOT/scripts/backup/backup_database.sh" daily || die "backup failed - aborting upgrade"
git pull --ff-only || die "git pull failed"
NEW=$(git rev-parse HEAD); [ "$OLD" != "$NEW" ] || info "already up to date (rebuilding anyway)"
compose build
if ! compose run --rm migrate; then
  warn "MIGRATION FAILED - rolling code back to $OLD"
  git checkout -q "$OLD"; compose build
  die "Upgrade aborted; database untouched or restore with scripts/backup/restore_database.sh (see docs/DISASTER_RECOVERY.md)"
fi
compose up -d backend dashboard pi-worker
compose up -d --wait backend dashboard
"$SIP_ROOT/scripts/pi/health_check.sh" || warn "health check reported problems"
info "Updated $OLD -> $NEW"

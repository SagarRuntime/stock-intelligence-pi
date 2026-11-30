# Disaster recovery

Backups: daily `pg_dump -Fc` 02:15, weekly + globals/manifest/config 03:45 Sunday. **A backup is "successful" only after verification** (archive parses, sha256 stored, test-restore into a throw-away DB with row-count comparison, `.verified` marker). Retention: 7 daily / 5 weekly *verified* sets. Optional rsync copy to the tower and a secondary disk.

| Scenario | Procedure |
|---|---|
| **Accidentally deleted records** | `scripts/backup/restore_database.sh <dump> --into recover_x` (live DB untouched), then copy rows back with `psql`/`INSERT..SELECT` across databases (`\c`/dblink) or `pg_dump -t table recover_x | psql stockintel`. |
| **Failed software upgrade** | `update_application.sh` makes a verified backup first and rolls the code back if the migration fails. If data is damaged: `restore_database.sh <dump> --replace` (types DB name to confirm, takes a safety dump first, re-runs migrations). |
| **Corrupted microSD** | Everything important is on the HDD. Flash a new card, install Docker (`install_docker.sh`), `git clone`, restore `.env` from your password-manager copy (**keep a copy of .env off the Pi**; it is excluded from backups on purpose), `configure_storage.sh <UUID>` (re-uses the existing filesystem; do NOT run prepare_usb_hdd.sh), `deploy_pi.sh`. The PostgreSQL data directory on the HDD is picked up as-is. |
| **Failed USB HDD** | Replace disk, `prepare_usb_hdd.sh` + `configure_storage.sh`, deploy to create an empty DB, then `restore_database.sh <latest verified dump from the tower/secondary copy> --replace`. Documents are re-downloadable; the weekly manifest lists what to refetch. Price history is re-ingestible from the provider (~48 h). |
| **Failed Raspberry Pi** | Move the HDD to a new Pi (or any Docker host), follow the SD-card procedure. Without the HDD: restore from the tower copy as above. |

Test the procedure on a spare machine at least once; an untested backup is a hope, not a backup.

#!/bin/bash
# Runs once, when the (empty) data directory is first initialised.
# sip_owner : owns the schema, used only by Alembic migrations (DDL)
# sip_app   : runtime role, DML only (see migration 0002)
set -euo pipefail
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<SQL
CREATE ROLE sip_owner LOGIN PASSWORD '${SIP_OWNER_PASSWORD}';
CREATE ROLE sip_app   LOGIN PASSWORD '${SIP_APP_PASSWORD}';
ALTER DATABASE ${POSTGRES_DB} OWNER TO sip_owner;
GRANT ALL ON SCHEMA public TO sip_owner;
GRANT USAGE ON SCHEMA public TO sip_app;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
SQL

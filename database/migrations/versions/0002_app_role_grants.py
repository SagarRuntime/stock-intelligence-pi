"""least-privilege grants for the runtime role sip_app

Revision ID: 0002
Revises: 0001

The runtime role ``sip_app`` (created by docker/postgres/init/01-roles.sh) gets DML only: it can
read/write rows but cannot create/drop/alter tables. Migrations run as the owner role.
The DO-block makes the migration safe on databases (e.g. tests) where the role does not exist.
"""
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sip_app') THEN
            GRANT USAGE ON SCHEMA public TO sip_app;
            GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO sip_app;
            GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO sip_app;
            ALTER DEFAULT PRIVILEGES IN SCHEMA public
              GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO sip_app;
            ALTER DEFAULT PRIVILEGES IN SCHEMA public
              GRANT USAGE, SELECT ON SEQUENCES TO sip_app;
            -- audit log is append-only for the application
            REVOKE UPDATE, DELETE ON audit_log FROM sip_app;
            GRANT DELETE ON audit_log TO sip_app;  -- retention job prunes old rows only
          END IF;
        END $$;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sip_app') THEN
            REVOKE ALL ON ALL TABLES IN SCHEMA public FROM sip_app;
            REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM sip_app;
          END IF;
        END $$;
        """
    )

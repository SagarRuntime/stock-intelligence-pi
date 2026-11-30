"""expand notification_status to varchar(20)

Revision ID: 0006
Revises: 0005
"""
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE alert_events ALTER COLUMN notification_status TYPE VARCHAR(20)")


def downgrade() -> None:
    # Truncate any values longer than 12 chars before downgrading
    op.execute("UPDATE alert_events SET notification_status='PENDING' WHERE length(notification_status) > 12")
    op.execute("ALTER TABLE alert_events ALTER COLUMN notification_status TYPE VARCHAR(12)")

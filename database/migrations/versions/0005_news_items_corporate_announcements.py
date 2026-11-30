"""Phase 5: news_items and corporate_announcements tables.

Revision ID: 0005
Revises: 0004
"""
import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "news_items",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("instrument_id", sa.BigInteger(), nullable=True),
        sa.Column("symbol", sa.String(length=40), server_default="", nullable=False),
        sa.Column("headline", sa.String(length=1000), nullable=False),
        sa.Column("summary", sa.Text(), server_default="", nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("source", sa.String(length=80), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sentiment", sa.String(length=12), server_default="neutral", nullable=False),
        sa.Column("category", sa.String(length=30), server_default="other", nullable=False),
        sa.Column("retrieved_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("is_demo", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["instrument_id"], ["instruments.id"],
            name=op.f("fk_news_items_instrument_id_instruments"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_news_items")),
        sa.UniqueConstraint("instrument_id", "url", name="uq_news_instrument_url"),
    )
    op.create_index("ix_news_instrument_published", "news_items", ["instrument_id", "published_at"])
    op.create_index("ix_news_category", "news_items", ["category"])
    op.create_index("ix_news_sentiment", "news_items", ["sentiment"])

    op.create_table(
        "corporate_announcements",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("instrument_id", sa.BigInteger(), nullable=True),
        sa.Column("symbol", sa.String(length=40), server_default="", nullable=False),
        sa.Column("exchange", sa.String(length=5), nullable=False),
        sa.Column("subject", sa.String(length=1000), nullable=False),
        sa.Column("attachment_url", sa.Text(), server_default="", nullable=False),
        sa.Column("announced_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("category", sa.String(length=30), server_default="other", nullable=False),
        sa.Column("scrip_code", sa.String(length=20), server_default="", nullable=False),
        sa.Column("retrieved_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["instrument_id"], ["instruments.id"],
            name=op.f("fk_corp_ann_instrument_id_instruments"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_corporate_announcements")),
    )
    op.create_index("ix_corp_ann_instrument_date", "corporate_announcements", ["instrument_id", "announced_at"])
    op.create_index("ix_corp_ann_symbol", "corporate_announcements", ["symbol"])
    op.create_index("ix_corp_ann_category", "corporate_announcements", ["category"])


def downgrade() -> None:
    op.drop_index("ix_corp_ann_category", table_name="corporate_announcements")
    op.drop_index("ix_corp_ann_symbol", table_name="corporate_announcements")
    op.drop_index("ix_corp_ann_instrument_date", table_name="corporate_announcements")
    op.drop_table("corporate_announcements")

    op.drop_index("ix_news_sentiment", table_name="news_items")
    op.drop_index("ix_news_category", table_name="news_items")
    op.drop_index("ix_news_instrument_published", table_name="news_items")
    op.drop_table("news_items")

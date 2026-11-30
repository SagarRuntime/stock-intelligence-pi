"""phase3 documents extracted_facts customer_suppliers sector_intelligence

Revision ID: 0004
Revises: 0003
"""
import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "documents",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("instrument_id", sa.BigInteger(), nullable=True),
        sa.Column("company_id", sa.BigInteger(), nullable=True),
        sa.Column("doc_type", sa.String(length=20), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("file_path", sa.Text(), nullable=True),
        sa.Column("file_hash", sa.String(length=64), nullable=True),
        sa.Column("pages", sa.Integer(), nullable=True),
        sa.Column("published_date", sa.Date(), nullable=True),
        sa.Column("fiscal_year", sa.String(length=10), nullable=True),
        sa.Column("downloaded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ocr_required", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("is_demo", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "doc_type IN ('annual_report','presentation','transcript','announcement','credit_rating')",
            name="ck_documents_doc_type_valid",
        ),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], name=op.f("fk_documents_company_id_companies"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["instrument_id"], ["instruments.id"], name=op.f("fk_documents_instrument_id_instruments"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_documents")),
    )
    op.create_index("ix_documents_company", "documents", ["company_id"], unique=False)
    op.create_index("ix_documents_hash", "documents", ["file_hash"], unique=False)
    op.create_index("ix_documents_instrument", "documents", ["instrument_id", "published_date"], unique=False)

    op.create_table(
        "extracted_facts",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("document_id", sa.BigInteger(), nullable=False),
        sa.Column("instrument_id", sa.BigInteger(), nullable=False),
        sa.Column("fact_type", sa.String(length=30), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("confidence", sa.String(length=12), nullable=False),
        sa.Column("source_excerpt", sa.Text(), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=True),
        sa.Column("extraction_model", sa.String(length=80), nullable=True),
        sa.Column("extraction_version", sa.String(length=20), nullable=True),
        sa.Column("human_verified", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "fact_type IN ('business_description','product','segment','plant','customer','supplier',"
            "'competitor','management','capacity','order_book','risk','outlook','rating')",
            name="ck_extracted_facts_fact_type_valid",
        ),
        sa.CheckConstraint(
            "confidence IN ('high','medium','low','unverified')",
            name="ck_extracted_facts_confidence_valid",
        ),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], name=op.f("fk_extracted_facts_document_id_documents"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["instrument_id"], ["instruments.id"], name=op.f("fk_extracted_facts_instrument_id_instruments"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_extracted_facts")),
    )
    op.create_index("ix_extracted_facts_document", "extracted_facts", ["document_id"], unique=False)
    op.create_index("ix_extracted_facts_instrument", "extracted_facts", ["instrument_id", "fact_type"], unique=False)

    op.create_table(
        "customer_suppliers",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("instrument_id", sa.BigInteger(), nullable=False),
        sa.Column("entity_name", sa.String(length=300), nullable=False),
        sa.Column("relationship", sa.String(length=12), nullable=False),
        sa.Column("named_explicitly", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("category_description", sa.Text(), nullable=True),
        sa.Column("source_document_id", sa.BigInteger(), nullable=True),
        sa.Column("confidence", sa.String(length=12), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "relationship IN ('CUSTOMER','SUPPLIER','COMPETITOR')",
            name="ck_customer_suppliers_relationship_valid",
        ),
        sa.CheckConstraint(
            "confidence IN ('high','medium','low','unverified')",
            name="ck_customer_suppliers_cs_confidence_valid",
        ),
        sa.ForeignKeyConstraint(["instrument_id"], ["instruments.id"], name=op.f("fk_customer_suppliers_instrument_id_instruments"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["source_document_id"], ["documents.id"], name=op.f("fk_customer_suppliers_source_document_id_documents"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_customer_suppliers")),
    )
    op.create_index("ix_cs_instrument", "customer_suppliers", ["instrument_id", "relationship"], unique=False)

    op.create_table(
        "sector_intelligence",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("sector", sa.String(length=100), nullable=False),
        sa.Column("industry", sa.String(length=150), nullable=True),
        sa.Column("metric_name", sa.String(length=100), nullable=False),
        sa.Column("metric_value", sa.Text(), nullable=True),
        sa.Column("unit", sa.String(length=30), nullable=True),
        sa.Column("geography", sa.String(length=60), nullable=False),
        sa.Column("reference_period", sa.String(length=20), nullable=True),
        sa.Column("source", sa.String(length=200), nullable=True),
        sa.Column("update_date", sa.Date(), nullable=True),
        sa.Column("confidence", sa.String(length=12), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sector_intelligence")),
        sa.UniqueConstraint("sector", "industry", "metric_name", "reference_period", name="uq_sector_intel"),
    )
    op.create_index("ix_sector_intel_sector", "sector_intelligence", ["sector", "update_date"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_sector_intel_sector", table_name="sector_intelligence")
    op.drop_table("sector_intelligence")
    op.drop_index("ix_cs_instrument", table_name="customer_suppliers")
    op.drop_table("customer_suppliers")
    op.drop_index("ix_extracted_facts_instrument", table_name="extracted_facts")
    op.drop_index("ix_extracted_facts_document", table_name="extracted_facts")
    op.drop_table("extracted_facts")
    op.drop_index("ix_documents_instrument", table_name="documents")
    op.drop_index("ix_documents_hash", table_name="documents")
    op.drop_index("ix_documents_company", table_name="documents")
    op.drop_table("documents")

"""Phase 3 models: document intelligence, extracted facts, customer/supplier, sector intelligence.

Design notes
------------
* Every ExtractedFact MUST have a source_excerpt (the verbatim quote from the document).
  AI-generated content without source evidence is never stored.
* CustomerSupplier.named_explicitly distinguishes companies mentioned by name vs inferred
  from category descriptions. Never invent names.
* SectorIntelligence stores macro/sector metrics with full provenance.
* is_demo=True on all synthetic/generated rows.
"""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from database.models.base import Base


class Document(Base):
    """A downloaded PDF/document associated with an instrument."""

    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint(
            "doc_type IN ('annual_report','presentation','transcript','announcement','credit_rating')",
            name="doc_type_valid",
        ),
        Index("ix_documents_instrument", "instrument_id", "published_date"),
        Index("ix_documents_company", "company_id"),
        Index("ix_documents_hash", "file_hash"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    instrument_id: Mapped[int | None] = mapped_column(ForeignKey("instruments.id", ondelete="CASCADE"))
    company_id: Mapped[int | None] = mapped_column(ForeignKey("companies.id", ondelete="SET NULL"))
    doc_type: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(500))
    source_url: Mapped[str | None] = mapped_column(Text)
    file_path: Mapped[str | None] = mapped_column(Text)
    file_hash: Mapped[str | None] = mapped_column(String(64))   # SHA-256 hex
    pages: Mapped[int | None] = mapped_column(Integer)
    published_date: Mapped[date | None] = mapped_column(Date)
    fiscal_year: Mapped[str | None] = mapped_column(String(10))  # e.g. FY2024
    downloaded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ocr_required: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ExtractedFact(Base):
    """A single fact extracted from a document. MUST have source_excerpt.

    Every fact carries the verbatim quote (source_excerpt) from the source document so that
    any reader can verify the claim. AI-generated summaries without evidence are never stored.
    """

    __tablename__ = "extracted_facts"
    __table_args__ = (
        CheckConstraint(
            "fact_type IN ('business_description','product','segment','plant','customer','supplier',"
            "'competitor','management','capacity','order_book','risk','outlook','rating')",
            name="fact_type_valid",
        ),
        CheckConstraint(
            "confidence IN ('high','medium','low','unverified')",
            name="confidence_valid",
        ),
        Index("ix_extracted_facts_instrument", "instrument_id", "fact_type"),
        Index("ix_extracted_facts_document", "document_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id", ondelete="CASCADE"))
    fact_type: Mapped[str] = mapped_column(String(30))
    value: Mapped[str] = mapped_column(Text)                     # the extracted fact text
    confidence: Mapped[str] = mapped_column(String(12), default="unverified")
    source_excerpt: Mapped[str] = mapped_column(Text)            # REQUIRED: verbatim quote
    page_number: Mapped[int | None] = mapped_column(Integer)
    extraction_model: Mapped[str | None] = mapped_column(String(80))   # e.g. 'llama3', 'regex_v1'
    extraction_version: Mapped[str | None] = mapped_column(String(20))
    human_verified: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CustomerSupplier(Base):
    """Named or category-level customer/supplier/competitor relationships.

    named_explicitly=True  : the entity name appears verbatim in a source document.
    named_explicitly=False : only a category is known (e.g. 'large auto OEM'); name is NOT invented.
    """

    __tablename__ = "customer_suppliers"
    __table_args__ = (
        CheckConstraint(
            "relationship IN ('CUSTOMER','SUPPLIER','COMPETITOR')",
            name="relationship_valid",
        ),
        CheckConstraint(
            "confidence IN ('high','medium','low','unverified')",
            name="cs_confidence_valid",
        ),
        Index("ix_cs_instrument", "instrument_id", "relationship"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id", ondelete="CASCADE"))
    entity_name: Mapped[str] = mapped_column(String(300))
    relationship: Mapped[str] = mapped_column(String(12))
    named_explicitly: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    category_description: Mapped[str | None] = mapped_column(Text)
    source_document_id: Mapped[int | None] = mapped_column(ForeignKey("documents.id", ondelete="SET NULL"))
    confidence: Mapped[str] = mapped_column(String(12), default="unverified")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SectorIntelligence(Base):
    """Macro/sector-level metrics with full provenance."""

    __tablename__ = "sector_intelligence"
    __table_args__ = (
        UniqueConstraint("sector", "industry", "metric_name", "reference_period", name="uq_sector_intel"),
        Index("ix_sector_intel_sector", "sector", "update_date"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    sector: Mapped[str] = mapped_column(String(100))
    industry: Mapped[str | None] = mapped_column(String(150))
    metric_name: Mapped[str] = mapped_column(String(100))
    metric_value: Mapped[str | None] = mapped_column(Text)       # stored as text; parse as needed
    unit: Mapped[str | None] = mapped_column(String(30))
    geography: Mapped[str] = mapped_column(String(60), default="India")
    reference_period: Mapped[str | None] = mapped_column(String(20))  # e.g. 'FY2024', 'Q3FY24'
    source: Mapped[str | None] = mapped_column(String(200))
    update_date: Mapped[date | None] = mapped_column(Date)
    confidence: Mapped[str] = mapped_column(String(12), default="medium")
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

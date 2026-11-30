"""Phase 2 models: financial statements, ratios, ownership, shareholding, dividends.

Design notes
------------
* ``FinancialStatement`` stores one period (annual or quarterly) of raw line items as JSONB
  (``data`` column). This avoids a column-per-metric schema that breaks every time a new
  metric is added. Computed ratios live in ``FinancialRatio`` (also JSONB) so they can be
  recalculated without touching the raw data.
* ``standalone`` flag: SEBI requires both standalone and consolidated results. We store both
  and never silently mix them. The dashboard always shows which one is displayed.
* ``period_end`` is the last day of the reporting period (e.g. 2024-03-31 for FY2024 annual).
  ``period_type`` is 'annual' or 'quarterly'. Together they form the natural key.
* ``source_*`` columns on every row: source name, URL/file reference, publication date,
  retrieval date, confidence, verification status. No fact is stored without provenance.
* Sector-specific templates (banks/NBFCs, insurers) are handled by storing extra keys in the
  JSONB ``data`` dict — no separate table needed.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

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
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from database.models.base import MONEY, PRICE, RATIO, Base


class FinancialStatement(Base):
    """One period of raw financial line items (income statement + balance sheet + cash flow).

    ``data`` keys follow a stable snake_case vocabulary documented in docs/FINANCIALS.md.
    Unknown keys are stored as-is and flagged with ``data_quality_flags``.
    """

    __tablename__ = "financial_statements"
    __table_args__ = (
        UniqueConstraint(
            "instrument_id", "period_end", "period_type", "standalone",
            name="uq_fin_stmt_period",
        ),
        CheckConstraint("period_type IN ('annual','quarterly')", name="period_type_valid"),
        CheckConstraint(
            "result_type IN ('audited','unaudited','limited_review','provisional')",
            name="result_type_valid",
        ),
        CheckConstraint(
            "sector_template IN ('generic','bank','nbfc','insurer','nbfc_mfi')",
            name="sector_template_valid",
        ),
        Index("ix_fin_stmt_instrument", "instrument_id", "period_type", "period_end"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id", ondelete="CASCADE"))
    period_end: Mapped[date] = mapped_column(Date)
    period_type: Mapped[str] = mapped_column(String(10))          # annual | quarterly
    standalone: Mapped[bool] = mapped_column(Boolean)             # True=standalone, False=consolidated
    result_type: Mapped[str] = mapped_column(String(20), default="unaudited")
    sector_template: Mapped[str] = mapped_column(String(12), default="generic")
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    unit: Mapped[str] = mapped_column(String(10), default="cr")   # cr | lakh | absolute
    data: Mapped[dict[str, Any]] = mapped_column(JSONB)           # all line items
    data_quality_flags: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    # provenance
    source: Mapped[str | None] = mapped_column(String(100))       # e.g. 'BSE_XBRL', 'screener.in'
    source_url: Mapped[str | None] = mapped_column(Text)
    source_publication_date: Mapped[date | None] = mapped_column(Date)
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    confidence: Mapped[str] = mapped_column(String(10), default="medium")  # high|medium|low
    verified: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    provider: Mapped[str | None] = mapped_column(String(30))


class FinancialRatio(Base):
    """Computed ratios for one period. Recalculated from FinancialStatement; never edited directly."""

    __tablename__ = "financial_ratios"
    __table_args__ = (
        UniqueConstraint(
            "instrument_id", "period_end", "period_type", "standalone",
            name="uq_fin_ratio_period",
        ),
        Index("ix_fin_ratio_instrument", "instrument_id", "period_type", "period_end"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id", ondelete="CASCADE"))
    period_end: Mapped[date] = mapped_column(Date)
    period_type: Mapped[str] = mapped_column(String(10))
    standalone: Mapped[bool] = mapped_column(Boolean)
    ratios: Mapped[dict[str, Any]] = mapped_column(JSONB)          # all computed ratios
    algo_version: Mapped[str] = mapped_column(String(20))
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))


class ShareholdingPattern(Base):
    """Quarterly shareholding pattern (SEBI format). One row per quarter per instrument."""

    __tablename__ = "shareholding_patterns"
    __table_args__ = (
        UniqueConstraint("instrument_id", "quarter_end", name="uq_shareholding_quarter"),
        Index("ix_shareholding_instrument", "instrument_id", "quarter_end"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id", ondelete="CASCADE"))
    quarter_end: Mapped[date] = mapped_column(Date)
    # top-level buckets (%)
    promoter_pct: Mapped[Decimal | None] = mapped_column(RATIO)
    promoter_pledged_pct: Mapped[Decimal | None] = mapped_column(RATIO)  # % of promoter holding pledged
    fii_fpi_pct: Mapped[Decimal | None] = mapped_column(RATIO)
    dii_pct: Mapped[Decimal | None] = mapped_column(RATIO)
    mutual_fund_pct: Mapped[Decimal | None] = mapped_column(RATIO)
    public_pct: Mapped[Decimal | None] = mapped_column(RATIO)
    employee_trust_pct: Mapped[Decimal | None] = mapped_column(RATIO)
    total_shares: Mapped[int | None] = mapped_column(BigInteger)
    # full breakdown stored as JSONB (top shareholders, category details)
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # provenance
    source: Mapped[str | None] = mapped_column(String(100))
    source_url: Mapped[str | None] = mapped_column(Text)
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    provider: Mapped[str | None] = mapped_column(String(30))


class InsiderTransaction(Base):
    """SEBI insider trading disclosures."""

    __tablename__ = "insider_transactions"
    __table_args__ = (
        UniqueConstraint("instrument_id", "transaction_date", "person_name", "quantity",
                         name="uq_insider_txn"),
        Index("ix_insider_instrument", "instrument_id", "transaction_date"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id", ondelete="CASCADE"))
    person_name: Mapped[str] = mapped_column(String(200))
    person_category: Mapped[str | None] = mapped_column(String(50))  # promoter|director|KMP|other
    transaction_type: Mapped[str] = mapped_column(String(10))        # BUY|SELL|PLEDGE|REVOKE
    transaction_date: Mapped[date] = mapped_column(Date)
    quantity: Mapped[int] = mapped_column(BigInteger)
    price: Mapped[Decimal | None] = mapped_column(PRICE)
    value_cr: Mapped[Decimal | None] = mapped_column(MONEY)
    pre_holding_pct: Mapped[Decimal | None] = mapped_column(RATIO)
    post_holding_pct: Mapped[Decimal | None] = mapped_column(RATIO)
    source: Mapped[str | None] = mapped_column(String(100))
    source_url: Mapped[str | None] = mapped_column(Text)
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))


class DividendEvent(Base):
    """Dividend history (derived from corporate_actions but denormalised for fast calendar queries)."""

    __tablename__ = "dividend_events"
    __table_args__ = (
        UniqueConstraint("instrument_id", "ex_date", "dividend_type", name="uq_dividend_event"),
        Index("ix_dividend_ex_date", "ex_date"),
        Index("ix_dividend_instrument", "instrument_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id", ondelete="CASCADE"))
    corporate_action_id: Mapped[int | None] = mapped_column(
        ForeignKey("corporate_actions.id", ondelete="SET NULL")
    )
    dividend_type: Mapped[str] = mapped_column(String(20))   # INTERIM|FINAL|SPECIAL
    amount_per_share: Mapped[Decimal] = mapped_column(PRICE)
    face_value: Mapped[Decimal | None] = mapped_column(PRICE)
    announcement_date: Mapped[date | None] = mapped_column(Date)
    board_date: Mapped[date | None] = mapped_column(Date)
    ex_date: Mapped[date | None] = mapped_column(Date)
    record_date: Mapped[date | None] = mapped_column(Date)
    payment_date: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(24), default="PROPOSED")
    fiscal_year: Mapped[str | None] = mapped_column(String(10))  # e.g. FY2024
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    source: Mapped[str | None] = mapped_column(String(100))
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CompanyProfile(Base):
    """Extended company metadata: description, management, auditors, credit ratings.
    One row per company (upserted). Phase 3 adds extracted facts with source evidence."""

    __tablename__ = "company_profiles"

    company_id: Mapped[int] = mapped_column(
        ForeignKey("companies.id", ondelete="CASCADE"), primary_key=True
    )
    description: Mapped[str | None] = mapped_column(Text)
    business_segments: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    products_services: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    management: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )  # [{name, designation, din}]
    auditors: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    credit_ratings: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )  # [{agency, rating, outlook, date, instrument_type}]
    website: Mapped[str | None] = mapped_column(String(300))
    registered_office: Mapped[str | None] = mapped_column(Text)
    cin: Mapped[str | None] = mapped_column(String(21))  # Corporate Identity Number
    source: Mapped[str | None] = mapped_column(String(100))
    source_url: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))


class SectorSnapshot(Base):
    """Weekly sector-level aggregated metrics (breadth, valuation, growth).
    Populated by the sector_update job. Phase 3 adds richer sector intelligence."""

    __tablename__ = "sector_snapshots"
    __table_args__ = (
        UniqueConstraint("sector", "snap_date", name="uq_sector_snapshot"),
        Index("ix_sector_snap_date", "snap_date"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    sector: Mapped[str] = mapped_column(String(100))
    snap_date: Mapped[date] = mapped_column(Date)
    constituent_count: Mapped[int] = mapped_column(Integer, default=0)
    above_50dma_pct: Mapped[Decimal | None] = mapped_column(RATIO)
    above_200dma_pct: Mapped[Decimal | None] = mapped_column(RATIO)
    median_pe: Mapped[Decimal | None] = mapped_column(RATIO)
    median_pb: Mapped[Decimal | None] = mapped_column(RATIO)
    median_roe: Mapped[Decimal | None] = mapped_column(RATIO)
    median_roce: Mapped[Decimal | None] = mapped_column(RATIO)
    perf_1m_pct: Mapped[Decimal | None] = mapped_column(RATIO)
    perf_3m_pct: Mapped[Decimal | None] = mapped_column(RATIO)
    perf_6m_pct: Mapped[Decimal | None] = mapped_column(RATIO)
    perf_1y_pct: Mapped[Decimal | None] = mapped_column(RATIO)
    perf_vs_nifty_1y_pct: Mapped[Decimal | None] = mapped_column(RATIO)
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


__all__ = [
    "CompanyProfile",
    "DividendEvent",
    "FinancialRatio",
    "FinancialStatement",
    "InsiderTransaction",
    "SectorSnapshot",
    "ShareholdingPattern",
]

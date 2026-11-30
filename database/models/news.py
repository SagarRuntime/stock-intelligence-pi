"""News items and corporate announcements database models (Phase 5)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from database.models.base import Base


class NewsItemModel(Base):
    """A news article or headline associated with an instrument."""

    __tablename__ = "news_items"
    __table_args__ = (
        UniqueConstraint("instrument_id", "url", name="uq_news_instrument_url"),
        Index("ix_news_instrument_published", "instrument_id", "published_at"),
        Index("ix_news_category", "category"),
        Index("ix_news_sentiment", "sentiment"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    instrument_id: Mapped[int | None] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE"), nullable=True
    )
    # symbol stored denormalised for fast lookup without join
    symbol: Mapped[str] = mapped_column(String(40), default="", server_default="")
    headline: Mapped[str] = mapped_column(String(1000))
    summary: Mapped[str] = mapped_column(Text, default="", server_default="")
    url: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(80))
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # keyword-based only, NOT LLM
    sentiment: Mapped[str] = mapped_column(String(12), default="neutral", server_default="neutral")
    category: Mapped[str] = mapped_column(String(30), default="other", server_default="other")
    retrieved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    is_demo: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class CorporateAnnouncementModel(Base):
    """A corporate announcement from NSE or BSE."""

    __tablename__ = "corporate_announcements"
    __table_args__ = (
        Index("ix_corp_ann_instrument_date", "instrument_id", "announced_at"),
        Index("ix_corp_ann_symbol", "symbol"),
        Index("ix_corp_ann_category", "category"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    instrument_id: Mapped[int | None] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE"), nullable=True
    )
    symbol: Mapped[str] = mapped_column(String(40), default="", server_default="")
    exchange: Mapped[str] = mapped_column(String(5))
    subject: Mapped[str] = mapped_column(String(1000))
    attachment_url: Mapped[str] = mapped_column(Text, default="", server_default="")
    announced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    category: Mapped[str] = mapped_column(String(30), default="other", server_default="other")
    scrip_code: Mapped[str] = mapped_column(String(20), default="", server_default="")
    retrieved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

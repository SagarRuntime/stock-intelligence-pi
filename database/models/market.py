"""Instrument master, candles, corporate actions, indicators and support/resistance zones."""

from __future__ import annotations

import uuid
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
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from database.models.base import PRICE, RATIO, Base


class Company(Base):
    """One legal entity. NSE and BSE listings of the same company share a company row (via ISIN)."""

    __tablename__ = "companies"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(String(300))
    primary_isin: Mapped[str | None] = mapped_column(String(12), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Instrument(Base):
    __tablename__ = "instruments"
    __table_args__ = (
        UniqueConstraint("exchange", "symbol", "series", name="uq_instruments_listing"),
        CheckConstraint("exchange IN ('NSE','BSE')", name="exchange_valid"),
        CheckConstraint("instrument_type IN ('EQUITY','INDEX','ETF')", name="type_valid"),
        CheckConstraint("priority BETWEEN 1 AND 7", name="priority_range"),
        Index("ix_instruments_isin", "isin"),
        Index("ix_instruments_company", "company_id"),
        Index("ix_instruments_priority", "priority", "id"),
        Index("ix_instruments_sector", "sector"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    company_id: Mapped[int | None] = mapped_column(ForeignKey("companies.id"))
    exchange: Mapped[str] = mapped_column(String(3))
    symbol: Mapped[str] = mapped_column(String(40))
    series: Mapped[str] = mapped_column(String(8), default="EQ", server_default="EQ")
    instrument_type: Mapped[str] = mapped_column(String(8), default="EQUITY", server_default="EQUITY")
    name: Mapped[str] = mapped_column(String(300))
    isin: Mapped[str | None] = mapped_column(String(12))
    security_code: Mapped[str | None] = mapped_column(String(20))  # BSE scrip code / provider token
    sector: Mapped[str | None] = mapped_column(String(100))
    industry: Mapped[str | None] = mapped_column(String(150))
    listing_status: Mapped[str] = mapped_column(String(12), default="LISTED", server_default="LISTED")
    listing_date: Mapped[date | None] = mapped_column(Date)
    face_value: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    trading_status: Mapped[str] = mapped_column(String(12), default="ACTIVE", server_default="ACTIVE")
    suspension_status: Mapped[str | None] = mapped_column(String(40))  # e.g. 'SUSPENDED', 'ASM-4', NULL
    delisted_on: Mapped[date | None] = mapped_column(Date)
    priority: Mapped[int] = mapped_column(SmallInteger, default=6, server_default="6")
    market_cap_cr: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    provider: Mapped[str | None] = mapped_column(String(30))
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    last_provider_update: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completeness_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class InstrumentAlias(Base):
    """Symbol / ISIN history so renamed or re-coded securities keep one continuous history."""

    __tablename__ = "instrument_aliases"
    __table_args__ = (Index("ix_instrument_aliases_lookup", "exchange", "symbol"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id", ondelete="CASCADE"))
    exchange: Mapped[str] = mapped_column(String(3))
    symbol: Mapped[str] = mapped_column(String(40))
    isin: Mapped[str | None] = mapped_column(String(12))
    valid_from: Mapped[date | None] = mapped_column(Date)
    valid_to: Mapped[date | None] = mapped_column(Date)
    reason: Mapped[str | None] = mapped_column(String(200))


class IndexConstituent(Base):
    """Membership of NIFTY 50 / NEXT 50 / 200 / 500 etc. Drives ingestion priority."""

    __tablename__ = "index_constituents"
    __table_args__ = (UniqueConstraint("index_name", "instrument_id", "valid_from", name="uq_index_member"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    index_name: Mapped[str] = mapped_column(String(40))
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id", ondelete="CASCADE"))
    weight: Mapped[Decimal | None] = mapped_column(Numeric(8, 4))
    valid_from: Mapped[date] = mapped_column(Date, server_default=func.current_date())
    valid_to: Mapped[date | None] = mapped_column(Date)


class WatchlistItem(Base):
    __tablename__ = "watchlist"
    __table_args__ = (UniqueConstraint("instrument_id", name="uq_watchlist_instrument"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id", ondelete="CASCADE"))
    notes: Mapped[str | None] = mapped_column(Text)
    alerts_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Candle(Base):
    """OHLCV. ``timeframe`` is '1d' or an intraday code ('5m'). Unadjusted prices + adj_close.

    PK (instrument_id, timeframe, ts) prevents duplicate candles and makes inserts idempotent
    (``INSERT .. ON CONFLICT DO UPDATE``). Daily candles use ts = 00:00 IST of the trading date
    expressed in UTC, so the trading date is always ``(ts AT TIME ZONE 'Asia/Kolkata')::date``.
    """

    __tablename__ = "candles"
    __table_args__ = (
        CheckConstraint("high >= low", name="high_ge_low"),
        CheckConstraint("volume >= 0", name="volume_nonneg"),
        CheckConstraint("timeframe IN ('1d','1m','5m','15m','60m')", name="timeframe_valid"),
        Index("ix_candles_ts", "timeframe", "ts"),
    )

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE"), primary_key=True
    )
    timeframe: Mapped[str] = mapped_column(String(4), primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    open: Mapped[Decimal] = mapped_column(PRICE)
    high: Mapped[Decimal] = mapped_column(PRICE)
    low: Mapped[Decimal] = mapped_column(PRICE)
    close: Mapped[Decimal] = mapped_column(PRICE)
    adj_close: Mapped[Decimal | None] = mapped_column(PRICE)
    volume: Mapped[int] = mapped_column(BigInteger, default=0)
    delivery_qty: Mapped[int | None] = mapped_column(BigInteger)
    delivery_pct: Mapped[Decimal | None] = mapped_column(Numeric(7, 3))
    trades: Mapped[int | None] = mapped_column(BigInteger)
    open_interest: Mapped[int | None] = mapped_column(BigInteger)
    provider: Mapped[str] = mapped_column(String(30))
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    quality: Mapped[str] = mapped_column(String(12), default="OK", server_default="OK")  # OK|OUTLIER|STALE|REPAIRED


class CorporateAction(Base):
    __tablename__ = "corporate_actions"
    __table_args__ = (
        UniqueConstraint("instrument_id", "action_type", "ex_date", "ratio_num", "ratio_den", name="uq_corp_action"),
        CheckConstraint(
            "action_type IN ('DIVIDEND','BONUS','SPLIT','RIGHTS','BUYBACK','MERGER','DEMERGER','SYMBOL_CHANGE','ISIN_CHANGE')",
            name="type_valid",
        ),
        CheckConstraint(
            "status IN ('PROPOSED','BOARD_APPROVED','SHAREHOLDER_APPROVED','EXCHANGE_CONFIRMED','COMPLETED','CANCELLED','REVISED')",
            name="status_valid",
        ),
        Index("ix_corp_actions_ex", "ex_date"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id", ondelete="CASCADE"))
    action_type: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(24), default="PROPOSED", server_default="PROPOSED")
    announcement_date: Mapped[date | None] = mapped_column(Date)
    board_date: Mapped[date | None] = mapped_column(Date)
    ex_date: Mapped[date | None] = mapped_column(Date)
    record_date: Mapped[date | None] = mapped_column(Date)
    payment_date: Mapped[date | None] = mapped_column(Date)
    amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    dividend_type: Mapped[str | None] = mapped_column(String(20))
    ratio_num: Mapped[int] = mapped_column(Integer, default=1, server_default="1")  # new shares ...
    ratio_den: Mapped[int] = mapped_column(Integer, default=1, server_default="1")  # ... per existing
    details: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    source: Mapped[str | None] = mapped_column(String(300))
    provider: Mapped[str | None] = mapped_column(String(30))
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class IndicatorSnapshot(Base):
    """Per-day indicator values. ``values`` is JSONB so indicator periods stay configurable
    (keys like ``sma_50``, ``rsi_14``). ``ind_version`` + ``config_hash`` identify the parameters."""

    __tablename__ = "indicators_daily"

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE"), primary_key=True
    )
    trade_date: Mapped[date] = mapped_column(Date, primary_key=True)
    ind_version: Mapped[str] = mapped_column(String(20), primary_key=True)
    config_hash: Mapped[str] = mapped_column(String(16))
    values: Mapped[dict[str, Any]] = mapped_column(JSONB)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SupportResistanceZone(Base):
    __tablename__ = "sr_zones"
    __table_args__ = (
        CheckConstraint("kind IN ('SUPPORT','RESISTANCE')", name="kind_valid"),
        CheckConstraint("zone_high >= zone_low", name="zone_ordered"),
        CheckConstraint("strength BETWEEN 0 AND 100", name="strength_range"),
        Index("ix_sr_zones_latest", "instrument_id", "calc_date", "kind"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(10))
    calc_date: Mapped[date] = mapped_column(Date)  # info cut-off: only data <= calc_date was used
    zone_low: Mapped[Decimal] = mapped_column(PRICE)
    zone_high: Mapped[Decimal] = mapped_column(PRICE)
    strength: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    methods: Mapped[list[str]] = mapped_column(JSONB)
    test_count: Mapped[int] = mapped_column(Integer, default=0)
    latest_test_date: Mapped[date | None] = mapped_column(Date)
    invalidation_level: Mapped[Decimal | None] = mapped_column(PRICE)
    score_breakdown: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    algo_version: Mapped[str] = mapped_column(String(20))
    config_hash: Mapped[str] = mapped_column(String(16))
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


__all__ = [
    "Candle",
    "Company",
    "CorporateAction",
    "IndexConstituent",
    "IndicatorSnapshot",
    "Instrument",
    "InstrumentAlias",
    "RATIO",
    "SupportResistanceZone",
    "WatchlistItem",
]

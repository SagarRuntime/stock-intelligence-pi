"""Declarative base, naming convention and shared column helpers."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, MetaData, Numeric, func
from sqlalchemy.orm import DeclarativeBase, mapped_column

# Deterministic constraint names => reliable Alembic autogenerate/diff and clean downgrades.
NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


# Prices: 4 dp is enough for NSE/BSE (tick 0.05/0.01) and keeps adjusted values exact.
PRICE = Numeric(18, 4)
MONEY = Numeric(24, 4)  # financial statement values (INR crore/lakh handled by unit column)
RATIO = Numeric(18, 6)


def ts_col(**kw):
    """timestamptz column (always UTC at rest)."""
    return mapped_column(DateTime(timezone=True), **kw)


def created_col():
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


__all__ = ["MONEY", "PRICE", "RATIO", "Base", "Decimal", "datetime", "created_col", "ts_col"]

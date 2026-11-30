"""Time helpers. Rule: store UTC, display IST."""

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def utcnow() -> datetime:
    return datetime.now(UTC)


def ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        raise ValueError("naive datetime not allowed; attach a timezone")
    return dt.astimezone(UTC)


def to_ist(dt: datetime) -> datetime:
    return ensure_utc(dt).astimezone(IST)


def fmt_ist(dt: datetime | None) -> str:
    """DD-MM-YYYY HH:MM IST (the format required in alerts)."""
    if dt is None:
        return "-"
    return to_ist(dt).strftime("%d-%m-%Y %H:%M IST")


def today_ist(now: datetime | None = None) -> date:
    return to_ist(now or utcnow()).date()

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=60)
    password: str = Field(min_length=1, max_length=200)


class TokenOut(BaseModel):
    token: str
    expires_at: datetime
    role: str
    username: str


class UserCreate(BaseModel):
    username: str = Field(pattern=r"^[A-Za-z0-9_.-]{3,60}$")
    password: str = Field(min_length=10, max_length=200)
    role: str = Field(pattern=r"^(admin|viewer|worker)$")


class InstrumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    exchange: str
    symbol: str
    name: str
    isin: str | None = None
    sector: str | None = None
    industry: str | None = None
    priority: int
    is_demo: bool
    trading_status: str


class WatchlistAdd(BaseModel):
    symbol: str = Field(min_length=1, max_length=40)
    exchange: str = Field(default="NSE", pattern=r"^(NSE|BSE)$")
    notes: str | None = Field(default=None, max_length=500)

    @field_validator("symbol")
    @classmethod
    def _upper(cls, v: str) -> str:
        return v.strip().upper()


class CandleOut(BaseModel):
    ts: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int
    is_demo: bool


class ZoneOut(BaseModel):
    kind: str
    calc_date: date
    zone_low: Decimal
    zone_high: Decimal
    strength: Decimal
    methods: list[str]
    test_count: int
    latest_test_date: date | None
    invalidation_level: Decimal | None
    algo_version: str


class AlertOut(BaseModel):
    id: UUID
    symbol: str
    exchange: str
    trigger_type: str
    triggered_at: datetime
    trigger_price: Decimal
    zone_low: Decimal | None
    zone_high: Decimal | None
    strength: Decimal | None
    distance_pct: Decimal | None
    invalidation_level: Decimal | None
    reasons: list[str]
    notification_status: str
    is_demo: bool
    algo_version: str


class SettingIn(BaseModel):
    value: dict[str, Any]


class EnqueueIn(BaseModel):
    job_type: str = Field(pattern=r"^[a-z_]{3,40}$")
    entity_id: int | None = None
    priority: int = Field(default=100, ge=1, le=1000)
    queue: str = Field(default="pi", pattern=r"^(pi|tower)$")
    input_ref: dict[str, Any] | None = None


class Page(BaseModel):
    items: list[Any]
    total: int
    limit: int
    offset: int

"""Provider interfaces + shared HTTP plumbing (rate limit, retry/backoff, timeout, audit, checksum).

Design: providers are *synchronous* and run inside worker threads/processes. Async buys nothing on a
Pi when the binding constraint is the vendor's rate limit, and sync code is far easier to test.
"""

from __future__ import annotations

import hashlib
import json
import logging
import random
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import httpx

log = logging.getLogger("sip.provider")


# ------------------------------------------------------------------------------ errors
class ProviderError(Exception):
    """Base class. ``retryable`` tells the job layer whether to back off and retry."""

    retryable = True


class ProviderAuthError(ProviderError):
    retryable = False  # never hammer an API with bad credentials


class ProviderRateLimited(ProviderError):
    pass


class ProviderNotSupported(ProviderError):
    retryable = False


# ------------------------------------------------------------------------------ records
@dataclass(frozen=True)
class InstrumentRecord:
    exchange: str
    symbol: str
    name: str
    series: str = "EQ"
    isin: str | None = None
    security_code: str | None = None
    sector: str | None = None
    industry: str | None = None
    listing_status: str = "LISTED"
    trading_status: str = "ACTIVE"
    face_value: Decimal | None = None
    listing_date: date | None = None
    market_cap_cr: Decimal | None = None
    indices: tuple[str, ...] = ()  # e.g. ("NIFTY 50", "NIFTY 200")


@dataclass(frozen=True)
class CandleRecord:
    ts: datetime  # tz-aware; daily candles: 00:00 IST of the trading date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int
    adj_close: Decimal | None = None
    delivery_qty: int | None = None
    delivery_pct: Decimal | None = None
    trades: int | None = None
    open_interest: int | None = None


@dataclass(frozen=True)
class CorporateActionRecord:
    action_type: str
    status: str = "PROPOSED"
    announcement_date: date | None = None
    ex_date: date | None = None
    record_date: date | None = None
    payment_date: date | None = None
    amount: Decimal | None = None
    ratio_num: int = 1
    ratio_den: int = 1
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class FetchResult:
    candles: list[CandleRecord]
    checksum: str  # of the raw payload -> skip unchanged re-fetches
    raw_rows: int = 0


# ------------------------------------------------------------------------------ news / announcement records
@dataclass
class NewsItem:
    """A single news article or headline. sentiment is keyword-based only (not LLM)."""

    id: str                    # deterministic hash of url
    symbol: str
    headline: str
    summary: str
    url: str
    source: str
    published_at: datetime     # UTC
    sentiment: str             # positive | negative | neutral  (keyword-based)
    category: str              # results | order_win | expansion | management | regulatory | other
    retrieved_at: datetime
    is_demo: bool = False


@dataclass
class AnnouncementRecord:
    """A corporate announcement from NSE or BSE."""

    symbol: str
    exchange: str
    subject: str
    attachment_url: str
    date: datetime             # UTC
    category: str              # results | order_win | expansion | management | regulatory | other
    scrip_code: str = ""
    retrieved_at: datetime = field(default_factory=lambda: datetime.now(UTC))


def checksum_of(payload: Any) -> str:
    data = payload if isinstance(payload, bytes) else json.dumps(payload, sort_keys=True, default=str).encode()
    return hashlib.sha256(data).hexdigest()


# ------------------------------------------------------------------------------ rate limiting
class RateLimiter:
    """Thread-safe token bucket. ``rate`` tokens/second, burst = max(1, rate)."""

    def __init__(self, rate: float, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.rate = max(rate, 0.01)
        self.capacity = max(1.0, rate)
        self._tokens = self.capacity
        self._clock, self._sleep = clock, sleep
        self._last = clock()
        self._lock = threading.Lock()

    def acquire(self) -> float:
        waited = 0.0
        while True:
            with self._lock:
                now = self._clock()
                self._tokens = min(self.capacity, self._tokens + (now - self._last) * self.rate)
                self._last = now
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return waited
                need = (1.0 - self._tokens) / self.rate
            self._sleep(need)
            waited += need


def backoff_delay(attempt: int, base: float = 1.0, cap: float = 60.0, jitter: bool = True) -> float:
    d = min(cap, base * (2 ** attempt))
    return d * (0.5 + random.random() / 2) if jitter else d  # noqa: S311


AuditHook = Callable[[dict[str, Any]], None]


# ------------------------------------------------------------------------------ interfaces
class MarketDataProvider(ABC):
    name: str = "base"
    is_demo: bool = False

    @abstractmethod
    def list_instruments(self) -> list[InstrumentRecord]: ...

    @abstractmethod
    def fetch_candles(self, exchange: str, symbol: str, timeframe: str, start: date, end: date) -> FetchResult: ...

    def fetch_corporate_actions(self, exchange: str, symbol: str) -> list[CorporateActionRecord]:
        return []

    def health(self) -> dict[str, Any]:
        return {"provider": self.name, "demo": self.is_demo}


class FundamentalsProvider(ABC):
    """Provider that supplies fundamental financial data (P&L, balance sheet, etc.)."""

    name: str = "base_fundamentals"

    @abstractmethod
    def list_instruments(self) -> list[InstrumentRecord]: ...

    @abstractmethod
    def fetch_fundamentals(self, symbol: str) -> list[dict[str, Any]]: ...


class NewsProvider(ABC):
    """Provider that supplies news articles for instruments."""

    name: str = "base_news"

    @abstractmethod
    def fetch_news(self, symbol: str, days: int = 7) -> list[NewsItem]: ...


class CorporateEventProvider(ABC):
    """Provider that supplies corporate announcements from exchanges."""

    name: str = "base_corporate_events"

    @abstractmethod
    def fetch_announcements(self, symbol: str, days: int = 30) -> list[AnnouncementRecord]: ...


class HttpProvider(MarketDataProvider, ABC):
    """Shared request logic for REST vendors."""

    base_url: str = ""

    def __init__(
        self,
        rate_per_second: float = 3.0,
        timeout: float = 20.0,
        max_retries: int = 4,
        audit: AuditHook | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.limiter = RateLimiter(rate_per_second, sleep=sleep)
        self.max_retries = max_retries
        self.audit = audit or (lambda rec: None)
        self._sleep = sleep
        self._client = httpx.Client(base_url=self.base_url, timeout=timeout, transport=transport,
                                    follow_redirects=False)

    def close(self) -> None:
        self._client.close()

    def _headers(self) -> dict[str, str]:
        return {}

    def _request(self, method: str, path: str, params: dict[str, Any] | None = None) -> httpx.Response:
        digest = hashlib.sha256(json.dumps(params or {}, sort_keys=True, default=str).encode()).hexdigest()
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            self.limiter.acquire()
            t0 = time.monotonic()
            status: int | None = None
            try:
                resp = self._client.request(method, path, params=params, headers=self._headers())
                status = resp.status_code
                if status in (401, 403):
                    raise ProviderAuthError(f"{self.name}: authentication/authorisation failed (HTTP {status})")
                if status == 429:
                    raise ProviderRateLimited(f"{self.name}: rate limited (HTTP 429)")
                if status >= 500:
                    raise ProviderError(f"{self.name}: server error HTTP {status}")
                if status >= 400:
                    err = ProviderError(f"{self.name}: client error HTTP {status}: {resp.text[:200]}")
                    err.retryable = False
                    raise err
                self.audit({"provider": self.name, "endpoint": path, "params_digest": digest, "status_code": status,
                            "ok": True, "duration_ms": int((time.monotonic() - t0) * 1000), "error": None})
                return resp
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = ProviderError(f"{self.name}: network error: {type(exc).__name__}")
            except ProviderError as exc:
                last_exc = exc
                if not exc.retryable:
                    self._audit_fail(path, digest, status, t0, exc)
                    raise
            self._audit_fail(path, digest, status, t0, last_exc)
            if attempt < self.max_retries:
                delay = backoff_delay(attempt)
                log.warning("provider retry", extra={"provider": self.name, "attempt": attempt + 1, "delay_s": round(delay, 2)})
                self._sleep(delay)
        assert last_exc is not None
        raise last_exc

    def _audit_fail(self, path: str, digest: str, status: int | None, t0: float, exc: Exception | None) -> None:
        self.audit({"provider": self.name, "endpoint": path, "params_digest": digest, "status_code": status,
                    "ok": False, "duration_ms": int((time.monotonic() - t0) * 1000), "error": str(exc)[:300]})

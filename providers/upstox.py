"""Upstox API v2 adapter (official broker API, free with Upstox account).

Auth: access_token (daily refresh), api_key, api_secret.
Base URL: https://api.upstox.com/v2
Rate limit: 1000 req/day for historical -> use RateLimiter(2.0).
Env vars: SIP_UPSTOX_API_KEY, SIP_UPSTOX_ACCESS_TOKEN
Falls back to demo automatically if credentials are missing (handled by Settings validator).
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from providers.base import (
    CandleRecord,
    FetchResult,
    HttpProvider,
    InstrumentRecord,
    ProviderError,
    checksum_of,
)

log = logging.getLogger("sip.upstox")

# Upstox interval names
_INTERVAL_MAP: dict[str, str] = {
    "1d": "day",
    "1w": "week",
    "1mo": "month",
    "1m": "1minute",
    "5m": "5minute",
    "30m": "30minute",
}

_BASE = "https://api.upstox.com/v2"


class UpstoxProvider(HttpProvider):
    """Upstox v2 REST adapter."""

    name = "upstox"
    base_url = _BASE

    def __init__(
        self,
        api_key: str,
        access_token: str,
        rate_per_second: float = 2.0,
        **kw: Any,
    ) -> None:
        super().__init__(rate_per_second=rate_per_second, **kw)
        self._api_key = api_key
        self._access_token = access_token

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._access_token}",
            "Api-Version": "2.0",
            "Accept": "application/json",
        }

    # ------------------------------------------------------------------ instruments
    def list_instruments(self) -> list[InstrumentRecord]:
        out: list[InstrumentRecord] = []
        for exchange in ("NSE", "BSE"):
            try:
                resp = self._request("GET", f"/market-quote/instruments/{exchange}")
                data = resp.json().get("data", [])
                for item in data:
                    isin = item.get("isin") or None
                    out.append(
                        InstrumentRecord(
                            exchange=exchange,
                            symbol=item.get("trading_symbol", ""),
                            name=item.get("name", item.get("trading_symbol", "")),
                            isin=isin,
                            security_code=item.get("instrument_key"),
                            series=item.get("series", "EQ"),
                        )
                    )
            except ProviderError as exc:
                log.warning("upstox list_instruments failed for %s: %s", exchange, exc)
        return out

    # ------------------------------------------------------------------ candles
    def fetch_candles(
        self,
        exchange: str,
        symbol: str,
        timeframe: str,
        start: date,
        end: date,
    ) -> FetchResult:
        interval = _INTERVAL_MAP.get(timeframe)
        if interval is None:
            raise ProviderError(f"upstox: unsupported timeframe '{timeframe}'")

        # instrument_key format: NSE_EQ|<ISIN>  or  NSE_EQ|<symbol>
        instrument_key = f"{exchange}_EQ|{symbol}"
        path = (
            f"/historical-candle/{instrument_key}/{interval}"
            f"/{end.isoformat()}/{start.isoformat()}"
        )
        resp = self._request("GET", path)
        payload = resp.json()

        status = payload.get("status", "")
        if status != "success":
            msg = payload.get("message") or payload.get("errors") or "unexpected response"
            raise ProviderError(f"upstox: {str(msg)[:120]}")

        candles_raw = payload.get("data", {}).get("candles", [])
        out: list[CandleRecord] = []
        for row in candles_raw:
            # row: [timestamp, open, high, low, close, volume, oi]
            if len(row) < 6:
                continue
            ts_str, o, h, lo, c, v = row[0], row[1], row[2], row[3], row[4], row[5]
            oi = int(row[6]) if len(row) > 6 and row[6] else None
            try:
                dt = datetime.fromisoformat(str(ts_str))
                if dt.tzinfo is None:
                    from common.timeutil import IST
                    dt = dt.replace(tzinfo=IST)
                dt = dt.astimezone(UTC)
            except (ValueError, TypeError) as exc:
                log.debug("upstox: bad timestamp %s: %s", ts_str, exc)
                continue
            out.append(
                CandleRecord(
                    ts=dt,
                    open=Decimal(str(o)),
                    high=Decimal(str(h)),
                    low=Decimal(str(lo)),
                    close=Decimal(str(c)),
                    volume=int(v),
                    open_interest=oi,
                )
            )
        return FetchResult(out, checksum_of(candles_raw), len(out))

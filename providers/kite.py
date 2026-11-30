"""Zerodha Kite Connect adapter (official, authenticated REST API - no scraping).

Requires your own Kite Connect subscription: SIP_KITE_API_KEY + SIP_KITE_ACCESS_TOKEN. The access
token expires daily (SEBI/Zerodha rule) - refresh it with the login flow documented by Zerodha and
update .env; this adapter intentionally does NOT automate the login (it would bypass 2FA/CAPTCHA).

Endpoints used: GET /instruments (CSV dump), GET /instruments/historical/{token}/{interval}.
Kite's historical API is limited to 3 req/s -> default limiter 3.0.
"""

from __future__ import annotations

import csv
import io
from datetime import UTC, date, datetime
from decimal import Decimal

from common.timeutil import IST
from providers.base import (
    CandleRecord,
    FetchResult,
    HttpProvider,
    InstrumentRecord,
    ProviderError,
    checksum_of,
)

INTERVALS = {"1d": "day", "1m": "minute", "5m": "5minute", "15m": "15minute", "60m": "60minute"}


class KiteProvider(HttpProvider):
    name = "kite"
    base_url = "https://api.kite.trade"

    def __init__(self, api_key: str, access_token: str, **kw) -> None:
        super().__init__(**kw)
        self._key, self._tok = api_key, access_token
        self._tokens: dict[tuple[str, str], str] = {}

    def _headers(self) -> dict[str, str]:
        return {"X-Kite-Version": "3", "Authorization": f"token {self._key}:{self._tok}"}

    def list_instruments(self) -> list[InstrumentRecord]:
        out: list[InstrumentRecord] = []
        for exch in ("NSE", "BSE"):
            resp = self._request("GET", f"/instruments/{exch}")
            for r in csv.DictReader(io.StringIO(resp.text)):
                if r.get("instrument_type") != "EQ" or r.get("segment") not in (exch, f"{exch}-EQ", exch):
                    continue
                self._tokens[(exch, r["tradingsymbol"])] = r["instrument_token"]
                out.append(InstrumentRecord(exchange=exch, symbol=r["tradingsymbol"], name=r.get("name") or r["tradingsymbol"],
                                            security_code=r["instrument_token"]))
        return out

    def fetch_candles(self, exchange: str, symbol: str, timeframe: str, start: date, end: date) -> FetchResult:
        token = self._tokens.get((exchange, symbol))
        if token is None:
            self.list_instruments()
            token = self._tokens.get((exchange, symbol))
        if token is None:
            raise ProviderError(f"kite: unknown instrument {exchange}:{symbol}")
        resp = self._request("GET", f"/instruments/historical/{token}/{INTERVALS[timeframe]}",
                             {"from": f"{start.isoformat()} 00:00:00", "to": f"{end.isoformat()} 23:59:59", "oi": 1})
        payload = resp.json()
        if payload.get("status") != "success":
            raise ProviderError(f"kite: {payload.get('message', 'unexpected response')[:120]}")
        out: list[CandleRecord] = []
        for ts, o, h, lo, c, v, *rest in payload["data"]["candles"]:
            dt = datetime.fromisoformat(ts)
            if timeframe == "1d":
                dt = datetime(dt.year, dt.month, dt.day, tzinfo=IST)
            out.append(CandleRecord(ts=dt.astimezone(UTC), open=Decimal(str(o)), high=Decimal(str(h)),
                                    low=Decimal(str(lo)), close=Decimal(str(c)), volume=int(v),
                                    open_interest=int(rest[0]) if rest and rest[0] else None))
        return FetchResult(out, checksum_of(payload["data"]["candles"]), len(out))

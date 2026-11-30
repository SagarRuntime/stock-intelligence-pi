"""Angel One SmartAPI adapter (official broker API, free with Angel One account).

Requires: pip install smartapi-python pyotp
Auth: api_key, client_id, password, totp_secret (TOTP for daily login).
Rate limit: 3 req/sec.
Env vars: SIP_ANGEL_API_KEY, SIP_ANGEL_CLIENT_ID, SIP_ANGEL_PASSWORD, SIP_ANGEL_TOTP_SECRET

IMPORTANT: smartapi-python may not be installed. Uses try/except ImportError and raises
ProviderError("install smartapi-python") if missing.
"""

from __future__ import annotations

import json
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

log = logging.getLogger("sip.angel_one")

_MASTER_URL = (
    "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
)
_HIST_URL = "https://apiconnect.angelbroking.com/rest/secure/angelbroking/historical/v1/getCandleData"

_INTERVAL_MAP: dict[str, str] = {
    "1d": "ONE_DAY",
    "1h": "ONE_HOUR",
    "15m": "FIFTEEN_MINUTE",
    "5m": "FIVE_MINUTE",
    "1m": "ONE_MINUTE",
}


class AngelOneProvider(HttpProvider):
    """Angel One SmartAPI adapter.

    Falls back gracefully if smartapi-python is not installed.
    """

    name = "angel_one"
    base_url = "https://apiconnect.angelbroking.com"

    def __init__(
        self,
        api_key: str,
        client_id: str,
        password: str,
        totp_secret: str,
        rate_per_second: float = 3.0,
        **kw: Any,
    ) -> None:
        # Validate smartapi-python is available before doing anything else
        try:
            import SmartApi  # noqa: F401
        except ImportError as exc:
            raise ProviderError(
                "angel_one: smartapi-python is not installed. "
                "Run: pip install smartapi-python pyotp"
            ) from exc
        super().__init__(rate_per_second=rate_per_second, **kw)
        self._api_key = api_key
        self._client_id = client_id
        self._password = password
        self._totp_secret = totp_secret
        self._auth_token: str | None = None
        self._instruments: list[dict[str, Any]] = []

    # ------------------------------------------------------------------ auth
    def _login(self) -> None:
        try:
            import pyotp
            from SmartApi import SmartConnect
        except ImportError as exc:
            raise ProviderError("angel_one: smartapi-python or pyotp not installed") from exc

        totp = pyotp.TOTP(self._totp_secret).now()
        obj = SmartConnect(api_key=self._api_key)
        data = obj.generateSession(self._client_id, self._password, totp)
        if data.get("status") is False:
            from providers.base import ProviderAuthError
            raise ProviderAuthError(f"angel_one: login failed: {data.get('message', '')[:120]}")
        self._auth_token = data["data"]["jwtToken"]

    def _headers(self) -> dict[str, str]:
        if not self._auth_token:
            self._login()
        return {
            "Authorization": f"Bearer {self._auth_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-UserType": "USER",
            "X-SourceID": "WEB",
            "X-ClientLocalIP": "127.0.0.1",
            "X-ClientPublicIP": "127.0.0.1",
            "X-MACAddress": "00:00:00:00:00:00",
            "X-PrivateKey": self._api_key,
        }

    # ------------------------------------------------------------------ instruments
    def list_instruments(self) -> list[InstrumentRecord]:
        resp = self._client.get(_MASTER_URL, headers={"Accept": "application/json"})
        if resp.status_code != 200:
            raise ProviderError(f"angel_one: master download failed HTTP {resp.status_code}")
        raw: list[dict[str, Any]] = resp.json()
        self._instruments = raw
        out: list[InstrumentRecord] = []
        for item in raw:
            exch = item.get("exch_seg", "")
            if exch not in ("NSE", "BSE"):
                continue
            if item.get("instrumenttype", "") not in ("", "EQ", "EQUITY"):
                continue
            out.append(
                InstrumentRecord(
                    exchange=exch,
                    symbol=item.get("symbol", ""),
                    name=item.get("name", item.get("symbol", "")),
                    isin=item.get("isin") or None,
                    security_code=str(item.get("token", "")),
                )
            )
        return out

    def _token_for(self, exchange: str, symbol: str) -> str:
        if not self._instruments:
            self.list_instruments()
        for item in self._instruments:
            if item.get("exch_seg") == exchange and item.get("symbol") == symbol:
                return str(item["token"])
        raise ProviderError(f"angel_one: unknown instrument {exchange}:{symbol}")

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
            raise ProviderError(f"angel_one: unsupported timeframe '{timeframe}'")

        token = self._token_for(exchange, symbol)
        payload = {
            "exchange": exchange,
            "symboltoken": token,
            "interval": interval,
            "fromdate": f"{start.isoformat()} 09:00",
            "todate": f"{end.isoformat()} 15:30",
        }
        self.limiter.acquire()
        resp = self._client.post(
            _HIST_URL,
            content=json.dumps(payload),
            headers=self._headers(),
        )
        if resp.status_code in (401, 403):
            from providers.base import ProviderAuthError
            raise ProviderAuthError(f"angel_one: auth failed HTTP {resp.status_code}")
        if resp.status_code != 200:
            raise ProviderError(f"angel_one: HTTP {resp.status_code}: {resp.text[:200]}")

        data = resp.json()
        if not data.get("status"):
            raise ProviderError(f"angel_one: {data.get('message', 'unexpected response')[:120]}")

        candles_raw = data.get("data", []) or []
        out: list[CandleRecord] = []
        for row in candles_raw:
            # row: [timestamp, open, high, low, close, volume]
            if len(row) < 6:
                continue
            ts_str, o, h, lo, c, v = row[0], row[1], row[2], row[3], row[4], row[5]
            try:
                dt = datetime.fromisoformat(str(ts_str))
                if dt.tzinfo is None:
                    from common.timeutil import IST
                    dt = dt.replace(tzinfo=IST)
                dt = dt.astimezone(UTC)
            except (ValueError, TypeError) as exc:
                log.debug("angel_one: bad timestamp %s: %s", ts_str, exc)
                continue
            out.append(
                CandleRecord(
                    ts=dt,
                    open=Decimal(str(o)),
                    high=Decimal(str(h)),
                    low=Decimal(str(lo)),
                    close=Decimal(str(c)),
                    volume=int(v),
                )
            )
        return FetchResult(out, checksum_of(candles_raw), len(out))

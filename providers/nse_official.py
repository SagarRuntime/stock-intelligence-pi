"""NSE official data downloader – multiple public endpoints, no credentials required.

Endpoints used:
  a) Bhavcopy (EOD prices):
     https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{YYYYMMDD}_F_0000.csv.zip
  b) Delivery data:
     https://nsearchives.nseindia.com/archives/equities/mto/MTO_{DDMMYYYY}.DAT
  c) Index constituents (Nifty 50 / Next 50 / 200 / 500):
     https://www.nseindia.com/api/equity-stockIndices?index=NIFTY%2050
  d) Corporate actions:
     https://www.nseindia.com/api/corporates-corporateActions?index=equities&from_date={}&to_date={}
  e) Shareholding pattern:
     https://www.nseindia.com/api/corporate-share-holdings-master?symbol={symbol}
  f) Financial results:
     https://www.nseindia.com/api/corporates-financial-results?index=equities&period=Quarterly

NSE requires browser-like headers + a session cookie obtained by first hitting the homepage.
Cookies are cached for 30 minutes.  Bhavcopy CSV files are cached locally forever (immutable).
"""

from __future__ import annotations

import csv
import io
import logging
import threading
import time
import zipfile
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import httpx

from providers.base import (
    CandleRecord,
    CorporateActionRecord,
    FetchResult,
    InstrumentRecord,
    MarketDataProvider,
    ProviderError,
    RateLimiter,
    checksum_of,
)

log = logging.getLogger("sip.nse_official")

_HOMEPAGE = "https://www.nseindia.com/"
_ARCHIVE_BASE = "https://nsearchives.nseindia.com"
_API_BASE = "https://www.nseindia.com/api"

_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate, br",
    "Referer": "https://www.nseindia.com/",
    "Connection": "keep-alive",
}

_MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN",
           "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]

_COOKIE_TTL = 1800  # 30 minutes


def _bhavcopy_urls(d: date) -> list[str]:
    ymd = d.strftime("%Y%m%d")
    mon = _MONTHS[d.month - 1]
    dd = d.strftime("%d")
    yyyy = d.strftime("%Y")
    return [
        f"{_ARCHIVE_BASE}/content/cm/BhavCopy_NSE_CM_0_0_0_{ymd}_F_0000.csv.zip",
        f"https://www1.nseindia.com/content/historical/EQUITIES/{yyyy}/{mon}/cm{dd}{mon}{yyyy}bhav.csv.zip",
    ]


def _delivery_url(d: date) -> str:
    return f"{_ARCHIVE_BASE}/archives/equities/mto/MTO_{d.strftime('%d%m%Y')}.DAT"


def _parse_bhavcopy_csv(content: bytes) -> list[dict[str, Any]]:
    text = content.decode("utf-8", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    return [{k.strip(): v.strip() for k, v in row.items() if k} for row in reader]


def _parse_delivery_dat(content: bytes) -> dict[str, dict[str, Any]]:
    """Parse MTO_DDMMYYYY.DAT delivery file.

    Format (pipe-separated or fixed-width CSV):
      Record Type | Sr No | Symbol | Series | Traded Qty | Deliverable Qty | % Dly Qt to Traded Qty
    Returns dict keyed by SYMBOL.
    """
    result: dict[str, dict[str, Any]] = {}
    text = content.decode("utf-8", errors="replace")
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("Record"):
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 7:
            continue
        try:
            sym = parts[2].strip()
            series = parts[3].strip()
            if series not in ("EQ", "BE", "BZ"):
                continue
            traded = int(float(parts[4].replace(",", "")))
            deliv = int(float(parts[5].replace(",", "")))
            pct_raw = parts[6].replace(",", "")
            pct = Decimal(pct_raw) if pct_raw else None
            result[sym] = {"delivery_qty": deliv, "delivery_pct": pct, "traded_qty": traded}
        except (ValueError, InvalidOperation, IndexError):
            continue
    return result


def _row_to_candle(
    row: dict[str, Any],
    d: date,
    delivery: dict[str, Any] | None = None,
    provider_name: str = "nse_official",
) -> CandleRecord | None:
    try:
        from common.timeutil import IST
        ts = datetime(d.year, d.month, d.day, tzinfo=IST).astimezone(UTC)
        o = Decimal(row.get("OPEN") or row.get("Open") or "0")
        h = Decimal(row.get("HIGH") or row.get("High") or "0")
        lo = Decimal(row.get("LOW") or row.get("Low") or "0")
        c = Decimal(row.get("CLOSE") or row.get("Close") or "0")
        vol_raw = row.get("TOTTRDQTY") or row.get("TotalTradedQuantity") or "0"
        vol = int(float(str(vol_raw).replace(",", "")))
        trades_raw = row.get("TOTALTRADES") or row.get("TotalTrades") or None
        trades = int(float(str(trades_raw).replace(",", ""))) if trades_raw else None
        deliv_qty = delivery.get("delivery_qty") if delivery else None
        deliv_pct = delivery.get("delivery_pct") if delivery else None
        return CandleRecord(
            ts=ts, open=o, high=h, low=lo, close=c, volume=vol,
            delivery_qty=deliv_qty, delivery_pct=deliv_pct, trades=trades,
        )
    except (InvalidOperation, ValueError, TypeError) as exc:
        log.debug("nse_official: bad row %s: %s", row.get("SYMBOL", "?"), exc)
        return None


class NseOfficialProvider(MarketDataProvider):
    """NSE official public data – bhavcopy, delivery, index constituents, corporate actions.

    No credentials required.  Uses browser-like headers + session cookie.
    """

    name = "nse_official"
    is_demo = False

    def __init__(
        self,
        cache_dir: Path | None = None,
        rate_per_second: float = 0.5,
        timeout: float = 30.0,
        sleep: Callable[[float], None] = time.sleep,
        transport: httpx.BaseTransport | None = None,
        audit: Any = None,
    ) -> None:
        self.cache_dir = Path(cache_dir or "/data/cache/nse_official")
        self.limiter = RateLimiter(rate_per_second, sleep=sleep)
        self._sleep = sleep
        self.audit = audit or (lambda rec: None)
        self._client = httpx.Client(
            timeout=timeout,
            transport=transport,
            follow_redirects=True,
            headers=_BROWSER_HEADERS,
        )
        self._cookie_lock = threading.Lock()
        self._cookies: dict[str, str] = {}
        self._cookie_ts: float = 0.0

    # ------------------------------------------------------------------ session / cookies
    def _refresh_cookies(self) -> None:
        """Hit NSE homepage to obtain session cookies."""
        try:
            self.limiter.acquire()
            resp = self._client.get(_HOMEPAGE)
            self._cookies = dict(resp.cookies)
            self._cookie_ts = time.monotonic()
            log.debug("nse_official: refreshed session cookies (%d)", len(self._cookies))
        except Exception as exc:
            log.warning("nse_official: cookie refresh failed: %s", exc)

    def _ensure_cookies(self) -> None:
        with self._cookie_lock:
            if time.monotonic() - self._cookie_ts > _COOKIE_TTL:
                self._refresh_cookies()

    def _get(self, url: str, params: dict[str, Any] | None = None) -> httpx.Response:
        self._ensure_cookies()
        self.limiter.acquire()
        try:
            resp = self._client.get(url, params=params, cookies=self._cookies)
            if resp.status_code == 401:
                # Cookie expired mid-session; refresh once and retry
                self._refresh_cookies()
                self.limiter.acquire()
                resp = self._client.get(url, params=params, cookies=self._cookies)
            if resp.status_code not in (200, 206):
                raise ProviderError(f"nse_official: HTTP {resp.status_code} for {url}")
            return resp
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(f"nse_official: request error for {url}: {exc}") from exc

    # ------------------------------------------------------------------ caching helpers
    def _bhavcopy_cache_path(self, d: date) -> Path:
        return self.cache_dir / "bhavcopy" / f"bhavcopy_{d.strftime('%Y%m%d')}.csv"

    def _delivery_cache_path(self, d: date) -> Path:
        return self.cache_dir / "delivery" / f"delivery_{d.strftime('%Y%m%d')}.dat"

    def _download_bhavcopy(self, d: date) -> bytes:
        cached = self._bhavcopy_cache_path(d)
        if cached.exists():
            return cached.read_bytes()

        last_exc: Exception | None = None
        for url in _bhavcopy_urls(d):
            try:
                resp = self._get(url)
                with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
                    names = zf.namelist()
                    csv_name = next((n for n in names if n.endswith(".csv")), names[0])
                    csv_bytes = zf.read(csv_name)
                cached.parent.mkdir(parents=True, exist_ok=True)
                cached.write_bytes(csv_bytes)
                log.info("nse_official: cached bhavcopy %s", d)
                return csv_bytes
            except (zipfile.BadZipFile, KeyError) as exc:
                last_exc = ProviderError(f"nse_official: zip error {url}: {exc}")
            except ProviderError as exc:
                last_exc = exc
            except Exception as exc:
                last_exc = ProviderError(f"nse_official: {exc}")

        raise last_exc or ProviderError(f"nse_official: no bhavcopy for {d}")

    def _download_delivery(self, d: date) -> dict[str, dict[str, Any]]:
        cached = self._delivery_cache_path(d)
        if cached.exists():
            return _parse_delivery_dat(cached.read_bytes())
        try:
            resp = self._get(_delivery_url(d))
            cached.parent.mkdir(parents=True, exist_ok=True)
            cached.write_bytes(resp.content)
            return _parse_delivery_dat(resp.content)
        except ProviderError as exc:
            log.debug("nse_official: delivery data unavailable for %s: %s", d, exc)
            return {}

    # ------------------------------------------------------------------ MarketDataProvider
    def list_instruments(self) -> list[InstrumentRecord]:
        """Parse latest bhavcopy for all EQ-series instruments."""
        today = date.today()
        for delta in range(5):
            d = today - timedelta(days=delta)
            if d.weekday() >= 5:
                continue
            try:
                csv_bytes = self._download_bhavcopy(d)
                rows = _parse_bhavcopy_csv(csv_bytes)
                out: list[InstrumentRecord] = []
                for row in rows:
                    sym = row.get("SYMBOL") or row.get("Symbol") or ""
                    series = row.get("SERIES") or row.get("Series") or "EQ"
                    isin = row.get("ISIN") or row.get("Isin") or None
                    if not sym or series not in ("EQ", "BE", "BZ"):
                        continue
                    out.append(InstrumentRecord(
                        exchange="NSE", symbol=sym, name=sym,
                        series=series, isin=isin,
                    ))
                return out
            except ProviderError:
                continue
        raise ProviderError("nse_official: could not fetch any recent bhavcopy")

    def fetch_candles(
        self,
        exchange: str,
        symbol: str,
        timeframe: str,
        start: date,
        end: date,
    ) -> FetchResult:
        if timeframe != "1d":
            raise ProviderError("nse_official: only daily ('1d') timeframe supported")

        all_candles: list[CandleRecord] = []
        all_raw: list[dict[str, Any]] = []
        current = start
        while current <= end:
            if current.weekday() >= 5:
                current += timedelta(days=1)
                continue
            try:
                csv_bytes = self._download_bhavcopy(current)
                rows = _parse_bhavcopy_csv(csv_bytes)
                delivery = self._download_delivery(current)
                sym_delivery = delivery.get(symbol.upper())
                for row in rows:
                    sym = row.get("SYMBOL") or row.get("Symbol") or ""
                    series = row.get("SERIES") or row.get("Series") or "EQ"
                    if sym.upper() == symbol.upper() and series in ("EQ", "BE", "BZ"):
                        candle = _row_to_candle(row, current, sym_delivery)
                        if candle:
                            all_candles.append(candle)
                            all_raw.append(row)
                        break
            except ProviderError as exc:
                log.debug("nse_official: skipping %s: %s", current, exc)
            current += timedelta(days=1)

        return FetchResult(all_candles, checksum_of(all_raw), len(all_raw))

    def fetch_corporate_actions(self, exchange: str, symbol: str) -> list[CorporateActionRecord]:
        """Fetch corporate actions from NSE API."""
        today = date.today()
        from_date = (today - timedelta(days=365)).strftime("%d-%m-%Y")
        to_date = today.strftime("%d-%m-%Y")
        url = f"{_API_BASE}/corporates-corporateActions"
        params = {
            "index": "equities",
            "from_date": from_date,
            "to_date": to_date,
            "symbol": symbol.upper(),
        }
        try:
            resp = self._get(url, params=params)
            data = resp.json()
        except Exception as exc:
            log.warning("nse_official: corporate actions error for %s: %s", symbol, exc)
            return []

        actions: list[CorporateActionRecord] = []
        if not isinstance(data, list):
            data = data.get("data", []) if isinstance(data, dict) else []
        for item in data:
            try:
                action_type = str(item.get("subject") or item.get("purpose") or "UNKNOWN").upper()
                ex_date_raw = item.get("exDate") or item.get("ex_date")
                ex_date = None
                if ex_date_raw:
                    for fmt in ("%d-%b-%Y", "%Y-%m-%d", "%d-%m-%Y"):
                        try:
                            ex_date = datetime.strptime(ex_date_raw, fmt).date()
                            break
                        except ValueError:
                            continue
                amount_raw = item.get("faceVal") or item.get("amount") or None
                amount = Decimal(str(amount_raw)) if amount_raw else None
                actions.append(CorporateActionRecord(
                    action_type=action_type,
                    ex_date=ex_date,
                    amount=amount,
                    details=item,
                ))
            except Exception as exc:
                log.debug("nse_official: bad corporate action row: %s", exc)
        return actions

    def fetch_index_constituents(self, index_name: str = "NIFTY 50") -> list[InstrumentRecord]:
        """Fetch index constituents from NSE API."""
        url = f"{_API_BASE}/equity-stockIndices"
        params = {"index": index_name}
        try:
            resp = self._get(url, params=params)
            data = resp.json()
        except Exception as exc:
            log.warning("nse_official: index constituents error for %s: %s", index_name, exc)
            return []

        records: list[InstrumentRecord] = []
        items = data.get("data", []) if isinstance(data, dict) else []
        for item in items:
            sym = item.get("symbol") or ""
            if not sym or sym == index_name:
                continue
            records.append(InstrumentRecord(
                exchange="NSE",
                symbol=sym,
                name=item.get("meta", {}).get("companyName") or sym,
                isin=item.get("meta", {}).get("isin"),
                indices=(index_name,),
            ))
        return records

    def fetch_shareholding(self, symbol: str) -> dict[str, Any]:
        """Fetch shareholding pattern for a symbol."""
        url = f"{_API_BASE}/corporate-share-holdings-master"
        params = {"symbol": symbol.upper()}
        try:
            resp = self._get(url, params=params)
            return resp.json()
        except Exception as exc:
            log.warning("nse_official: shareholding error for %s: %s", symbol, exc)
            return {}

    def fetch_financial_results(self, period: str = "Quarterly") -> list[dict[str, Any]]:
        """Fetch latest financial results from NSE."""
        url = f"{_API_BASE}/corporates-financial-results"
        params = {"index": "equities", "period": period}
        try:
            resp = self._get(url, params=params)
            data = resp.json()
            return data if isinstance(data, list) else data.get("data", [])
        except Exception as exc:
            log.warning("nse_official: financial results error: %s", exc)
            return []

    def health(self) -> dict[str, Any]:
        try:
            self._ensure_cookies()
            ok = bool(self._cookies)
        except Exception as exc:
            return {"provider": self.name, "ok": False, "error": str(exc)[:200]}
        return {"provider": self.name, "ok": ok, "demo": False, "cookies": len(self._cookies)}

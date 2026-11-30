"""NSE official bhavcopy downloader (100% free, 100% legal, end-of-day).

Downloads the official NSE CM bhavcopy CSV for a given date.
Caches downloaded files in {data_root}/cache/bhavcopy/ to avoid re-downloading.
No credentials needed.

URL patterns tried in order:
  1. https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{YYYYMMDD}_F_0000.csv.zip
  2. https://www1.nseindia.com/content/historical/EQUITIES/{YYYY}/{MON}/cm{DD}{MON}{YYYY}bhav.csv.zip
"""

from __future__ import annotations

import csv
import io
import logging
import time
import zipfile
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import httpx

from providers.base import (
    CandleRecord,
    FetchResult,
    InstrumentRecord,
    MarketDataProvider,
    ProviderError,
    RateLimiter,
    checksum_of,
)

log = logging.getLogger("sip.nse_bhavcopy")

_MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN",
           "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; StockIntelligencePi/1.0; "
        "+https://github.com/sip/stock-intelligence-pi)"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
    "Referer": "https://www.nseindia.com/",
}


def _bhavcopy_urls(d: date) -> list[str]:
    ymd = d.strftime("%Y%m%d")
    mon = _MONTHS[d.month - 1]
    dd = d.strftime("%d")
    yyyy = d.strftime("%Y")
    return [
        f"https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{ymd}_F_0000.csv.zip",
        f"https://www1.nseindia.com/content/historical/EQUITIES/{yyyy}/{mon}/cm{dd}{mon}{yyyy}bhav.csv.zip",
    ]


def _parse_bhavcopy_csv(content: bytes) -> list[dict[str, Any]]:
    """Parse bhavcopy CSV bytes into list of row dicts."""
    text = content.decode("utf-8", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    rows = []
    for row in reader:
        # Normalise keys (strip whitespace)
        clean = {k.strip(): v.strip() for k, v in row.items() if k}
        rows.append(clean)
    return rows


def _row_to_candle(row: dict[str, Any], d: date) -> CandleRecord | None:
    """Convert a bhavcopy CSV row to a CandleRecord."""
    try:
        from common.timeutil import IST
        ts = datetime(d.year, d.month, d.day, tzinfo=IST).astimezone(UTC)
        o = Decimal(row.get("OPEN") or row.get("Open") or "0")
        h = Decimal(row.get("HIGH") or row.get("High") or "0")
        lo = Decimal(row.get("LOW") or row.get("Low") or "0")
        c = Decimal(row.get("CLOSE") or row.get("Close") or "0")
        vol_raw = row.get("TOTTRDQTY") or row.get("TotalTradedQuantity") or "0"
        vol = int(float(vol_raw.replace(",", "")))
        deliv_raw = row.get("DELIV_QTY") or row.get("DeliveryQuantity") or None
        deliv_qty = int(float(deliv_raw.replace(",", ""))) if deliv_raw else None
        deliv_pct_raw = row.get("DELIV_PER") or row.get("DeliveryPercentage") or None
        deliv_pct = Decimal(deliv_pct_raw) if deliv_pct_raw else None
        trades_raw = row.get("TOTALTRADES") or row.get("TotalTrades") or None
        trades = int(float(trades_raw.replace(",", ""))) if trades_raw else None
        return CandleRecord(
            ts=ts, open=o, high=h, low=lo, close=c, volume=vol,
            delivery_qty=deliv_qty, delivery_pct=deliv_pct, trades=trades,
        )
    except (InvalidOperation, ValueError, TypeError) as exc:
        log.debug("bhavcopy: bad row %s: %s", row.get("SYMBOL", "?"), exc)
        return None


class NseBhavCopyProvider(MarketDataProvider):
    """NSE bhavcopy end-of-day provider. No credentials required."""

    name = "nse_bhavcopy"

    def __init__(
        self,
        cache_dir: Path | None = None,
        rate_per_second: float = 0.5,
        timeout: float = 30.0,
        sleep: Callable[[float], None] = time.sleep,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.cache_dir = Path(cache_dir or "/data/cache/bhavcopy")
        self.limiter = RateLimiter(rate_per_second, sleep=sleep)
        self._sleep = sleep
        self._client = httpx.Client(
            timeout=timeout,
            transport=transport,
            follow_redirects=True,
            headers=_HEADERS,
        )

    def _cache_path(self, d: date) -> Path:
        return self.cache_dir / f"bhavcopy_{d.strftime('%Y%m%d')}.csv"

    def _download_bhavcopy(self, d: date) -> bytes:
        """Download and unzip bhavcopy for date d. Returns raw CSV bytes."""
        cached = self._cache_path(d)
        if cached.exists():
            log.debug("bhavcopy: cache hit %s", cached)
            return cached.read_bytes()

        last_exc: Exception | None = None
        for url in _bhavcopy_urls(d):
            self.limiter.acquire()
            try:
                resp = self._client.get(url)
                if resp.status_code == 404:
                    log.debug("bhavcopy: 404 for %s", url)
                    continue
                if resp.status_code != 200:
                    raise ProviderError(f"nse_bhavcopy: HTTP {resp.status_code} for {url}")
                # Unzip
                with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
                    names = zf.namelist()
                    csv_name = next((n for n in names if n.endswith(".csv")), names[0])
                    csv_bytes = zf.read(csv_name)
                # Cache it
                self.cache_dir.mkdir(parents=True, exist_ok=True)
                cached.write_bytes(csv_bytes)
                log.info("bhavcopy: downloaded and cached %s", d)
                return csv_bytes
            except (zipfile.BadZipFile, KeyError) as exc:
                last_exc = ProviderError(f"nse_bhavcopy: zip error for {url}: {exc}")
            except ProviderError as exc:
                last_exc = exc
            except Exception as exc:
                last_exc = ProviderError(f"nse_bhavcopy: {exc}")

        raise last_exc or ProviderError(f"nse_bhavcopy: no bhavcopy available for {d}")

    def list_instruments(self) -> list[InstrumentRecord]:
        """Parse today's (or latest available) bhavcopy to get all symbols."""
        from datetime import timedelta
        today = date.today()
        for delta in range(5):  # try last 5 days to skip weekends/holidays
            d = today - timedelta(days=delta)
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
        raise ProviderError("nse_bhavcopy: could not fetch any recent bhavcopy")

    def fetch_candles(
        self,
        exchange: str,
        symbol: str,
        timeframe: str,
        start: date,
        end: date,
    ) -> FetchResult:
        """Download each day's bhavcopy in [start, end] and combine for symbol."""
        if timeframe != "1d":
            raise ProviderError("nse_bhavcopy: only daily ('1d') timeframe supported")

        from datetime import timedelta
        all_candles: list[CandleRecord] = []
        all_raw: list[dict[str, Any]] = []
        current = start
        while current <= end:
            # Skip weekends
            if current.weekday() >= 5:
                current += timedelta(days=1)
                continue
            try:
                csv_bytes = self._download_bhavcopy(current)
                rows = _parse_bhavcopy_csv(csv_bytes)
                for row in rows:
                    sym = row.get("SYMBOL") or row.get("Symbol") or ""
                    series = row.get("SERIES") or row.get("Series") or "EQ"
                    if sym.upper() == symbol.upper() and series in ("EQ", "BE", "BZ"):
                        candle = _row_to_candle(row, current)
                        if candle:
                            all_candles.append(candle)
                            all_raw.append(row)
                        break
            except ProviderError as exc:
                log.debug("bhavcopy: skipping %s: %s", current, exc)
            current += timedelta(days=1)

        return FetchResult(all_candles, checksum_of(all_raw), len(all_raw))

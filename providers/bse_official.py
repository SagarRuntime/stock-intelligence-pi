"""BSE official data downloader – multiple public endpoints, no credentials required.

Endpoints used:
  a) Bhavcopy (EOD prices):
     https://www.bseindia.com/download/BhavCopy/Equity/EQ{DDMMYY}_CSV.ZIP
  b) Corporate announcements:
     https://api.bseindia.com/BseIndiaAPI/api/AnnSubCategoryGetData/w?...
  c) Shareholding pattern:
     https://api.bseindia.com/BseIndiaAPI/api/ShareHoldingPatterns/w?scripcode={code}&type=C&flag=C
  d) Financial results:
     https://api.bseindia.com/BseIndiaAPI/api/FinancialResults/w?scripcode={code}&period=Q
  e) Corporate actions:
     https://api.bseindia.com/BseIndiaAPI/api/CorporateAction/w?scripcode={code}&Flag=C

BSE requires browser-like headers with Referer: https://www.bseindia.com/
Bhavcopy CSV files are cached locally (never re-downloaded for the same date).
"""

from __future__ import annotations

import csv
import io
import logging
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

log = logging.getLogger("sip.bse_official")

_BSE_BHAVCOPY_BASE = "https://www.bseindia.com/download/BhavCopy/Equity"
_BSE_API_BASE = "https://api.bseindia.com/BseIndiaAPI/api"

_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate, br",
    "Referer": "https://www.bseindia.com/",
    "Connection": "keep-alive",
}


def _bhavcopy_url(d: date) -> str:
    """BSE bhavcopy URL: EQ{DDMMYY}_CSV.ZIP"""
    return f"{_BSE_BHAVCOPY_BASE}/EQ{d.strftime('%d%m%y')}_CSV.ZIP"


def _parse_bse_bhavcopy(content: bytes) -> list[dict[str, Any]]:
    """Parse BSE bhavcopy CSV.

    BSE CSV columns (typical):
      Code, Name, Open, High, Low, Close, Last, PrevClose, TotalTradedQty,
      TotalTradedValue, 52wH, 52wL, TotalTrades, ISIN
    """
    text = content.decode("utf-8", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    return [{k.strip(): (v.strip() if v else "") for k, v in row.items() if k} for row in reader]


def _row_to_candle(row: dict[str, Any], d: date) -> CandleRecord | None:
    """Convert a BSE bhavcopy row to a CandleRecord."""
    try:
        from common.timeutil import IST
        ts = datetime(d.year, d.month, d.day, tzinfo=IST).astimezone(UTC)

        def _dec(keys: list[str]) -> Decimal:
            for k in keys:
                v = row.get(k, "").replace(",", "").strip()
                if v:
                    return Decimal(v)
            return Decimal("0")

        o = _dec(["Open", "OPEN"])
        h = _dec(["High", "HIGH"])
        lo = _dec(["Low", "LOW"])
        c = _dec(["Close", "CLOSE"])
        vol_raw = (row.get("TotalTradedQty") or row.get("TOTTRDQTY") or "0").replace(",", "")
        vol = int(float(vol_raw)) if vol_raw else 0
        trades_raw = (row.get("TotalTrades") or row.get("TOTALTRADES") or "").replace(",", "")
        trades = int(float(trades_raw)) if trades_raw else None
        return CandleRecord(
            ts=ts, open=o, high=h, low=lo, close=c, volume=vol, trades=trades,
        )
    except (InvalidOperation, ValueError, TypeError) as exc:
        log.debug("bse_official: bad row %s: %s", row.get("Code", "?"), exc)
        return None


class BseOfficialProvider(MarketDataProvider):
    """BSE official public data – bhavcopy, corporate actions, announcements.

    No credentials required.
    """

    name = "bse_official"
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
        self.cache_dir = Path(cache_dir or "/data/cache/bse_official")
        self.limiter = RateLimiter(rate_per_second, sleep=sleep)
        self._sleep = sleep
        self.audit = audit or (lambda rec: None)
        self._client = httpx.Client(
            timeout=timeout,
            transport=transport,
            follow_redirects=True,
            headers=_BROWSER_HEADERS,
        )

    # ------------------------------------------------------------------ helpers
    def _bhavcopy_cache_path(self, d: date) -> Path:
        return self.cache_dir / "bhavcopy" / f"bse_bhavcopy_{d.strftime('%Y%m%d')}.csv"

    def _get(self, url: str, params: dict[str, Any] | None = None) -> httpx.Response:
        self.limiter.acquire()
        try:
            resp = self._client.get(url, params=params)
            if resp.status_code not in (200, 206):
                raise ProviderError(f"bse_official: HTTP {resp.status_code} for {url}")
            return resp
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(f"bse_official: request error for {url}: {exc}") from exc

    def _download_bhavcopy(self, d: date) -> bytes:
        """Download and cache BSE bhavcopy for date d."""
        cached = self._bhavcopy_cache_path(d)
        if cached.exists():
            return cached.read_bytes()

        url = _bhavcopy_url(d)
        try:
            resp = self._get(url)
            with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
                names = zf.namelist()
                csv_name = next((n for n in names if n.upper().endswith(".CSV")), names[0])
                csv_bytes = zf.read(csv_name)
            cached.parent.mkdir(parents=True, exist_ok=True)
            cached.write_bytes(csv_bytes)
            log.info("bse_official: cached bhavcopy %s", d)
            return csv_bytes
        except (zipfile.BadZipFile, KeyError) as exc:
            raise ProviderError(f"bse_official: zip error for {url}: {exc}") from exc

    # ------------------------------------------------------------------ symbol <-> scrip code
    def _symbol_to_code(self, symbol: str, rows: list[dict[str, Any]]) -> str | None:
        """Try to find BSE scrip code from bhavcopy rows by matching Name field."""
        sym_up = symbol.upper()
        for row in rows:
            name = (row.get("Name") or row.get("SC_NAME") or "").upper().strip()
            code = row.get("Code") or row.get("SC_CODE") or ""
            if name == sym_up or name.startswith(sym_up + " ") or name.startswith(sym_up + "-"):
                return str(code).strip()
        return None

    # ------------------------------------------------------------------ MarketDataProvider
    def list_instruments(self) -> list[InstrumentRecord]:
        """Parse latest BSE bhavcopy for all instruments."""
        today = date.today()
        for delta in range(5):
            d = today - timedelta(days=delta)
            if d.weekday() >= 5:
                continue
            try:
                csv_bytes = self._download_bhavcopy(d)
                rows = _parse_bse_bhavcopy(csv_bytes)
                out: list[InstrumentRecord] = []
                for row in rows:
                    code = str(row.get("Code") or row.get("SC_CODE") or "").strip()
                    name = str(row.get("Name") or row.get("SC_NAME") or "").strip()
                    isin = str(row.get("ISIN") or row.get("Isin") or "").strip() or None
                    if not code or not name:
                        continue
                    # Use name as symbol for BSE (no separate symbol column in bhavcopy)
                    sym = name.replace(" ", "").replace("-", "").upper()[:20]
                    out.append(InstrumentRecord(
                        exchange="BSE",
                        symbol=sym,
                        name=name,
                        security_code=code,
                        isin=isin,
                    ))
                return out
            except ProviderError:
                continue
        raise ProviderError("bse_official: could not fetch any recent bhavcopy")

    def fetch_candles(
        self,
        exchange: str,
        symbol: str,
        timeframe: str,
        start: date,
        end: date,
    ) -> FetchResult:
        if timeframe != "1d":
            raise ProviderError("bse_official: only daily ('1d') timeframe supported")

        all_candles: list[CandleRecord] = []
        all_raw: list[dict[str, Any]] = []
        current = start
        while current <= end:
            if current.weekday() >= 5:
                current += timedelta(days=1)
                continue
            try:
                csv_bytes = self._download_bhavcopy(current)
                rows = _parse_bse_bhavcopy(csv_bytes)
                sym_up = symbol.upper()
                for row in rows:
                    name = (row.get("Name") or row.get("SC_NAME") or "").upper().strip()
                    isin = (row.get("ISIN") or "").strip()
                    # Match by name prefix or ISIN
                    if name.startswith(sym_up) or (isin and isin.upper() == sym_up):
                        candle = _row_to_candle(row, current)
                        if candle:
                            all_candles.append(candle)
                            all_raw.append(row)
                        break
            except ProviderError as exc:
                log.debug("bse_official: skipping %s: %s", current, exc)
            current += timedelta(days=1)

        return FetchResult(all_candles, checksum_of(all_raw), len(all_raw))

    def fetch_corporate_actions(self, exchange: str, symbol: str) -> list[CorporateActionRecord]:
        """Fetch corporate actions from BSE API using scrip code."""
        scrip_code = self._resolve_scrip_code(symbol)
        if not scrip_code:
            log.debug("bse_official: no scrip code for %s", symbol)
            return []
        url = f"{_BSE_API_BASE}/CorporateAction/w"
        params = {"scripcode": scrip_code, "Flag": "C"}
        try:
            resp = self._get(url, params=params)
            data = resp.json()
        except Exception as exc:
            log.warning("bse_official: corporate actions error for %s: %s", symbol, exc)
            return []

        actions: list[CorporateActionRecord] = []
        items = data if isinstance(data, list) else data.get("Table", [])
        for item in items:
            try:
                action_type = str(item.get("Purpose") or item.get("action") or "UNKNOWN").upper()
                ex_date_raw = item.get("ExDate") or item.get("ex_date")
                ex_date = None
                if ex_date_raw:
                    for fmt in ("%d/%m/%Y", "%Y-%m-%dT%H:%M:%S", "%d-%b-%Y", "%Y-%m-%d"):
                        try:
                            ex_date = datetime.strptime(str(ex_date_raw)[:10], fmt[:len(fmt)]).date()
                            break
                        except ValueError:
                            continue
                amount_raw = item.get("Remarks") or item.get("amount") or None
                amount = None
                if amount_raw:
                    try:
                        amount = Decimal(str(amount_raw).replace(",", "").strip())
                    except InvalidOperation:
                        pass
                actions.append(CorporateActionRecord(
                    action_type=action_type,
                    ex_date=ex_date,
                    amount=amount,
                    details=item,
                ))
            except Exception as exc:
                log.debug("bse_official: bad corporate action row: %s", exc)
        return actions

    def fetch_announcements(
        self,
        from_date: date | None = None,
        to_date: date | None = None,
        scrip_code: str = "",
    ) -> list[dict[str, Any]]:
        """Fetch corporate announcements from BSE API."""
        today = date.today()
        fd = (from_date or today - timedelta(days=7)).strftime("%Y%m%d")
        td = (to_date or today).strftime("%Y%m%d")
        url = f"{_BSE_API_BASE}/AnnSubCategoryGetData/w"
        params = {
            "strCat": "-1",
            "strPrevDate": fd,
            "strScrip": scrip_code,
            "strSearch": "P",
            "strToDate": td,
            "strType": "C",
            "subcategory": "-1",
        }
        try:
            resp = self._get(url, params=params)
            data = resp.json()
            return data if isinstance(data, list) else data.get("Table", [])
        except Exception as exc:
            log.warning("bse_official: announcements error: %s", exc)
            return []

    def fetch_shareholding(self, scrip_code: str) -> dict[str, Any]:
        """Fetch shareholding pattern for a BSE scrip code."""
        url = f"{_BSE_API_BASE}/ShareHoldingPatterns/w"
        params = {"scripcode": scrip_code, "type": "C", "flag": "C"}
        try:
            resp = self._get(url, params=params)
            return resp.json()
        except Exception as exc:
            log.warning("bse_official: shareholding error for %s: %s", scrip_code, exc)
            return {}

    def fetch_financial_results(self, scrip_code: str, period: str = "Q") -> list[dict[str, Any]]:
        """Fetch financial results for a BSE scrip code."""
        url = f"{_BSE_API_BASE}/FinancialResults/w"
        params = {"scripcode": scrip_code, "period": period}
        try:
            resp = self._get(url, params=params)
            data = resp.json()
            return data if isinstance(data, list) else data.get("Table", [])
        except Exception as exc:
            log.warning("bse_official: financial results error for %s: %s", scrip_code, exc)
            return []

    def _resolve_scrip_code(self, symbol: str) -> str | None:
        """Try to resolve BSE scrip code from latest bhavcopy."""
        today = date.today()
        for delta in range(5):
            d = today - timedelta(days=delta)
            if d.weekday() >= 5:
                continue
            try:
                csv_bytes = self._download_bhavcopy(d)
                rows = _parse_bse_bhavcopy(csv_bytes)
                code = self._symbol_to_code(symbol, rows)
                if code:
                    return code
            except ProviderError:
                continue
        return None

    def health(self) -> dict[str, Any]:
        today = date.today()
        for delta in range(5):
            d = today - timedelta(days=delta)
            if d.weekday() >= 5:
                continue
            try:
                self._download_bhavcopy(d)
                return {"provider": self.name, "ok": True, "demo": False}
            except ProviderError as exc:
                return {"provider": self.name, "ok": False, "error": str(exc)[:200]}
        return {"provider": self.name, "ok": False, "error": "no recent bhavcopy"}

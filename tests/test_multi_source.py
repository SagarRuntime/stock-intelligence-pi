"""Tests for multi-source aggregator, yfinance, NSE/BSE official, and screener Excel providers."""

from __future__ import annotations

import io
import sys
import zipfile
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import pytest

from providers.base import (
    CandleRecord,
    FetchResult,
    InstrumentRecord,
    ProviderError,
    checksum_of,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_candle(close: float = 100.0, ts: datetime | None = None) -> CandleRecord:
    ts = ts or datetime(2024, 1, 15, tzinfo=UTC)
    d = Decimal(str(close))
    return CandleRecord(ts=ts, open=d, high=d, low=d, close=d, volume=1000)


def _make_instrument(symbol: str, isin: str | None = None, exchange: str = "NSE") -> InstrumentRecord:
    return InstrumentRecord(exchange=exchange, symbol=symbol, name=symbol, isin=isin)


def _make_fetch_result(candles: list[CandleRecord] | None = None) -> FetchResult:
    c = candles or [_make_candle()]
    return FetchResult(c, checksum_of([]), len(c))


# ---------------------------------------------------------------------------
# Stub providers for aggregator tests
# ---------------------------------------------------------------------------

class _OkProvider:
    """Always succeeds."""
    def __init__(self, name: str, instruments: list[InstrumentRecord] | None = None,
                 candles: list[CandleRecord] | None = None):
        self.name = name
        self.is_demo = False
        self._instruments = instruments if instruments is not None else [_make_instrument("RELIANCE", isin="INE002A01018")]
        self._candles = candles if candles is not None else [_make_candle()]
        self.calls: list[str] = []

    def list_instruments(self) -> list[InstrumentRecord]:
        self.calls.append("list_instruments")
        return self._instruments

    def fetch_candles(self, exchange, symbol, timeframe, start, end) -> FetchResult:
        self.calls.append(f"fetch_candles:{symbol}")
        return FetchResult(self._candles, checksum_of([]), len(self._candles))

    def fetch_corporate_actions(self, exchange, symbol):
        return []

    def health(self) -> dict[str, Any]:
        return {"provider": self.name, "ok": True}


class _FailProvider:
    """Always raises ProviderError."""
    def __init__(self, name: str):
        self.name = name
        self.is_demo = False
        self.calls: list[str] = []

    def list_instruments(self):
        self.calls.append("list_instruments")
        raise ProviderError(f"{self.name}: simulated failure")

    def fetch_candles(self, exchange, symbol, timeframe, start, end):
        self.calls.append(f"fetch_candles:{symbol}")
        raise ProviderError(f"{self.name}: simulated failure")

    def fetch_corporate_actions(self, exchange, symbol):
        raise ProviderError(f"{self.name}: simulated failure")

    def health(self) -> dict[str, Any]:
        return {"provider": self.name, "ok": False, "error": "simulated"}


# ---------------------------------------------------------------------------
# 1. test_aggregator_falls_back_on_failure
# ---------------------------------------------------------------------------

def test_aggregator_falls_back_on_failure():
    from providers.aggregator import MultiSourceProvider

    fail = _FailProvider("primary")
    ok_p = _OkProvider("secondary")
    agg = MultiSourceProvider([fail, ok_p])

    result = agg.fetch_candles("NSE", "RELIANCE", "1d", date(2024, 1, 1), date(2024, 1, 31))

    assert len(result.candles) == 1
    assert "fetch_candles:RELIANCE" in fail.calls   # primary was tried
    assert "fetch_candles:RELIANCE" in ok_p.calls   # secondary succeeded


def test_aggregator_all_fail_raises():
    from providers.aggregator import MultiSourceProvider

    agg = MultiSourceProvider([_FailProvider("p1"), _FailProvider("p2")])
    with pytest.raises(ProviderError):
        agg.fetch_candles("NSE", "TCS", "1d", date(2024, 1, 1), date(2024, 1, 31))


def test_aggregator_skips_empty_candles_and_tries_next():
    """A provider returning 0 candles should be skipped, not treated as success."""
    from providers.aggregator import MultiSourceProvider

    empty_p = _OkProvider("empty", candles=[])
    real_p = _OkProvider("real", candles=[_make_candle(200.0)])
    agg = MultiSourceProvider([empty_p, real_p])

    result = agg.fetch_candles("NSE", "INFY", "1d", date(2024, 1, 1), date(2024, 1, 31))
    assert result.candles[0].close == Decimal("200.0")


# ---------------------------------------------------------------------------
# 2. test_aggregator_merges_instruments (dedup by ISIN)
# ---------------------------------------------------------------------------

def test_aggregator_merges_instruments_dedup_by_isin():
    from providers.aggregator import MultiSourceProvider

    isin = "INE002A01018"
    p1 = _OkProvider("p1", instruments=[
        InstrumentRecord(exchange="NSE", symbol="RELIANCE", name="Reliance Industries", isin=isin),
    ])
    p2 = _OkProvider("p2", instruments=[
        InstrumentRecord(exchange="BSE", symbol="RELIANCE", name="Reliance Industries Ltd",
                         isin=isin, sector="Energy"),
    ])
    agg = MultiSourceProvider([p1, p2])
    instruments = agg.list_instruments()

    # Only one record for this ISIN
    reliance = [i for i in instruments if i.isin == isin]
    assert len(reliance) == 1
    # The richer record (with sector) should win
    assert reliance[0].sector == "Energy"


def test_aggregator_merges_instruments_no_isin_dedup_by_symbol():
    from providers.aggregator import MultiSourceProvider

    p1 = _OkProvider("p1", instruments=[
        InstrumentRecord(exchange="NSE", symbol="TCS", name="TCS"),
    ])
    p2 = _OkProvider("p2", instruments=[
        InstrumentRecord(exchange="NSE", symbol="TCS", name="Tata Consultancy Services"),
        InstrumentRecord(exchange="NSE", symbol="INFY", name="Infosys"),
    ])
    agg = MultiSourceProvider([p1, p2])
    instruments = agg.list_instruments()

    syms = [i.symbol for i in instruments]
    assert syms.count("TCS") == 1
    assert "INFY" in syms


def test_aggregator_merges_instruments_from_all_providers():
    from providers.aggregator import MultiSourceProvider

    p1 = _OkProvider("p1", instruments=[_make_instrument("RELIANCE", "INE002A01018")])
    p2 = _OkProvider("p2", instruments=[_make_instrument("TCS", "INE467B01029")])
    p3 = _OkProvider("p3", instruments=[_make_instrument("INFY", "INE009A01021")])
    agg = MultiSourceProvider([p1, p2, p3])

    instruments = agg.list_instruments()
    syms = {i.symbol for i in instruments}
    assert {"RELIANCE", "TCS", "INFY"}.issubset(syms)


# ---------------------------------------------------------------------------
# 3. test_aggregator_records_provider_name
# ---------------------------------------------------------------------------

def test_aggregator_records_provider_name():
    from providers.aggregator import MultiSourceProvider

    ok_p = _OkProvider("nse_official")
    agg = MultiSourceProvider([ok_p])

    result = agg.fetch_candles("NSE", "RELIANCE", "1d", date(2024, 1, 1), date(2024, 1, 31))
    # provider_name is attached as a dynamic attribute on FetchResult
    assert hasattr(result, "provider_name")
    assert result.provider_name == "nse_official"  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# 4. test_yfinance_symbol_mapping
# ---------------------------------------------------------------------------

def test_yfinance_symbol_mapping_nse():
    from providers.yfinance_provider import _yf_symbol
    assert _yf_symbol("NSE", "RELIANCE") == "RELIANCE.NS"
    assert _yf_symbol("NSE", "TCS") == "TCS.NS"


def test_yfinance_symbol_mapping_bse():
    from providers.yfinance_provider import _yf_symbol
    assert _yf_symbol("BSE", "500325") == "500325.BO"
    assert _yf_symbol("BSE", "RELIANCE") == "RELIANCE.BO"


def test_yfinance_symbol_mapping_other():
    from providers.yfinance_provider import _yf_symbol
    assert _yf_symbol("NYSE", "AAPL") == "AAPL"


# ---------------------------------------------------------------------------
# 5. test_yfinance_graceful_if_not_installed
# ---------------------------------------------------------------------------

def test_yfinance_graceful_if_not_installed():
    """YFinanceProvider must raise ProviderError (not ImportError) when yfinance absent."""
    # Temporarily hide yfinance from imports
    original = sys.modules.get("yfinance")
    sys.modules["yfinance"] = None  # type: ignore[assignment]
    try:
        # Re-import to pick up the patched sys.modules
        import importlib

        import providers.yfinance_provider as yfmod
        importlib.reload(yfmod)
        with pytest.raises(ProviderError, match="not installed"):
            yfmod.YFinanceProvider()
    finally:
        if original is None:
            sys.modules.pop("yfinance", None)
        else:
            sys.modules["yfinance"] = original


# ---------------------------------------------------------------------------
# 6. test_screener_excel_reads_profit_loss
# ---------------------------------------------------------------------------

def _make_mock_workbook(sheet_data: dict[str, list[list[Any]]]) -> MagicMock:
    """Build a mock openpyxl workbook with given sheets."""
    wb = MagicMock()
    wb.sheetnames = list(sheet_data.keys())

    def _make_ws(rows_data):
        ws = MagicMock()
        ws.iter_rows.return_value = iter([
            tuple(cell for cell in row) for row in rows_data
        ])
        return ws

    # MagicMock.__getitem__ must be set as side_effect on the magic method
    wb.__getitem__ = MagicMock(side_effect=lambda name: _make_ws(sheet_data[name]))
    return wb


def test_screener_excel_reads_profit_loss(tmp_path):
    from providers.screener_excel import ScreenerExcelProvider

    # Create a dummy .xlsx file so _find_file succeeds
    xlsx_path = tmp_path / "RELIANCE.xlsx"
    xlsx_path.write_bytes(b"dummy")

    pl_rows = [
        ["",          "Mar 2024", "Mar 2023", "Mar 2022"],
        ["Sales",     150000,     130000,     110000],
        ["Net Profit", 18000,      16000,      14000],
        ["EPS in Rs",  26.5,       23.1,       20.0],
    ]
    mock_wb = _make_mock_workbook({"Profit & Loss": pl_rows})

    with patch("providers.screener_excel.ScreenerExcelProvider._open_workbook", return_value=mock_wb):
        provider = ScreenerExcelProvider(tmp_path)
        results = provider.fetch_fundamentals("RELIANCE")

    assert len(results) == 3  # Mar 2024, Mar 2023, Mar 2022
    mar24 = next(r for r in results if r["period"] == "Mar 2024")
    assert mar24["metrics"]["revenue"] == pytest.approx(150000.0)
    assert mar24["metrics"]["net_profit"] == pytest.approx(18000.0)
    assert mar24["metrics"]["eps"] == pytest.approx(26.5)
    assert mar24["source"] == "screener_excel"
    assert mar24["symbol"] == "RELIANCE"


def test_screener_excel_reads_multiple_sheets(tmp_path):
    from providers.screener_excel import ScreenerExcelProvider

    xlsx_path = tmp_path / "TCS.xlsx"
    xlsx_path.write_bytes(b"dummy")

    pl_rows = [
        ["",       "Mar 2024"],
        ["Sales",  200000],
    ]
    bs_rows = [
        ["",              "Mar 2024"],
        ["Total Assets",  500000],
    ]
    mock_wb = _make_mock_workbook({
        "Profit & Loss": pl_rows,
        "Balance Sheet": bs_rows,
    })

    with patch("providers.screener_excel.ScreenerExcelProvider._open_workbook", return_value=mock_wb):
        provider = ScreenerExcelProvider(tmp_path)
        results = provider.fetch_fundamentals("TCS")

    file_types = {r["file_type"] for r in results}
    assert "Profit & Loss" in file_types
    assert "Balance Sheet" in file_types


# ---------------------------------------------------------------------------
# 7. test_screener_excel_handles_missing_sheet
# ---------------------------------------------------------------------------

def test_screener_excel_handles_missing_sheet(tmp_path):
    """Provider must not crash when a sheet is absent; just skip it."""
    from providers.screener_excel import ScreenerExcelProvider

    xlsx_path = tmp_path / "INFY.xlsx"
    xlsx_path.write_bytes(b"dummy")

    # Only Ratios sheet present (no P&L, Balance Sheet, etc.)
    ratios_rows = [
        ["",       "Mar 2024"],
        ["ROE %",  22.5],
    ]
    mock_wb = _make_mock_workbook({"Ratios": ratios_rows})

    with patch("providers.screener_excel.ScreenerExcelProvider._open_workbook", return_value=mock_wb):
        provider = ScreenerExcelProvider(tmp_path)
        results = provider.fetch_fundamentals("INFY")

    assert len(results) == 1
    assert results[0]["metrics"]["roe_pct"] == pytest.approx(22.5)


def test_screener_excel_handles_empty_workbook(tmp_path):
    """Empty workbook returns empty list, no crash."""
    from providers.screener_excel import ScreenerExcelProvider

    xlsx_path = tmp_path / "WIPRO.xlsx"
    xlsx_path.write_bytes(b"dummy")

    mock_wb = _make_mock_workbook({})

    with patch("providers.screener_excel.ScreenerExcelProvider._open_workbook", return_value=mock_wb):
        provider = ScreenerExcelProvider(tmp_path)
        results = provider.fetch_fundamentals("WIPRO")

    assert results == []


def test_screener_excel_missing_file_raises(tmp_path):
    """ProviderError raised when no Excel file found for symbol."""
    from providers.screener_excel import ScreenerExcelProvider

    provider = ScreenerExcelProvider(tmp_path)
    with pytest.raises(ProviderError, match="no Excel file found"):
        provider.fetch_fundamentals("NONEXISTENT")


def test_screener_excel_list_instruments(tmp_path):
    from providers.screener_excel import ScreenerExcelProvider

    (tmp_path / "RELIANCE.xlsx").write_bytes(b"x")
    (tmp_path / "TCS_screener.xlsx").write_bytes(b"x")
    (tmp_path / "INFY.xls").write_bytes(b"x")

    provider = ScreenerExcelProvider(tmp_path)
    instruments = provider.list_instruments()
    syms = {i.symbol for i in instruments}
    assert "RELIANCE" in syms
    assert "TCS" in syms
    assert "INFY" in syms


# ---------------------------------------------------------------------------
# 8. test_nse_official_parses_bhavcopy
# ---------------------------------------------------------------------------

_NSE_BHAVCOPY_CSV = (
    "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN\n"
    "RELIANCE,EQ,2900.00,2950.00,2880.00,2930.00,2930.00,2895.00,1234567,3612345678.00,15-JAN-2024,45678,INE002A01018\n"
    "TCS,EQ,3800.00,3850.00,3780.00,3820.00,3820.00,3790.00,987654,3771234567.00,15-JAN-2024,34567,INE467B01029\n"
)

def _make_zip(csv_content: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("bhavcopy.csv", csv_content)
    return buf.getvalue()


def test_nse_official_parses_bhavcopy(tmp_path):
    from providers.nse_official import NseOfficialProvider

    zip_bytes = _make_zip(_NSE_BHAVCOPY_CSV)

    def _mock_transport(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "nseindia.com" in url and request.method == "GET":
            if "BhavCopy" in url or "bhav.csv" in url:
                return httpx.Response(200, content=zip_bytes)
            # Homepage for cookies
            return httpx.Response(200, content=b"<html></html>")
        return httpx.Response(404)

    provider = NseOfficialProvider(
        cache_dir=tmp_path,
        transport=httpx.MockTransport(_mock_transport),
    )
    # Manually prime cookies so _ensure_cookies doesn't hit network
    provider._cookies = {"nsit": "test"}
    provider._cookie_ts = 9999999999.0

    result = provider.fetch_candles("NSE", "RELIANCE", "1d", date(2024, 1, 15), date(2024, 1, 15))
    assert len(result.candles) == 1
    assert result.candles[0].close == Decimal("2930.00")
    assert result.candles[0].volume == 1234567


def test_nse_official_list_instruments(tmp_path):
    from providers.nse_official import NseOfficialProvider

    zip_bytes = _make_zip(_NSE_BHAVCOPY_CSV)

    def _mock_transport(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "BhavCopy" in url or "bhav.csv" in url:
            return httpx.Response(200, content=zip_bytes)
        return httpx.Response(200, content=b"<html></html>")

    provider = NseOfficialProvider(
        cache_dir=tmp_path,
        transport=httpx.MockTransport(_mock_transport),
    )
    provider._cookies = {"nsit": "test"}
    provider._cookie_ts = 9999999999.0

    instruments = provider.list_instruments()
    syms = {i.symbol for i in instruments}
    assert "RELIANCE" in syms
    assert "TCS" in syms
    assert all(i.exchange == "NSE" for i in instruments)


def test_nse_official_caches_bhavcopy(tmp_path):
    """Second call for same date must not hit network."""
    from providers.nse_official import NseOfficialProvider

    zip_bytes = _make_zip(_NSE_BHAVCOPY_CSV)
    call_count = [0]

    def _mock_transport(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "BhavCopy" in url or "bhav.csv" in url:
            call_count[0] += 1
            return httpx.Response(200, content=zip_bytes)
        return httpx.Response(200, content=b"<html></html>")

    provider = NseOfficialProvider(
        cache_dir=tmp_path,
        transport=httpx.MockTransport(_mock_transport),
    )
    provider._cookies = {"nsit": "test"}
    provider._cookie_ts = 9999999999.0

    provider.fetch_candles("NSE", "TCS", "1d", date(2024, 1, 15), date(2024, 1, 15))
    provider.fetch_candles("NSE", "TCS", "1d", date(2024, 1, 15), date(2024, 1, 15))
    assert call_count[0] == 1  # downloaded only once


# ---------------------------------------------------------------------------
# 9. test_bse_official_parses_bhavcopy
# ---------------------------------------------------------------------------

_BSE_BHAVCOPY_CSV = (
    "Code,Name,Open,High,Low,Close,Last,PrevClose,TotalTradedQty,TotalTradedValue,52wH,52wL,TotalTrades,ISIN\n"
    "500325,RELIANCE INDUSTRIES LTD,2900.00,2950.00,2880.00,2930.00,2930.00,2895.00,1234567,3612345678.00,3024.90,2220.30,45678,INE002A01018\n"
    "532540,TCS LTD,3800.00,3850.00,3780.00,3820.00,3820.00,3790.00,987654,3771234567.00,4045.00,3056.05,34567,INE467B01029\n"
)


def test_bse_official_parses_bhavcopy(tmp_path):
    from providers.bse_official import BseOfficialProvider

    zip_bytes = _make_zip(_BSE_BHAVCOPY_CSV)

    def _mock_transport(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "bseindia.com" in url and "EQ" in url and url.endswith(".ZIP"):
            return httpx.Response(200, content=zip_bytes)
        return httpx.Response(404)

    provider = BseOfficialProvider(
        cache_dir=tmp_path,
        transport=httpx.MockTransport(_mock_transport),
    )
    result = provider.fetch_candles("BSE", "RELIANCE", "1d", date(2024, 1, 15), date(2024, 1, 15))
    assert len(result.candles) == 1
    assert result.candles[0].close == Decimal("2930.00")


def test_bse_official_list_instruments(tmp_path):
    from providers.bse_official import BseOfficialProvider

    zip_bytes = _make_zip(_BSE_BHAVCOPY_CSV)

    def _mock_transport(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "EQ" in url and url.endswith(".ZIP"):
            return httpx.Response(200, content=zip_bytes)
        return httpx.Response(404)

    provider = BseOfficialProvider(
        cache_dir=tmp_path,
        transport=httpx.MockTransport(_mock_transport),
    )
    instruments = provider.list_instruments()
    assert len(instruments) >= 2
    assert all(i.exchange == "BSE" for i in instruments)
    codes = {i.security_code for i in instruments}
    assert "500325" in codes


def test_bse_official_caches_bhavcopy(tmp_path):
    from providers.bse_official import BseOfficialProvider

    zip_bytes = _make_zip(_BSE_BHAVCOPY_CSV)
    call_count = [0]

    def _mock_transport(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "EQ" in url and url.endswith(".ZIP"):
            call_count[0] += 1
            return httpx.Response(200, content=zip_bytes)
        return httpx.Response(404)

    provider = BseOfficialProvider(
        cache_dir=tmp_path,
        transport=httpx.MockTransport(_mock_transport),
    )
    provider.fetch_candles("BSE", "TCS", "1d", date(2024, 1, 15), date(2024, 1, 15))
    provider.fetch_candles("BSE", "TCS", "1d", date(2024, 1, 15), date(2024, 1, 15))
    assert call_count[0] == 1


# ---------------------------------------------------------------------------
# 10. test_multi_source_health_report
# ---------------------------------------------------------------------------

def test_multi_source_health_report():
    from providers.aggregator import MultiSourceProvider

    p1 = _OkProvider("nse_official")
    p2 = _FailProvider("bse_official")
    p3 = _OkProvider("yfinance")
    agg = MultiSourceProvider([p1, p2, p3])

    health = agg.health()

    assert health["provider"] == "multi_source"
    assert health["provider_count"] == 3
    assert set(health["provider_names"]) == {"nse_official", "bse_official", "yfinance"}

    sub = {s["provider"]: s for s in health["sub_providers"]}
    assert sub["nse_official"]["ok"] is True
    assert sub["bse_official"]["ok"] is False
    assert sub["yfinance"]["ok"] is True

    # overall ok = False because bse_official is down
    assert health["ok"] is False


def test_multi_source_health_all_ok():
    from providers.aggregator import MultiSourceProvider

    agg = MultiSourceProvider([_OkProvider("p1"), _OkProvider("p2")])
    health = agg.health()
    assert health["ok"] is True


def test_multi_source_health_provider_exception():
    """A provider whose health() raises must not crash the aggregator."""
    from providers.aggregator import MultiSourceProvider

    class _BrokenHealth:
        name = "broken"
        is_demo = False
        def list_instruments(self): return []
        def fetch_candles(self, *a): raise ProviderError("x")
        def fetch_corporate_actions(self, *a): return []
        def health(self): raise RuntimeError("health exploded")

    agg = MultiSourceProvider([_BrokenHealth(), _OkProvider("good")])
    health = agg.health()
    broken = next(s for s in health["sub_providers"] if s["provider"] == "broken")
    assert broken["ok"] is False
    assert "exploded" in broken["error"]


# ---------------------------------------------------------------------------
# 11. Additional aggregator edge cases
# ---------------------------------------------------------------------------

def test_aggregator_corporate_actions_prefers_nse_official():
    """fetch_corporate_actions should prefer nse_official over generic providers."""
    from providers.aggregator import MultiSourceProvider
    from providers.base import CorporateActionRecord

    class _NseProvider(_OkProvider):
        def fetch_corporate_actions(self, exchange, symbol):
            return [CorporateActionRecord(action_type="DIVIDEND", amount=Decimal("5.0"))]

    class _GenericProvider(_OkProvider):
        def fetch_corporate_actions(self, exchange, symbol):
            return [CorporateActionRecord(action_type="BONUS")]

    nse = _NseProvider("nse_official")
    generic = _GenericProvider("generic")
    # generic is listed first in providers list but nse_official should be preferred
    agg = MultiSourceProvider([generic, nse])
    actions = agg.fetch_corporate_actions("NSE", "RELIANCE")

    assert len(actions) == 1
    assert actions[0].action_type == "DIVIDEND"


def test_aggregator_requires_at_least_one_provider():
    from providers.aggregator import MultiSourceProvider
    with pytest.raises(ValueError, match="at least one"):
        MultiSourceProvider([])


def test_aggregator_list_instruments_partial_failure():
    """list_instruments should return results from working providers even if some fail."""
    from providers.aggregator import MultiSourceProvider

    fail = _FailProvider("bad")
    ok_p = _OkProvider("good", instruments=[_make_instrument("RELIANCE", "INE002A01018")])
    agg = MultiSourceProvider([fail, ok_p])

    instruments = agg.list_instruments()
    assert len(instruments) >= 1
    assert any(i.symbol == "RELIANCE" for i in instruments)


def test_aggregator_list_instruments_all_fail():
    from providers.aggregator import MultiSourceProvider

    agg = MultiSourceProvider([_FailProvider("p1"), _FailProvider("p2")])
    with pytest.raises(ProviderError):
        agg.list_instruments()


# ---------------------------------------------------------------------------
# 12. NSE official – only daily timeframe supported
# ---------------------------------------------------------------------------

def test_nse_official_rejects_intraday(tmp_path):
    from providers.nse_official import NseOfficialProvider

    provider = NseOfficialProvider(cache_dir=tmp_path)
    with pytest.raises(ProviderError, match="only daily"):
        provider.fetch_candles("NSE", "TCS", "1h", date(2024, 1, 1), date(2024, 1, 31))


def test_bse_official_rejects_intraday(tmp_path):
    from providers.bse_official import BseOfficialProvider

    provider = BseOfficialProvider(cache_dir=tmp_path)
    with pytest.raises(ProviderError, match="only daily"):
        provider.fetch_candles("BSE", "TCS", "15m", date(2024, 1, 1), date(2024, 1, 31))


# ---------------------------------------------------------------------------
# 13. Config – new settings fields present
# ---------------------------------------------------------------------------

def test_config_new_fields_have_defaults():
    """New Settings fields must exist with correct defaults."""
    import os
    # Patch env to avoid loading a real .env
    with patch.dict(os.environ, {
        "SIP_ENV": "test",
        "SIP_API_SECRET": "x" * 32,
        "SIP_DATABASE_URL": "postgresql+psycopg://u:p@localhost/db",
    }, clear=False):
        from common.config import Settings
        s = Settings()
        assert s.use_multi_source is True
        assert s.yfinance_enabled is True
        assert s.nse_official_enabled is True
        assert s.bse_official_enabled is True
        assert s.screener_excel_dir is None


def test_config_new_fields_env_override():
    import os
    with patch.dict(os.environ, {
        "SIP_ENV": "test",
        "SIP_USE_MULTI_SOURCE": "false",
        "SIP_YFINANCE_ENABLED": "false",
        "SIP_NSE_OFFICIAL_ENABLED": "false",
        "SIP_BSE_OFFICIAL_ENABLED": "false",
    }, clear=False):
        from common.config import Settings
        s = Settings()
        assert s.use_multi_source is False
        assert s.yfinance_enabled is False
        assert s.nse_official_enabled is False
        assert s.bse_official_enabled is False

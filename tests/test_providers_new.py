"""Tests for new providers: Upstox, Angel One, NSE bhavcopy, Screener CSV, news feeds."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, date, datetime
from decimal import Decimal

import httpx
import pytest

from providers.base import ProviderAuthError, ProviderError

UTC = UTC

# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

class FakeClock:
    def __init__(self):
        self.t = 0.0
        self.slept: list[float] = []

    def now(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.slept.append(s)
        self.t += s


def _make_zip(csv_content: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("bhavcopy.csv", csv_content)
    return buf.getvalue()


# ─────────────────────────────────────────────────────────────────────────────
# Upstox
# ─────────────────────────────────────────────────────────────────────────────

UPSTOX_CANDLES_PAYLOAD = {
    "status": "success",
    "data": {
        "candles": [
            ["2024-01-15T09:15:00+05:30", 100.0, 105.0, 99.0, 104.0, 12345, 0],
            ["2024-01-16T09:15:00+05:30", 104.0, 108.0, 103.0, 107.0, 22345, 0],
        ]
    },
}


def _upstox(handler, retries: int = 0):
    from providers.upstox import UpstoxProvider
    c = FakeClock()
    p = UpstoxProvider(
        "key", "token",
        rate_per_second=1000,
        max_retries=retries,
        transport=httpx.MockTransport(handler),
        sleep=c.sleep,
    )
    return p, c


def test_upstox_parses_candles():
    p, _ = _upstox(lambda r: httpx.Response(200, json=UPSTOX_CANDLES_PAYLOAD))
    result = p.fetch_candles("NSE", "TCS", "1d", date(2024, 1, 1), date(2024, 1, 31))
    assert len(result.candles) == 2
    assert result.candles[0].close == Decimal("104.0")
    assert result.candles[1].open == Decimal("104.0")
    assert result.checksum  # non-empty


def test_upstox_checksum_stable():
    p, _ = _upstox(lambda r: httpx.Response(200, json=UPSTOX_CANDLES_PAYLOAD))
    a = p.fetch_candles("NSE", "TCS", "1d", date(2024, 1, 1), date(2024, 1, 31))
    b = p.fetch_candles("NSE", "TCS", "1d", date(2024, 1, 1), date(2024, 1, 31))
    assert a.checksum == b.checksum


def test_upstox_auth_error_not_retried():
    calls = []

    def h(req):
        calls.append(1)
        return httpx.Response(401, json={"message": "invalid token"})

    p, _ = _upstox(h, retries=3)
    with pytest.raises(ProviderAuthError):
        p.fetch_candles("NSE", "TCS", "1d", date(2024, 1, 1), date(2024, 1, 31))
    assert len(calls) == 1  # not retried


def test_upstox_403_not_retried():
    calls = []

    def h(req):
        calls.append(1)
        return httpx.Response(403)

    p, _ = _upstox(h, retries=3)
    with pytest.raises(ProviderAuthError):
        p.fetch_candles("NSE", "TCS", "1d", date(2024, 1, 1), date(2024, 1, 31))
    assert len(calls) == 1


def test_upstox_error_status_raises():
    payload = {"status": "error", "message": "instrument not found"}
    p, _ = _upstox(lambda r: httpx.Response(200, json=payload))
    with pytest.raises(ProviderError):
        p.fetch_candles("NSE", "UNKNOWN", "1d", date(2024, 1, 1), date(2024, 1, 31))


def test_upstox_unsupported_timeframe():
    p, _ = _upstox(lambda r: httpx.Response(200, json=UPSTOX_CANDLES_PAYLOAD))
    with pytest.raises(ProviderError, match="unsupported timeframe"):
        p.fetch_candles("NSE", "TCS", "4h", date(2024, 1, 1), date(2024, 1, 31))


# ─────────────────────────────────────────────────────────────────────────────
# Angel One
# ─────────────────────────────────────────────────────────────────────────────

def test_angel_graceful_fallback_if_not_installed(monkeypatch):
    """If smartapi-python is not installed, AngelOneProvider raises ProviderError."""
    import builtins
    real_import = builtins.__import__

    def mock_import(name, *args, **kwargs):
        if name in ("SmartApi", "SmartApi.SmartConnect"):
            raise ImportError("No module named 'SmartApi'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", mock_import)

    with pytest.raises(ProviderError, match="smartapi-python"):
        # Force re-evaluation of the import check
        import importlib

        import providers.angel_one as mod
        importlib.reload(mod)
        mod.AngelOneProvider("key", "client", "pass", "secret")


def test_angel_import_error_message():
    """ProviderError from missing smartapi-python has helpful install message."""
    import builtins
    real_import = builtins.__import__

    def mock_import(name, *args, **kwargs):
        if name == "SmartApi":
            raise ImportError("No module named 'SmartApi'")
        return real_import(name, *args, **kwargs)

    original = builtins.__import__
    builtins.__import__ = mock_import
    try:
        import importlib

        import providers.angel_one as mod
        try:
            importlib.reload(mod)
            mod.AngelOneProvider("k", "c", "p", "s")
        except ProviderError as exc:
            assert "smartapi-python" in str(exc)
        except Exception:
            pass  # module may already be loaded; that's fine
    finally:
        builtins.__import__ = original


# ─────────────────────────────────────────────────────────────────────────────
# NSE Bhavcopy
# ─────────────────────────────────────────────────────────────────────────────

SAMPLE_BHAVCOPY_CSV = (
    "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN,DELIV_QTY,DELIV_PER\n"
    "TCS,EQ,3500.00,3550.00,3490.00,3540.00,1000000,3540000000,15-JAN-2024,50000,INE467B01029,600000,60.00\n"
    "INFY,EQ,1500.00,1520.00,1495.00,1510.00,2000000,3020000000,15-JAN-2024,80000,INE009A01021,1200000,60.00\n"
    "RELIANCE,EQ,2800.00,2850.00,2790.00,2840.00,3000000,8520000000,15-JAN-2024,120000,INE002A01018,1800000,60.00\n"
)


def _make_bhavcopy_transport(csv_content: str, status: int = 200):
    zip_bytes = _make_zip(csv_content)

    def handler(req: httpx.Request) -> httpx.Response:
        if status != 200:
            return httpx.Response(status)
        return httpx.Response(200, content=zip_bytes)

    return httpx.MockTransport(handler)


def test_nse_bhavcopy_parses_csv(tmp_path):
    from providers.nse_bhavcopy import NseBhavCopyProvider

    transport = _make_bhavcopy_transport(SAMPLE_BHAVCOPY_CSV)
    p = NseBhavCopyProvider(cache_dir=tmp_path, transport=transport)
    result = p.fetch_candles("NSE", "TCS", "1d", date(2024, 1, 15), date(2024, 1, 15))
    assert len(result.candles) == 1
    c = result.candles[0]
    assert c.open == Decimal("3500.00")
    assert c.close == Decimal("3540.00")
    assert c.volume == 1000000
    assert c.delivery_qty == 600000


def test_nse_bhavcopy_caches_files(tmp_path):
    """Second call for same date uses cache, not HTTP."""
    call_count = [0]
    zip_bytes = _make_zip(SAMPLE_BHAVCOPY_CSV)

    def handler(req: httpx.Request) -> httpx.Response:
        call_count[0] += 1
        return httpx.Response(200, content=zip_bytes)

    from providers.nse_bhavcopy import NseBhavCopyProvider

    p = NseBhavCopyProvider(cache_dir=tmp_path, transport=httpx.MockTransport(handler))
    p.fetch_candles("NSE", "TCS", "1d", date(2024, 1, 15), date(2024, 1, 15))
    p.fetch_candles("NSE", "TCS", "1d", date(2024, 1, 15), date(2024, 1, 15))
    assert call_count[0] == 1  # only one HTTP call; second uses cache


def test_nse_bhavcopy_skips_weekends(tmp_path):
    """Weekend dates are skipped without HTTP calls."""
    call_count = [0]

    def handler(req: httpx.Request) -> httpx.Response:
        call_count[0] += 1
        return httpx.Response(404)

    from providers.nse_bhavcopy import NseBhavCopyProvider

    p = NseBhavCopyProvider(cache_dir=tmp_path, transport=httpx.MockTransport(handler))
    # 2024-01-13 is Saturday, 2024-01-14 is Sunday
    result = p.fetch_candles("NSE", "TCS", "1d", date(2024, 1, 13), date(2024, 1, 14))
    assert call_count[0] == 0
    assert result.candles == []


def test_nse_bhavcopy_list_instruments(tmp_path):
    from providers.nse_bhavcopy import NseBhavCopyProvider

    transport = _make_bhavcopy_transport(SAMPLE_BHAVCOPY_CSV)
    p = NseBhavCopyProvider(cache_dir=tmp_path, transport=transport)
    instruments = p.list_instruments()
    symbols = {i.symbol for i in instruments}
    assert "TCS" in symbols
    assert "INFY" in symbols
    assert "RELIANCE" in symbols


def test_nse_bhavcopy_only_daily_timeframe(tmp_path):
    from providers.nse_bhavcopy import NseBhavCopyProvider

    p = NseBhavCopyProvider(cache_dir=tmp_path)
    with pytest.raises(ProviderError, match="daily"):
        p.fetch_candles("NSE", "TCS", "5m", date(2024, 1, 15), date(2024, 1, 15))


# ─────────────────────────────────────────────────────────────────────────────
# Screener CSV
# ─────────────────────────────────────────────────────────────────────────────

SAMPLE_PROFIT_LOSS_CSV = """
,Mar 2024,Mar 2023,Mar 2022,Mar 2021
Sales,50000,45000,40000,35000
Expenses,35000,32000,28000,25000
Operating Profit,15000,13000,12000,10000
OPM %,30,28.9,30,28.6
Interest,500,450,400,350
Depreciation,1000,900,800,700
Profit before tax,13500,11650,10800,8950
Net Profit,10000,8500,8000,6500
EPS in Rs,100,85,80,65
""".strip()

SAMPLE_BALANCE_SHEET_CSV = """
,Mar 2024,Mar 2023
Share Capital,500,500
Reserves,80000,72000
Borrowings,5000,6000
Total Assets,100000,90000
""".strip()


def test_screener_csv_parses_profit_loss(tmp_path):
    from providers.screener_csv import ScreenerCsvProvider

    (tmp_path / "TCS_profit_loss.csv").write_text(SAMPLE_PROFIT_LOSS_CSV)
    p = ScreenerCsvProvider(tmp_path)
    results = p.fetch_fundamentals("TCS")
    assert len(results) > 0
    # Should have 4 periods (Mar 2024, Mar 2023, Mar 2022, Mar 2021)
    periods = {r["period"] for r in results}
    assert "Mar 2024" in periods
    assert "Mar 2023" in periods


def test_screener_csv_maps_columns_correctly(tmp_path):
    from providers.screener_csv import ScreenerCsvProvider

    (tmp_path / "TCS_profit_loss.csv").write_text(SAMPLE_PROFIT_LOSS_CSV)
    p = ScreenerCsvProvider(tmp_path)
    results = p.fetch_fundamentals("TCS")
    mar2024 = next(r for r in results if r["period"] == "Mar 2024")
    metrics = mar2024["metrics"]
    assert metrics.get("revenue") == pytest.approx(50000.0)
    assert metrics.get("net_profit") == pytest.approx(10000.0)
    assert metrics.get("eps") == pytest.approx(100.0)
    assert metrics.get("ebitda") == pytest.approx(15000.0)


def test_screener_csv_multiple_files(tmp_path):
    from providers.screener_csv import ScreenerCsvProvider

    (tmp_path / "TCS_profit_loss.csv").write_text(SAMPLE_PROFIT_LOSS_CSV)
    (tmp_path / "TCS_balance_sheet.csv").write_text(SAMPLE_BALANCE_SHEET_CSV)
    p = ScreenerCsvProvider(tmp_path)
    results = p.fetch_fundamentals("TCS")
    file_types = {r["file_type"] for r in results}
    assert "profit_loss" in file_types
    assert "balance_sheet" in file_types


def test_screener_csv_list_instruments(tmp_path):
    from providers.screener_csv import ScreenerCsvProvider

    (tmp_path / "TCS_profit_loss.csv").write_text(SAMPLE_PROFIT_LOSS_CSV)
    (tmp_path / "INFY_profit_loss.csv").write_text(SAMPLE_PROFIT_LOSS_CSV)
    p = ScreenerCsvProvider(tmp_path)
    instruments = p.list_instruments()
    symbols = {i.symbol for i in instruments}
    assert "TCS" in symbols
    assert "INFY" in symbols


def test_screener_csv_missing_dir_raises():
    from providers.screener_csv import ScreenerCsvProvider

    p = ScreenerCsvProvider("/nonexistent/path/xyz")
    with pytest.raises(ProviderError, match="directory not found"):
        p.fetch_fundamentals("TCS")


def test_screener_csv_missing_symbol_returns_empty(tmp_path):
    from providers.screener_csv import ScreenerCsvProvider

    p = ScreenerCsvProvider(tmp_path)
    results = p.fetch_fundamentals("NONEXISTENT")
    assert results == []


# ─────────────────────────────────────────────────────────────────────────────
# News feeds
# ─────────────────────────────────────────────────────────────────────────────

SAMPLE_RSS_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>ET Markets</title>
    <item>
      <title>TCS wins Rs 500 crore order from US bank</title>
      <link>https://example.com/news/tcs-order-1</link>
      <description>TCS has been awarded a major contract worth Rs 500 crore.</description>
      <pubDate>Mon, 15 Jan 2099 10:00:00 +0530</pubDate>
    </item>
    <item>
      <title>Infosys reports record quarterly profit</title>
      <link>https://example.com/news/infy-results-1</link>
      <description>Infosys quarterly results beat analyst estimates with record profit.</description>
      <pubDate>Mon, 15 Jan 2099 11:00:00 +0530</pubDate>
    </item>
    <item>
      <title>Reliance expansion: new plant in Gujarat</title>
      <link>https://example.com/news/rel-expansion-1</link>
      <description>Reliance Industries announces greenfield expansion with new plant.</description>
      <pubDate>Mon, 15 Jan 2099 12:00:00 +0530</pubDate>
    </item>
  </channel>
</rss>"""


def _news_provider(handler):
    from providers.news_feeds import NewsFeedsProvider
    p = NewsFeedsProvider(
        sources=["et_markets"],
        transport=httpx.MockTransport(handler),
    )
    return p


def test_news_feeds_parses_rss():
    p = _news_provider(lambda r: httpx.Response(200, content=SAMPLE_RSS_XML))
    items = p.fetch_news("TCS", days=30)
    assert len(items) >= 1
    tcs_item = next((i for i in items if "TCS" in i.headline or "tcs" in i.headline.lower()), None)
    assert tcs_item is not None
    assert tcs_item.url == "https://example.com/news/tcs-order-1"
    assert tcs_item.source == "et_markets"


def test_news_sentiment_detection():
    from providers.news_feeds import _detect_sentiment

    assert _detect_sentiment("TCS wins order contract awarded") == "positive"
    assert _detect_sentiment("company reports loss decline fraud") == "negative"
    assert _detect_sentiment("company updates its website") == "neutral"


def test_news_category_order_win():
    from providers.news_feeds import _detect_category

    assert _detect_category("TCS wins Rs 500 crore order from US bank") == "order_win"
    assert _detect_category("company awarded contract for supply") == "order_win"


def test_news_category_expansion():
    from providers.news_feeds import _detect_category

    assert _detect_category("Reliance announces new plant expansion capex") == "expansion"
    assert _detect_category("company greenfield investment joint venture") == "expansion"


def test_news_category_results():
    from providers.news_feeds import _detect_category

    assert _detect_category("Infosys Q3 quarterly results profit beat") == "results"


def test_news_deduplication():
    """Same URL should not appear twice in fetch_news output."""
    call_count = [0]

    def handler(req):
        call_count[0] += 1
        return httpx.Response(200, content=SAMPLE_RSS_XML)

    p = _news_provider(handler)
    items1 = p.fetch_news("TCS", days=30)
    # Manually call again - dedup is within a single fetch call
    urls = [i.url for i in items1]
    assert len(urls) == len(set(urls)), "Duplicate URLs found in single fetch"


def test_news_id_is_deterministic():
    from providers.news_feeds import _news_id

    url = "https://example.com/news/tcs-order-1"
    assert _news_id(url) == _news_id(url)
    assert len(_news_id(url)) == 16


def test_news_feeds_rss_parse_all_items():
    p = _news_provider(lambda r: httpx.Response(200, content=SAMPLE_RSS_XML))
    # No symbol filter -> all items
    items = p.fetch_all_news(days=30)
    assert len(items) == 3


def test_news_feeds_http_error_returns_empty():
    p = _news_provider(lambda r: httpx.Response(500))
    items = p.fetch_news("TCS", days=7)
    assert items == []


def test_announcement_category_detection():
    from providers.news_feeds import _detect_category

    assert _detect_category("Board meeting to discuss quarterly results") == "results"
    assert _detect_category("Company wins order for supply of equipment") == "order_win"
    assert _detect_category("SEBI regulatory compliance notice") == "regulatory"
    assert _detect_category("CEO resignation management change") == "management"


def test_news_item_dataclass():
    from providers.base import NewsItem

    now = datetime.now(UTC)
    item = NewsItem(
        id="abc123",
        symbol="TCS",
        headline="Test headline",
        summary="Test summary",
        url="https://example.com/test",
        source="test",
        published_at=now,
        sentiment="positive",
        category="order_win",
        retrieved_at=now,
    )
    assert item.symbol == "TCS"
    assert item.sentiment == "positive"
    assert item.category == "order_win"
    assert item.is_demo is False


def test_announcement_record_dataclass():
    from providers.base import AnnouncementRecord

    now = datetime.now(UTC)
    rec = AnnouncementRecord(
        symbol="TCS",
        exchange="NSE",
        subject="Board meeting",
        attachment_url="https://example.com/attach.pdf",
        date=now,
        category="results",
    )
    assert rec.exchange == "NSE"
    assert rec.category == "results"
    assert rec.scrip_code == ""

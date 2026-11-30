from datetime import date
from decimal import Decimal

from providers.demo import DemoProvider


def test_demo_is_flagged_and_deterministic(calendar):
    a = DemoProvider(calendar, date(2026, 11, 23))
    b = DemoProvider(calendar, date(2026, 11, 23))
    assert a.is_demo and all("(DEMO DATA)" in i.name for i in a.list_instruments())
    ra = a.fetch_candles("NSE", "TCS", "1d", date(2025, 1, 1), date(2026, 11, 23))
    rb = b.fetch_candles("NSE", "TCS", "1d", date(2025, 1, 1), date(2026, 11, 23))
    assert ra.checksum == rb.checksum and len(ra.candles) > 300


def test_demo_candles_valid_and_trading_days_only(calendar):
    p = DemoProvider(calendar, date(2026, 11, 23))
    from common.timeutil import IST
    for c in p.fetch_candles("NSE", "RELIANCE", "1d", date(2026, 1, 1), date(2026, 11, 23)).candles:
        d = c.ts.astimezone(IST).date()
        assert calendar.is_trading_day(d)
        assert c.low <= c.open <= c.high and c.low <= c.close <= c.high and c.volume > 0
        assert isinstance(c.close, Decimal)


def test_demo_universe_has_dual_listed_and_benchmark(calendar):
    ins = DemoProvider(calendar, date(2026, 11, 23)).list_instruments()
    assert {i.exchange for i in ins if i.symbol == "RELIANCE"} == {"NSE", "BSE"}
    assert any(i.symbol == "NIFTY 50" for i in ins)


def test_every_demo_candle_passes_ingestion_validation(calendar):
    """Regression: scripted demo series once produced open/close outside the high-low range."""
    from backend.services.ingestion import validate_candle

    p = DemoProvider(calendar, date(2026, 11, 23))
    for sym in ("TATAMOTORS", "ITC", "HDFCBANK", "TCS", "NIFTY 50"):
        bad = [c for c in p.fetch_candles("NSE", sym, "1d", date(2018, 1, 1), date(2026, 11, 23)).candles if validate_candle(c)]
        assert bad == [], f"{sym}: {len(bad)} invalid demo candles"

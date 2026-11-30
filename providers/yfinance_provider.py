"""yfinance adapter – additional free fallback for EOD prices + basic fundamentals.

Requires: pip install yfinance
If yfinance is not installed the module still imports cleanly; YFinanceProvider raises
ProviderError on construction so the factory can catch ImportError at import time.

Symbol mapping:
  NSE  -> {symbol}.NS
  BSE  -> {symbol}.BO
  other -> symbol as-is

Rate limit: 2 req/sec (Yahoo is lenient but we stay polite).
All timestamps UTC. Prices as Decimal.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from providers.base import (
    CandleRecord,
    FetchResult,
    FundamentalsProvider,
    InstrumentRecord,
    MarketDataProvider,
    ProviderError,
    RateLimiter,
    checksum_of,
)

log = logging.getLogger("sip.yfinance")

# Nifty 500 representative subset (top ~100 by market cap) used for list_instruments()
_NIFTY500_SYMBOLS = [
    "RELIANCE", "TCS", "HDFCBANK", "INFY", "ICICIBANK", "HINDUNILVR", "ITC", "SBIN",
    "BHARTIARTL", "KOTAKBANK", "LT", "AXISBANK", "ASIANPAINT", "MARUTI", "TITAN",
    "SUNPHARMA", "ULTRACEMCO", "BAJFINANCE", "NESTLEIND", "WIPRO", "HCLTECH", "ONGC",
    "NTPC", "POWERGRID", "COALINDIA", "TATAMOTORS", "TATASTEEL", "JSWSTEEL", "HINDALCO",
    "ADANIENT", "ADANIPORTS", "ADANIGREEN", "ADANITRANS", "BAJAJFINSV", "BAJAJ-AUTO",
    "HEROMOTOCO", "EICHERMOT", "M&M", "TATACONSUM", "BRITANNIA", "DABUR", "MARICO",
    "GODREJCP", "COLPAL", "PIDILITIND", "BERGEPAINT", "HAVELLS", "VOLTAS", "WHIRLPOOL",
    "DIVISLAB", "DRREDDY", "CIPLA", "APOLLOHOSP", "FORTIS", "LUPIN", "BIOCON",
    "AUROPHARMA", "TORNTPHARM", "GLENMARK", "ALKEM", "IPCALAB", "ABBOTINDIA",
    "HDFCLIFE", "SBILIFE", "ICICIPRULI", "ICICIGI", "HDFCAMC", "MUTHOOTFIN",
    "CHOLAFIN", "SHRIRAMFIN", "BAJAJHLDNG", "RECLTD", "PFC", "IRFC",
    "INDUSINDBK", "FEDERALBNK", "BANDHANBNK", "IDFCFIRSTB", "RBLBANK", "PNB",
    "CANBK", "BANKBARODA", "UNIONBANK", "INDIANB",
    "TECHM", "MPHASIS", "LTIM", "PERSISTENT", "COFORGE", "OFSS",
    "ZOMATO", "NYKAA", "PAYTM", "POLICYBZR", "DELHIVERY",
    "IRCTC", "CONCOR", "GMRINFRA", "INDIGO", "SPICEJET",
    "GRASIM", "AMBUJACEM", "ACC", "SHREECEM", "RAMCOCEM",
    "VEDL", "NMDC", "SAIL", "JINDALSTEL", "RATNAMANI",
    "SIEMENS", "ABB", "BHEL", "CUMMINSIND", "THERMAX",
    "DLF", "GODREJPROP", "OBEROIRLTY", "PRESTIGE", "PHOENIXLTD",
    "TRENT", "DMART", "ABFRL", "PAGEIND", "MANYAVAR",
    "NIFTY50", "NIFTYNXT50",
]


def _yf_symbol(exchange: str, symbol: str) -> str:
    """Map NSE/BSE symbol to Yahoo Finance ticker."""
    ex = exchange.upper()
    if ex == "NSE":
        return f"{symbol}.NS"
    if ex == "BSE":
        return f"{symbol}.BO"
    return symbol


def _to_decimal(val: Any) -> Decimal | None:
    if val is None:
        return None
    try:
        return Decimal(str(val))
    except (InvalidOperation, TypeError):
        return None


class YFinanceProvider(MarketDataProvider, FundamentalsProvider):
    """yfinance-backed EOD price + basic fundamentals provider.

    Gracefully raises ProviderError if yfinance is not installed.
    """

    name = "yfinance"
    is_demo = False

    def __init__(
        self,
        rate_per_second: float = 2.0,
        sleep: Any = time.sleep,
        **_kw: Any,
    ) -> None:
        try:
            import yfinance  # noqa: F401
        except ImportError as exc:
            raise ProviderError(
                "yfinance: package not installed. Run: pip install yfinance"
            ) from exc
        self.limiter = RateLimiter(rate_per_second, sleep=sleep)
        self._sleep = sleep
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ helpers
    def _ticker(self, exchange: str, symbol: str):  # type: ignore[return]
        import yfinance as yf
        self.limiter.acquire()
        return yf.Ticker(_yf_symbol(exchange, symbol))

    # ------------------------------------------------------------------ MarketDataProvider
    def list_instruments(self) -> list[InstrumentRecord]:
        """Return a static list of Nifty 500 representative symbols."""
        return [
            InstrumentRecord(exchange="NSE", symbol=sym, name=sym)
            for sym in _NIFTY500_SYMBOLS
            if not sym.startswith("NIFTY")  # skip index pseudo-symbols
        ]

    def fetch_candles(
        self,
        exchange: str,
        symbol: str,
        timeframe: str,
        start: date,
        end: date,
    ) -> FetchResult:
        if timeframe not in ("1d", "1wk", "1mo"):
            raise ProviderError(f"yfinance: unsupported timeframe '{timeframe}' (use 1d/1wk/1mo)")

        yf_interval = {"1d": "1d", "1wk": "1wk", "1mo": "1mo"}.get(timeframe, "1d")
        ticker_sym = _yf_symbol(exchange, symbol)
        log.debug("yfinance: fetching %s %s->%s", ticker_sym, start, end)

        try:
            import yfinance as yf
            self.limiter.acquire()
            df = yf.Ticker(ticker_sym).history(
                start=start.isoformat(),
                end=end.isoformat(),
                interval=yf_interval,
                auto_adjust=True,
                actions=False,
            )
        except Exception as exc:
            raise ProviderError(f"yfinance: network/parse error for {ticker_sym}: {exc}") from exc

        if df is None or df.empty:
            raise ProviderError(f"yfinance: no data returned for {ticker_sym} [{start}..{end}]")

        candles: list[CandleRecord] = []
        raw: list[dict[str, Any]] = []
        for ts_idx, row in df.iterrows():
            try:
                # pandas Timestamp -> UTC datetime
                if hasattr(ts_idx, "to_pydatetime"):
                    ts_dt = ts_idx.to_pydatetime()
                    if ts_dt.tzinfo is None:
                        ts_dt = ts_dt.replace(tzinfo=UTC)
                    else:
                        ts_dt = ts_dt.astimezone(UTC)
                else:
                    ts_dt = datetime(ts_idx.year, ts_idx.month, ts_idx.day, tzinfo=UTC)

                o = Decimal(str(round(float(row["Open"]), 4)))
                h = Decimal(str(round(float(row["High"]), 4)))
                lo = Decimal(str(round(float(row["Low"]), 4)))
                c = Decimal(str(round(float(row["Close"]), 4)))
                vol = int(row.get("Volume", 0) or 0)
                candles.append(CandleRecord(
                    ts=ts_dt, open=o, high=h, low=lo, close=c, volume=vol,
                    provider="yfinance",  # type: ignore[call-arg]
                ))
                raw.append({"ts": str(ts_dt), "close": str(c)})
            except (KeyError, ValueError, InvalidOperation, TypeError) as exc:
                log.debug("yfinance: bad row for %s: %s", ticker_sym, exc)

        if not candles:
            raise ProviderError(f"yfinance: all rows invalid for {ticker_sym}")

        log.info("yfinance: fetched %d candles for %s via %s", len(candles), symbol, ticker_sym)
        return FetchResult(candles, checksum_of(raw), len(raw))

    def fetch_corporate_actions(self, exchange: str, symbol: str):
        return []

    def health(self) -> dict[str, Any]:
        try:
            import yfinance as yf
            self.limiter.acquire()
            t = yf.Ticker("RELIANCE.NS")
            info = t.fast_info
            ok = info is not None
        except Exception as exc:
            return {"provider": self.name, "ok": False, "error": str(exc)[:200]}
        return {"provider": self.name, "ok": ok, "demo": False}

    # ------------------------------------------------------------------ FundamentalsProvider
    def fetch_fundamentals(self, symbol: str, exchange: str = "NSE") -> list[dict[str, Any]]:
        """Return basic ratios/fundamentals from yf.Ticker.info."""
        ticker_sym = _yf_symbol(exchange, symbol)
        try:
            import yfinance as yf
            self.limiter.acquire()
            info = yf.Ticker(ticker_sym).info or {}
        except Exception as exc:
            raise ProviderError(f"yfinance: fundamentals error for {ticker_sym}: {exc}") from exc

        if not info:
            raise ProviderError(f"yfinance: empty info for {ticker_sym}")

        # Map yfinance info keys -> internal schema
        _MAP = {
            "trailingPE": "pe_ratio",
            "forwardPE": "forward_pe",
            "priceToBook": "pb_ratio",
            "trailingEps": "eps",
            "forwardEps": "forward_eps",
            "dividendYield": "dividend_yield_pct",
            "payoutRatio": "dividend_payout_pct",
            "returnOnEquity": "roe_pct",
            "returnOnAssets": "roa_pct",
            "debtToEquity": "debt_to_equity",
            "currentRatio": "current_ratio",
            "quickRatio": "quick_ratio",
            "totalRevenue": "revenue",
            "grossProfits": "gross_profit",
            "ebitda": "ebitda",
            "netIncomeToCommon": "net_profit",
            "freeCashflow": "fcf",
            "operatingCashflow": "cfo",
            "totalDebt": "total_debt",
            "totalCash": "cash",
            "marketCap": "market_cap",
            "enterpriseValue": "enterprise_value",
            "enterpriseToEbitda": "ev_ebitda",
            "enterpriseToRevenue": "ev_revenue",
            "52WeekChange": "return_52w",
            "beta": "beta",
            "bookValue": "book_value_per_share",
            "revenueGrowth": "revenue_growth_pct",
            "earningsGrowth": "earnings_growth_pct",
            "grossMargins": "gross_margin_pct",
            "operatingMargins": "operating_margin_pct",
            "profitMargins": "net_margin_pct",
        }

        metrics: dict[str, Any] = {}
        for yf_key, internal_key in _MAP.items():
            val = info.get(yf_key)
            if val is not None:
                metrics[internal_key] = val

        if not metrics:
            raise ProviderError(f"yfinance: no fundamental metrics for {ticker_sym}")

        return [{
            "symbol": symbol.upper(),
            "period": "TTM",
            "statement_type": "ratios",
            "file_type": "yfinance_info",
            "metrics": metrics,
            "source": "yfinance",
            "sector": info.get("sector"),
            "industry": info.get("industry"),
            "name": info.get("longName") or info.get("shortName"),
        }]

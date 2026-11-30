"""CSV end-of-day provider: reads files you obtained legitimately (licensed vendor export, official
exchange bhavcopy converted to CSV, ...). One file per symbol: ``<dir>/<EXCHANGE>/<SYMBOL>.csv`` with
header ``date,open,high,low,close,volume[,adj_close,delivery_qty,delivery_pct,trades]``.
Instrument master: ``<dir>/instruments.csv`` (exchange,symbol,name,isin,sector,industry,series,indices)."""

from __future__ import annotations

import csv
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from common.timeutil import IST
from providers.base import (
    CandleRecord,
    FetchResult,
    InstrumentRecord,
    MarketDataProvider,
    ProviderError,
    checksum_of,
)


def _dec(v: str | None) -> Decimal | None:
    return Decimal(v) if v not in (None, "") else None


class CsvEodProvider(MarketDataProvider):
    name = "csv_eod"

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def list_instruments(self) -> list[InstrumentRecord]:
        path = self.root / "instruments.csv"
        if not path.exists():
            raise ProviderError(f"{path} not found")
        out = []
        with path.open(newline="", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                out.append(InstrumentRecord(
                    exchange=r["exchange"].upper(), symbol=r["symbol"], name=r.get("name") or r["symbol"],
                    series=r.get("series") or "EQ", isin=r.get("isin") or None, sector=r.get("sector") or None,
                    industry=r.get("industry") or None,
                    indices=tuple(x.strip() for x in (r.get("indices") or "").split("|") if x.strip())))
        return out

    def fetch_candles(self, exchange: str, symbol: str, timeframe: str, start: date, end: date) -> FetchResult:
        if timeframe != "1d":
            return FetchResult([], checksum_of([]), 0)
        path = self.root / exchange / f"{symbol}.csv"
        if not path.exists():
            raise ProviderError(f"no CSV for {exchange}:{symbol}")
        raw = path.read_bytes()
        out = []
        with path.open(newline="", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                d = date.fromisoformat(r["date"])
                if not (start <= d <= end):
                    continue
                ts = datetime(d.year, d.month, d.day, tzinfo=IST).astimezone(UTC)
                out.append(CandleRecord(
                    ts=ts, open=Decimal(r["open"]), high=Decimal(r["high"]), low=Decimal(r["low"]),
                    close=Decimal(r["close"]), volume=int(float(r["volume"])), adj_close=_dec(r.get("adj_close")),
                    delivery_qty=int(r["delivery_qty"]) if r.get("delivery_qty") else None,
                    delivery_pct=_dec(r.get("delivery_pct")), trades=int(r["trades"]) if r.get("trades") else None))
        return FetchResult(out, checksum_of(raw), len(out))

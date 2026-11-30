"""DEMO provider: deterministic SYNTHETIC data. Never live market data.

* Every record is flagged ``is_demo`` downstream, company names carry a "(DEMO DATA)" suffix and the
  dashboard shows a permanent banner whenever demo data is present.
* Series are pure functions of (symbol, date) so repeated/incremental fetches are idempotent.
* Three symbols are *scripted* to finish near a well-tested support zone so a fresh install can
  demonstrate the alert flow end-to-end. Scripted symbols are labelled in their names.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import numpy as np
import yaml

from common.market_calendar import MarketCalendar
from common.timeutil import IST
from providers.base import CandleRecord, FetchResult, InstrumentRecord, MarketDataProvider, checksum_of

SAMPLE = Path(__file__).resolve().parent.parent / "sample_data" / "demo_instruments.yaml"
EPOCH = date(2018, 1, 1)
OFFSET = 0.28
SCRIPTED = {"TATAMOTORS": "support", "ITC": "support", "HDFCBANK": "support"}  # scripted near-support finishes


def _q(x: float) -> Decimal:
    return Decimal(f"{x:.2f}")


def _seed(symbol: str) -> int:
    return int(hashlib.sha256(symbol.encode()).hexdigest()[:8], 16)


class DemoProvider(MarketDataProvider):
    name = "demo"
    is_demo = True

    def __init__(self, calendar: MarketCalendar, last_session: date, sample_path: Path = SAMPLE) -> None:
        self.calendar = calendar
        self.last_session = last_session
        self._instruments = self._load(sample_path)
        self._cache: dict[str, list[CandleRecord]] = {}

    @staticmethod
    def _load(path: Path) -> list[InstrumentRecord]:
        rows = yaml.safe_load(path.read_text(encoding="utf-8"))["instruments"]
        out = []
        for r in rows:
            out.append(
                InstrumentRecord(
                    exchange=r.get("exchange", "NSE"), symbol=r["symbol"],
                    name=f"{r['name']} (DEMO DATA)", isin=r.get("isin"), security_code=r.get("code"),
                    sector=r.get("sector"), industry=r.get("industry"),
                    face_value=Decimal(str(r.get("face_value", 1))),
                    market_cap_cr=Decimal(str(r["mcap"])) if r.get("mcap") else None,
                    indices=tuple(r.get("indices", [])),
                )
            )
        return out

    def list_instruments(self) -> list[InstrumentRecord]:
        return list(self._instruments)

    # ------------------------------------------------------------------ series generation
    def _series(self, symbol: str) -> list[CandleRecord]:
        if symbol in self._cache:
            return self._cache[symbol]
        days = self.calendar.trading_days(EPOCH, self.last_session)
        n = len(days)
        rng = np.random.default_rng(_seed(symbol))
        base = 50 + (_seed(symbol) % 4000) / 4.0
        if symbol == "NIFTY 50":
            base = 15000.0
        drift = 0.0003
        vol = 0.012 if symbol != "NIFTY 50" else 0.008
        rets = rng.normal(drift, vol, n)
        close = base * np.exp(np.cumsum(rets))
        if symbol in SCRIPTED:
            close = self._scripted_tail(close, rng)
        op = close * (1 + rng.normal(0, 0.003, n))
        hi = np.maximum(op, close) * (1 + np.abs(rng.normal(0, 0.005, n)))
        lo = np.minimum(op, close) * (1 - np.abs(rng.normal(0, 0.005, n)))
        volume = (rng.lognormal(12.5, 0.4, n)).astype(np.int64)
        if symbol in SCRIPTED:
            hi, lo, op, volume = self._scripted_ohlcv(close, op, hi, lo, volume, rng)
        # invariant: every candle internally consistent (low <= open,close <= high)
        hi = np.maximum.reduce([hi, op, close])
        lo = np.minimum.reduce([lo, op, close])
        out = []
        for i, d in enumerate(days):
            ts = datetime(d.year, d.month, d.day, tzinfo=IST).astimezone(UTC)
            out.append(CandleRecord(ts=ts, open=_q(op[i]), high=_q(hi[i]), low=_q(lo[i]), close=_q(close[i]),
                                    volume=int(volume[i]), adj_close=_q(close[i]),
                                    delivery_pct=Decimal(f"{35 + rng.random() * 30:.2f}")))
        self._cache[symbol] = out
        return out

    # The last ~360 bars oscillate between a floor and a ceiling with a trough every ~45 bars and
    # finish just before the next trough, producing a repeatedly-tested support zone.
    SCRIPT_BARS, SCRIPT_PERIOD = 540, 45  # >= support.lookback_days so the whole analysed window is scripted

    def _scripted_tail(self, close: np.ndarray, rng: np.random.Generator) -> np.ndarray:
        m, p = self.SCRIPT_BARS, self.SCRIPT_PERIOD
        anchor = close[-m - 1]
        floor, amp = anchor, anchor * 0.12
        t = np.arange(m)
        phase = 2 * np.pi * (t - (m - 1)) / p + 1.5 * np.pi + OFFSET  # ends shortly before a trough
        wave = floor + amp * (1 + np.sin(phase)) / 2  # sin(1.5*pi) = -1 -> trough at the floor
        wave = wave + rng.normal(0, floor * 0.0012, m)
        close = close.copy()
        close[-m:] = np.maximum(wave, floor * 1.0005)
        return close

    def _scripted_ohlcv(self, close, op, hi, lo, volume, rng):
        m = self.SCRIPT_BARS
        floor = float(close[-m:].min())
        for k in range(m):
            j = len(close) - m + k
            if close[j] <= floor * 1.012:  # near the floor: wick to floor, bullish close, volume spike
                lo[j] = min(lo[j], floor * 0.998)
                op[j] = min(op[j], close[j] * 0.995)
                hi[j] = max(hi[j], close[j] * 1.004)
                volume[j] = int(volume[j] * 1.8)
        return hi, lo, op, volume

    def fetch_candles(self, exchange: str, symbol: str, timeframe: str, start: date, end: date) -> FetchResult:
        if timeframe != "1d":
            return FetchResult([], checksum_of([]), 0)  # demo provides daily candles only
        series = self._series(symbol)
        sel = [c for c in series if start <= c.ts.astimezone(IST).date() <= end]
        return FetchResult(sel, checksum_of([(c.ts.isoformat(), str(c.close), c.volume) for c in sel]), len(sel))

    def health(self) -> dict:
        return {"provider": self.name, "demo": True, "note": "SYNTHETIC DATA - not live market data"}

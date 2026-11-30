"""Phase 4: backtesting engine.

Rules
-----
* NO LOOK-AHEAD: zones at day i are computed using only data available up to day i.
* Replay the alert state machine day by day.
* BacktestResult contains per-signal outcomes and aggregate statistics.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import pandas as pd

from analytics.alert_rules import Bar, SideState, evaluate_resistance, evaluate_support
from analytics.indicators import compute_indicator_frame
from analytics.support import compute_zones
from common.config import AppConfig
from common.market_calendar import MarketCalendar

log = logging.getLogger("sip.backtest")


@dataclass
class SignalRecord:
    signal_date: date
    trigger_type: str
    trigger_price: float
    zone_low: float | None
    zone_high: float | None
    invalidation_level: float | None
    return_5d: float | None = None
    return_20d: float | None = None
    mfe_20d: float | None = None
    mae_20d: float | None = None
    support_held: bool | None = None
    invalidated: bool | None = None


@dataclass
class BacktestResult:
    symbol: str
    start_date: date
    end_date: date
    total_signals: int = 0
    true_positives: int = 0   # support_held=True
    false_positives: int = 0  # invalidated=True
    win_rate_pct: float | None = None
    avg_return_5d: float | None = None
    avg_return_20d: float | None = None
    avg_mfe_20d: float | None = None
    avg_mae_20d: float | None = None
    sharpe_like: float | None = None
    signals: list[SignalRecord] = field(default_factory=list)
    error: str | None = None


def _compute_outcomes(
    df: pd.DataFrame,
    signal_idx: int,
    trigger_price: float,
    invalidation_level: float | None,
) -> dict[str, Any]:
    """Compute forward outcomes for a signal at signal_idx. No look-ahead."""
    result: dict[str, Any] = {
        "return_5d": None, "return_20d": None,
        "mfe_20d": None, "mae_20d": None,
        "support_held": None, "invalidated": None,
    }
    remaining = df.iloc[signal_idx + 1:]
    if remaining.empty or trigger_price <= 0:
        return result

    closes = remaining["close"].astype(float)

    if len(closes) >= 5:
        ret5 = (float(closes.iloc[4]) - trigger_price) / trigger_price * 100
        result["return_5d"] = round(ret5, 4)

    window = closes.iloc[:20] if len(closes) >= 20 else closes
    if len(window) >= 1:
        last_close = float(window.iloc[-1])
        result["return_20d"] = round((last_close - trigger_price) / trigger_price * 100, 4)
        result["mfe_20d"] = round((float(window.max()) - trigger_price) / trigger_price * 100, 4)
        result["mae_20d"] = round((float(window.min()) - trigger_price) / trigger_price * 100, 4)

    if invalidation_level is not None and len(window) >= 1:
        result["support_held"] = bool((window >= invalidation_level).all())
        result["invalidated"] = not result["support_held"]

    return result


def backtest_strategy(
    df: pd.DataFrame,
    cfg: AppConfig,
    calendar: MarketCalendar,
    symbol: str = "UNKNOWN",
    start_date: date | None = None,
    end_date: date | None = None,
    min_bars: int = 80,
) -> BacktestResult:
    """Replay the alert state machine day by day using only data available at each day.

    Parameters
    ----------
    df : DataFrame with columns [open, high, low, close, volume], DatetimeIndex (UTC).
    cfg : AppConfig with indicators + support + alerts config.
    calendar : MarketCalendar for trading day checks.
    symbol : instrument symbol (for labelling).
    start_date / end_date : optional date range filter for signal generation.
    min_bars : minimum bars needed before starting signal generation.
    """
    if df.empty or len(df) < min_bars:
        return BacktestResult(
            symbol=symbol,
            start_date=start_date or date.today(),
            end_date=end_date or date.today(),
            error=f"insufficient data: {len(df)} bars",
        )

    result = BacktestResult(
        symbol=symbol,
        start_date=start_date or df.index[0].date(),
        end_date=end_date or df.index[-1].date(),
    )

    support_state = SideState()
    resistance_state = SideState()

    for i in range(min_bars, len(df)):
        bar_date = df.index[i].date()
        if start_date and bar_date < start_date:
            continue
        if end_date and bar_date > end_date:
            break

        # Use only data up to and including bar i (NO LOOK-AHEAD)
        window = df.iloc[: i + 1]

        try:
            ind = compute_indicator_frame(window, cfg.indicators, bench=None)
            zones = compute_zones(window, ind, cfg.support, cfg.indicators)
        except Exception as exc:
            log.debug("backtest compute error at %s: %s", bar_date, exc)
            continue

        if ind.empty:
            continue

        last_ind = ind.iloc[-1]
        row = window.iloc[-1]
        prev_row = window.iloc[-2] if len(window) >= 2 else None

        bar = Bar(
            ts=df.index[i].to_pydatetime(),
            open=float(row["open"]),
            high=float(row["high"]),
            low=float(row["low"]),
            close=float(row["close"]),
            prev_close=float(prev_row["close"]) if prev_row is not None else None,
        )

        atr = float(last_ind.get("atr_14", 0) or 0) or None
        rsi = float(last_ind.get("rsi_14", 50) or 50)

        # Evaluate support triggers
        support_zones = [z for z in zones if z.kind == "SUPPORT"]
        support_state, s_triggers = evaluate_support(
            support_state, bar, support_zones, atr, rsi,
            cfg.alerts, cfg.support, data_ok=True, tradable=True,
        )
        for trig in s_triggers:
            inv = trig.invalidation
            outcomes = _compute_outcomes(df, i, float(trig.zone_low), inv)
            sig = SignalRecord(
                signal_date=bar_date,
                trigger_type=trig.trigger_type,
                trigger_price=float(trig.zone_low),
                zone_low=float(trig.zone_low),
                zone_high=float(trig.zone_high),
                invalidation_level=inv,
                **outcomes,
            )
            result.signals.append(sig)

        # Evaluate resistance triggers
        resistance_zones = [z for z in zones if z.kind == "RESISTANCE"]
        resistance_state, r_triggers = evaluate_resistance(
            resistance_state, bar, resistance_zones, atr, rsi,
            cfg.alerts, cfg.support, data_ok=True, tradable=True,
        )
        for trig in r_triggers:
            inv = trig.invalidation
            outcomes = _compute_outcomes(df, i, float(trig.zone_high), inv)
            sig = SignalRecord(
                signal_date=bar_date,
                trigger_type=trig.trigger_type,
                trigger_price=float(trig.zone_high),
                zone_low=float(trig.zone_low),
                zone_high=float(trig.zone_high),
                invalidation_level=inv,
                **outcomes,
            )
            result.signals.append(sig)

    # Aggregate statistics
    result.total_signals = len(result.signals)
    if result.total_signals == 0:
        return result

    tp = sum(1 for s in result.signals if s.support_held is True)
    fp = sum(1 for s in result.signals if s.invalidated is True)
    result.true_positives = tp
    result.false_positives = fp
    evaluated = tp + fp
    if evaluated > 0:
        result.win_rate_pct = round(tp / evaluated * 100, 1)

    ret5_vals = [s.return_5d for s in result.signals if s.return_5d is not None]
    ret20_vals = [s.return_20d for s in result.signals if s.return_20d is not None]
    mfe_vals = [s.mfe_20d for s in result.signals if s.mfe_20d is not None]
    mae_vals = [s.mae_20d for s in result.signals if s.mae_20d is not None]

    if ret5_vals:
        result.avg_return_5d = round(sum(ret5_vals) / len(ret5_vals), 4)
    if ret20_vals:
        result.avg_return_20d = round(sum(ret20_vals) / len(ret20_vals), 4)
    if mfe_vals:
        result.avg_mfe_20d = round(sum(mfe_vals) / len(mfe_vals), 4)
    if mae_vals:
        result.avg_mae_20d = round(sum(mae_vals) / len(mae_vals), 4)

    # Sharpe-like: avg_return_20d / std_dev_20d
    if len(ret20_vals) >= 2:
        import statistics
        std = statistics.stdev(ret20_vals)
        if std > 0 and result.avg_return_20d is not None:
            result.sharpe_like = round(result.avg_return_20d / std, 4)

    return result

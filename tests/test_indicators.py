"""Indicator tests against hand-computed / textbook reference values."""

import numpy as np
import pandas as pd
import pytest

from analytics.indicators import (
    anchored_vwap,
    atr,
    bollinger,
    compute_indicator_frame,
    ema,
    fibonacci_levels,
    macd,
    rsi,
    sma,
    swing_points,
)
from common.config import IndicatorConfig

# Classic Wilder RSI worked example (StockCharts "RSI" spreadsheet, 14-period)
WILDER_CLOSES = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61,
                 46.28, 46.28, 46.00, 46.03, 46.41, 46.22, 45.64]


def test_sma_known():
    s = pd.Series([1, 2, 3, 4, 5], dtype=float)
    out = sma(s, 3)
    assert np.isnan(out.iloc[1])
    assert out.tolist()[2:] == [2.0, 3.0, 4.0]


def test_ema_seeded_with_sma():
    s = pd.Series([1, 2, 3, 4, 5, 6], dtype=float)
    out = ema(s, 3)
    assert out.iloc[2] == pytest.approx(2.0)  # SMA seed
    assert out.iloc[3] == pytest.approx(0.5 * 4 + 0.5 * 2.0)  # alpha = 0.5
    assert out.iloc[4] == pytest.approx(0.5 * 5 + 0.5 * 3.0)


def test_rsi_wilder_reference():
    out = rsi(pd.Series(WILDER_CLOSES), 14)
    assert out.iloc[14] == pytest.approx(70.46, abs=0.05)  # published value at first RSI point
    assert out.iloc[15] == pytest.approx(66.25, abs=0.1)
    assert out.iloc[16] == pytest.approx(66.48, abs=0.1)
    assert out.iloc[:14].isna().all()


def test_rsi_bounds_and_flat_series():
    assert rsi(pd.Series([10.0] * 30), 14).dropna().eq(50.0).all()
    up = rsi(pd.Series(np.arange(1, 40, dtype=float)), 14).dropna()
    assert (up == 100.0).all()
    rng = np.random.default_rng(0)
    r = rsi(pd.Series(100 + np.cumsum(rng.normal(0, 1, 300))), 14).dropna()
    assert r.between(0, 100).all()


def test_atr_constant_range():
    n = 40
    df = pd.DataFrame({"open": 100.0, "high": 102.0, "low": 98.0, "close": 100.0, "volume": 1000.0},
                      index=pd.bdate_range("2024-01-01", periods=n))
    out = atr(df, 14)
    assert out.dropna().round(6).eq(4.0).all()
    assert out.iloc[:14].isna().all()


def test_macd_relationship():
    close = pd.Series(100 + np.cumsum(np.random.default_rng(3).normal(0, 1, 200)))
    m = macd(close)
    assert (m["macd_hist"].dropna() - (m["macd"] - m["macd_signal"]).dropna()).abs().max() < 1e-9
    assert m["macd"].first_valid_index() == 25  # slow EMA(26) first value at index 25


def test_bollinger_symmetry():
    close = pd.Series(np.sin(np.arange(60) / 4) * 5 + 100)
    bb = bollinger(close, 20, 2.0).dropna()
    assert ((bb["bb_upper"] - bb["bb_mid"]) - (bb["bb_mid"] - bb["bb_lower"])).abs().max() < 1e-9


def test_swing_points_confirmation_delay():
    hi = [1, 2, 3, 10, 3, 2, 1, 2, 3, 2, 1, 0.5, 1, 2]
    df = pd.DataFrame({"high": hi, "low": [h - 0.5 for h in hi]})
    sw = swing_points(df, 2, 2)
    peak = sw[(sw.kind == "HIGH") & (sw.price == 10)].iloc[0]
    assert peak.idx == 3 and peak.confirmed_idx == 5  # known only 2 bars later


def test_swing_flat_top_single_pivot():
    hi = [1, 2, 5, 5, 5, 2, 1, 1, 1]
    df = pd.DataFrame({"high": hi, "low": [0.5] * len(hi)})
    sw = swing_points(df, 2, 2)
    assert (sw.kind == "HIGH").sum() == 1


def test_anchored_vwap_hand_calc():
    df = pd.DataFrame({"high": [11, 12, 13], "low": [9, 10, 11], "close": [10, 11, 12], "volume": [100, 200, 100]})
    v = anchored_vwap(df, 1)
    assert np.isnan(v.iloc[0])
    assert v.iloc[1] == pytest.approx(11.0)
    assert v.iloc[2] == pytest.approx((11 * 200 + 12 * 100) / 300)


def test_fibonacci():
    up = fibonacci_levels(200, 100, True)
    assert up["fib_0.5"] == 150 and up["fib_0.618"] == pytest.approx(138.2)
    down = fibonacci_levels(200, 100, False)
    assert down["fib_0.5"] == 150 and down["fib_0.382"] == pytest.approx(138.2)


def _frame(n=400, seed=7):
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(0.0004, 0.014, n)))
    o = c * (1 + rng.normal(0, 0.003, n))
    return pd.DataFrame({"open": o, "high": np.maximum(o, c) * 1.004, "low": np.minimum(o, c) * 0.996, "close": c,
                         "volume": rng.integers(1e5, 5e5, n).astype(float)}, index=pd.bdate_range("2023-01-02", periods=n))


def test_indicator_frame_is_causal():
    """Appending future bars must not change any historical indicator value (no look-ahead)."""
    df = _frame()
    cfg = IndicatorConfig()
    full = compute_indicator_frame(df, cfg)
    part = compute_indicator_frame(df.iloc[:300], cfg)
    pd.testing.assert_frame_equal(full.iloc[:300], part, check_exact=False, rtol=1e-9, atol=1e-9)


def test_periods_configurable():
    out = compute_indicator_frame(_frame(), IndicatorConfig(sma_periods=[7], ema_periods=[5], rsi_period=9, atr_period=10))
    assert {"sma_7", "ema_5", "rsi_9", "atr_10"} <= set(out.columns)
    assert "sma_200" not in out.columns


def test_relative_volume_excludes_today():
    df = _frame(60)
    df.loc[df.index[-1], "volume"] = 10_000_000.0
    out = compute_indicator_frame(df, IndicatorConfig())
    base = df["volume"].iloc[-21:-1].mean()
    assert out["rel_volume"].iloc[-1] == pytest.approx(10_000_000.0 / base)


def test_gap_and_breakout_flags():
    df = _frame(60)
    df.loc[df.index[-1], ["open", "high", "low", "close"]] = [df.close.iat[-2] * 1.05] * 4
    out = compute_indicator_frame(df, IndicatorConfig())
    assert out["gap_flag"].iat[-1] == 1
    assert out["gap_pct"].iat[-1] == pytest.approx(5.0, abs=1e-6)

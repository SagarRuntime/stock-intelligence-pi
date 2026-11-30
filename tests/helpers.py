"""Synthetic-series builders shared by tests."""

from __future__ import annotations

import numpy as np
import pandas as pd


def bounce_series(n_cycles: int = 6, floor: float = 100.0, period: int = 30, seed: int = 5) -> pd.DataFrame:
    """Price oscillating between ``floor`` and floor*1.15; every trough wicks to the floor with a bullish close.
    Gives a clear, repeatedly tested support zone at ~floor."""
    rng = np.random.default_rng(seed)
    n = n_cycles * period + 80
    t = np.arange(n)
    close = floor * (1.075 - 0.075 * np.cos(2 * np.pi * t / period)) + rng.normal(0, floor * 0.0015, n)
    open_ = close * (1 + rng.normal(0, 0.002, n))
    high = np.maximum(open_, close) * 1.004
    low = np.minimum(open_, close) * 0.996
    trough = close < floor * 1.01
    low[trough] = np.minimum(low[trough], floor * 0.999)
    open_[trough] = close[trough] * 0.996  # bullish bodies at the trough
    vol = rng.integers(100_000, 200_000, n).astype(float)
    vol[trough] *= 2
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close, "volume": vol},
                        index=pd.bdate_range("2022-01-03", periods=n))

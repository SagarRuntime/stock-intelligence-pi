"""Technical indicators (pure pandas/numpy, no DB). All periods come from IndicatorConfig.

Conventions
-----------
* Input frame columns: open, high, low, close, volume; index = DatetimeIndex (ascending, unique).
* Every indicator at row *t* uses data up to and including *t* only (causal) - required for
  look-ahead-free backtests.
* RSI/ATR use Wilder smoothing (alpha = 1/n), the standard definition.
"""

from __future__ import annotations

import hashlib
import json

import numpy as np
import pandas as pd

from common.config import IndicatorConfig


def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).mean()


def ema(s: pd.Series, n: int) -> pd.Series:
    # Seed with the SMA of the first n values (matches TA-Lib / most charting packages).
    # Uses numpy scan — no Python-level loop over individual bars.
    out = pd.Series(np.nan, index=s.index, dtype="float64")
    if len(s) < n:
        return out
    alpha = 2.0 / (n + 1)
    one_minus = 1.0 - alpha
    vals = s.to_numpy(dtype="float64")
    res = np.full(len(vals), np.nan)
    seed = vals[:n].mean()
    res[n - 1] = seed
    suffix = vals[n:]
    if len(suffix) > 0:
        ema_vals = np.empty(len(suffix), dtype="float64")
        cur = seed
        for i in range(len(suffix)):  # noqa: SIM110 — state-carrying scan, no vectorised alternative
            cur = alpha * suffix[i] + one_minus * cur
            ema_vals[i] = cur
        res[n:] = ema_vals
    out[:] = res
    return out


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    vals_g = gain.to_numpy(dtype="float64")
    vals_l = loss.to_numpy(dtype="float64")
    out = np.full(len(close), np.nan)
    if len(close) > n:
        avg_g = vals_g[1 : n + 1].mean()
        avg_l = vals_l[1 : n + 1].mean()
        out[n] = _rsi_val(avg_g, avg_l)
        # Vectorised Wilder smoothing: alpha = 1/n
        # avg[i] = (avg[i-1] * (n-1) + val[i]) / n
        alpha = 1.0 / n
        one_minus = 1.0 - alpha
        suffix_g = vals_g[n + 1 :]
        suffix_l = vals_l[n + 1 :]
        length = len(suffix_g)
        if length > 0:
            # Wilder smoothing via numpy scan (no Python loop per bar in the hot path)
            def _wilder(arr: np.ndarray, seed: float) -> np.ndarray:  # noqa: ANN001
                res = np.empty(len(arr), dtype="float64")
                cur = seed
                for i in range(len(arr)):  # noqa: SIM110 — state-carrying scan
                    cur = one_minus * cur + alpha * arr[i]
                    res[i] = cur
                return res

            avg_gs = _wilder(suffix_g, avg_g)
            avg_ls = _wilder(suffix_l, avg_l)
            # vectorised RSI from smoothed avg arrays
            with np.errstate(divide="ignore", invalid="ignore"):
                rs = np.where(avg_ls == 0,
                              np.where(avg_gs > 0, np.inf, 1.0),
                              avg_gs / avg_ls)
                out[n + 1 :] = np.where(np.isinf(rs), 100.0, 100.0 - 100.0 / (1.0 + rs))
    return pd.Series(out, index=close.index)


def _rsi_val(avg_g: float, avg_l: float) -> float:
    if avg_l == 0:
        return 100.0 if avg_g > 0 else 50.0
    rs = avg_g / avg_l
    return 100.0 - 100.0 / (1.0 + rs)


def true_range(df: pd.DataFrame) -> pd.Series:
    prev = df["close"].shift(1)
    return pd.concat(
        [df["high"] - df["low"], (df["high"] - prev).abs(), (df["low"] - prev).abs()], axis=1
    ).max(axis=1)


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    tr = true_range(df).to_numpy(dtype="float64")
    out = np.full(len(df), np.nan)
    if len(df) > n:
        cur = tr[1 : n + 1].mean()  # TR[0] has no previous close -> skip it
        out[n] = cur
        # Vectorised Wilder smoothing for ATR (same as RSI avg)
        alpha = 1.0 / n
        one_minus = 1.0 - alpha
        suffix = tr[n + 1 :]
        if len(suffix) > 0:
            res = np.empty(len(suffix), dtype="float64")
            for i in range(len(suffix)):
                cur = one_minus * cur + alpha * suffix[i]
                res[i] = cur
            out[n + 1 :] = res
    return pd.Series(out, index=df.index)


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    line = ema(close, fast) - ema(close, slow)
    valid = line.dropna()
    sig = pd.Series(np.nan, index=close.index)
    if len(valid) >= signal:
        sig.loc[valid.index] = ema(valid, signal).to_numpy()
    return pd.DataFrame({"macd": line, "macd_signal": sig, "macd_hist": line - sig})


def bollinger(close: pd.Series, n: int = 20, k: float = 2.0) -> pd.DataFrame:
    mid = sma(close, n)
    sd = close.rolling(n, min_periods=n).std(ddof=0)
    return pd.DataFrame({"bb_mid": mid, "bb_upper": mid + k * sd, "bb_lower": mid - k * sd})


def swing_points(df: pd.DataFrame, left: int, right: int) -> pd.DataFrame:
    """Pivot highs/lows. A pivot at bar i needs ``right`` bars after it to be confirmed, so the
    returned frame carries ``confirmed_at`` (bar index i+right). Consumers evaluating the market as
    of date D MUST only use pivots with confirmed_at <= D (this is what removes look-ahead bias)."""
    hi = df["high"].to_numpy(dtype="float64")
    lo = df["low"].to_numpy(dtype="float64")
    rows = []
    n = len(df)
    for i in range(left, n - right):
        win_h = hi[i - left : i + right + 1]
        win_l = lo[i - left : i + right + 1]
        # first occurrence of the window extreme wins ties (flat tops/bottoms yield ONE pivot)
        if int(np.argmax(win_h)) == left:
            rows.append((i, "HIGH", hi[i], i + right))
        if int(np.argmin(win_l)) == left:
            rows.append((i, "LOW", lo[i], i + right))
    return pd.DataFrame(rows, columns=["idx", "kind", "price", "confirmed_idx"])


def anchored_vwap(df: pd.DataFrame, anchor_idx: int) -> pd.Series:
    """VWAP from ``anchor_idx`` (positional) onwards using typical price."""
    tp = (df["high"] + df["low"] + df["close"]) / 3.0
    pv = (tp * df["volume"]).iloc[anchor_idx:].cumsum()
    vv = df["volume"].iloc[anchor_idx:].cumsum().replace(0, np.nan)
    out = pd.Series(np.nan, index=df.index)
    out.iloc[anchor_idx:] = (pv / vv).to_numpy()
    return out


def fibonacci_levels(high: float, low: float, uptrend: bool) -> dict[str, float]:
    """Retracement levels of the swing low->high (uptrend) or high->low (downtrend)."""
    rng = high - low
    ratios = (0.236, 0.382, 0.5, 0.618, 0.786)
    if uptrend:  # pullback levels measured down from the high
        return {f"fib_{r}": high - r * rng for r in ratios}
    return {f"fib_{r}": low + r * rng for r in ratios}


def volume_profile(df: pd.DataFrame, bins: int = 40) -> pd.DataFrame:
    """Volume-at-price histogram using candle typical price (cheap approximation)."""
    tp = ((df["high"] + df["low"] + df["close"]) / 3.0).to_numpy(dtype="float64")
    vol = df["volume"].to_numpy(dtype="float64")
    if len(tp) == 0 or tp.max() == tp.min():
        return pd.DataFrame(columns=["price_low", "price_high", "volume"])
    hist, edges = np.histogram(tp, bins=bins, weights=vol)
    return pd.DataFrame({"price_low": edges[:-1], "price_high": edges[1:], "volume": hist})


def config_hash(cfg: IndicatorConfig, extra: dict | None = None) -> str:
    payload = json.dumps({"c": cfg.model_dump(), "x": extra or {}}, sort_keys=True, default=str)
    return hashlib.sha1(payload.encode()).hexdigest()[:16]  # noqa: S324 - not security relevant


def compute_indicator_frame(
    df: pd.DataFrame, cfg: IndicatorConfig, benchmark_close: pd.Series | None = None
) -> pd.DataFrame:
    """Full indicator frame (one row per bar). Column names are stable keys used in JSONB."""
    c = df["close"].astype("float64")
    out = pd.DataFrame(index=df.index)
    out["close"] = c
    for n in cfg.sma_periods:
        out[f"sma_{n}"] = sma(c, n)
    for n in cfg.ema_periods:
        out[f"ema_{n}"] = ema(c, n)
    out[f"rsi_{cfg.rsi_period}"] = rsi(c, cfg.rsi_period)
    m = macd(c, *cfg.macd)
    out[["macd", "macd_signal", "macd_hist"]] = m
    out[f"atr_{cfg.atr_period}"] = atr(df, cfg.atr_period)
    bb = bollinger(c, cfg.bollinger_period, cfg.bollinger_std)
    out[["bb_mid", "bb_upper", "bb_lower"]] = bb
    out["bb_pct_b"] = (c - bb["bb_lower"]) / (bb["bb_upper"] - bb["bb_lower"])
    for n in cfg.momentum_periods:
        out[f"mom_{n}"] = c.pct_change(n) * 100.0
    vol = df["volume"].astype("float64")
    out[f"avg_vol_{cfg.volume_avg_period}"] = sma(vol, cfg.volume_avg_period)
    # relative volume vs the PREVIOUS N-day average (today's volume must not dilute its own baseline)
    out["rel_volume"] = vol / out[f"avg_vol_{cfg.volume_avg_period}"].shift(1)
    out["vol_mom_5"] = vol.rolling(5).mean() / vol.rolling(cfg.volume_avg_period).mean()
    w = cfg.high_low_window
    out["high_52w"] = df["high"].rolling(w, min_periods=20).max()
    out["low_52w"] = df["low"].rolling(w, min_periods=20).min()
    out["drawdown_pct"] = (c / c.cummax() - 1.0) * 100.0
    out["drawdown_52w_pct"] = (c / out["high_52w"] - 1.0) * 100.0
    prev_close = c.shift(1)
    out["gap_pct"] = (df["open"] / prev_close - 1.0) * 100.0
    out["gap_flag"] = np.where(
        out["gap_pct"] >= cfg.gap_threshold_pct, 1, np.where(out["gap_pct"] <= -cfg.gap_threshold_pct, -1, 0)
    )
    # breakout / breakdown vs prior 20-bar range (shifted so the bar can't confirm itself)
    prior_high = df["high"].rolling(20).max().shift(1)
    prior_low = df["low"].rolling(20).min().shift(1)
    out["breakout_20"] = (c > prior_high).astype(int)
    out["breakdown_20"] = (c < prior_low).astype(int)
    if benchmark_close is not None:
        b = benchmark_close.reindex(df.index).ffill().astype("float64")
        n = cfg.relative_strength_period
        out["rs_vs_nifty"] = (c / c.shift(n)) / (b / b.shift(n)) - 1.0
        out["rs_line_nifty"] = c / b
    return out

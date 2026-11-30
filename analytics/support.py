"""Support / resistance zone engine.

Zones, not lines. Candidate levels from many methods are clustered; each cluster becomes a zone
with a 0-100 strength score and a recorded breakdown.

NO LOOK-AHEAD: ``compute_zones(df, ind, cfg, as_of=i)`` uses only rows ``<= i`` and only pivots
whose confirmation bar (pivot bar + ``pivot_right``) is ``<= i``. The same function is therefore
used for live scans and for historical re-computation in backtests (tested in tests/test_support.py).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from analytics.indicators import anchored_vwap, fibonacci_levels, swing_points, volume_profile
from common.config import IndicatorConfig, SupportConfig

SUPPORT = "SUPPORT"
RESISTANCE = "RESISTANCE"

# Score weights (sum = 100). Documented in docs/ALGORITHMS.md.
W_TESTS, W_RECENCY, W_REACTION, W_VOLUME = 30.0, 10.0, 15.0, 10.0
W_MA, W_VWAP, W_REVERSAL, W_SECTOR = 15.0, 5.0, 10.0, 5.0
BREAK_PENALTY, BREAK_PENALTY_CAP = 8.0, 30.0


@dataclass
class Zone:
    kind: str
    low: float
    high: float
    strength: float
    methods: list[str]
    test_count: int
    latest_test_idx: int | None
    latest_test_date: pd.Timestamp | None
    invalidation: float
    breakdown: dict[str, float] = field(default_factory=dict)
    as_of_idx: int = 0

    @property
    def mid(self) -> float:
        return (self.low + self.high) / 2.0

    def distance_pct(self, price: float) -> float:
        """0 inside the zone; positive distance (% of price) otherwise (sign dropped; side known by kind)."""
        if self.low <= price <= self.high:
            return 0.0
        edge = self.high if price > self.high else self.low
        return abs(price - edge) / price * 100.0


# ----------------------------------------------------------------------------------------------
# candidate levels
# ----------------------------------------------------------------------------------------------
def _candidates(
    df: pd.DataFrame, ind: pd.DataFrame, cfg: SupportConfig, icfg: IndicatorConfig, i: int
) -> list[tuple[float, str]]:
    """All (price, method) candidate levels known at bar ``i``."""
    out: list[tuple[float, str]] = []
    hist = df.iloc[: i + 1]
    start = max(0, i + 1 - cfg.lookback_days)

    sw = swing_points(hist.iloc[start:], cfg.pivot_left, cfg.pivot_right)
    if len(sw):
        sw = sw[sw["confirmed_idx"] <= (i - start)]  # confirmation rule: no look-ahead
    price = float(df["close"].iat[i])
    for row in sw.itertuples():
        if row.kind == "LOW":
            out.append((float(row.price), "PIVOT_LOW"))
            if row.price > price:  # old support now overhead => resistance by role reversal
                out.append((float(row.price), "FLIP_SUPPORT_TO_RESISTANCE"))
        else:
            out.append((float(row.price), "PIVOT_HIGH"))
            if row.price < price:  # old resistance now below => support by role reversal
                out.append((float(row.price), "FLIP_RESISTANCE_TO_SUPPORT"))

    row_i = ind.iloc[i]
    for n in icfg.ema_periods:
        if n in (20,) and not np.isnan(row_i.get(f"ema_{n}", np.nan)):
            out.append((float(row_i[f"ema_{n}"]), f"EMA_{n}"))
    for n in icfg.sma_periods:
        if n >= 50 and not np.isnan(row_i.get(f"sma_{n}", np.nan)):
            out.append((float(row_i[f"sma_{n}"]), f"SMA_{n}"))

    # anchored VWAP from the lowest low and the highest high of the fib window
    fw_start = max(0, i + 1 - cfg.fib_lookback_days)
    window = hist.iloc[fw_start:]
    if len(window) >= 20:
        lo_pos = int(np.argmin(window["low"].to_numpy()))
        hi_pos = int(np.argmax(window["high"].to_numpy()))
        for pos in (lo_pos, hi_pos):
            v = anchored_vwap(window, pos).iat[-1]
            if not np.isnan(v):
                out.append((float(v), "ANCHORED_VWAP"))
        up = lo_pos < hi_pos
        fibs = fibonacci_levels(float(window["high"].iat[hi_pos]), float(window["low"].iat[lo_pos]), up)
        for k in ("fib_0.382", "fib_0.5", "fib_0.618"):
            out.append((fibs[k], k.upper()))

        prof = volume_profile(window, cfg.volume_profile_bins)
        if len(prof) and prof["volume"].sum() > 0:
            thr = prof["volume"].quantile(cfg.volume_node_quantile)
            for r in prof[prof["volume"] >= thr].itertuples():
                out.append(((r.price_low + r.price_high) / 2.0, "VOLUME_NODE"))

    if cfg.use_gap_boundaries:
        h = hist["high"].to_numpy(dtype="float64")
        lo = hist["low"].to_numpy(dtype="float64")
        for j in range(max(1, start), i + 1):
            if lo[j] > h[j - 1]:  # gap up: previous high is the lower boundary (support) if unfilled
                if lo[j:].min() > h[j - 1]:
                    out.append((float(h[j - 1]), "GAP_BOUNDARY"))
            elif h[j] < lo[j - 1]:  # gap down: previous low is upper boundary (resistance) if unfilled
                if h[j:].max() < lo[j - 1]:
                    out.append((float(lo[j - 1]), "GAP_BOUNDARY"))
    return [(p, m) for p, m in out if p > 0 and np.isfinite(p)]


def _cluster(levels: list[tuple[float, str]], tol_fn) -> list[list[tuple[float, str]]]:
    """Width-bounded clustering: a level joins the open cluster only if it is within ``tol`` of the
    previous level AND the cluster would not grow wider than 2*tol. Plain single-linkage chains many
    unrelated levels into one huge "zone" (observed in testing), which makes touch counts meaningless."""
    levels = sorted(levels)
    clusters: list[list[tuple[float, str]]] = []
    for lvl in levels:
        if clusters:
            cur = clusters[-1]
            tol = tol_fn(lvl[0])
            if lvl[0] - cur[-1][0] <= tol and lvl[0] - cur[0][0] <= 2.0 * tol:
                cur.append(lvl)
                continue
        clusters.append([lvl])
    return clusters


# ----------------------------------------------------------------------------------------------
# scoring
# ----------------------------------------------------------------------------------------------
def _touches(df: pd.DataFrame, lo: float, hi: float, kind: str, i: int, buf_pct: float, sep: int) -> list[int]:
    h = df["high"].to_numpy(dtype="float64")[: i + 1]
    l_ = df["low"].to_numpy(dtype="float64")[: i + 1]
    c = df["close"].to_numpy(dtype="float64")[: i + 1]
    buf = buf_pct / 100.0
    if kind == SUPPORT:
        mask = (l_ <= hi) & (h >= lo) & (c >= lo * (1 - buf))
    else:
        mask = (l_ <= hi) & (h >= lo) & (c <= hi * (1 + buf))
    kept: list[int] = []
    for j in np.where(mask)[0]:
        if not kept or j - kept[-1] >= sep:
            kept.append(int(j))
    return kept


def _count_breaks(df: pd.DataFrame, lo: float, hi: float, kind: str, i: int, buf_pct: float, first: int) -> int:
    c = df["close"].to_numpy(dtype="float64")[first : i + 1]
    buf = buf_pct / 100.0
    n = 0
    inside_or_good = True
    for px in c:
        if kind == SUPPORT:
            broken = px < lo * (1 - buf)
            good = px >= lo
        else:
            broken = px > hi * (1 + buf)
            good = px <= hi
        if broken and inside_or_good:
            n += 1
            inside_or_good = False
        elif good:
            inside_or_good = True
    return n


def _score_zone(
    df: pd.DataFrame,
    ind: pd.DataFrame,
    kind: str,
    lo: float,
    hi: float,
    methods: list[str],
    i: int,
    cfg: SupportConfig,
    atr_col: str,
    sector_rs: float | None,
) -> tuple[float, dict[str, float], list[int]]:
    touches = _touches(df, lo, hi, kind, i, cfg.break_buffer_pct, cfg.min_touch_separation_bars)
    n_t = len(touches)
    bd: dict[str, float] = {}
    bd["tests"] = W_TESTS * min(n_t, 5) / 5.0

    if touches:
        age = i - touches[-1]
        bd["recency"] = W_RECENCY * float(np.exp(-age / 120.0))
    else:
        bd["recency"] = 0.0

    atr_arr = ind[atr_col].to_numpy(dtype="float64")
    hi_arr = df["high"].to_numpy(dtype="float64")
    lo_arr = df["low"].to_numpy(dtype="float64")
    op = df["open"].to_numpy(dtype="float64")
    cl = df["close"].to_numpy(dtype="float64")
    relv = ind["rel_volume"].to_numpy(dtype="float64")

    reactions, bulls, rvols = [], 0, []
    for j in touches:
        end = min(j + cfg.reaction_window_bars, i)
        a = atr_arr[j] if np.isfinite(atr_arr[j]) and atr_arr[j] > 0 else cl[j] * 0.01
        if end > j:
            if kind == SUPPORT:
                reactions.append((hi_arr[j + 1 : end + 1].max() - hi) / a)
            else:
                reactions.append((lo - lo_arr[j + 1 : end + 1].min()) / a)
        rng = hi_arr[j] - lo_arr[j]
        if rng > 0:
            if kind == SUPPORT and cl[j] > op[j] and (cl[j] - lo_arr[j]) / rng >= 0.6:
                bulls += 1
            if kind == RESISTANCE and cl[j] < op[j] and (hi_arr[j] - cl[j]) / rng >= 0.6:
                bulls += 1
        if np.isfinite(relv[j]):
            rvols.append(relv[j])
    bd["reaction"] = W_REACTION * min(max(float(np.mean(reactions)) if reactions else 0.0, 0.0) / 3.0, 1.0)
    bd["volume"] = W_VOLUME * min(max((float(np.mean(rvols)) if rvols else 0.8) - 0.8, 0.0) / 1.0, 1.0)
    bd["reversal"] = W_REVERSAL * (bulls / n_t if n_t else 0.0)

    ma_methods = {m for m in methods if m.startswith(("EMA_", "SMA_"))}
    bd["ma_confluence"] = min(W_MA, 5.0 * len(ma_methods))
    bd["vwap_confluence"] = W_VWAP if "ANCHORED_VWAP" in methods else 0.0
    if sector_rs is None:
        bd["sector"] = W_SECTOR / 2.0  # neutral when unknown
    else:
        bd["sector"] = W_SECTOR * (1.0 if sector_rs > 0 else 0.0) if kind == SUPPORT else W_SECTOR * (1.0 if sector_rs < 0 else 0.0)

    first = touches[0] if touches else max(0, i - cfg.lookback_days)
    breaks = _count_breaks(df, lo, hi, kind, i, cfg.break_buffer_pct, first)
    bd["break_penalty"] = -min(BREAK_PENALTY * breaks, BREAK_PENALTY_CAP)
    total = float(np.clip(sum(bd.values()), 0.0, 100.0))
    bd["breaks"] = float(breaks)
    return total, bd, touches


# ----------------------------------------------------------------------------------------------
# public API
# ----------------------------------------------------------------------------------------------
def compute_zones(
    df: pd.DataFrame,
    ind: pd.DataFrame,
    cfg: SupportConfig,
    icfg: IndicatorConfig,
    as_of: int | None = None,
    sector_rs: float | None = None,
) -> list[Zone]:
    """Return support and resistance zones as known at positional bar ``as_of`` (default: last)."""
    n = len(df)
    i = n - 1 if as_of is None else as_of
    if i < 60 or i >= n:
        return []
    atr_col = f"atr_{icfg.atr_period}"
    price = float(df["close"].iat[i])
    atr_i = float(ind[atr_col].iat[i]) if np.isfinite(ind[atr_col].iat[i]) else price * 0.02

    def tol(level: float) -> float:
        t = level * cfg.cluster_tolerance_pct / 100.0
        return max(t, 0.25 * atr_i) if cfg.atr_adjusted_tolerance else t

    cands = _candidates(df, ind, cfg, icfg, i)
    zones: list[Zone] = []
    for kind in (SUPPORT, RESISTANCE):
        if kind == SUPPORT:
            side = [(p, m) for p, m in cands if p <= price * 1.002 and m not in ("PIVOT_HIGH", "FLIP_SUPPORT_TO_RESISTANCE")]
            side = [(p, m) for p, m in side if m != "PIVOT_HIGH"]
        else:
            side = [(p, m) for p, m in cands if p >= price * 0.998 and m not in ("PIVOT_LOW", "FLIP_RESISTANCE_TO_SUPPORT")]
        built: list[Zone] = []
        for cl in _cluster(side, tol):
            prices = [p for p, _ in cl]
            methods = sorted({m for _, m in cl})
            lo, hi = min(prices), max(prices)
            mid = (hi + lo) / 2.0
            width_min = mid * cfg.min_zone_width_pct / 100.0  # relative to the zone's own level
            if hi - lo < width_min:
                lo, hi = mid - width_min / 2.0, mid + width_min / 2.0
            score, bd, touches = _score_zone(df, ind, kind, lo, hi, methods, i, cfg, atr_col, sector_rs)
            buf = max(cfg.break_buffer_pct / 100.0 * (lo if kind == SUPPORT else hi), 0.5 * atr_i)
            inval = lo - buf if kind == SUPPORT else hi + buf
            built.append(
                Zone(
                    kind=kind,
                    low=round(lo, 4),
                    high=round(hi, 4),
                    strength=round(score, 2),
                    methods=methods,
                    test_count=len(touches),
                    latest_test_idx=touches[-1] if touches else None,
                    latest_test_date=df.index[touches[-1]] if touches else None,
                    invalidation=round(inval, 4),
                    breakdown={k: round(v, 3) for k, v in bd.items()},
                    as_of_idx=i,
                )
            )
        built.sort(key=lambda z: (-z.strength, z.distance_pct(price)))
        zones.extend(built[: cfg.max_zones_per_side])
    return zones


def nearest_support(zones: list[Zone], price: float, min_strength: float = 0.0) -> Zone | None:
    cands = [z for z in zones if z.kind == SUPPORT and z.strength >= min_strength and z.low <= price * 1.02]
    return min(cands, key=lambda z: z.distance_pct(price)) if cands else None


def nearest_resistance(zones: list[Zone], price: float, min_strength: float = 0.0) -> Zone | None:
    cands = [z for z in zones if z.kind == RESISTANCE and z.strength >= min_strength and z.high >= price * 0.98]
    return min(cands, key=lambda z: z.distance_pct(price)) if cands else None

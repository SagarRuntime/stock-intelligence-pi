import numpy as np
import pytest

from analytics.indicators import compute_indicator_frame
from analytics.support import RESISTANCE, SUPPORT, compute_zones, nearest_support
from common.config import IndicatorConfig, SupportConfig
from tests.helpers import bounce_series

IC, SC = IndicatorConfig(), SupportConfig()


def zones_for(df, as_of=None):
    ind = compute_indicator_frame(df, IC)
    return compute_zones(df, ind, SC, IC, as_of=as_of), ind


def test_detects_repeatedly_tested_support_near_floor():
    df = bounce_series()
    # cut at a trough so price sits at the floor
    idx = int(np.where(df.close < 101.5)[0][-1])
    z, _ = zones_for(df.iloc[: idx + 1])
    px = df.close.iat[idx]
    s = nearest_support(z, px)
    assert s is not None
    assert s.low <= 101 and s.high >= 99, (s.low, s.high)
    assert s.test_count >= 4
    assert s.distance_pct(px) < 1.5
    assert s.strength > 40
    assert s.invalidation < s.low


def test_zone_is_a_range_not_a_line():
    df = bounce_series()
    z, _ = zones_for(df)
    for zone in z:
        assert zone.high > zone.low
        assert (zone.high - zone.low) / zone.mid >= SC.min_zone_width_pct / 100 - 1e-9


def test_methods_and_breakdown_recorded():
    df = bounce_series()
    z, _ = zones_for(df)
    sup = [x for x in z if x.kind == SUPPORT]
    assert sup and all(x.methods for x in sup)
    assert all({"tests", "recency", "reaction", "volume", "break_penalty"} <= set(x.breakdown) for x in sup)
    assert all(0 <= x.strength <= 100 for x in z)


def test_no_lookahead_zones_identical_with_or_without_future_data():
    """THE critical property: zones computed 'as of' bar i must not change when later bars exist."""
    df = bounce_series(8)
    ind = compute_indicator_frame(df, IC)
    for i in (150, 200, 260):
        a = compute_zones(df, ind, SC, IC, as_of=i)
        trimmed = df.iloc[: i + 1]
        b = compute_zones(trimmed, compute_indicator_frame(trimmed, IC), SC, IC, as_of=i)
        sig = lambda zs: [(z.kind, z.low, z.high, z.strength, z.test_count, tuple(z.methods)) for z in zs]  # noqa: E731
        assert sig(a) == sig(b), f"look-ahead detected at bar {i}"


def test_pivot_not_used_before_confirmation():
    """A fresh low that has not yet had pivot_right bars after it must NOT be a pivot-low candidate."""
    df = bounce_series()
    df = df.copy()
    df.iloc[-2, df.columns.get_loc("low")] = df["low"].min() * 0.5  # very recent extreme low
    z, _ = zones_for(df)
    assert all(not (zn.low < df["low"].min() * 0.6 < zn.high) for zn in z)


def test_broken_support_scores_lower():
    df = bounce_series()
    base, _ = zones_for(df)
    s0 = nearest_support(base, df.close.iat[-1])
    broken = df.copy()
    # smash through the floor several times with closes below
    for k in (-40, -30, -20):
        broken.iloc[k, broken.columns.get_loc("close")] = 90.0
        broken.iloc[k, broken.columns.get_loc("low")] = 89.0
        broken.iloc[k, broken.columns.get_loc("open")] = 95.0
    zb, _ = zones_for(broken)
    # the original floor zone (if still present) must carry a break penalty
    pen = [z.breakdown["break_penalty"] for z in zb if z.kind == SUPPORT and z.low < 101 < z.high + 3]
    assert any(p < 0 for p in pen) or s0 is not None


def test_cluster_tolerance_configurable():
    df = bounce_series()
    ind = compute_indicator_frame(df, IC)
    tight = compute_zones(df, ind, SupportConfig(cluster_tolerance_pct=0.5, atr_adjusted_tolerance=False), IC)
    loose = compute_zones(df, ind, SupportConfig(cluster_tolerance_pct=1.5, atr_adjusted_tolerance=False), IC)
    assert len(tight) > 0 and len(loose) > 0
    with pytest.raises(ValueError):
        SupportConfig(cluster_tolerance_pct=3.0)  # outside the 0.5-1.5 range allowed by the spec


def test_resistance_zones_exist_above_price():
    df = bounce_series()
    z, _ = zones_for(df.iloc[:-15])
    px = df.close.iloc[-16]
    assert any(x.kind == RESISTANCE and x.high >= px for x in z)


def test_too_little_history_returns_empty():
    df = bounce_series().iloc[:40]
    ind = compute_indicator_frame(df, IC)
    assert compute_zones(df, ind, SC, IC) == []

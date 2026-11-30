from datetime import UTC, datetime, timedelta

from analytics.alert_rules import (
    Bar,
    SideState,
    approach_threshold_pct,
    evaluate_resistance,
    evaluate_support,
)
from analytics.support import RESISTANCE, SUPPORT, Zone
from common.config import AlertConfig, SupportConfig

CFG, SCFG = AlertConfig(), SupportConfig()
T0 = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)


def zone(low=100.0, high=102.0, strength=80.0, kind=SUPPORT, tests=4):
    return Zone(kind, low, high, strength, ["PIVOT_LOW", "SMA_200"], tests, 10, None,
                invalidation=low * 0.99 - 0.5, breakdown={"volume": 5.0})


def bar(close, open_=None, prev=None, ts=T0):
    return Bar(open_ if open_ is not None else close - 0.5, close + 0.5, close - 1, close, prev, ts)


def run(st, b, zones, atr=2.0, ok=True, tradable=True, fn=evaluate_support):
    return fn(st, b, zones, atr, 35.0, CFG, SCFG, ok, tradable)


def test_threshold_is_max_of_pct_and_half_atr():
    assert approach_threshold_pct(100, None, CFG) == 1.0
    assert approach_threshold_pct(100, 1.0, CFG) == 1.0  # 0.5% < 1%
    assert approach_threshold_pct(100, 6.0, CFG) == 3.0  # 0.5*ATR = 3%


def test_approaching_then_no_repeat():
    st, tr = run(SideState(), bar(103.0), [zone()])
    assert [t.trigger_type for t in tr] == ["APPROACHING_SUPPORT"] and st.state == "APPROACHING"
    st2, tr2 = run(st, bar(103.1, ts=T0 + timedelta(minutes=5)), [zone()])
    assert tr2 == []  # state unchanged -> no flood


def test_entering_zone_and_cooldown_blocks_duplicates():
    st, tr = run(SideState(), bar(101.0), [zone()])
    assert tr[0].trigger_type == "ENTERING_SUPPORT" and st.state == "IN_ZONE"
    # force re-entry quickly: reset state but keep cooldown history
    again = SideState("NEUTRAL", last_by_type=st.last_by_type)
    _, tr2 = run(again, bar(101.0, ts=T0 + timedelta(hours=1)), [zone()])
    assert tr2 == []
    _, tr3 = run(again, bar(101.0, ts=T0 + timedelta(hours=13)), [zone()])
    assert [t.trigger_type for t in tr3] == ["ENTERING_SUPPORT"]


def test_reversal_confirmation_after_bullish_close_above_zone():
    st, _ = run(SideState(), bar(101.0), [zone()])
    st, tr = run(st, bar(103.0, open_=101.2, prev=101.0, ts=T0 + timedelta(days=1)), [zone()])
    assert [t.trigger_type for t in tr] == ["REVERSAL_CONFIRMATION"] and st.state == "CONFIRMED"


def test_support_broken_then_reclaimed():
    st, _ = run(SideState(), bar(101.0), [zone()])
    inval = zone().invalidation
    st, tr = run(st, bar(inval - 1, ts=T0 + timedelta(days=1)), [zone()])
    assert [t.trigger_type for t in tr] == ["SUPPORT_BROKEN"] and st.state == "BROKEN"
    st, tr = run(st, bar(103.5, ts=T0 + timedelta(days=3)), [zone()])
    assert [t.trigger_type for t in tr] == ["SUPPORT_RECLAIMED"] and st.state == "NEUTRAL"


def test_weak_zone_never_alerts():
    _, tr = run(SideState(), bar(101.0), [zone(strength=50)])
    assert tr == []


def test_stale_data_blocks_alerts():
    st, tr = run(SideState(), bar(101.0), [zone()], ok=False)
    assert tr == []


def test_suspended_security_blocks_alerts():
    _, tr = run(SideState(), bar(101.0), [zone()], tradable=False)
    assert tr == []


def test_far_from_zone_no_alert():
    _, tr = run(SideState(), bar(112.0), [zone()])
    assert tr == []


def test_approach_state_resets_when_price_leaves():
    st, _ = run(SideState(), bar(103.0), [zone()])
    st, tr = run(st, bar(112.0, ts=T0 + timedelta(days=1)), [zone()])
    assert st.state == "NEUTRAL" and tr == []


def test_disabled_type_is_silent():
    cfg = AlertConfig(enabled_types=["ENTERING_SUPPORT"])
    _, tr = evaluate_support(SideState(), bar(103.0), [zone()], 2.0, 35.0, cfg, SCFG, True, True)
    assert tr == []


def test_resistance_approach_and_breakout():
    rz = zone(110, 112, kind=RESISTANCE)
    st, tr = run(SideState(), bar(109.2), [rz], fn=evaluate_resistance)
    assert [t.trigger_type for t in tr] == ["APPROACHING_RESISTANCE"]
    st, tr = run(st, bar(113.5, open_=111.0, ts=T0 + timedelta(days=1)), [rz], fn=evaluate_resistance)
    assert [t.trigger_type for t in tr] == ["RESISTANCE_BREAKOUT"] and st.state == "BROKE_OUT"


def test_reasons_are_populated():
    _, tr = run(SideState(), bar(101.0), [zone()])
    assert any("repeated" in r for r in tr[0].reasons) and any("moving-average" in r for r in tr[0].reasons)

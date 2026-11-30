"""Alert state machine (pure, no DB, no clock).

Alerts fire on STATE TRANSITIONS, not on every scan where a condition is true. Together with per-type
cooldowns and a deterministic dedupe key this prevents flooding.

SUPPORT side
    NEUTRAL --near zone-------> APPROACHING   [APPROACHING_SUPPORT]
    NEUTRAL/APPROACHING --in zone--> IN_ZONE  [ENTERING_SUPPORT]
    IN_ZONE --bullish close above zone--> CONFIRMED [REVERSAL_CONFIRMATION]
    IN_ZONE/APPROACHING/CONFIRMED --close below invalidation--> BROKEN [SUPPORT_BROKEN]
    BROKEN --close back above zone high--> NEUTRAL [SUPPORT_RECLAIMED]
    APPROACHING/CONFIRMED --price drifts > reset distance away--> NEUTRAL (silent)
RESISTANCE side
    NEUTRAL --near zone--> APPROACHING [APPROACHING_RESISTANCE]
    NEUTRAL/APPROACHING --close above zone high (+buffer)--> BROKE_OUT [RESISTANCE_BREAKOUT]
    BROKE_OUT --falls back below zone--> NEUTRAL (silent)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from analytics.support import RESISTANCE, SUPPORT, Zone, nearest_resistance, nearest_support
from common.config import AlertConfig, SupportConfig


@dataclass
class SideState:
    state: str = "NEUTRAL"
    zone_low: float | None = None
    zone_high: float | None = None
    invalidation: float | None = None
    last_by_type: dict[str, str] = field(default_factory=dict)  # trigger type -> ISO time


@dataclass
class Bar:
    open: float
    high: float
    low: float
    close: float
    prev_close: float | None
    ts: datetime  # data timestamp (UTC)


@dataclass
class Trigger:
    trigger_type: str
    side: str
    zone: Zone | None
    zone_low: float
    zone_high: float
    strength: float | None
    invalidation: float | None
    distance_pct: float
    reasons: list[str]


def approach_threshold_pct(price: float, atr: float | None, cfg: AlertConfig) -> float:
    """distance <= max(1% of price, 0.5*ATR)  expressed as % of price."""
    t = cfg.approach_pct
    if atr and atr > 0:
        t = max(t, cfg.approach_atr_mult * atr / price * 100.0)
    return t


def _cooldown_ok(st: SideState, ttype: str, now: datetime, cfg: AlertConfig) -> bool:
    last = st.last_by_type.get(ttype)
    if not last:
        return True
    hours = cfg.cooldown_hours.get(ttype, 24)
    return now - datetime.fromisoformat(last) >= timedelta(hours=hours)


def evaluate_support(
    st: SideState, bar: Bar, zones: list[Zone], atr: float | None, rsi: float | None,
    cfg: AlertConfig, scfg: SupportConfig, data_ok: bool, tradable: bool,
) -> tuple[SideState, list[Trigger]]:
    """Returns (new_state, triggers). Does not mutate ``st``."""
    new = SideState(st.state, st.zone_low, st.zone_high, st.invalidation, dict(st.last_by_type))
    out: list[Trigger] = []
    px = bar.close

    def emit(ttype: str, zone_low: float, zone_high: float, strength: float | None, inval: float | None,
             zone: Zone | None, reasons: list[str]) -> None:
        if ttype not in cfg.enabled_types or not data_ok or not tradable:
            return
        if not _cooldown_ok(st, ttype, bar.ts, cfg):
            return
        edge = zone_high if px > zone_high else zone_low
        dist = 0.0 if zone_low <= px <= zone_high else abs(px - edge) / px * 100.0
        out.append(Trigger(ttype, SUPPORT, zone, zone_low, zone_high, strength, inval, dist, reasons))
        new.last_by_type[ttype] = bar.ts.isoformat()

    # ---- states that track an already-identified zone (stored bounds survive zone recomputation)
    if st.state in ("IN_ZONE", "CONFIRMED", "BROKEN") and st.zone_low is not None and st.zone_high is not None:
        lo, hi = st.zone_low, st.zone_high
        inval = st.invalidation if st.invalidation is not None else lo * (1 - scfg.break_buffer_pct / 100.0)
        if st.state == "BROKEN":
            if px > hi:
                emit("SUPPORT_RECLAIMED", lo, hi, None, inval, None, ["close back above the broken support zone"])
                new.state, new.zone_low, new.zone_high, new.invalidation = "NEUTRAL", None, None, None
            return new, out
        if px < inval:
            emit("SUPPORT_BROKEN", lo, hi, None, inval, None, ["close below invalidation level"])
            new.state = "BROKEN"
            return new, out
        if st.state == "IN_ZONE":
            bullish = bar.close > bar.open and (bar.prev_close is None or bar.close > bar.prev_close)
            if px > hi and bullish:
                emit("REVERSAL_CONFIRMATION", lo, hi, None, inval, None,
                     ["bullish close back above the support zone", "price held the zone"])
                new.state = "CONFIRMED"
            return new, out
        if st.state == "CONFIRMED" and (px - hi) / px * 100.0 > cfg.approach_pct * cfg.reset_distance_mult:
            new.state, new.zone_low, new.zone_high, new.invalidation = "NEUTRAL", None, None, None
        return new, out

    # ---- NEUTRAL / APPROACHING
    z = nearest_support(zones, px, cfg.min_strength)
    if z is None:
        if st.state == "APPROACHING":
            new.state, new.zone_low, new.zone_high, new.invalidation = "NEUTRAL", None, None, None
        return new, out
    dist = z.distance_pct(px)
    thr = approach_threshold_pct(px, atr, cfg)
    reasons = _reasons(z, rsi)
    if z.low <= px <= z.high or (px < z.low and px >= z.invalidation):  # inside / marginally below zone
        emit("ENTERING_SUPPORT", z.low, z.high, z.strength, z.invalidation, z, reasons)
        new.state, new.zone_low, new.zone_high, new.invalidation = "IN_ZONE", z.low, z.high, z.invalidation
    elif px < z.invalidation:
        pass  # already beyond invalidation; wait for a new zone
    elif dist <= thr:
        if st.state != "APPROACHING":
            emit("APPROACHING_SUPPORT", z.low, z.high, z.strength, z.invalidation, z, reasons)
            new.state, new.zone_low, new.zone_high, new.invalidation = "APPROACHING", z.low, z.high, z.invalidation
    elif st.state == "APPROACHING" and dist > thr * cfg.reset_distance_mult:
        new.state, new.zone_low, new.zone_high, new.invalidation = "NEUTRAL", None, None, None
    return new, out


def evaluate_resistance(
    st: SideState, bar: Bar, zones: list[Zone], atr: float | None, rsi: float | None,
    cfg: AlertConfig, scfg: SupportConfig, data_ok: bool, tradable: bool,
) -> tuple[SideState, list[Trigger]]:
    new = SideState(st.state, st.zone_low, st.zone_high, st.invalidation, dict(st.last_by_type))
    out: list[Trigger] = []
    px = bar.close

    def emit(ttype: str, z_low: float, z_high: float, strength: float | None, zone: Zone | None,
             reasons: list[str]) -> None:
        if ttype not in cfg.enabled_types or not data_ok or not tradable or not _cooldown_ok(st, ttype, bar.ts, cfg):
            return
        dist = 0.0 if z_low <= px <= z_high else abs(px - (z_high if px > z_high else z_low)) / px * 100.0
        out.append(Trigger(ttype, RESISTANCE, zone, z_low, z_high, strength, None, dist, reasons))
        new.last_by_type[ttype] = bar.ts.isoformat()

    if st.state == "BROKE_OUT" and st.zone_low is not None and st.zone_high is not None:
        if px < st.zone_high:
            new.state, new.zone_low, new.zone_high = "NEUTRAL", None, None
        return new, out

    z = nearest_resistance(zones, px, cfg.min_strength)
    if z is None:
        return new, out
    buf = z.high * scfg.break_buffer_pct / 100.0
    thr = approach_threshold_pct(px, atr, cfg)
    reasons = _reasons(z, rsi)
    if px > z.high + buf and bar.close > bar.open:
        emit("RESISTANCE_BREAKOUT", z.low, z.high, z.strength, z, reasons + ["bullish close above resistance"])
        new.state, new.zone_low, new.zone_high = "BROKE_OUT", z.low, z.high
    elif z.distance_pct(px) <= thr and px <= z.high:
        if st.state != "APPROACHING":
            emit("APPROACHING_RESISTANCE", z.low, z.high, z.strength, z, reasons)
            new.state, new.zone_low, new.zone_high = "APPROACHING", z.low, z.high
    elif st.state == "APPROACHING" and z.distance_pct(px) > thr * cfg.reset_distance_mult:
        new.state, new.zone_low, new.zone_high = "NEUTRAL", None, None
    return new, out


def _reasons(z: Zone, rsi: float | None) -> list[str]:
    r: list[str] = []
    if z.test_count >= 2:
        r.append(f"repeated historical reactions ({z.test_count} tests)")
    mas = [m.replace("_", " ") for m in z.methods if m.startswith(("SMA_", "EMA_"))]
    if mas:
        r.append("moving-average confluence: " + ", ".join(mas))
    if "ANCHORED_VWAP" in z.methods:
        r.append("anchored VWAP confluence")
    if any(m.startswith("FIB") for m in z.methods):
        r.append("Fibonacci retracement confluence")
    if "VOLUME_NODE" in z.methods:
        r.append("high-volume price zone")
    if "GAP_BOUNDARY" in z.methods:
        r.append("unfilled gap boundary")
    if any(m.startswith("FLIP_") for m in z.methods):
        r.append("previous resistance/support role reversal")
    if z.breakdown.get("volume", 0) >= 4:
        r.append("increased volume at previous tests")
    if rsi is not None and z.kind == SUPPORT and rsi < 40:
        r.append(f"RSI {rsi:.0f} (oversold-leaning)")
    if not r:
        r.append("pivot cluster")
    return r

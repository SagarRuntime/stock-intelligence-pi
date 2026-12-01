"""Compute + persist indicators, zones and alert triggers for an instrument.

Memory discipline (Pi): only the last ``lookback`` bars are loaded (default ~700), never full history.
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from functools import lru_cache
from typing import Any

import pandas as pd
from sqlalchemy import text
from sqlalchemy.orm import Session

from analytics.alert_rules import Bar, SideState, Trigger, evaluate_resistance, evaluate_support
from analytics.indicators import compute_indicator_frame, config_hash
from analytics.support import RESISTANCE, SUPPORT, Zone, compute_zones
from common.config import AppConfig
from common.market_calendar import MarketCalendar
from common.timeutil import IST, utcnow

log = logging.getLogger("sip.analysis")


@lru_cache(maxsize=1)
def _cached_indicator_config(cfg_json: str):
    """Cache the parsed IndicatorConfig so repeated analysis calls don't re-parse YAML.
    Key is the JSON-serialised config (stable across calls within one process lifetime).
    """
    import json

    from common.config import IndicatorConfig
    return IndicatorConfig(**json.loads(cfg_json))


def batch_analyse(
    s: Session,
    instrument_ids: list[int],
    cfg: AppConfig,
    calendar: MarketCalendar,
    bench: pd.Series | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Analyse multiple instruments in one call, reusing the benchmark series.

    Returns a summary dict: {ok, skipped, errors, total}.
    Used by the Pi worker after EOD download to run all analysis in one pass.
    """
    now = now or utcnow()
    ok = skipped = errors = 0
    for iid in instrument_ids:
        try:
            result = analyse_instrument(s, iid, cfg, calendar, bench, now)
            if result.get("status") == "ok":
                ok += 1
            else:
                skipped += 1
        except Exception as exc:
            log.warning("batch_analyse: instrument %s failed: %s", iid, exc)
            errors += 1
    return {"ok": ok, "skipped": skipped, "errors": errors, "total": len(instrument_ids)}

LOOKBACK_BARS = 700


def load_candles(s: Session, instrument_id: int, timeframe: str = "1d", limit: int = LOOKBACK_BARS) -> pd.DataFrame:
    rows = s.execute(
        text("SELECT ts, open, high, low, close, volume FROM candles WHERE instrument_id=:i AND timeframe=:t "
             "ORDER BY ts DESC LIMIT :n"),
        {"i": instrument_id, "t": timeframe, "n": limit},
    ).all()
    if not rows:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    df = pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close", "volume"]).iloc[::-1]
    df = df.set_index("ts")
    for c in ("open", "high", "low", "close"):
        df[c] = df[c].astype("float64")
    df["volume"] = df["volume"].astype("float64")
    return df


def benchmark_series(s: Session, cfg: AppConfig, limit: int = LOOKBACK_BARS) -> pd.Series | None:
    iid = s.execute(text("SELECT id FROM instruments WHERE symbol=:s AND instrument_type='INDEX' LIMIT 1"),
                    {"s": cfg.indicators.benchmark_symbol}).scalar()
    if not iid:
        return None
    df = load_candles(s, iid, "1d", limit)
    return df["close"] if len(df) else None


def analyse_instrument(
    s: Session, instrument_id: int, cfg: AppConfig, calendar: MarketCalendar,
    bench: pd.Series | None = None, now: datetime | None = None, emit_alerts: bool = True,
) -> dict[str, Any]:
    now = now or utcnow()
    inst = s.execute(
        text("SELECT id, exchange, symbol, trading_status, suspension_status, listing_status, is_demo, sector "
             "FROM instruments WHERE id=:i"), {"i": instrument_id}).mappings().one()
    df = load_candles(s, instrument_id)
    if len(df) < 80:
        return {"status": "insufficient-data", "bars": len(df)}
    ind = compute_indicator_frame(df, cfg.indicators, bench)
    chash = config_hash(cfg.indicators, {"s": cfg.support.model_dump()})
    last_ts = df.index[-1].to_pydatetime()
    last_date = last_ts.astimezone(IST).date()

    _store_indicators(s, instrument_id, last_date, cfg, chash, ind.iloc[-1])
    zones = compute_zones(df, ind, cfg.support, cfg.indicators)
    _store_zones(s, instrument_id, last_date, cfg, chash, zones)

    triggers: list[dict[str, Any]] = []
    if emit_alerts:
        triggers = _run_alert_engine(s, inst, df, ind, zones, cfg, calendar, now, last_ts, last_date, chash)
    return {"status": "ok", "zones": len(zones), "triggers": len(triggers), "last_date": str(last_date)}


def is_data_current(last_ts: datetime, calendar: MarketCalendar, cfg: AppConfig, now: datetime) -> bool:
    """Daily bars are current if they belong to the last completed (or in-progress) session."""
    last_session = calendar.last_completed_session(now)
    last_date = last_ts.astimezone(IST).date()
    if calendar.is_market_open(now):
        # intraday: previous completed session's bar is fine for a daily-bar based scan
        return last_date >= calendar.previous_trading_day(now.astimezone(IST).date())
    return last_date >= last_session


def _store_indicators(s: Session, iid: int, d: date, cfg: AppConfig, chash: str, row: pd.Series) -> None:
    import json

    vals = {k: (None if pd.isna(v) else round(float(v), 6)) for k, v in row.items()}
    s.execute(
        text("INSERT INTO indicators_daily (instrument_id, trade_date, ind_version, config_hash, values) "
             "VALUES (:i,:d,:v,:h,CAST(:vals AS jsonb)) ON CONFLICT (instrument_id, trade_date, ind_version) "
             "DO UPDATE SET values=EXCLUDED.values, config_hash=EXCLUDED.config_hash, computed_at=now()"),
        {"i": iid, "d": d, "v": cfg.ind_version, "h": chash, "vals": json.dumps(vals)},
    )


def _store_zones(s: Session, iid: int, d: date, cfg: AppConfig, chash: str, zones: list[Zone]) -> None:
    import json

    s.execute(text("DELETE FROM sr_zones WHERE instrument_id=:i AND calc_date=:d AND algo_version=:v"),
              {"i": iid, "d": d, "v": cfg.algo_version})
    for z in zones:
        s.execute(
            text("INSERT INTO sr_zones (id, instrument_id, kind, calc_date, zone_low, zone_high, strength, methods, "
                 "test_count, latest_test_date, invalidation_level, score_breakdown, algo_version, config_hash) "
                 "VALUES (gen_random_uuid(), :i,:k,:d,:lo,:hi,:st,CAST(:m AS jsonb),:tc,:lt,:inv,CAST(:bd AS jsonb),:av,:h)"),
            {"i": iid, "k": z.kind, "d": d, "lo": z.low, "hi": z.high, "st": z.strength,
             "m": json.dumps(z.methods), "tc": z.test_count,
             "lt": z.latest_test_date.date() if z.latest_test_date is not None else None,
             "inv": z.invalidation, "bd": json.dumps(z.breakdown), "av": cfg.algo_version, "h": chash},
        )
    # keep a bounded history of zone snapshots (needed for audit of past triggers, not for hot queries)
    s.execute(text("DELETE FROM sr_zones WHERE instrument_id=:i AND calc_date < :d - 120"), {"i": iid, "d": d})


def _load_state(s: Session, iid: int, side: str) -> SideState:
    r = s.execute(text("SELECT state, zone_low, zone_high, last_by_type FROM alert_state WHERE instrument_id=:i AND side=:s"),
                  {"i": iid, "s": side}).first()
    if not r:
        return SideState()
    return SideState(r.state, float(r.zone_low) if r.zone_low is not None else None,
                     float(r.zone_high) if r.zone_high is not None else None, None, dict(r.last_by_type or {}))


def _save_state(s: Session, iid: int, side: str, st: SideState, trig: Trigger | None, ts: datetime) -> None:
    import json

    s.execute(
        text("INSERT INTO alert_state (instrument_id, side, state, zone_low, zone_high, last_trigger_type, last_trigger_at, last_by_type) "
             "VALUES (:i,:s,:st,:lo,:hi,:lt,:la,CAST(:lb AS jsonb)) ON CONFLICT (instrument_id, side) DO UPDATE SET "
             "state=EXCLUDED.state, zone_low=EXCLUDED.zone_low, zone_high=EXCLUDED.zone_high, "
             "last_trigger_type=COALESCE(EXCLUDED.last_trigger_type, alert_state.last_trigger_type), "
             "last_trigger_at=COALESCE(EXCLUDED.last_trigger_at, alert_state.last_trigger_at), "
             "last_by_type=EXCLUDED.last_by_type, updated_at=now()"),
        {"i": iid, "s": side, "st": st.state, "lo": st.zone_low, "hi": st.zone_high,
         "lt": trig.trigger_type if trig else None, "la": ts if trig else None, "lb": json.dumps(st.last_by_type)},
    )


def _run_alert_engine(s, inst, df, ind, zones, cfg, calendar, now, last_ts, last_date, chash) -> list[dict[str, Any]]:
    import json

    iid = inst["id"]
    tradable = inst["trading_status"] == "ACTIVE" and not inst["suspension_status"] and inst["listing_status"] == "LISTED"
    data_ok = is_data_current(last_ts, calendar, cfg, now)
    row = ind.iloc[-1]
    prev_close = float(df["close"].iat[-2]) if len(df) > 1 else None
    bar = Bar(float(df["open"].iat[-1]), float(df["high"].iat[-1]), float(df["low"].iat[-1]),
              float(df["close"].iat[-1]), prev_close, last_ts)
    atr = float(row[f"atr_{cfg.indicators.atr_period}"]) if pd.notna(row.get(f"atr_{cfg.indicators.atr_period}")) else None
    rsi = float(row[f"rsi_{cfg.indicators.rsi_period}"]) if pd.notna(row.get(f"rsi_{cfg.indicators.rsi_period}")) else None
    snapshot = {k: (None if pd.isna(v) else round(float(v), 4)) for k, v in row.items()}
    created: list[dict[str, Any]] = []
    for side, fn in ((SUPPORT, evaluate_support), (RESISTANCE, evaluate_resistance)):
        st = _load_state(s, iid, side)
        new, trigs = fn(st, bar, zones, atr, rsi, cfg.alerts, cfg.support, data_ok, tradable)
        first: Trigger | None = None
        for t in trigs:
            first = first or t
            dk = f"{iid}:{t.trigger_type}:{round(t.zone_low, 2)}:{last_date.isoformat()}"
            r = s.execute(
                text("INSERT INTO alert_events (id, instrument_id, exchange, trigger_type, triggered_at, trigger_price, "
                     "zone_id, zone_low, zone_high, strength, invalidation_level, distance_pct, reasons, indicator_snapshot, "
                     "algo_version, config_hash, is_demo, dedupe_key) VALUES (gen_random_uuid(), :i,:ex,:tt,:ts,:px,"
                     "NULL,:lo,:hi,:st,:inv,:dist,CAST(:rs AS jsonb),CAST(:snap AS jsonb),:av,:h,:demo,:dk) "
                     "ON CONFLICT (dedupe_key) DO NOTHING RETURNING id"),
                {"i": iid, "ex": inst["exchange"], "tt": t.trigger_type, "ts": last_ts, "px": bar.close,
                 "lo": t.zone_low, "hi": t.zone_high, "st": t.strength, "inv": t.invalidation,
                 "dist": round(t.distance_pct, 4), "rs": json.dumps(t.reasons), "snap": json.dumps(snapshot),
                 "av": cfg.algo_version, "h": chash, "demo": inst["is_demo"], "dk": dk},
            ).first()
            if r:
                created.append({"id": r[0], "type": t.trigger_type})
        _save_state(s, iid, side, new, first, now)
    return created

"""Phase 4: alert outcome evaluation.

Rules
-----
* NO LOOK-AHEAD: only candle data available at or before the horizon date is used.
* Horizons: 1, 5, 20, 60, 120 trading days after the trigger date.
* MFE = max favourable excursion (best close in window vs trigger price).
* MAE = max adverse excursion (worst close in window vs trigger price).
* support_held = price never closed below invalidation_level during the window.
* vs_nifty_pct = instrument return minus Nifty 50 return over same window.
"""

from __future__ import annotations

import logging
from datetime import date
from decimal import Decimal
from typing import Any

import pandas as pd
from sqlalchemy import text
from sqlalchemy.orm import Session

log = logging.getLogger("sip.outcomes")

HORIZONS = [1, 5, 20, 60, 120]


def _load_closes(
    s: Session, instrument_id: int, from_date: date, to_date: date
) -> pd.Series:
    """Load daily close prices for an instrument between two dates (inclusive). No look-ahead."""
    rows = s.execute(
        text("""
            SELECT (ts AT TIME ZONE 'Asia/Kolkata')::date AS trade_date, close
            FROM candles
            WHERE instrument_id = :i AND timeframe = '1d'
              AND (ts AT TIME ZONE 'Asia/Kolkata')::date BETWEEN :fd AND :td
            ORDER BY ts
        """),
        {"i": instrument_id, "fd": from_date, "td": to_date},
    ).all()
    if not rows:
        return pd.Series(dtype=float)
    idx = pd.to_datetime([r[0] for r in rows])
    vals = [float(r[1]) for r in rows]
    return pd.Series(vals, index=idx)


def _nth_trading_day(closes: pd.Series, n: int) -> float | None:
    """Return the close price at the n-th bar (1-indexed). Returns None if not enough data."""
    if len(closes) < n:
        return None
    return float(closes.iloc[n - 1])


def evaluate_alert_outcomes(
    s: Session,
    alert_id: str,
    instrument_id: int,
    trigger_date: date,
    trigger_price: Decimal,
    invalidation_level: Decimal | None,
    nifty_instrument_id: int | None,
    as_of_date: date,
) -> list[dict[str, Any]]:
    """Compute outcome rows for all horizons that have enough data by as_of_date.

    Returns a list of dicts ready to upsert into alert_outcomes.
    No look-ahead: only data up to as_of_date is used.
    """
    results: list[dict[str, Any]] = []
    tp = float(trigger_price)
    inv = float(invalidation_level) if invalidation_level else None

    # Load instrument closes from trigger_date onwards (up to as_of_date = no look-ahead)
    closes = _load_closes(s, instrument_id, trigger_date, as_of_date)
    if closes.empty:
        return results

    # Load Nifty closes for the same window
    nifty_closes: pd.Series = pd.Series(dtype=float)
    if nifty_instrument_id:
        nifty_closes = _load_closes(s, nifty_instrument_id, trigger_date, as_of_date)

    for horizon in HORIZONS:
        horizon_price = _nth_trading_day(closes, horizon)
        if horizon_price is None:
            continue  # not enough data yet

        window = closes.iloc[:horizon]
        return_pct = Decimal(str(round((horizon_price - tp) / tp * 100, 4)))
        mfe_pct = Decimal(str(round((float(window.max()) - tp) / tp * 100, 4)))
        mae_pct = Decimal(str(round((float(window.min()) - tp) / tp * 100, 4)))

        support_held: bool | None = None
        invalidated: bool | None = None
        if inv is not None:
            support_held = bool((window >= inv).all())
            invalidated = not support_held

        vs_nifty: Decimal | None = None
        if not nifty_closes.empty:
            nifty_h = _nth_trading_day(nifty_closes, horizon)
            if nifty_h is not None and len(nifty_closes) >= 1:
                nifty_start = float(nifty_closes.iloc[0])
                if nifty_start > 0:
                    nifty_ret = (nifty_h - nifty_start) / nifty_start * 100
                    vs_nifty = Decimal(str(round(float(return_pct) - nifty_ret, 4)))

        results.append({
            "alert_id": alert_id,
            "horizon_days": horizon,
            "evaluated_on": as_of_date,
            "return_pct": return_pct,
            "mfe_pct": mfe_pct,
            "mae_pct": mae_pct,
            "support_held": support_held,
            "invalidated": invalidated,
            "vs_nifty_pct": vs_nifty,
        })

    return results


def upsert_outcomes(s: Session, outcomes: list[dict[str, Any]]) -> int:
    """Upsert outcome rows. Returns count stored."""
    stored = 0
    for o in outcomes:
        s.execute(
            text("""
                INSERT INTO alert_outcomes
                  (alert_id, horizon_days, evaluated_on, return_pct, mfe_pct, mae_pct,
                   support_held, invalidated, vs_nifty_pct)
                VALUES
                  (:aid, :h, :eon, :ret, :mfe, :mae, :sh, :inv, :vn)
                ON CONFLICT (alert_id, horizon_days) DO UPDATE SET
                  evaluated_on = EXCLUDED.evaluated_on,
                  return_pct   = EXCLUDED.return_pct,
                  mfe_pct      = EXCLUDED.mfe_pct,
                  mae_pct      = EXCLUDED.mae_pct,
                  support_held = EXCLUDED.support_held,
                  invalidated  = EXCLUDED.invalidated,
                  vs_nifty_pct = EXCLUDED.vs_nifty_pct
            """),
            dict(
                aid=str(o["alert_id"]),
                h=o["horizon_days"],
                eon=o["evaluated_on"],
                ret=o["return_pct"],
                mfe=o["mfe_pct"],
                mae=o["mae_pct"],
                sh=o["support_held"],
                inv=o["invalidated"],
                vn=o["vs_nifty_pct"],
            ),
        )
        stored += 1
    return stored


def get_alert_outcomes(s: Session, alert_id: str) -> list[dict[str, Any]]:
    rows = s.execute(
        text("""
            SELECT horizon_days, evaluated_on, return_pct, mfe_pct, mae_pct,
                   support_held, invalidated, vs_nifty_pct
            FROM alert_outcomes
            WHERE alert_id = :aid
            ORDER BY horizon_days
        """),
        {"aid": alert_id},
    ).mappings().all()
    return [dict(r) for r in rows]


def aggregate_performance(s: Session) -> dict[str, Any]:
    """Aggregate win rate, avg return, by trigger type. Only uses completed outcomes."""
    rows = s.execute(
        text("""
            SELECT ae.trigger_type,
                   ao.horizon_days,
                   COUNT(*) AS total,
                   SUM(CASE WHEN ao.support_held THEN 1 ELSE 0 END) AS wins,
                   AVG(ao.return_pct) AS avg_return,
                   AVG(ao.mfe_pct) AS avg_mfe,
                   AVG(ao.mae_pct) AS avg_mae,
                   AVG(ao.vs_nifty_pct) AS avg_vs_nifty
            FROM alert_outcomes ao
            JOIN alert_events ae ON ae.id = ao.alert_id
            WHERE ao.return_pct IS NOT NULL
            GROUP BY ae.trigger_type, ao.horizon_days
            ORDER BY ae.trigger_type, ao.horizon_days
        """)
    ).mappings().all()

    by_type: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        tt = r["trigger_type"]
        if tt not in by_type:
            by_type[tt] = []
        total = int(r["total"])
        wins = int(r["wins"]) if r["wins"] else 0
        by_type[tt].append({
            "horizon_days": r["horizon_days"],
            "total": total,
            "wins": wins,
            "win_rate_pct": round(wins / total * 100, 1) if total else None,
            "avg_return_pct": float(r["avg_return"]) if r["avg_return"] is not None else None,
            "avg_mfe_pct": float(r["avg_mfe"]) if r["avg_mfe"] is not None else None,
            "avg_mae_pct": float(r["avg_mae"]) if r["avg_mae"] is not None else None,
            "avg_vs_nifty_pct": float(r["avg_vs_nifty"]) if r["avg_vs_nifty"] is not None else None,
        })

    return {"by_trigger_type": by_type, "total_evaluated": sum(len(v) for v in by_type.values())}


def run_pending_outcome_evaluations(s: Session, as_of_date: date) -> dict[str, int]:
    """Find alerts without outcomes for due horizons and compute them.

    Only processes alerts where enough trading days have passed (no look-ahead).
    """
    # Find Nifty instrument id
    nifty_id = s.execute(
        text("SELECT id FROM instruments WHERE symbol='NIFTY 50' AND instrument_type='INDEX' LIMIT 1")
    ).scalar()

    # Find alerts that are missing at least one horizon outcome
    alerts = s.execute(
        text("""
            SELECT ae.id, ae.instrument_id, ae.trigger_price, ae.invalidation_level,
                   (ae.triggered_at AT TIME ZONE 'Asia/Kolkata')::date AS trigger_date
            FROM alert_events ae
            WHERE ae.triggered_at <= now() - interval '1 day'
            ORDER BY ae.triggered_at
            LIMIT 500
        """)
    ).mappings().all()

    evaluated = 0
    for alert in alerts:
        trigger_date = alert["trigger_date"]
        outcomes = evaluate_alert_outcomes(
            s,
            alert_id=str(alert["id"]),
            instrument_id=alert["instrument_id"],
            trigger_date=trigger_date,
            trigger_price=alert["trigger_price"],
            invalidation_level=alert["invalidation_level"],
            nifty_instrument_id=nifty_id,
            as_of_date=as_of_date,
        )
        if outcomes:
            upsert_outcomes(s, outcomes)
            evaluated += len(outcomes)

    return {"alerts_processed": len(alerts), "outcomes_stored": evaluated}

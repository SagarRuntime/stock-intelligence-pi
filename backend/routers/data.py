from __future__ import annotations

import csv
import io
from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.deps import Principal, admin, audit, get_db, viewer
from backend.schemas import EnqueueIn, SettingIn, WatchlistAdd
from backend.services import jobs
from backend.services.dataquality import dq_summary
from backend.services.health import full_report
from backend.services.ingestion import ingestion_summary
from common.config import Settings, get_settings

router = APIRouter(prefix="/api", tags=["data"])


@router.get("/health")
def health_public() -> dict:
    """Unauthenticated liveness only (used by Docker healthcheck). Reveals nothing sensitive."""
    return {"status": "ok"}


@router.get("/status")
def system_status(db: Session = Depends(get_db), st: Settings = Depends(get_settings), _: Principal = Depends(viewer)) -> dict:
    rep = full_report(db, st)
    rep["ingestion"] = ingestion_summary(db)
    rep["jobs"] = jobs.stats(db)
    rep["data_quality"] = dq_summary(db)
    return rep


@router.get("/instruments")
def list_instruments(q: str | None = Query(None, max_length=40), sector: str | None = None, exchange: str | None = None,
                     limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0),
                     db: Session = Depends(get_db), _: Principal = Depends(viewer)) -> dict:
    where, p = ["instrument_type <> 'INDEX'"], {"l": limit, "o": offset}
    if q:
        where.append("(symbol ILIKE :q OR name ILIKE :q)")
        p["q"] = f"%{q}%"
    if sector:
        where.append("sector = :sec")
        p["sec"] = sector
    if exchange:
        where.append("exchange = :ex")
        p["ex"] = exchange
    w = " AND ".join(where)
    total = db.execute(text(f"SELECT count(*) FROM instruments WHERE {w}"), p).scalar()  # noqa: S608 (static fragments only)
    rows = db.execute(text(f"SELECT id, exchange, symbol, name, isin, sector, industry, priority, is_demo, trading_status "  # noqa: S608
                           f"FROM instruments WHERE {w} ORDER BY priority, symbol LIMIT :l OFFSET :o"), p).mappings().all()
    return {"items": [dict(r) for r in rows], "total": total, "limit": limit, "offset": offset}


@router.get("/watchlist")
def get_watchlist(db: Session = Depends(get_db), _: Principal = Depends(viewer)) -> list[dict]:
    rows = db.execute(text(
        """SELECT w.id, i.id AS instrument_id, i.exchange, i.symbol, i.name, w.notes, w.alerts_enabled, i.is_demo,
                  (SELECT close FROM candles c WHERE c.instrument_id=i.id AND timeframe='1d' ORDER BY ts DESC LIMIT 1) AS last_close
           FROM watchlist w JOIN instruments i ON i.id=w.instrument_id ORDER BY i.symbol""")).mappings().all()
    return [dict(r) for r in rows]


@router.post("/watchlist", status_code=201)
def add_watchlist(body: WatchlistAdd, request: Request, db: Session = Depends(get_db), p: Principal = Depends(admin)) -> dict:
    iid = db.execute(text("SELECT id FROM instruments WHERE exchange=:e AND symbol=:s AND series='EQ'"),
                     {"e": body.exchange, "s": body.symbol}).scalar()
    if not iid:
        raise HTTPException(404, f"{body.exchange}:{body.symbol} not in instrument master")
    db.execute(text("INSERT INTO watchlist (instrument_id, notes) VALUES (:i,:n) ON CONFLICT ON CONSTRAINT uq_watchlist_instrument DO NOTHING"),
               {"i": iid, "n": body.notes})
    db.execute(text("UPDATE instruments SET priority=1 WHERE id=:i"), {"i": iid})
    jobs.enqueue(db, "historical_price_download", entity_id=iid, priority=101, dedupe_key=f"hist:{iid}")  # fetch now
    audit(db, p.username, "watchlist_add", f"{body.exchange}:{body.symbol}", request=request)
    return {"instrument_id": iid}


@router.delete("/watchlist/{instrument_id}", status_code=204)
def remove_watchlist(instrument_id: int, request: Request, db: Session = Depends(get_db), p: Principal = Depends(admin)) -> None:
    db.execute(text("DELETE FROM watchlist WHERE instrument_id=:i"), {"i": instrument_id})
    db.execute(text(
        """UPDATE instruments i SET priority = COALESCE((SELECT MIN(CASE index_name WHEN 'NIFTY 50' THEN 2
               WHEN 'NIFTY NEXT 50' THEN 3 WHEN 'NIFTY 200' THEN 4 WHEN 'NIFTY 500' THEN 5 END)
               FROM index_constituents c WHERE c.instrument_id=i.id), CASE WHEN i.exchange='BSE' THEN 7 ELSE 6 END)
           WHERE i.id=:i"""), {"i": instrument_id})
    audit(db, p.username, "watchlist_remove", str(instrument_id), request=request)


@router.get("/instruments/{instrument_id}/candles")
def candles(instrument_id: int, timeframe: str = Query("1d", pattern=r"^(1d|1m|5m|15m|60m)$"),
            limit: int = Query(400, ge=1, le=3000), db: Session = Depends(get_db), _: Principal = Depends(viewer)) -> list[dict]:
    rows = db.execute(text("SELECT ts, open, high, low, close, volume, is_demo FROM candles WHERE instrument_id=:i AND timeframe=:t "
                           "ORDER BY ts DESC LIMIT :n"), {"i": instrument_id, "t": timeframe, "n": limit}).mappings().all()
    return [dict(r) for r in reversed(rows)]


@router.get("/instruments/{instrument_id}/zones")
def zones(instrument_id: int, db: Session = Depends(get_db), _: Principal = Depends(viewer)) -> list[dict]:
    rows = db.execute(text(
        """SELECT kind, calc_date, zone_low, zone_high, strength, methods, test_count, latest_test_date,
                  invalidation_level, score_breakdown, algo_version FROM sr_zones
           WHERE instrument_id=:i AND calc_date = (SELECT max(calc_date) FROM sr_zones WHERE instrument_id=:i)
           ORDER BY kind, strength DESC"""), {"i": instrument_id}).mappings().all()
    return [dict(r) for r in rows]


@router.get("/instruments/{instrument_id}/indicators")
def indicators(instrument_id: int, db: Session = Depends(get_db), _: Principal = Depends(viewer)) -> dict:
    r = db.execute(text("SELECT trade_date, values, ind_version FROM indicators_daily WHERE instrument_id=:i "
                        "ORDER BY trade_date DESC LIMIT 1"), {"i": instrument_id}).mappings().first()
    return dict(r) if r else {}


@router.get("/alerts")
def alerts(trigger_type: str | None = None, symbol: str | None = None, since: date | None = None,
           limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0),
           db: Session = Depends(get_db), _: Principal = Depends(viewer)) -> dict:
    where, p = ["1=1"], {"l": limit, "o": offset}
    if trigger_type:
        where.append("a.trigger_type=:tt")
        p["tt"] = trigger_type
    if symbol:
        where.append("i.symbol=:sym")
        p["sym"] = symbol.upper()
    if since:
        where.append("a.triggered_at >= :since")
        p["since"] = since
    w = " AND ".join(where)
    total = db.execute(text(f"SELECT count(*) FROM alert_events a JOIN instruments i ON i.id=a.instrument_id WHERE {w}"), p).scalar()  # noqa: S608
    rows = db.execute(text(f"""SELECT a.id, i.symbol, a.exchange, a.trigger_type, a.triggered_at, a.trigger_price, a.zone_low,
              a.zone_high, a.strength, a.distance_pct, a.invalidation_level, a.reasons, a.notification_status, a.is_demo,
              a.algo_version FROM alert_events a JOIN instruments i ON i.id=a.instrument_id WHERE {w}
              ORDER BY a.triggered_at DESC LIMIT :l OFFSET :o"""), p).mappings().all()  # noqa: S608
    return {"items": [dict(r) for r in rows], "total": total, "limit": limit, "offset": offset}


@router.get("/alerts/export.csv")
def alerts_csv(db: Session = Depends(get_db), _: Principal = Depends(viewer)) -> Response:
    rows = db.execute(text("""SELECT i.symbol, a.exchange, a.trigger_type, a.triggered_at, a.trigger_price, a.zone_low, a.zone_high,
              a.strength, a.invalidation_level, a.is_demo FROM alert_events a JOIN instruments i ON i.id=a.instrument_id
              ORDER BY a.triggered_at DESC LIMIT 50000""")).all()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["symbol", "exchange", "trigger_type", "triggered_at_utc", "price", "zone_low", "zone_high", "strength", "invalidation", "demo"])
    for r in rows:
        w.writerow([_csv_safe(x) for x in r])
    return Response(buf.getvalue(), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=alerts.csv"})


def _csv_safe(v):
    """Neutralise spreadsheet formula injection in exported text cells."""
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@") and not s[1:2].isdigit() else s


@router.get("/scanner")
def scanner(
    max_distance_pct: float = Query(3.0, ge=0, le=50),
    min_strength: float = Query(0, ge=0, le=100),
    max_rsi: float | None = Query(None, ge=0, le=100),
    min_rel_volume: float | None = Query(None, ge=0),
    sector: str | None = None,
    exchange: str | None = None,
    watchlist_only: bool = False,
    # Phase 2 fundamental filters
    min_roe: float | None = Query(None, description="Min ROE %"),
    max_pe: float | None = Query(None, description="Max P/E"),
    max_debt_equity: float | None = Query(None, description="Max debt/equity"),
    min_promoter_pct: float | None = Query(None, description="Min promoter holding %"),
    max_promoter_pledge: float | None = Query(None, description="Max promoter pledge %"),
    min_revenue_growth: float | None = Query(None, description="Min revenue CAGR % (3yr)"),
    limit: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db),
    _: Principal = Depends(viewer),
) -> list[dict]:
    # Dashboard hint: wrap this endpoint with @st.cache_data(ttl=300) on the Streamlit side
    # to avoid hammering the Pi API on every rerun. The CTE (lastz/px) is the hot path —
    # ensure indexes: sr_zones(instrument_id, calc_date), candles(instrument_id, timeframe, ts DESC),
    # indicators_daily(instrument_id, trade_date DESC) are present (created by migrations).
    where = ["i.listing_status='LISTED'", "z.kind='SUPPORT'"]
    p: dict = {"md": max_distance_pct, "ms": min_strength, "l": limit}
    if max_rsi is not None:
        where.append("(ind.values->>'rsi_14')::numeric <= :rsi")
        p["rsi"] = max_rsi
    if min_rel_volume is not None:
        where.append("(ind.values->>'rel_volume')::numeric >= :rv")
        p["rv"] = min_rel_volume
    if sector:
        where.append("i.sector=:sec")
        p["sec"] = sector
    if exchange:
        where.append("i.exchange=:ex")
        p["ex"] = exchange
    if watchlist_only:
        where.append("i.id IN (SELECT instrument_id FROM watchlist)")
    # fundamental filters (join financial_ratios if any are set)
    if any(v is not None for v in [min_roe, max_pe, max_debt_equity, min_revenue_growth]):
        where.append("""i.id IN (
            SELECT instrument_id FROM financial_ratios
            WHERE period_type='annual' AND standalone=true
              AND period_end = (SELECT max(r2.period_end) FROM financial_ratios r2
                                WHERE r2.instrument_id=financial_ratios.instrument_id AND r2.period_type='annual')
              AND (:min_roe IS NULL OR (ratios->>'roe')::numeric >= :min_roe)
              AND (:max_pe IS NULL OR (ratios->>'pe')::numeric <= :max_pe)
              AND (:max_de IS NULL OR (ratios->>'debt_to_equity')::numeric <= :max_de)
        )""")
        p["min_roe"] = min_roe
        p["max_pe"] = max_pe
        p["max_de"] = max_debt_equity
    if min_promoter_pct is not None or max_promoter_pledge is not None:
        where.append("""i.id IN (
            SELECT instrument_id FROM shareholding_patterns
            WHERE quarter_end = (SELECT max(q2.quarter_end) FROM shareholding_patterns q2
                                 WHERE q2.instrument_id=shareholding_patterns.instrument_id)
              AND (:min_pr IS NULL OR promoter_pct >= :min_pr)
              AND (:max_pp IS NULL OR promoter_pledged_pct <= :max_pp)
        )""")
        p["min_pr"] = min_promoter_pct
        p["max_pp"] = max_promoter_pledge
    sql = f"""
    WITH lastz AS (SELECT instrument_id, max(calc_date) AS d FROM sr_zones GROUP BY 1),
    px AS (SELECT DISTINCT ON (instrument_id) instrument_id, close FROM candles WHERE timeframe='1d' ORDER BY instrument_id, ts DESC)
    SELECT * FROM (
      SELECT i.id AS instrument_id, i.symbol, i.exchange, i.sector, i.is_demo, px.close AS price, z.zone_low, z.zone_high,
             z.strength, z.test_count, z.invalidation_level,
             CASE WHEN px.close BETWEEN z.zone_low AND z.zone_high THEN 0
                  ELSE ABS(px.close - CASE WHEN px.close > z.zone_high THEN z.zone_high ELSE z.zone_low END) / px.close * 100 END AS distance_pct,
             (ind.values->>'rsi_14')::numeric AS rsi, (ind.values->>'rel_volume')::numeric AS rel_volume,
             ROW_NUMBER() OVER (PARTITION BY i.id ORDER BY ABS(px.close - (z.zone_low+z.zone_high)/2)) AS rn
      FROM instruments i
      JOIN lastz ON lastz.instrument_id=i.id
      JOIN sr_zones z ON z.instrument_id=i.id AND z.calc_date=lastz.d
      JOIN px ON px.instrument_id=i.id
      LEFT JOIN indicators_daily ind ON ind.instrument_id=i.id AND ind.trade_date=lastz.d
      WHERE {' AND '.join(where)} AND z.strength >= :ms
    ) t WHERE rn=1 AND distance_pct <= :md ORDER BY distance_pct, strength DESC LIMIT :l"""  # noqa: S608
    return [dict(r) for r in db.execute(text(sql), p).mappings().all()]


@router.get("/jobs")
def list_jobs(status: str | None = None, job_type: str | None = None, limit: int = Query(100, ge=1, le=500),
              db: Session = Depends(get_db), _: Principal = Depends(viewer)) -> list[dict]:
    where, p = ["1=1"], {"l": limit}
    if status:
        where.append("status=:s")
        p["s"] = status
    if job_type:
        where.append("job_type=:t")
        p["t"] = job_type
    rows = db.execute(text(f"SELECT id, job_type, entity_id, priority, status, progress, created_at, started_at, completed_at, "  # noqa: S608
                           f"worker_id, retry_count, max_retries, last_error, queue FROM jobs WHERE {' AND '.join(where)} "
                           f"ORDER BY created_at DESC LIMIT :l"), p).mappings().all()
    return [dict(r) for r in rows]


@router.post("/jobs", status_code=201)
def enqueue_job(body: EnqueueIn, request: Request, db: Session = Depends(get_db), p: Principal = Depends(admin)) -> dict:
    jid = jobs.enqueue(db, body.job_type, entity_id=body.entity_id, priority=body.priority, queue=body.queue,
                       input_ref=body.input_ref, dedupe_key=f"manual:{body.job_type}:{body.entity_id}")
    audit(db, p.username, "job_enqueue", body.job_type, request=request)
    return {"job_id": str(jid) if jid else None, "duplicate": jid is None}


@router.post("/jobs/{job_id}/retry")
def retry_job(job_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(admin)) -> dict:
    if not jobs.requeue(db, job_id):
        raise HTTPException(409, "job is not in a retryable terminal state")
    audit(db, p.username, "job_retry", str(job_id))
    return {"ok": True}


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(admin)) -> dict:
    if not jobs.cancel(db, job_id):
        raise HTTPException(409, "job already finished")
    audit(db, p.username, "job_cancel", str(job_id))
    return {"ok": True}


ALLOWED_SETTINGS = {"indicators", "support", "alerts", "schedule", "retention"}


@router.get("/settings")
def get_settings_api(db: Session = Depends(get_db), _: Principal = Depends(viewer)) -> dict:
    return {r.key: r.value for r in db.execute(text("SELECT key, value FROM system_settings"))}


@router.put("/settings/{key}")
def put_setting(key: str, body: SettingIn, request: Request, db: Session = Depends(get_db), p: Principal = Depends(admin)) -> dict:
    """Validated against AppConfig so a bad value can never reach the analytics code."""
    import json

    from common.config import load_app_config
    if key not in ALLOWED_SETTINGS:
        raise HTTPException(422, f"unknown settings section; allowed: {sorted(ALLOWED_SETTINGS)}")
    try:
        load_app_config().merged({key: body.value})
    except Exception as exc:
        raise HTTPException(422, f"invalid value: {str(exc)[:300]}") from exc
    db.execute(text("INSERT INTO system_settings (key, value, updated_by) VALUES (:k, CAST(:v AS jsonb), :u) "
                    "ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=now(), updated_by=EXCLUDED.updated_by"),
               {"k": key, "v": json.dumps(body.value), "u": p.username})
    audit(db, p.username, "setting_update", key, body.value, request)
    return {"ok": True}

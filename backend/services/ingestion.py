"""Instrument sync + idempotent candle ingestion with per-instrument watermarks.

* Candles are upserted in batches (INSERT .. ON CONFLICT DO UPDATE) so re-running is harmless.
* ``ingestion_progress`` holds the watermark (``last_data_date``), so incremental runs only fetch
  the missing tail and the dashboard can show progress / ETA.
* Payload checksum: if the vendor returns byte-identical data, nothing is rewritten.
* Priority 1..7 follows the brief: watchlist, Nifty 50, Next 50, Nifty 200, Nifty 500, other NSE, other BSE.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from common.market_calendar import MarketCalendar
from common.timeutil import IST, utcnow
from providers.base import CandleRecord, InstrumentRecord, MarketDataProvider

log = logging.getLogger("sip.ingest")

INDEX_PRIORITY = {"NIFTY 50": 2, "NIFTY NEXT 50": 3, "NIFTY 200": 4, "NIFTY 500": 5}


def priority_for(rec: InstrumentRecord) -> int:
    best = 7 if rec.exchange == "BSE" else 6
    for idx in rec.indices:
        best = min(best, INDEX_PRIORITY.get(idx.upper(), best))
    return best


def sync_instruments(s: Session, provider: MarketDataProvider) -> dict[str, int]:
    """Upsert instrument master. Same ISIN on NSE+BSE shares one ``companies`` row."""
    created = updated = 0
    for rec in provider.list_instruments():
        company_id = _company_for(s, rec)
        prio = priority_for(rec)
        itype = "INDEX" if rec.sector == "Index" else "EQUITY"
        row = s.execute(
            text(
                """
                INSERT INTO instruments (company_id, exchange, symbol, series, instrument_type, name, isin,
                    security_code, sector, industry, listing_status, trading_status, face_value, listing_date,
                    market_cap_cr, priority, provider, is_demo, last_provider_update)
                VALUES (:cid, :ex, :sym, :ser, :it, :name, :isin, :code, :sec, :ind, :ls, :ts, :fv, :ld, :mc,
                        :prio, :prov, :demo, now())
                ON CONFLICT ON CONSTRAINT uq_instruments_listing DO UPDATE SET
                    name = EXCLUDED.name, isin = COALESCE(EXCLUDED.isin, instruments.isin),
                    security_code = EXCLUDED.security_code, sector = EXCLUDED.sector, industry = EXCLUDED.industry,
                    listing_status = EXCLUDED.listing_status, trading_status = EXCLUDED.trading_status,
                    face_value = EXCLUDED.face_value, market_cap_cr = EXCLUDED.market_cap_cr,
                    priority = LEAST(instruments.priority, EXCLUDED.priority),
                    company_id = COALESCE(instruments.company_id, EXCLUDED.company_id),
                    provider = EXCLUDED.provider, is_demo = EXCLUDED.is_demo, last_provider_update = now()
                RETURNING id, (xmax = 0) AS inserted
                """
            ),
            {"cid": company_id, "ex": rec.exchange, "sym": rec.symbol, "ser": rec.series, "it": itype,
             "name": rec.name, "isin": rec.isin, "code": rec.security_code, "sec": rec.sector,
             "ind": rec.industry, "ls": rec.listing_status, "ts": rec.trading_status, "fv": rec.face_value,
             "ld": rec.listing_date, "mc": rec.market_cap_cr, "prio": prio, "prov": provider.name,
             "demo": provider.is_demo},
        ).one()
        created += 1 if row.inserted else 0
        updated += 0 if row.inserted else 1
        for idx in rec.indices:
            s.execute(
                text("INSERT INTO index_constituents (index_name, instrument_id) VALUES (:i, :id) "
                     "ON CONFLICT ON CONSTRAINT uq_index_member DO NOTHING"),
                {"i": idx, "id": row.id},
            )
    apply_watchlist_priority(s)
    return {"created": created, "updated": updated}


def apply_watchlist_priority(s: Session) -> None:
    s.execute(text("UPDATE instruments SET priority = 1 WHERE id IN (SELECT instrument_id FROM watchlist)"))


def _company_for(s: Session, rec: InstrumentRecord) -> int | None:
    if not rec.isin:
        return None
    cid = s.execute(text("SELECT id FROM companies WHERE primary_isin = :i"), {"i": rec.isin}).scalar()
    if cid:
        return cid
    return s.execute(
        text("INSERT INTO companies (name, primary_isin) VALUES (:n, :i) ON CONFLICT (primary_isin) DO UPDATE "
             "SET name = companies.name RETURNING id"),
        {"n": rec.name, "i": rec.isin},
    ).scalar()


# ------------------------------------------------------------------------------------------- candles
_UPSERT = text(
    """
    INSERT INTO candles (instrument_id, timeframe, ts, open, high, low, close, adj_close, volume, delivery_qty,
                         delivery_pct, trades, open_interest, provider, is_demo, quality)
    VALUES (:instrument_id, :timeframe, :ts, :open, :high, :low, :close, :adj_close, :volume, :delivery_qty,
            :delivery_pct, :trades, :open_interest, :provider, :is_demo, :quality)
    ON CONFLICT (instrument_id, timeframe, ts) DO UPDATE SET
        open = EXCLUDED.open, high = EXCLUDED.high, low = EXCLUDED.low, close = EXCLUDED.close,
        adj_close = EXCLUDED.adj_close, volume = EXCLUDED.volume, delivery_qty = EXCLUDED.delivery_qty,
        delivery_pct = EXCLUDED.delivery_pct, trades = EXCLUDED.trades, provider = EXCLUDED.provider,
        is_demo = EXCLUDED.is_demo, quality = EXCLUDED.quality, retrieved_at = now()
    """
)


def validate_candle(c: CandleRecord) -> str | None:
    """Return a reason string if the candle is structurally impossible (rejected, not stored)."""
    if min(c.open, c.high, c.low, c.close) <= 0:
        return "non-positive price"
    if c.high < c.low:
        return "high < low"
    if not (c.low <= c.open <= c.high and c.low <= c.close <= c.high):
        return "open/close outside high-low range"
    if c.volume < 0:
        return "negative volume"
    return None


def upsert_candles(
    s: Session, instrument_id: int, timeframe: str, candles: list[CandleRecord], provider: str, is_demo: bool,
    batch: int = 500,
) -> tuple[int, int]:
    """Batch upsert. Returns (stored, rejected). Rejected candles are logged as data-quality issues."""
    rows: list[dict[str, Any]] = []
    rejected = 0
    for c in candles:
        why = validate_candle(c)
        if why:
            rejected += 1
            s.execute(
                text("INSERT INTO data_quality_issues (instrument_id, issue_type, ref_date, severity, detail) "
                     "VALUES (:i, 'INVALID_CANDLE', :d, 'ERROR', :t) "
                     "ON CONFLICT ON CONSTRAINT uq_dq_issue DO NOTHING"),
                {"i": instrument_id, "d": c.ts.astimezone(IST).date(), "t": why},
            )
            continue
        rows.append({"instrument_id": instrument_id, "timeframe": timeframe, "ts": c.ts, "open": c.open,
                     "high": c.high, "low": c.low, "close": c.close, "adj_close": c.adj_close or c.close,
                     "volume": c.volume, "delivery_qty": c.delivery_qty, "delivery_pct": c.delivery_pct,
                     "trades": c.trades, "open_interest": c.open_interest, "provider": provider,
                     "is_demo": is_demo, "quality": "OK"})
    for i in range(0, len(rows), batch):
        s.execute(_UPSERT, rows[i : i + batch])
    return len(rows), rejected


def ingest_instrument(
    s: Session, provider: MarketDataProvider, instrument_id: int, exchange: str, symbol: str,
    calendar: MarketCalendar, history_years: int, now: datetime | None = None,
) -> dict[str, Any]:
    """Incremental daily ingestion for one instrument. Safe to call repeatedly (idempotent)."""
    now = now or utcnow()
    end = calendar.last_completed_session(now)
    wm = s.execute(
        text("SELECT last_data_date, payload_checksum FROM ingestion_progress "
             "WHERE instrument_id=:i AND dataset='daily'"), {"i": instrument_id},
    ).first()
    if wm and wm.last_data_date:
        start = wm.last_data_date - timedelta(days=5)  # small overlap heals late corrections
    else:
        start = end - timedelta(days=int(365.25 * history_years))
    s.execute(
        text("INSERT INTO ingestion_progress (instrument_id, dataset, status, last_attempt_at, attempts) "
             "VALUES (:i,'daily','PENDING',now(),1) ON CONFLICT (instrument_id, dataset) DO UPDATE "
             "SET last_attempt_at=now(), attempts = ingestion_progress.attempts + 1"),
        {"i": instrument_id},
    )
    if start > end:
        return {"stored": 0, "skipped": "up-to-date"}
    res = provider.fetch_candles(exchange, symbol, "1d", start, end)
    if wm and wm.payload_checksum == res.checksum:
        _progress_ok(s, instrument_id, wm.last_data_date, res.checksum, 0)
        return {"stored": 0, "skipped": "unchanged"}
    stored, rejected = upsert_candles(s, instrument_id, "1d", res.candles, provider.name, provider.is_demo)
    last = max((c.ts.astimezone(IST).date() for c in res.candles), default=(wm.last_data_date if wm else None))
    _progress_ok(s, instrument_id, last, res.checksum, stored)
    return {"stored": stored, "rejected": rejected, "last_data_date": last}


def _progress_ok(s: Session, instrument_id: int, last: date | None, checksum: str, stored: int) -> None:
    s.execute(
        text("UPDATE ingestion_progress SET status='DONE', last_data_date=:d, last_success_at=now(), "
             "payload_checksum=:c, last_error=NULL, rows_total = rows_total + :n "
             "WHERE instrument_id=:i AND dataset='daily'"),
        {"d": last, "c": checksum, "i": instrument_id, "n": stored},
    )


def record_failure(s: Session, instrument_id: int, error: str) -> None:
    s.execute(
        text("UPDATE ingestion_progress SET status='FAILED', last_error=:e WHERE instrument_id=:i AND dataset='daily'"),
        {"e": error[:500], "i": instrument_id},
    )


def ingestion_summary(s: Session) -> dict[str, Any]:
    """Counts + naive ETA from the observed completion rate in the last hour."""
    r = s.execute(
        text(
            """SELECT count(*) FILTER (WHERE i.instrument_type <> 'INDEX') AS total,
                      count(*) FILTER (WHERE p.status='DONE' AND i.instrument_type <> 'INDEX') AS done,
                      count(*) FILTER (WHERE p.status='FAILED') AS failed,
                      count(*) FILTER (WHERE p.last_success_at > now() - interval '1 hour') AS last_hour
               FROM instruments i LEFT JOIN ingestion_progress p ON p.instrument_id = i.id AND p.dataset='daily'
               WHERE i.listing_status='LISTED'"""
        )
    ).one()
    remaining = max(r.total - r.done, 0)
    eta_h = (remaining / r.last_hour) if r.last_hour else None
    return {"total": r.total, "done": r.done, "failed": r.failed, "remaining": remaining,
            "rate_per_hour": r.last_hour, "eta_hours": round(eta_h, 1) if eta_h is not None else None}

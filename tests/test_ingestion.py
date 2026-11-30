from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import text

from backend.services import ingestion
from common.timeutil import IST
from providers.base import CandleRecord
from providers.demo import DemoProvider

NOW = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)  # a Tuesday, after the 20:00? no: 17:30 IST -> market closed


def _prov(calendar):
    return DemoProvider(calendar, calendar.last_completed_session(NOW))


def test_sync_instruments_idempotent_and_priorities(session, calendar):
    p = _prov(calendar)
    r1 = ingestion.sync_instruments(session, p)
    session.commit()
    r2 = ingestion.sync_instruments(session, p)
    session.commit()
    assert r1["created"] == 37 and r2["created"] == 0 and r2["updated"] == 37
    pr = dict(session.execute(text("SELECT symbol || ':' || exchange, priority FROM instruments")).all())
    assert pr["TCS:NSE"] == 2 and pr["DMART:NSE"] == 3 and pr["MPHASIS:NSE"] == 4 and pr["CESC:NSE"] == 5
    assert pr["TRIDENT:NSE"] == 6 and pr["TCS:BSE"] == 7 and pr["RAILTEL:NSE"] == 6
    # NSE+BSE listing of the same ISIN share one company
    assert session.execute(text("SELECT count(DISTINCT company_id) FROM instruments WHERE symbol IN ('TCS')")).scalar() == 1
    assert session.execute(text("SELECT count(*) FROM instruments WHERE is_demo")).scalar() == 37


def test_watchlist_priority_overrides(session, calendar):
    ingestion.sync_instruments(session, _prov(calendar))
    iid = session.execute(text("SELECT id FROM instruments WHERE symbol='RAILTEL'")).scalar()
    session.execute(text("INSERT INTO watchlist (instrument_id) VALUES (:i)"), {"i": iid})
    ingestion.apply_watchlist_priority(session)
    session.commit()
    assert session.execute(text("SELECT priority FROM instruments WHERE id=:i"), {"i": iid}).scalar() == 1


def test_candle_ingest_idempotent_incremental(session, calendar):
    p = _prov(calendar)
    ingestion.sync_instruments(session, p)
    iid = session.execute(text("SELECT id FROM instruments WHERE symbol='TCS' AND exchange='NSE'")).scalar()
    r1 = ingestion.ingest_instrument(session, p, iid, "NSE", "TCS", calendar, 2, NOW)
    session.commit()
    n1 = session.execute(text("SELECT count(*) FROM candles WHERE instrument_id=:i"), {"i": iid}).scalar()
    r2 = ingestion.ingest_instrument(session, p, iid, "NSE", "TCS", calendar, 2, NOW)
    session.commit()
    n2 = session.execute(text("SELECT count(*) FROM candles WHERE instrument_id=:i"), {"i": iid}).scalar()
    assert r1["stored"] > 400 and n1 == n2  # no duplicates
    assert r2.get("skipped") in ("unchanged", None) or r2["stored"] <= 10
    prog = session.execute(text("SELECT status, last_data_date FROM ingestion_progress WHERE instrument_id=:i"), {"i": iid}).one()
    assert prog.status == "DONE" and prog.last_data_date == calendar.last_completed_session(NOW)
    assert session.execute(text("SELECT bool_and(is_demo) FROM candles")).scalar() is True


def test_invalid_candles_rejected_and_logged(session, calendar):
    p = _prov(calendar)
    ingestion.sync_instruments(session, p)
    iid = session.execute(text("SELECT id FROM instruments WHERE symbol='TCS' AND exchange='NSE'")).scalar()
    ts = datetime(2026, 11, 20, tzinfo=IST).astimezone(UTC)
    bad = CandleRecord(ts, Decimal(100), Decimal(90), Decimal(95), Decimal(98), 10)  # high < low
    good = CandleRecord(ts.replace(day=19), Decimal(100), Decimal(105), Decimal(99), Decimal(104), 10)
    stored, rejected = ingestion.upsert_candles(session, iid, "1d", [bad, good], "demo", True)
    session.commit()
    assert (stored, rejected) == (1, 1)
    assert session.execute(text("SELECT count(*) FROM data_quality_issues WHERE issue_type='INVALID_CANDLE'")).scalar() == 1


def test_upsert_updates_corrected_candle(session, calendar):
    p = _prov(calendar)
    ingestion.sync_instruments(session, p)
    iid = session.execute(text("SELECT id FROM instruments LIMIT 1")).scalar()
    ts = datetime(2026, 11, 20, tzinfo=IST).astimezone(UTC)
    ingestion.upsert_candles(session, iid, "1d", [CandleRecord(ts, Decimal(100), Decimal(105), Decimal(99), Decimal(104), 10)], "demo", True)
    ingestion.upsert_candles(session, iid, "1d", [CandleRecord(ts, Decimal(100), Decimal(105), Decimal(99), Decimal(103), 12)], "demo", True)
    session.commit()
    rows = session.execute(text("SELECT close, volume FROM candles WHERE instrument_id=:i"), {"i": iid}).all()
    assert len(rows) == 1 and rows[0].close == Decimal("103.0000") and rows[0].volume == 12


def test_ingestion_summary(session, calendar):
    p = _prov(calendar)
    ingestion.sync_instruments(session, p)
    iid = session.execute(text("SELECT id FROM instruments WHERE symbol='TCS' AND exchange='NSE'")).scalar()
    ingestion.ingest_instrument(session, p, iid, "NSE", "TCS", calendar, 1, NOW)
    session.commit()
    s = ingestion.ingestion_summary(session)
    assert s["done"] == 1 and s["total"] == 36 and s["remaining"] == 35 and s["eta_hours"] is not None

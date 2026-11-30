"""Data-quality scan: missing candles, outliers, stale data, corporate-action discontinuities."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

from common.config import AppConfig
from common.market_calendar import MarketCalendar


def _issue(s: Session, iid: int, typ: str, ref, sev: str, detail: str) -> int:
    r = s.execute(
        text("INSERT INTO data_quality_issues (instrument_id, issue_type, ref_date, severity, detail) "
             "VALUES (:i,:t,:d,:s,:x) ON CONFLICT ON CONSTRAINT uq_dq_issue DO NOTHING RETURNING id"),
        {"i": iid, "t": typ, "d": ref, "s": sev, "x": detail})
    return 1 if r.first() else 0


def scan_instrument(s: Session, iid: int, calendar: MarketCalendar, cfg: AppConfig, days: int = 400) -> int:
    rows = s.execute(
        text("SELECT (ts AT TIME ZONE 'Asia/Kolkata')::date AS d, close FROM candles "
             "WHERE instrument_id=:i AND timeframe='1d' ORDER BY ts DESC LIMIT :n"), {"i": iid, "n": days}).all()
    if len(rows) < 2:
        return 0
    rows = rows[::-1]
    have = {r.d for r in rows}
    found = 0
    for d in calendar.trading_days(rows[0].d, rows[-1].d):
        if d not in have:
            found += _issue(s, iid, "MISSING_CANDLE", d, "WARN", "no daily candle on a trading day")
    prev = None
    for r in rows:
        if prev is not None and prev > 0:
            chg = float(r.close / prev - 1)
            if abs(chg) > 0.25:  # >25% daily move: outlier OR unadjusted corporate action
                found += _issue(s, iid, "OUTLIER", r.d, "WARN", f"daily move {chg * 100:.1f}% (check corporate actions)")
        prev = r.close
    last = rows[-1].d
    if last < calendar.last_completed_session() - timedelta(days=0) and not calendar.is_market_open():
        found += _issue(s, iid, "STALE", calendar.last_completed_session(), "WARN",
                        f"latest candle {last} is older than last completed session")
    return found


def dq_summary(s: Session) -> list[dict]:
    return [dict(r) for r in s.execute(
        text("SELECT issue_type, severity, count(*) AS n FROM data_quality_issues WHERE resolved_at IS NULL "
             "GROUP BY 1,2 ORDER BY n DESC")).mappings()]

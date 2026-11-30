"""Phase 2 fundamentals ingestion and query services."""

from __future__ import annotations

import json
import logging
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from analytics.fundamentals import RATIO_VERSION, compute_ratios

log = logging.getLogger("sip.fundamentals")


# ── helpers ──────────────────────────────────────────────────────────────────
def _json(v: Any) -> str:
    return json.dumps(v, default=str)


def _upsert_statement(s: Session, instrument_id: int, row: dict[str, Any], is_demo: bool) -> None:
    s.execute(
        text("""
        INSERT INTO financial_statements
            (instrument_id, period_end, period_type, standalone, result_type,
             sector_template, currency, unit, data, source, source_url,
             source_publication_date, confidence, is_demo, provider)
        VALUES
            (:iid, :pe, :pt, :sa, :rt, :st, 'INR', 'cr',
             CAST(:data AS jsonb), :src, :url, :spd, :conf, :demo, :prov)
        ON CONFLICT ON CONSTRAINT uq_fin_stmt_period DO UPDATE SET
            data                  = EXCLUDED.data,
            result_type           = EXCLUDED.result_type,
            sector_template       = EXCLUDED.sector_template,
            source                = EXCLUDED.source,
            source_url            = EXCLUDED.source_url,
            source_publication_date = EXCLUDED.source_publication_date,
            confidence            = EXCLUDED.confidence,
            is_demo               = EXCLUDED.is_demo,
            provider              = EXCLUDED.provider,
            retrieved_at          = now()
        """),
        {
            "iid": instrument_id,
            "pe": row["period_end"],
            "pt": row["period_type"],
            "sa": row.get("standalone", True),
            "rt": row.get("result_type", "unaudited"),
            "st": row.get("sector_template", "generic"),
            "data": _json(row["data"]),
            "src": row.get("source"),
            "url": row.get("source_url"),
            "spd": row.get("source_publication_date"),
            "conf": row.get("confidence", "medium"),
            "demo": is_demo,
            "prov": row.get("provider", "demo" if is_demo else None),
        },
    )


def _upsert_ratio(s: Session, instrument_id: int, period_end: date,
                  period_type: str, standalone: bool, ratios: dict, is_demo: bool) -> None:
    s.execute(
        text("""
        INSERT INTO financial_ratios
            (instrument_id, period_end, period_type, standalone, ratios, algo_version, is_demo)
        VALUES (:iid, :pe, :pt, :sa, CAST(:r AS jsonb), :av, :demo)
        ON CONFLICT ON CONSTRAINT uq_fin_ratio_period DO UPDATE SET
            ratios = EXCLUDED.ratios, algo_version = EXCLUDED.algo_version,
            computed_at = now(), is_demo = EXCLUDED.is_demo
        """),
        {"iid": instrument_id, "pe": period_end, "pt": period_type,
         "sa": standalone, "r": _json(ratios), "av": RATIO_VERSION, "demo": is_demo},
    )


# ── ingestion ─────────────────────────────────────────────────────────────────
def ingest_statements(
    s: Session,
    instrument_id: int,
    statements: list[dict[str, Any]],
    is_demo: bool,
    price: Decimal | None = None,
    shares: Decimal | None = None,
) -> dict[str, int]:
    stored = 0
    for row in statements:
        _upsert_statement(s, instrument_id, row, is_demo)
        ratios = compute_ratios(
            row["data"],
            price=price,
            shares_outstanding=shares,
            sector_template=row.get("sector_template", "generic"),
        )
        _upsert_ratio(s, instrument_id, row["period_end"], row["period_type"],
                      row.get("standalone", True), ratios, is_demo)
        stored += 1
    return {"stored": stored}


def ingest_shareholding(
    s: Session, instrument_id: int, rows: list[dict[str, Any]], is_demo: bool
) -> int:
    n = 0
    for row in rows:
        s.execute(
            text("""
            INSERT INTO shareholding_patterns
                (instrument_id, quarter_end, promoter_pct, promoter_pledged_pct,
                 fii_fpi_pct, dii_pct, mutual_fund_pct, public_pct, source, is_demo)
            VALUES (:iid,:qe,:pr,:pp,:fi,:di,:mf,:pu,:src,:demo)
            ON CONFLICT ON CONSTRAINT uq_shareholding_quarter DO UPDATE SET
                promoter_pct=EXCLUDED.promoter_pct,
                promoter_pledged_pct=EXCLUDED.promoter_pledged_pct,
                fii_fpi_pct=EXCLUDED.fii_fpi_pct, dii_pct=EXCLUDED.dii_pct,
                mutual_fund_pct=EXCLUDED.mutual_fund_pct, public_pct=EXCLUDED.public_pct,
                source=EXCLUDED.source, is_demo=EXCLUDED.is_demo, retrieved_at=now()
            """),
            {"iid": instrument_id, "qe": row["quarter_end"],
             "pr": row.get("promoter_pct"), "pp": row.get("promoter_pledged_pct"),
             "fi": row.get("fii_fpi_pct"), "di": row.get("dii_pct"),
             "mf": row.get("mutual_fund_pct"), "pu": row.get("public_pct"),
             "src": row.get("source"), "demo": is_demo},
        )
        n += 1
    return n


def ingest_dividends(
    s: Session, instrument_id: int, rows: list[dict[str, Any]], is_demo: bool
) -> int:
    n = 0
    for row in rows:
        s.execute(
            text("""
            INSERT INTO dividend_events
                (instrument_id, dividend_type, amount_per_share, ex_date, record_date,
                 payment_date, announcement_date, status, fiscal_year, source, is_demo)
            VALUES (:iid,:dt,:amt,:ex,:rec,:pay,:ann,:st,:fy,:src,:demo)
            ON CONFLICT ON CONSTRAINT uq_dividend_event DO UPDATE SET
                amount_per_share=EXCLUDED.amount_per_share,
                record_date=EXCLUDED.record_date, payment_date=EXCLUDED.payment_date,
                announcement_date=EXCLUDED.announcement_date, status=EXCLUDED.status,
                fiscal_year=EXCLUDED.fiscal_year, source=EXCLUDED.source,
                is_demo=EXCLUDED.is_demo, retrieved_at=now()
            """),
            {"iid": instrument_id, "dt": row["dividend_type"],
             "amt": row["amount_per_share"], "ex": row.get("ex_date"),
             "rec": row.get("record_date"), "pay": row.get("payment_date"),
             "ann": row.get("announcement_date"), "st": row.get("status", "COMPLETED"),
             "fy": row.get("fiscal_year"), "src": row.get("source"), "demo": is_demo},
        )
        n += 1
    return n


# ── queries ───────────────────────────────────────────────────────────────────
def get_statements(
    s: Session, instrument_id: int, period_type: str = "annual",
    standalone: bool = True, limit: int = 12,
) -> list[dict[str, Any]]:
    rows = s.execute(
        text("""SELECT period_end, period_type, standalone, result_type, sector_template,
                       currency, unit, data, source, source_url, confidence, verified, is_demo
               FROM financial_statements
               WHERE instrument_id=:i AND period_type=:pt AND standalone=:sa
               ORDER BY period_end DESC LIMIT :n"""),
        {"i": instrument_id, "pt": period_type, "sa": standalone, "n": limit},
    ).mappings().all()
    return [dict(r) for r in rows]


def get_ratios(
    s: Session, instrument_id: int, period_type: str = "annual",
    standalone: bool = True, limit: int = 12,
) -> list[dict[str, Any]]:
    rows = s.execute(
        text("""SELECT period_end, period_type, standalone, ratios, algo_version, is_demo
               FROM financial_ratios
               WHERE instrument_id=:i AND period_type=:pt AND standalone=:sa
               ORDER BY period_end DESC LIMIT :n"""),
        {"i": instrument_id, "pt": period_type, "sa": standalone, "n": limit},
    ).mappings().all()
    return [dict(r) for r in rows]


def get_latest_ratios(s: Session, instrument_id: int, standalone: bool = True) -> dict[str, Any]:
    r = s.execute(
        text("""SELECT ratios, period_end, algo_version, is_demo
               FROM financial_ratios
               WHERE instrument_id=:i AND period_type='annual' AND standalone=:sa
               ORDER BY period_end DESC LIMIT 1"""),
        {"i": instrument_id, "sa": standalone},
    ).mappings().first()
    return dict(r) if r else {}


def get_shareholding(s: Session, instrument_id: int, limit: int = 12) -> list[dict[str, Any]]:
    rows = s.execute(
        text("""SELECT quarter_end, promoter_pct, promoter_pledged_pct, fii_fpi_pct,
                       dii_pct, mutual_fund_pct, public_pct, source, is_demo
               FROM shareholding_patterns WHERE instrument_id=:i
               ORDER BY quarter_end DESC LIMIT :n"""),
        {"i": instrument_id, "n": limit},
    ).mappings().all()
    return [dict(r) for r in rows]


def get_dividends(s: Session, instrument_id: int, limit: int = 20) -> list[dict[str, Any]]:
    rows = s.execute(
        text("""SELECT dividend_type, amount_per_share, ex_date, record_date,
                       payment_date, announcement_date, status, fiscal_year, is_demo
               FROM dividend_events WHERE instrument_id=:i
               ORDER BY ex_date DESC NULLS LAST LIMIT :n"""),
        {"i": instrument_id, "n": limit},
    ).mappings().all()
    return [dict(r) for r in rows]


def upcoming_dividends(s: Session, days: int = 30) -> list[dict[str, Any]]:
    rows = s.execute(
        text("""SELECT i.symbol, i.exchange, d.dividend_type, d.amount_per_share,
                       d.ex_date, d.record_date, d.payment_date, d.status, d.is_demo
               FROM dividend_events d JOIN instruments i ON i.id=d.instrument_id
               WHERE d.ex_date BETWEEN current_date AND current_date + :days
                 AND d.status NOT IN ('CANCELLED','REVISED')
               ORDER BY d.ex_date"""),
        {"days": days},
    ).mappings().all()
    return [dict(r) for r in rows]


def sector_snapshot(s: Session, sector: str) -> dict[str, Any] | None:
    r = s.execute(
        text("""SELECT * FROM sector_snapshots WHERE sector=:sec
               ORDER BY snap_date DESC LIMIT 1"""),
        {"sec": sector},
    ).mappings().first()
    return dict(r) if r else None


def compute_sector_snapshot(s: Session, sector: str) -> dict[str, Any]:
    """Aggregate latest ratios for all instruments in a sector."""
    rows = s.execute(
        text("""
        SELECT r.ratios
        FROM financial_ratios r
        JOIN instruments i ON i.id=r.instrument_id
        WHERE i.sector=:sec AND r.period_type='annual' AND r.standalone=true
          AND r.period_end = (
              SELECT max(r2.period_end) FROM financial_ratios r2
              WHERE r2.instrument_id=r.instrument_id AND r2.period_type='annual'
          )
        """),
        {"sec": sector},
    ).all()
    if not rows:
        return {}
    import statistics
    def med(key):
        vals = [float(r.ratios[key]) for r in rows if r.ratios and r.ratios.get(key) is not None]
        return round(statistics.median(vals), 4) if vals else None

    # breadth from candles
    breadth = s.execute(
        text("""
        SELECT
          count(*) FILTER (WHERE c.close > ind.sma50)::float / nullif(count(*),0) * 100 AS above_50dma,
          count(*) FILTER (WHERE c.close > ind.sma200)::float / nullif(count(*),0) * 100 AS above_200dma
        FROM instruments i
        JOIN LATERAL (
            SELECT close FROM candles WHERE instrument_id=i.id AND timeframe='1d'
            ORDER BY ts DESC LIMIT 1
        ) c ON true
        JOIN LATERAL (
            SELECT (values->>'sma_50')::numeric AS sma50,
                   (values->>'sma_200')::numeric AS sma200
            FROM indicators_daily WHERE instrument_id=i.id
            ORDER BY trade_date DESC LIMIT 1
        ) ind ON true
        WHERE i.sector=:sec AND i.listing_status='LISTED'
        """),
        {"sec": sector},
    ).first()

    return {
        "sector": sector,
        "snap_date": date.today(),
        "constituent_count": len(rows),
        "median_pe": med("pe"),
        "median_pb": med("pb"),
        "median_roe": med("roe"),
        "median_roce": med("roce"),
        "above_50dma_pct": round(breadth.above_50dma, 1) if breadth and breadth.above_50dma else None,
        "above_200dma_pct": round(breadth.above_200dma, 1) if breadth and breadth.above_200dma else None,
    }


def upsert_sector_snapshot(s: Session, snap: dict[str, Any]) -> None:
    s.execute(
        text("""
        INSERT INTO sector_snapshots
            (sector, snap_date, constituent_count, median_pe, median_pb,
             median_roe, median_roce, above_50dma_pct, above_200dma_pct)
        VALUES (:sec,:sd,:cc,:pe,:pb,:roe,:roce,:a50,:a200)
        ON CONFLICT ON CONSTRAINT uq_sector_snapshot DO UPDATE SET
            constituent_count=EXCLUDED.constituent_count,
            median_pe=EXCLUDED.median_pe, median_pb=EXCLUDED.median_pb,
            median_roe=EXCLUDED.median_roe, median_roce=EXCLUDED.median_roce,
            above_50dma_pct=EXCLUDED.above_50dma_pct,
            above_200dma_pct=EXCLUDED.above_200dma_pct, computed_at=now()
        """),
        {"sec": snap["sector"], "sd": snap["snap_date"],
         "cc": snap.get("constituent_count", 0),
         "pe": snap.get("median_pe"), "pb": snap.get("median_pb"),
         "roe": snap.get("median_roe"), "roce": snap.get("median_roce"),
         "a50": snap.get("above_50dma_pct"), "a200": snap.get("above_200dma_pct")},
    )

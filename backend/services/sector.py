"""Sector intelligence service: compute sector performance, breadth, valuation, top constituents."""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

log = logging.getLogger("sip.sector")


def get_sector_intelligence(s: Session, sector: str) -> dict[str, Any]:
    """Return sector snapshot + breadth + valuation + top constituents."""
    # Latest snapshot
    snap = s.execute(
        text("""
            SELECT sector, snap_date, constituent_count,
                   above_50dma_pct, above_200dma_pct,
                   median_pe, median_pb, median_roe, median_roce,
                   perf_1m_pct, perf_3m_pct, perf_6m_pct, perf_1y_pct,
                   perf_vs_nifty_1y_pct, detail
            FROM sector_snapshots
            WHERE sector = :sec
            ORDER BY snap_date DESC
            LIMIT 1
        """),
        {"sec": sector},
    ).mappings().first()

    # Top 5 constituents by market cap
    constituents = s.execute(
        text("""
            SELECT i.symbol, i.name, i.market_cap_cr, i.industry
            FROM instruments i
            WHERE i.sector = :sec
              AND i.listing_status = 'LISTED'
              AND i.instrument_type = 'EQUITY'
              AND i.market_cap_cr IS NOT NULL
            ORDER BY i.market_cap_cr DESC
            LIMIT 5
        """),
        {"sec": sector},
    ).mappings().all()

    # Sector intelligence metrics
    intel_rows = s.execute(
        text("""
            SELECT metric_name, metric_value, unit, geography,
                   reference_period, source, update_date, confidence, notes
            FROM sector_intelligence
            WHERE sector = :sec
            ORDER BY update_date DESC NULLS LAST
        """),
        {"sec": sector},
    ).mappings().all()

    return {
        "sector": sector,
        "snapshot": dict(snap) if snap else None,
        "top_constituents": [dict(r) for r in constituents],
        "intelligence_metrics": [dict(r) for r in intel_rows],
    }


def list_sectors(s: Session) -> list[str]:
    rows = s.execute(
        text("""
            SELECT DISTINCT sector FROM instruments
            WHERE sector IS NOT NULL AND listing_status='LISTED'
            ORDER BY sector
        """)
    ).scalars().all()
    return list(rows)


def upsert_sector_intelligence(
    s: Session,
    sector: str,
    metric_name: str,
    metric_value: str | None,
    *,
    industry: str | None = None,
    unit: str | None = None,
    geography: str = "India",
    reference_period: str | None = None,
    source: str | None = None,
    update_date: date | None = None,
    confidence: str = "medium",
    notes: str | None = None,
) -> None:
    s.execute(
        text("""
            INSERT INTO sector_intelligence
              (sector, industry, metric_name, metric_value, unit, geography,
               reference_period, source, update_date, confidence, notes)
            VALUES
              (:sec, :ind, :mn, :mv, :unit, :geo, :rp, :src, :ud, :conf, :notes)
            ON CONFLICT (sector, industry, metric_name, reference_period)
            DO UPDATE SET
              metric_value = EXCLUDED.metric_value,
              unit = EXCLUDED.unit,
              geography = EXCLUDED.geography,
              source = EXCLUDED.source,
              update_date = EXCLUDED.update_date,
              confidence = EXCLUDED.confidence,
              notes = EXCLUDED.notes
        """),
        dict(sec=sector, ind=industry, mn=metric_name, mv=metric_value,
             unit=unit, geo=geography, rp=reference_period, src=source,
             ud=update_date, conf=confidence, notes=notes),
    )

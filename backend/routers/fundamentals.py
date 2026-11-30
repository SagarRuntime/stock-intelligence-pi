"""Phase 2 API routes: financials, ratios, shareholding, dividends, sector snapshots."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from backend.deps import get_db, viewer
from backend.services.fundamentals import (
    get_dividends,
    get_latest_ratios,
    get_ratios,
    get_shareholding,
    get_statements,
    sector_snapshot,
    upcoming_dividends,
)

router = APIRouter(prefix="/api", tags=["fundamentals"])


@router.get("/instruments/{instrument_id}/statements")
def statements(
    instrument_id: int,
    period_type: str = Query("annual", pattern="^(annual|quarterly)$"),
    standalone: bool = True,
    limit: int = Query(12, ge=1, le=40),
    db: Session = Depends(get_db),
    _=Depends(viewer),
) -> list[dict]:
    return get_statements(db, instrument_id, period_type, standalone, limit)


@router.get("/instruments/{instrument_id}/ratios")
def ratios(
    instrument_id: int,
    period_type: str = Query("annual", pattern="^(annual|quarterly)$"),
    standalone: bool = True,
    limit: int = Query(12, ge=1, le=40),
    db: Session = Depends(get_db),
    _=Depends(viewer),
) -> list[dict]:
    return get_ratios(db, instrument_id, period_type, standalone, limit)


@router.get("/instruments/{instrument_id}/ratios/latest")
def latest_ratios(
    instrument_id: int,
    standalone: bool = True,
    db: Session = Depends(get_db),
    _=Depends(viewer),
) -> dict:
    return get_latest_ratios(db, instrument_id, standalone)


@router.get("/instruments/{instrument_id}/shareholding")
def shareholding(
    instrument_id: int,
    limit: int = Query(12, ge=1, le=40),
    db: Session = Depends(get_db),
    _=Depends(viewer),
) -> list[dict]:
    return get_shareholding(db, instrument_id, limit)


@router.get("/instruments/{instrument_id}/dividends")
def dividends(
    instrument_id: int,
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    _=Depends(viewer),
) -> list[dict]:
    return get_dividends(db, instrument_id, limit)


@router.get("/dividends/upcoming")
def div_upcoming(
    days: int = Query(30, ge=1, le=180),
    db: Session = Depends(get_db),
    _=Depends(viewer),
) -> list[dict]:
    return upcoming_dividends(db, days)


@router.get("/sectors/{sector}/snapshot")
def sector_snap(
    sector: str,
    db: Session = Depends(get_db),
    _=Depends(viewer),
) -> dict:
    return sector_snapshot(db, sector) or {}


@router.get("/sectors")
def list_sectors(
    db: Session = Depends(get_db),
    _=Depends(viewer),
) -> list[str]:
    from sqlalchemy import text
    rows = db.execute(
        text("SELECT DISTINCT sector FROM instruments WHERE sector IS NOT NULL AND listing_status='LISTED' ORDER BY 1")
    ).scalars().all()
    return list(rows)

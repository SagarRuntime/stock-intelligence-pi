"""Phase 3+4 API routes: documents, facts, customer-suppliers, outcomes, performance, backtest."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from backend.deps import get_db, viewer
from backend.services.documents import (
    list_customer_suppliers,
    list_documents,
    list_facts,
)
from backend.services.outcomes import (
    aggregate_performance,
    get_alert_outcomes,
)
from backend.services.sector import get_sector_intelligence

router = APIRouter(prefix="/api", tags=["intelligence"])


# ── Documents ─────────────────────────────────────────────────────────────────

@router.get("/documents/{instrument_id}")
def get_documents(
    instrument_id: int,
    db: Session = Depends(get_db),
    _=Depends(viewer),
) -> dict:
    return {"items": list_documents(db, instrument_id)}


# ── Facts ─────────────────────────────────────────────────────────────────────

@router.get("/facts/{instrument_id}")
def get_facts(
    instrument_id: int,
    fact_type: str | None = None,
    db: Session = Depends(get_db),
    _=Depends(viewer),
) -> dict:
    return {"items": list_facts(db, instrument_id, fact_type)}


# ── Customer / Supplier ───────────────────────────────────────────────────────

@router.get("/customers-suppliers/{instrument_id}")
def get_customers_suppliers(
    instrument_id: int,
    db: Session = Depends(get_db),
    _=Depends(viewer),
) -> dict:
    return {"items": list_customer_suppliers(db, instrument_id)}


# ── Sector intelligence ───────────────────────────────────────────────────────

@router.get("/sectors/{sector}/intelligence")
def sector_intelligence(
    sector: str,
    db: Session = Depends(get_db),
    _=Depends(viewer),
) -> dict:
    return get_sector_intelligence(db, sector)


# ── Alert outcomes (Phase 4) ──────────────────────────────────────────────────

@router.get("/alerts/{alert_id}/outcomes")
def alert_outcomes(
    alert_id: str,
    db: Session = Depends(get_db),
    _=Depends(viewer),
) -> dict:
    return {"items": get_alert_outcomes(db, alert_id)}


@router.get("/performance")
def performance_stats(
    db: Session = Depends(get_db),
    _=Depends(viewer),
) -> dict:
    return aggregate_performance(db)

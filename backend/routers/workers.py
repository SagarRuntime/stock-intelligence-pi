"""Endpoints used by the tower worker and for document/fact/outcome management.

Phase 1: heartbeat only.
Phase 3: job claim/renew/complete, document CRUD, facts, customer-suppliers.
Phase 4: alert outcomes, performance aggregation, backtest.
"""

from __future__ import annotations

import json
import uuid
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.deps import Principal, get_db, require_role
from backend.services import jobs as job_svc
from backend.services.documents import (
    generate_demo_intelligence,
    list_customer_suppliers,
    list_documents,
    list_facts,
    store_customer_supplier,
    store_fact,
    upsert_document,
)
from backend.services.outcomes import (
    aggregate_performance,
    get_alert_outcomes,
)

router = APIRouter(prefix="/api/worker", tags=["worker"])
worker_or_admin = require_role("worker", "admin")
viewer_or_above = require_role("viewer", "worker", "admin")


# ── Heartbeat ─────────────────────────────────────────────────────────────────

class Heartbeat(BaseModel):
    worker_id: str = Field(pattern=r"^[A-Za-z0-9_.-]{3,80}$")
    kind: str = Field(default="tower", pattern=r"^(tower|pi)$")
    host: str | None = Field(default=None, max_length=120)
    version: str | None = Field(default=None, max_length=40)
    capabilities: dict = Field(default_factory=dict)


@router.post("/heartbeat")
def heartbeat(
    body: Heartbeat,
    db: Session = Depends(get_db),
    _: Principal = Depends(worker_or_admin),
) -> dict:
    db.execute(
        text("""INSERT INTO worker_heartbeats (worker_id, kind, host, version, capabilities)
                VALUES (:w,:k,:h,:v,CAST(:c AS jsonb))
                ON CONFLICT (worker_id) DO UPDATE SET last_seen=now(), host=EXCLUDED.host,
                  version=EXCLUDED.version, capabilities=EXCLUDED.capabilities"""),
        {"w": body.worker_id, "k": body.kind, "h": body.host,
         "v": body.version, "c": json.dumps(body.capabilities)},
    )
    return {"ok": True}


# ── Job queue endpoints ───────────────────────────────────────────────────────

class ClaimIn(BaseModel):
    worker_id: str = Field(pattern=r"^[A-Za-z0-9_.-]{3,80}$")
    lease_seconds: int = Field(default=120, ge=30, le=3600)
    limit: int = Field(default=1, ge=1, le=5)


class CompleteIn(BaseModel):
    worker_id: str
    output: dict[str, Any] = Field(default_factory=dict)


class FailIn(BaseModel):
    worker_id: str
    error: str = Field(max_length=2000)


class RenewIn(BaseModel):
    worker_id: str
    lease_seconds: int = Field(default=120, ge=30, le=3600)


@router.get("/jobs")
def list_tower_jobs(
    limit: int = 10,
    db: Session = Depends(get_db),
    _: Principal = Depends(worker_or_admin),
) -> dict:
    """List claimable tower jobs (status=pending/retry, queue=tower)."""
    rows = db.execute(
        text("""
            SELECT id, job_type, entity_id, priority, status, created_at, available_at, input_ref
            FROM jobs
            WHERE queue='tower' AND status IN ('pending','retry') AND available_at <= now()
            ORDER BY priority, available_at
            LIMIT :lim
        """),
        {"lim": limit},
    ).mappings().all()
    return {"items": [dict(r) for r in rows]}


@router.post("/jobs/{job_id}/claim")
def claim_job(
    job_id: str,
    body: ClaimIn,
    db: Session = Depends(get_db),
    _: Principal = Depends(worker_or_admin),
) -> dict:
    """Claim a specific tower job by id."""
    try:
        jid = uuid.UUID(job_id)
    except ValueError:
        raise HTTPException(400, "invalid job id") from None
    rows = db.execute(
        text("""
            UPDATE jobs SET status='leased', worker_id=:w,
                   lease_expires_at=now() + make_interval(secs => :lease)
            WHERE id=:id AND status IN ('pending','retry') AND queue='tower'
            RETURNING id, job_type, entity_id, priority, retry_count, max_retries, input_ref, algo_version
        """),
        {"w": body.worker_id, "lease": body.lease_seconds, "id": jid},
    ).mappings().all()
    if not rows:
        raise HTTPException(409, "job not available or already claimed")
    db.commit()
    return dict(rows[0])


@router.post("/jobs/{job_id}/complete")
def complete_job(
    job_id: str,
    body: CompleteIn,
    db: Session = Depends(get_db),
    _: Principal = Depends(worker_or_admin),
) -> dict:
    try:
        jid = uuid.UUID(job_id)
    except ValueError:
        raise HTTPException(400, "invalid job id") from None
    ok = job_svc.complete(db, jid, body.worker_id, body.output)
    if not ok:
        raise HTTPException(409, "job not owned by this worker or already completed")
    db.commit()
    return {"ok": True}


@router.post("/jobs/{job_id}/fail")
def fail_job(
    job_id: str,
    body: FailIn,
    db: Session = Depends(get_db),
    _: Principal = Depends(worker_or_admin),
) -> dict:
    try:
        jid = uuid.UUID(job_id)
    except ValueError:
        raise HTTPException(400, "invalid job id") from None
    job_svc.fail(db, jid, body.worker_id, body.error)
    db.commit()
    return {"ok": True}


@router.post("/jobs/{job_id}/renew")
def renew_job(
    job_id: str,
    body: RenewIn,
    db: Session = Depends(get_db),
    _: Principal = Depends(worker_or_admin),
) -> dict:
    try:
        jid = uuid.UUID(job_id)
    except ValueError:
        raise HTTPException(400, "invalid job id") from None
    ok = job_svc.renew_lease(db, jid, body.worker_id, body.lease_seconds)
    if not ok:
        raise HTTPException(409, "job not owned by this worker")
    db.commit()
    return {"ok": True}


# ── Document endpoints ────────────────────────────────────────────────────────

class DocumentIn(BaseModel):
    instrument_id: int | None = None
    company_id: int | None = None
    doc_type: str = Field(pattern=r"^(annual_report|presentation|transcript|announcement|credit_rating)$")
    title: str = Field(max_length=500)
    source_url: str | None = None
    file_path: str | None = None
    file_hash: str | None = None
    pages: int | None = None
    published_date: date | None = None
    fiscal_year: str | None = None
    ocr_required: bool = False
    is_demo: bool = False


@router.post("/documents")
def create_document(
    body: DocumentIn,
    db: Session = Depends(get_db),
    _: Principal = Depends(worker_or_admin),
) -> dict:
    doc_id = upsert_document(
        db,
        body.instrument_id,
        body.company_id,
        body.doc_type,
        body.title,
        source_url=body.source_url,
        file_path=body.file_path,
        file_hash=body.file_hash,
        pages=body.pages,
        published_date=body.published_date,
        fiscal_year=body.fiscal_year,
        ocr_required=body.ocr_required,
        is_demo=body.is_demo,
    )
    db.commit()
    return {"id": doc_id}


# ── Facts endpoints ───────────────────────────────────────────────────────────

class FactIn(BaseModel):
    document_id: int
    instrument_id: int
    fact_type: str
    value: str
    source_excerpt: str = Field(min_length=1)
    confidence: str = Field(default="unverified", pattern=r"^(high|medium|low|unverified)$")
    page_number: int | None = None
    extraction_model: str | None = None
    extraction_version: str | None = None


@router.post("/facts")
def create_fact(
    body: FactIn,
    db: Session = Depends(get_db),
    _: Principal = Depends(worker_or_admin),
) -> dict:
    if not body.source_excerpt.strip():
        raise HTTPException(422, "source_excerpt is required")
    fact_id = store_fact(
        db,
        body.document_id,
        body.instrument_id,
        body.fact_type,
        body.value,
        body.source_excerpt,
        confidence=body.confidence,
        page_number=body.page_number,
        extraction_model=body.extraction_model,
        extraction_version=body.extraction_version,
    )
    db.commit()
    return {"id": fact_id}


# ── Customer/Supplier endpoints ───────────────────────────────────────────────

class CustomerSupplierIn(BaseModel):
    instrument_id: int
    entity_name: str = Field(max_length=300)
    relationship: str = Field(pattern=r"^(CUSTOMER|SUPPLIER|COMPETITOR)$")
    named_explicitly: bool = False
    category_description: str | None = None
    source_document_id: int | None = None
    confidence: str = Field(default="unverified", pattern=r"^(high|medium|low|unverified)$")


@router.post("/customer-suppliers")
def create_customer_supplier(
    body: CustomerSupplierIn,
    db: Session = Depends(get_db),
    _: Principal = Depends(worker_or_admin),
) -> dict:
    cs_id = store_customer_supplier(
        db,
        body.instrument_id,
        body.entity_name,
        body.relationship,
        named_explicitly=body.named_explicitly,
        category_description=body.category_description,
        source_document_id=body.source_document_id,
        confidence=body.confidence,
    )
    db.commit()
    return {"id": cs_id}


# ── Read endpoints (viewer+) ──────────────────────────────────────────────────

@router.get("/documents/{instrument_id}")
def get_documents(
    instrument_id: int,
    db: Session = Depends(get_db),
    _: Principal = Depends(viewer_or_above),
) -> dict:
    return {"items": list_documents(db, instrument_id)}


@router.get("/facts/{instrument_id}")
def get_facts(
    instrument_id: int,
    fact_type: str | None = None,
    db: Session = Depends(get_db),
    _: Principal = Depends(viewer_or_above),
) -> dict:
    return {"items": list_facts(db, instrument_id, fact_type)}


@router.get("/customers-suppliers/{instrument_id}")
def get_customers_suppliers(
    instrument_id: int,
    db: Session = Depends(get_db),
    _: Principal = Depends(viewer_or_above),
) -> dict:
    return {"items": list_customer_suppliers(db, instrument_id)}


# ── Demo intelligence generation ──────────────────────────────────────────────

@router.post("/demo-intelligence/{instrument_id}")
def generate_demo(
    instrument_id: int,
    db: Session = Depends(get_db),
    _: Principal = Depends(worker_or_admin),
) -> dict:
    sym = db.execute(
        text("SELECT symbol FROM instruments WHERE id=:i"), {"i": instrument_id}
    ).scalar()
    if not sym:
        raise HTTPException(404, "instrument not found")
    result = generate_demo_intelligence(db, instrument_id, sym)
    db.commit()
    return result


# ── Alert outcomes (Phase 4) ──────────────────────────────────────────────────

@router.get("/alerts/{alert_id}/outcomes")
def alert_outcomes(
    alert_id: str,
    db: Session = Depends(get_db),
    _: Principal = Depends(viewer_or_above),
) -> dict:
    return {"items": get_alert_outcomes(db, alert_id)}


@router.get("/performance")
def performance_stats(
    db: Session = Depends(get_db),
    _: Principal = Depends(viewer_or_above),
) -> dict:
    return aggregate_performance(db)


# ── Backtest (Phase 4) ────────────────────────────────────────────────────────

class BacktestIn(BaseModel):
    instrument_id: int
    start_date: date | None = None
    end_date: date | None = None


@router.post("/backtest")
def run_backtest(
    body: BacktestIn,
    db: Session = Depends(get_db),
    _: Principal = Depends(worker_or_admin),
) -> dict:
    """Queue a backtest job and return the job id."""
    from backend.services.jobs import enqueue
    jid = enqueue(
        db,
        "backtest",
        entity_id=body.instrument_id,
        queue="pi",
        input_ref={
            "start_date": str(body.start_date) if body.start_date else None,
            "end_date": str(body.end_date) if body.end_date else None,
        },
        priority=200,
    )
    db.commit()
    return {"job_id": str(jid) if jid else None}

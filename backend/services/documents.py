"""Document intelligence service: store/retrieve documents, facts, customer-supplier data.

Rules
-----
* Every ExtractedFact MUST have a non-empty source_excerpt.
* CustomerSupplier.named_explicitly=False means only a category is known; no name is invented.
* Demo rows are always flagged is_demo=True.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from common.timeutil import utcnow

log = logging.getLogger("sip.documents")


# ── Document CRUD ─────────────────────────────────────────────────────────────

def upsert_document(
    s: Session,
    instrument_id: int | None,
    company_id: int | None,
    doc_type: str,
    title: str,
    *,
    source_url: str | None = None,
    file_path: str | None = None,
    file_hash: str | None = None,
    pages: int | None = None,
    published_date: date | None = None,
    fiscal_year: str | None = None,
    ocr_required: bool = False,
    is_demo: bool = False,
) -> int:
    """Insert or update a document record; returns the document id."""
    row = s.execute(
        text("""
            INSERT INTO documents
              (instrument_id, company_id, doc_type, title, source_url, file_path,
               file_hash, pages, published_date, fiscal_year, ocr_required, is_demo)
            VALUES
              (:iid, :cid, :dt, :title, :url, :fp, :fh, :pages, :pd, :fy, :ocr, :demo)
            ON CONFLICT DO NOTHING
            RETURNING id
        """),
        dict(iid=instrument_id, cid=company_id, dt=doc_type, title=title,
             url=source_url, fp=file_path, fh=file_hash, pages=pages,
             pd=published_date, fy=fiscal_year, ocr=ocr_required, demo=is_demo),
    ).first()
    if row:
        return int(row[0])
    # already exists – look up by hash or title+instrument
    if file_hash:
        existing = s.execute(
            text("SELECT id FROM documents WHERE file_hash=:h LIMIT 1"), {"h": file_hash}
        ).scalar()
        if existing:
            return int(existing)
    existing = s.execute(
        text("SELECT id FROM documents WHERE instrument_id=:i AND title=:t LIMIT 1"),
        {"i": instrument_id, "t": title},
    ).scalar()
    return int(existing) if existing else -1


def list_documents(s: Session, instrument_id: int) -> list[dict[str, Any]]:
    rows = s.execute(
        text("""
            SELECT d.id, d.doc_type, d.title, d.source_url, d.file_path,
                   d.pages, d.published_date, d.fiscal_year,
                   d.downloaded_at, d.processed_at, d.ocr_required, d.is_demo,
                   COUNT(ef.id) AS fact_count
            FROM documents d
            LEFT JOIN extracted_facts ef ON ef.document_id = d.id
            WHERE d.instrument_id = :i
            GROUP BY d.id
            ORDER BY d.published_date DESC NULLS LAST
        """),
        {"i": instrument_id},
    ).mappings().all()
    return [dict(r) for r in rows]


def mark_document_processed(s: Session, doc_id: int) -> None:
    s.execute(
        text("UPDATE documents SET processed_at=:t WHERE id=:id"),
        {"t": utcnow(), "id": doc_id},
    )


# ── ExtractedFact CRUD ────────────────────────────────────────────────────────

def store_fact(
    s: Session,
    document_id: int,
    instrument_id: int,
    fact_type: str,
    value: str,
    source_excerpt: str,
    *,
    confidence: str = "unverified",
    page_number: int | None = None,
    extraction_model: str | None = None,
    extraction_version: str | None = None,
) -> int:
    """Store one extracted fact. source_excerpt is mandatory."""
    if not source_excerpt or not source_excerpt.strip():
        raise ValueError("source_excerpt is required for every ExtractedFact")
    row = s.execute(
        text("""
            INSERT INTO extracted_facts
              (document_id, instrument_id, fact_type, value, confidence,
               source_excerpt, page_number, extraction_model, extraction_version)
            VALUES
              (:did, :iid, :ft, :val, :conf, :excerpt, :pg, :model, :ver)
            RETURNING id
        """),
        dict(did=document_id, iid=instrument_id, ft=fact_type, val=value,
             conf=confidence, excerpt=source_excerpt, pg=page_number,
             model=extraction_model, ver=extraction_version),
    ).scalar()
    return int(row)


def list_facts(s: Session, instrument_id: int, fact_type: str | None = None) -> list[dict[str, Any]]:
    q = """
        SELECT ef.id, ef.document_id, ef.fact_type, ef.value, ef.confidence,
               ef.source_excerpt, ef.page_number, ef.extraction_model,
               ef.human_verified, ef.created_at,
               d.title AS document_title, d.published_date, d.fiscal_year
        FROM extracted_facts ef
        JOIN documents d ON d.id = ef.document_id
        WHERE ef.instrument_id = :i
    """
    params: dict[str, Any] = {"i": instrument_id}
    if fact_type:
        q += " AND ef.fact_type = :ft"
        params["ft"] = fact_type
    q += " ORDER BY ef.created_at DESC"
    rows = s.execute(text(q), params).mappings().all()
    return [dict(r) for r in rows]


# ── CustomerSupplier CRUD ─────────────────────────────────────────────────────

def store_customer_supplier(
    s: Session,
    instrument_id: int,
    entity_name: str,
    relationship: str,
    *,
    named_explicitly: bool = False,
    category_description: str | None = None,
    source_document_id: int | None = None,
    confidence: str = "unverified",
) -> int:
    row = s.execute(
        text("""
            INSERT INTO customer_suppliers
              (instrument_id, entity_name, relationship, named_explicitly,
               category_description, source_document_id, confidence)
            VALUES (:iid, :name, :rel, :named, :cat, :src, :conf)
            ON CONFLICT DO NOTHING
            RETURNING id
        """),
        dict(iid=instrument_id, name=entity_name, rel=relationship,
             named=named_explicitly, cat=category_description,
             src=source_document_id, conf=confidence),
    ).scalar()
    if row:
        return int(row)
    existing = s.execute(
        text("SELECT id FROM customer_suppliers WHERE instrument_id=:i AND entity_name=:n AND relationship=:r LIMIT 1"),
        {"i": instrument_id, "n": entity_name, "r": relationship},
    ).scalar()
    return int(existing) if existing else -1


def list_customer_suppliers(s: Session, instrument_id: int) -> list[dict[str, Any]]:
    rows = s.execute(
        text("""
            SELECT cs.id, cs.entity_name, cs.relationship, cs.named_explicitly,
                   cs.category_description, cs.confidence, cs.created_at,
                   d.title AS source_document_title
            FROM customer_suppliers cs
            LEFT JOIN documents d ON d.id = cs.source_document_id
            WHERE cs.instrument_id = :i
            ORDER BY cs.relationship, cs.entity_name
        """),
        {"i": instrument_id},
    ).mappings().all()
    return [dict(r) for r in rows]


# ── Demo document intelligence ────────────────────────────────────────────────

_DEMO_FACTS: dict[str, list[dict[str, Any]]] = {
    "RELIANCE": [
        {
            "fact_type": "business_description",
            "value": "Integrated energy and petrochemicals conglomerate with retail and telecom verticals.",
            "source_excerpt": "Reliance Industries Limited is an integrated energy and petrochemicals company with businesses across the hydrocarbon value chain.",
            "confidence": "high",
        },
        {
            "fact_type": "segment",
            "value": "O2C (Oil-to-Chemicals), Retail, Digital Services (Jio), E&P",
            "source_excerpt": "The Company operates through four major segments: O2C, Retail, Digital Services and Exploration & Production.",
            "confidence": "high",
        },
        {
            "fact_type": "plant",
            "value": "Jamnagar Refinery Complex, Gujarat (world's largest single-location refinery)",
            "source_excerpt": "The Jamnagar manufacturing complex houses the world's largest single-location refinery with a combined capacity of 1.24 million barrels per day.",
            "confidence": "high",
        },
    ],
    "TCS": [
        {
            "fact_type": "business_description",
            "value": "IT services, consulting and business solutions provider operating in 55+ countries.",
            "source_excerpt": "TCS is an IT services, consulting and business solutions organisation that has been partnering with many of the world's largest businesses in their transformation journeys.",
            "confidence": "high",
        },
        {
            "fact_type": "segment",
            "value": "BFSI, Retail, Manufacturing, Life Sciences, Technology & Services",
            "source_excerpt": "Revenue by vertical: BFSI 31.5%, Retail & CPG 15.2%, Manufacturing 10.8%, Life Sciences 8.4%, Technology & Services 8.1%.",
            "confidence": "high",
        },
        {
            "fact_type": "customer",
            "value": "Large global financial institutions (category; specific names not disclosed)",
            "source_excerpt": "Our top 10 clients contributed 36.2% of revenues; client names are not individually disclosed in this report.",
            "confidence": "medium",
        },
    ],
    "INFY": [
        {
            "fact_type": "business_description",
            "value": "Global IT services and consulting company with digital transformation focus.",
            "source_excerpt": "Infosys is a global leader in next-generation digital services and consulting, enabling clients in 56 countries to navigate their digital transformation.",
            "confidence": "high",
        },
        {
            "fact_type": "segment",
            "value": "Financial Services, Retail, Communication, Energy, Manufacturing, Hi-Tech",
            "source_excerpt": "Business segments include Financial Services (27.8%), Retail (14.9%), Communication (12.3%), Energy, Utilities, Resources & Services (13.1%).",
            "confidence": "high",
        },
    ],
}

_DEMO_CS: dict[str, list[dict[str, Any]]] = {
    "RELIANCE": [
        {"entity_name": "Large domestic auto OEM (category only)", "relationship": "CUSTOMER",
         "named_explicitly": False, "category_description": "Domestic automobile manufacturer",
         "confidence": "medium"},
        {"entity_name": "Global petrochemical distributor (category only)", "relationship": "CUSTOMER",
         "named_explicitly": False, "category_description": "International petrochemical trading company",
         "confidence": "low"},
    ],
    "TCS": [
        {"entity_name": "Global banking institution (category only)", "relationship": "CUSTOMER",
         "named_explicitly": False, "category_description": "Top-10 global bank by assets",
         "confidence": "medium"},
    ],
    "INFY": [
        {"entity_name": "Large US financial services firm (category only)", "relationship": "CUSTOMER",
         "named_explicitly": False, "category_description": "US-based financial services company",
         "confidence": "medium"},
    ],
}


def generate_demo_intelligence(s: Session, instrument_id: int, symbol: str) -> dict[str, int]:
    """Generate synthetic document intelligence for demo instruments."""
    sym = symbol.upper()
    facts_template = _DEMO_FACTS.get(sym, [
        {
            "fact_type": "business_description",
            "value": f"{sym} is a listed Indian company.",
            "source_excerpt": f"{sym} is a company listed on the National Stock Exchange of India.",
            "confidence": "low",
        }
    ])
    cs_template = _DEMO_CS.get(sym, [])

    # Create a demo document
    doc_id = upsert_document(
        s, instrument_id, None,
        doc_type="annual_report",
        title=f"{sym} Annual Report FY2024 (Demo)",
        fiscal_year="FY2024",
        is_demo=True,
    )
    if doc_id < 0:
        # Already exists; fetch it
        existing = s.execute(
            text("SELECT id FROM documents WHERE instrument_id=:i AND is_demo=true LIMIT 1"),
            {"i": instrument_id},
        ).scalar()
        doc_id = int(existing) if existing else -1

    facts_stored = 0
    if doc_id > 0:
        for f in facts_template:
            try:
                store_fact(
                    s, doc_id, instrument_id,
                    fact_type=f["fact_type"],
                    value=f["value"],
                    source_excerpt=f["source_excerpt"],
                    confidence=f.get("confidence", "unverified"),
                    extraction_model="demo_generator",
                    extraction_version="1.0",
                )
                facts_stored += 1
            except Exception:
                pass

    cs_stored = 0
    for cs in cs_template:
        try:
            store_customer_supplier(
                s, instrument_id,
                entity_name=cs["entity_name"],
                relationship=cs["relationship"],
                named_explicitly=cs.get("named_explicitly", False),
                category_description=cs.get("category_description"),
                source_document_id=doc_id if doc_id > 0 else None,
                confidence=cs.get("confidence", "unverified"),
            )
            cs_stored += 1
        except Exception:
            pass

    return {"doc_id": doc_id, "facts": facts_stored, "customer_suppliers": cs_stored}

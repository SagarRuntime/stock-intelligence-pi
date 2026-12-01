"""Tower-specific job handlers.

These run on the Tower PC (Windows/Linux + GPU) and connect to the Pi's PostgreSQL
directly over LAN for heavy reads/writes.  The Tower polls the Pi's FastAPI for the
tower job queue, then executes analysis locally and writes results back to the shared DB.

Handler map built by build_tower_handlers(); merged into the JobRunner on startup.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, text

from database.session import session_factory
from workers.runner import JobContext, NonRetryable

log = logging.getLogger("sip.tower_worker")


# ── Optional heavy imports (graceful fallback) ────────────────────────────────

try:
    import fitz  # PyMuPDF
    HAS_FITZ = True
except ImportError:
    HAS_FITZ = False

try:
    import pdfplumber  # noqa: F401
    HAS_PDFPLUMBER = True
except ImportError:
    HAS_PDFPLUMBER = False

try:
    import importlib.util as _ilu
    HAS_TESSERACT = _ilu.find_spec("pytesseract") is not None
    HAS_HTTPX = _ilu.find_spec("httpx") is not None
except Exception:
    HAS_TESSERACT = False
    HAS_HTTPX = False


# ── PDF helpers ───────────────────────────────────────────────────────────────

def _extract_pdf_text(file_path: str) -> list[dict[str, Any]]:
    """Extract text page-by-page. Returns list of {page, text}."""
    pages: list[dict[str, Any]] = []
    if HAS_FITZ:
        try:
            doc = fitz.open(file_path)
            for i, page in enumerate(doc):
                pages.append({"page": i + 1, "text": page.get_text()})
            doc.close()
            return pages
        except Exception as exc:
            log.warning("fitz extraction failed: %s", exc)
    if HAS_PDFPLUMBER:
        try:
            import pdfplumber as _pp
            with _pp.open(file_path) as pdf:
                for i, page in enumerate(pdf.pages):
                    pages.append({"page": i + 1, "text": page.extract_text() or ""})
            return pages
        except Exception as exc:
            log.warning("pdfplumber extraction failed: %s", exc)
    return [{"page": 1, "text": "", "error": "no_pdf_library"}]


# ── Regex fact extraction ─────────────────────────────────────────────────────

_FACT_PATTERNS: dict[str, list[str]] = {
    "business_description": [
        r"(?:is|are)\s+(?:a|an|the)\s+([^.]{20,200}(?:company|corporation|manufacturer|provider|group)[^.]{0,100}\.)",
        r"(?:engaged in|operates in|specializes in)\s+([^.]{10,200}\.)",
    ],
    "product": [
        r"(?:products?|services?)\s+(?:include|such as|like|comprising)\s+([^.]{10,200}\.)",
        r"(?:manufactures?|produces?|offers?)\s+([^.]{10,200}\.)",
    ],
    "plant": [
        r"(?:plant|facility|facilities|manufacturing unit)\s+(?:located|situated|at|in)\s+([^.]{5,150}\.)",
    ],
    "capacity": [
        r"(?:capacity|installed capacity)\s+of\s+([^.]{5,100}(?:MT|MW|units|tonnes|lakh)[^.]{0,50}\.)",
    ],
    "order_book": [
        r"(?:order book|order backlog|pending orders?)\s+(?:of|stands at|at)\s+([^.]{5,100}\.)",
    ],
}

_CS_PATTERNS: dict[str, list[str]] = {
    "CUSTOMER": [
        r"(?:customers?|clients?)\s+(?:include|such as|like)\s+([A-Z][A-Za-z\s&.,]{3,80})",
        r"(?:supplied to|sold to|serving)\s+([A-Z][A-Za-z\s&.,]{3,80})",
    ],
    "SUPPLIER": [
        r"(?:suppliers?|vendors?)\s+(?:include|such as|like)\s+([A-Z][A-Za-z\s&.,]{3,80})",
        r"(?:sourced from|procured from|purchased from)\s+([A-Z][A-Za-z\s&.,]{3,80})",
    ],
}


def _regex_extract_facts(text: str, page: int = 1) -> list[dict[str, Any]]:
    facts: list[dict[str, Any]] = []
    for fact_type, patterns in _FACT_PATTERNS.items():
        for pat in patterns:
            for m in re.finditer(pat, text, re.IGNORECASE):
                es = max(0, m.start() - 50)
                ee = min(len(text), m.end() + 50)
                facts.append({
                    "fact_type": fact_type,
                    "value": m.group(1).strip(),
                    "source_excerpt": text[es:ee].strip(),
                    "page_number": page,
                    "confidence": "low",
                    "extraction_model": "regex_v1",
                })
    return facts


def _regex_extract_cs(text: str) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for rel, patterns in _CS_PATTERNS.items():
        for pat in patterns:
            for m in re.finditer(pat, text, re.IGNORECASE):
                name = m.group(1).strip().rstrip(".,;")
                if len(name) < 3 or len(name) > 100:
                    continue
                es = max(0, m.start() - 30)
                ee = min(len(text), m.end() + 30)
                results.append({
                    "entity_name": name,
                    "relationship": rel,
                    "named_explicitly": True,
                    "source_excerpt": text[es:ee].strip(),
                    "confidence": "low",
                })
    return results


def _ollama_extract_facts(text: str, ollama_base: str, model: str) -> list[dict[str, Any]]:
    """Extract facts via Ollama LLM; falls back to empty list on any error."""
    if not HAS_HTTPX:
        return []
    try:
        import json

        import httpx  # noqa: E401
        prompt = (
            "Extract key business facts from the following text. "
            "For each fact provide: fact_type (one of: business_description, product, segment, "
            "plant, capacity, order_book, risk, outlook), value (the fact), and source_excerpt "
            "(exact quote). Return as JSON array.\n\nText:\n" + text[:2000]
        )
        resp = httpx.post(
            f"{ollama_base}/api/generate",
            json={"model": model, "prompt": prompt, "stream": False},
            timeout=90.0,
        )
        resp.raise_for_status()
        raw = resp.json().get("response", "")
        match = re.search(r"\[.*\]", raw, re.DOTALL)
        if match:
            facts = json.loads(match.group())
            return [
                {**f, "extraction_model": model, "confidence": "medium"}
                for f in facts
                if f.get("source_excerpt") and f.get("value") and f.get("fact_type")
            ]
    except Exception as exc:
        log.debug("Ollama unavailable (%s); using regex fallback", exc)
    return []


# ── Handler factory ───────────────────────────────────────────────────────────

def build_tower_handlers(
    engine: Engine,
    settings: Any,
    cfg: Any,
    calendar: Any,
) -> dict[str, Callable[[JobContext], dict[str, Any] | None]]:
    """Build all tower-side job handlers.

    The engine connects directly to the Pi's PostgreSQL over LAN.
    Heavy reads/writes bypass the API for performance.
    """
    sf = session_factory(engine)
    ollama_base = os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
    ollama_model = os.environ.get("OLLAMA_MODEL", "llama3.1:8b")
    data_dir = Path(os.environ.get("SIP_DATA_ROOT", "/data"))

    # ── support_calculation ───────────────────────────────────────────────────
    def support_calculation(ctx: JobContext) -> dict[str, Any]:
        """Compute S/R zones + indicators for one instrument and persist to DB."""
        iid = ctx.entity_id
        if iid is None:
            raise NonRetryable("entity_id required")
        from backend.services.analysis import analyse_instrument, benchmark_series
        with sf() as s:
            bench = benchmark_series(s, cfg)
            res = analyse_instrument(s, iid, cfg, calendar, bench)
            s.commit()
        return res

    # ── indicator_calculation ─────────────────────────────────────────────────
    def indicator_calculation(ctx: JobContext) -> dict[str, Any]:
        """Compute technical indicators for one instrument."""
        iid = ctx.entity_id
        if iid is None:
            raise NonRetryable("entity_id required")
        from backend.services.analysis import analyse_instrument, benchmark_series
        with sf() as s:
            bench = benchmark_series(s, cfg)
            res = analyse_instrument(s, iid, cfg, calendar, bench)
            s.commit()
        return res

    # ── sector_update ─────────────────────────────────────────────────────────
    def sector_update(ctx: JobContext) -> dict[str, Any]:
        """Recompute sector snapshots for all sectors with listed instruments."""
        from backend.services.fundamentals import compute_sector_snapshot, upsert_sector_snapshot
        with sf() as s:
            sectors = [
                r[0] for r in s.execute(
                    text("SELECT DISTINCT sector FROM instruments "
                         "WHERE sector IS NOT NULL AND listing_status='LISTED'")
                )
            ]
        updated = 0
        for sec in sectors:
            ctx.check()
            with sf() as s:
                snap = compute_sector_snapshot(s, sec)
                if snap:
                    upsert_sector_snapshot(s, snap)
                    s.commit()
                    updated += 1
        return {"sectors_updated": updated}

    # ── financial_result_sync ─────────────────────────────────────────────────
    def financial_result_sync(ctx: JobContext) -> dict[str, Any]:
        """Ingest financial statements for one instrument (demo or real provider)."""
        iid = ctx.entity_id
        if iid is None:
            raise NonRetryable("entity_id required")
        from backend.services.fundamentals import ingest_statements
        from providers.demo_fundamentals import (
            generate_annual_statements,
            generate_quarterly_statements,
        )
        with sf() as s:
            inst = s.execute(
                text("SELECT symbol, sector, is_demo FROM instruments WHERE id=:i"), {"i": iid}
            ).mappings().one_or_none()
        if not inst:
            raise NonRetryable(f"unknown instrument {iid}")
        ctx.check()
        ann = generate_annual_statements(inst["symbol"], inst["sector"])
        qtr = generate_quarterly_statements(inst["symbol"], inst["sector"])
        with sf() as s:
            r1 = ingest_statements(s, iid, ann, is_demo=True)
            r2 = ingest_statements(s, iid, qtr, is_demo=True)
            s.commit()
        return {"annual": r1["stored"], "quarterly": r2["stored"]}

    # ── screener_excel_sync ───────────────────────────────────────────────────
    def screener_excel_sync(ctx: JobContext) -> dict[str, Any]:
        """Ingest Screener.in Excel files from SIP_SCREENER_DIR."""
        screener_dir = Path(
            getattr(settings, "screener_dir", None)
            or os.environ.get("SIP_SCREENER_DIR", "/data/market-data/screener")
        )
        if not screener_dir.exists():
            return {"status": "screener_dir_not_found", "path": str(screener_dir)}
        files = list(screener_dir.glob("*.xlsx")) + list(screener_dir.glob("*.xls"))
        if not files:
            return {"status": "no_files", "path": str(screener_dir)}
        from backend.services.fundamentals import ingest_statements
        from providers.screener_excel import ScreenerExcelProvider
        prov = ScreenerExcelProvider(screener_dir)
        processed = 0
        for f in files:
            sym = f.stem.upper()
            with sf() as s:
                iid = s.execute(
                    text("SELECT id FROM instruments WHERE symbol=:s AND exchange='NSE'"), {"s": sym}
                ).scalar()
                if not iid:
                    iid = s.execute(
                        text("SELECT id FROM instruments WHERE symbol=:s"), {"s": sym}
                    ).scalar()
            if not iid:
                log.debug("screener: no instrument found for %s", sym)
                continue
            try:
                stmts = prov.fetch_fundamentals(sym)
                if stmts:
                    with sf() as s:
                        ingest_statements(s, iid, stmts, is_demo=False)
                        s.commit()
                    processed += 1
            except Exception as exc:
                log.warning("screener ingest failed for %s: %s", sym, exc)
            ctx.check()
        return {"processed": processed, "total_files": len(files)}

    # ── trigger_performance_update ────────────────────────────────────────────
    def trigger_performance_update(ctx: JobContext) -> dict[str, Any]:
        """Evaluate alert outcomes for all alerts that have enough data."""
        from backend.services.outcomes import run_pending_outcome_evaluations
        from common.timeutil import utcnow
        as_of = utcnow().date()
        with sf() as s:
            result = run_pending_outcome_evaluations(s, as_of)
            s.commit()
        return result

    # ── backtest ──────────────────────────────────────────────────────────────
    def backtest(ctx: JobContext) -> dict[str, Any]:
        """Run a backtest for one instrument."""
        from datetime import date as _date

        from analytics.backtest import backtest_strategy
        from backend.services.analysis import load_candles
        iid = ctx.entity_id
        if iid is None:
            raise NonRetryable("entity_id required")
        inp = ctx.input or {}
        start_date = _date.fromisoformat(inp["start_date"]) if inp.get("start_date") else None
        end_date = _date.fromisoformat(inp["end_date"]) if inp.get("end_date") else None
        with sf() as s:
            sym = s.execute(text("SELECT symbol FROM instruments WHERE id=:i"), {"i": iid}).scalar()
            df = load_candles(s, iid, "1d", limit=1000)
        if df.empty:
            return {"error": "no candle data"}
        result = backtest_strategy(df, cfg, calendar, symbol=sym or str(iid),
                                   start_date=start_date, end_date=end_date)
        return {
            "symbol": result.symbol,
            "total_signals": result.total_signals,
            "win_rate_pct": result.win_rate_pct,
            "avg_return_5d": result.avg_return_5d,
            "avg_return_20d": result.avg_return_20d,
            "sharpe_like": result.sharpe_like,
            "error": result.error,
        }

    # ── document_download ─────────────────────────────────────────────────────
    def document_download(ctx: JobContext) -> dict[str, Any]:
        """Download a PDF from a URL and register it in the DB."""
        import hashlib
        if not HAS_HTTPX:
            raise NonRetryable("httpx not installed")
        import httpx
        inp = ctx.input or {}
        url = inp.get("url")
        instrument_id = inp.get("instrument_id") or ctx.entity_id
        doc_type = inp.get("doc_type", "annual_report")
        title = inp.get("title", "Unknown Document")
        if not url:
            raise NonRetryable("no url in input_ref")
        doc_dir = data_dir / "documents"
        doc_dir.mkdir(parents=True, exist_ok=True)
        try:
            r = httpx.get(url, timeout=60.0, follow_redirects=True)
            r.raise_for_status()
            content = r.content
        except Exception as exc:
            return {"error": f"download failed: {exc}"}
        file_hash = hashlib.sha256(content).hexdigest()
        fname = f"{file_hash[:16]}.pdf"
        fpath = doc_dir / fname
        fpath.write_bytes(content)
        from backend.services.documents import register_document
        with sf() as s:
            doc_id = register_document(s, instrument_id=instrument_id, doc_type=doc_type,
                                       title=title, source_url=url, file_path=str(fpath),
                                       file_hash=file_hash, is_demo=False)
            s.commit()
        return {"doc_id": doc_id, "file_path": str(fpath), "bytes": len(content)}

    # ── pdf_extraction ────────────────────────────────────────────────────────
    def pdf_extraction(ctx: JobContext) -> dict[str, Any]:
        """Extract text from a PDF and store facts in the DB."""
        inp = ctx.input or {}
        file_path = inp.get("file_path")
        doc_id = inp.get("doc_id")
        instrument_id = inp.get("instrument_id") or ctx.entity_id
        if not file_path or not doc_id or not instrument_id:
            raise NonRetryable("missing file_path, doc_id or instrument_id")
        pages = _extract_pdf_text(file_path)
        facts_stored = 0
        from backend.services.documents import store_fact
        for p in pages:
            txt = p.get("text", "")
            if not txt.strip():
                continue
            facts = _regex_extract_facts(txt, p.get("page", 1))
            for f in facts:
                if not f.get("source_excerpt"):
                    continue
                with sf() as s:
                    store_fact(s, document_id=doc_id, instrument_id=instrument_id,
                               fact_type=f["fact_type"], value=f["value"],
                               source_excerpt=f["source_excerpt"],
                               confidence=f.get("confidence", "low"),
                               page_number=f.get("page_number"),
                               extraction_model=f.get("extraction_model", "regex_v1"),
                               extraction_version="1.0")
                    s.commit()
                facts_stored += 1
            ctx.check()
        return {"pages": len(pages), "facts_stored": facts_stored}

    # ── llm_extraction ────────────────────────────────────────────────────────
    def llm_extraction(ctx: JobContext) -> dict[str, Any]:
        """Extract facts from text using Ollama LLM (regex fallback)."""
        inp = ctx.input or {}
        text_content = inp.get("text", "")
        doc_id = inp.get("doc_id")
        instrument_id = inp.get("instrument_id") or ctx.entity_id
        if not text_content or not doc_id or not instrument_id:
            raise NonRetryable("missing text, doc_id or instrument_id")
        facts = _ollama_extract_facts(text_content, ollama_base, ollama_model)
        if not facts:
            facts = _regex_extract_facts(text_content)
        stored = 0
        from backend.services.documents import store_fact
        for f in facts:
            if not f.get("source_excerpt"):
                continue
            with sf() as s:
                store_fact(s, document_id=doc_id, instrument_id=instrument_id,
                           fact_type=f.get("fact_type", "business_description"),
                           value=f["value"], source_excerpt=f["source_excerpt"],
                           confidence=f.get("confidence", "low"),
                           extraction_model=f.get("extraction_model", "regex_v1"),
                           extraction_version="1.0")
                s.commit()
            stored += 1
        return {"facts_stored": stored}

    # ── customer_supplier_extraction ──────────────────────────────────────────
    def customer_supplier_extraction(ctx: JobContext) -> dict[str, Any]:
        """Extract customer/supplier names from text and store in DB."""
        inp = ctx.input or {}
        text_content = inp.get("text", "")
        instrument_id = inp.get("instrument_id") or ctx.entity_id
        doc_id = inp.get("doc_id")
        if not text_content or not instrument_id:
            raise NonRetryable("missing text or instrument_id")
        cs_list = _regex_extract_cs(text_content)
        stored = 0
        from backend.services.documents import store_customer_supplier
        for cs in cs_list:
            with sf() as s:
                store_customer_supplier(s, instrument_id=instrument_id,
                                        entity_name=cs["entity_name"],
                                        relationship=cs["relationship"],
                                        named_explicitly=cs.get("named_explicitly", True),
                                        source_document_id=doc_id,
                                        confidence=cs.get("confidence", "low"))
                s.commit()
            stored += 1
        return {"customer_suppliers_stored": stored}

    # ── embedding_generation ──────────────────────────────────────────────────
    def embedding_generation(ctx: JobContext) -> dict[str, Any]:
        """Generate embeddings for document text (placeholder; requires sentence-transformers)."""
        return {"status": "skipped", "reason": "embeddings not yet implemented"}

    return {
        "support_calculation": support_calculation,
        "indicator_calculation": indicator_calculation,
        "sector_update": sector_update,
        "financial_result_sync": financial_result_sync,
        "screener_excel_sync": screener_excel_sync,
        "trigger_performance_update": trigger_performance_update,
        "backtest": backtest,
        "document_download": document_download,
        "pdf_extraction": pdf_extraction,
        "llm_extraction": llm_extraction,
        "customer_supplier_extraction": customer_supplier_extraction,
        "embedding_generation": embedding_generation,
    }

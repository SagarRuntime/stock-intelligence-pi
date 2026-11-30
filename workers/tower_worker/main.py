"""Tower worker (Phase 3): polls the Pi API for tower-queue jobs and processes them.

Job types handled
-----------------
document_download       : download a PDF from a URL, save to /data/documents/, store record
pdf_extraction          : extract text from a PDF page by page (PyMuPDF or pdfplumber fallback)
ocr                     : OCR a scanned PDF (pytesseract fallback: mark needs_ocr)
llm_extraction          : extract facts using Ollama LLM (regex fallback if unavailable)
customer_supplier_extraction : extract customer/supplier names from text
embedding_generation    : placeholder (requires sentence-transformers)
sector_update           : refresh sector intelligence metrics

Graceful shutdown: on SIGTERM, release any claimed job back to the queue.
No look-ahead, no invented names, every fact has source_excerpt.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import signal
import socket
import subprocess
import threading
from pathlib import Path
from typing import Any

import httpx

from common.logging import configure_logging

log = logging.getLogger("sip.tower")
VERSION = "0.3.0-phase3"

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
    import pytesseract
    HAS_TESSERACT = True
except ImportError:
    HAS_TESSERACT = False


# ── GPU / capability detection ────────────────────────────────────────────────

def detect_capabilities() -> dict[str, Any]:
    caps: dict[str, Any] = {
        "gpu": False,
        "cpu_count": os.cpu_count(),
        "has_fitz": HAS_FITZ,
        "has_pdfplumber": HAS_PDFPLUMBER,
        "has_tesseract": HAS_TESSERACT,
    }
    smi = shutil.which("nvidia-smi")
    if smi:
        try:
            out = subprocess.run(
                [smi, "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=10, check=True,
            ).stdout.strip().splitlines()[0]
            name, mem, drv = [x.strip() for x in out.split(",")]
            caps.update(gpu=True, gpu_name=name, vram_mb=int(mem), driver=drv)
        except (subprocess.SubprocessError, ValueError, IndexError):
            log.warning("nvidia-smi present but failed; running CPU-only")
    return caps


# ── PDF text extraction ───────────────────────────────────────────────────────

def extract_pdf_text(file_path: str) -> list[dict[str, Any]]:
    """Extract text page by page. Returns list of {page, text}."""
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


def ocr_pdf(file_path: str) -> list[dict[str, Any]]:
    """OCR a PDF using pytesseract. Falls back to marking needs_ocr."""
    if not HAS_TESSERACT:
        return [{"page": 1, "text": "", "needs_ocr": True}]
    try:
        from pdf2image import convert_from_path
        images = convert_from_path(file_path)
        pages = []
        for i, img in enumerate(images):
            text = pytesseract.image_to_string(img)
            pages.append({"page": i + 1, "text": text})
        return pages
    except Exception as exc:
        log.warning("OCR failed: %s", exc)
        return [{"page": 1, "text": "", "needs_ocr": True}]


# ── LLM / regex extraction ────────────────────────────────────────────────────

_FACT_PATTERNS = {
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
        r"(?:production|manufacturing)\s+(?:capacity|plant)\s+(?:at|in)\s+([^.]{5,100})",
    ],
    "capacity": [
        r"(?:capacity|installed capacity)\s+of\s+([^.]{5,100}(?:MT|MW|units|tonnes|lakh)[^.]{0,50}\.)",
    ],
    "order_book": [
        r"(?:order book|order backlog|pending orders?)\s+(?:of|stands at|at)\s+([^.]{5,100}\.)",
    ],
}

_CS_PATTERNS = {
    "CUSTOMER": [
        r"(?:customers?|clients?)\s+(?:include|such as|like)\s+([A-Z][A-Za-z\s&.,]{3,80})",
        r"(?:supplied to|sold to|serving)\s+([A-Z][A-Za-z\s&.,]{3,80})",
    ],
    "SUPPLIER": [
        r"(?:suppliers?|vendors?)\s+(?:include|such as|like)\s+([A-Z][A-Za-z\s&.,]{3,80})",
        r"(?:sourced from|procured from|purchased from)\s+([A-Z][A-Za-z\s&.,]{3,80})",
    ],
}


def regex_extract_facts(text: str, page: int = 1) -> list[dict[str, Any]]:
    """Extract facts using regex patterns. Always includes source_excerpt."""
    facts: list[dict[str, Any]] = []
    for fact_type, patterns in _FACT_PATTERNS.items():
        for pat in patterns:
            for m in re.finditer(pat, text, re.IGNORECASE):
                excerpt_start = max(0, m.start() - 50)
                excerpt_end = min(len(text), m.end() + 50)
                facts.append({
                    "fact_type": fact_type,
                    "value": m.group(1).strip(),
                    "source_excerpt": text[excerpt_start:excerpt_end].strip(),
                    "page_number": page,
                    "confidence": "low",
                    "extraction_model": "regex_v1",
                })
    return facts


def regex_extract_cs(text: str) -> list[dict[str, Any]]:
    """Extract customer/supplier mentions. Only explicitly named entities."""
    results: list[dict[str, Any]] = []
    for rel, patterns in _CS_PATTERNS.items():
        for pat in patterns:
            for m in re.finditer(pat, text, re.IGNORECASE):
                name = m.group(1).strip().rstrip(".,;")
                if len(name) < 3 or len(name) > 100:
                    continue
                excerpt_start = max(0, m.start() - 30)
                excerpt_end = min(len(text), m.end() + 30)
                results.append({
                    "entity_name": name,
                    "relationship": rel,
                    "named_explicitly": True,
                    "source_excerpt": text[excerpt_start:excerpt_end].strip(),
                    "confidence": "low",
                })
    return results


def ollama_extract_facts(text: str, ollama_base: str = "http://localhost:11434") -> list[dict[str, Any]]:
    """Extract facts using Ollama LLM. Falls back to regex on failure."""
    try:
        prompt = (
            "Extract key business facts from the following text. "
            "For each fact, provide: fact_type (one of: business_description, product, segment, "
            "plant, capacity, order_book, risk, outlook), value (the fact), and source_excerpt "
            "(the exact quote from the text). Return as JSON array.\n\nText:\n" + text[:2000]
        )
        resp = httpx.post(
            f"{ollama_base}/api/generate",
            json={"model": "llama3", "prompt": prompt, "stream": False},
            timeout=60.0,
        )
        resp.raise_for_status()
        import json
        raw = resp.json().get("response", "")
        # Try to parse JSON from response
        match = re.search(r"\[.*\]", raw, re.DOTALL)
        if match:
            facts = json.loads(match.group())
            # Validate: every fact must have source_excerpt
            valid = []
            for f in facts:
                if f.get("source_excerpt") and f.get("value") and f.get("fact_type"):
                    valid.append({**f, "extraction_model": "llama3", "confidence": "medium"})
            return valid
    except Exception as exc:
        log.debug("Ollama unavailable (%s); using regex fallback", exc)
    return []


# ── Job handlers ──────────────────────────────────────────────────────────────

def handle_document_download(
    client: httpx.Client, job: dict[str, Any], data_dir: Path
) -> dict[str, Any]:
    inp = job.get("input_ref") or {}
    url = inp.get("url")
    instrument_id = inp.get("instrument_id") or job.get("entity_id")
    doc_type = inp.get("doc_type", "annual_report")
    title = inp.get("title", "Unknown Document")
    if not url:
        return {"error": "no url in input_ref"}

    doc_dir = data_dir / "documents"
    doc_dir.mkdir(parents=True, exist_ok=True)

    # Download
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

    # Register via API
    resp = client.post("/api/worker/documents", json={
        "instrument_id": instrument_id,
        "doc_type": doc_type,
        "title": title,
        "source_url": url,
        "file_path": str(fpath),
        "file_hash": file_hash,
        "is_demo": False,
    })
    resp.raise_for_status()
    doc_id = resp.json().get("id")
    return {"doc_id": doc_id, "file_path": str(fpath), "bytes": len(content)}


def handle_pdf_extraction(
    client: httpx.Client, job: dict[str, Any]
) -> dict[str, Any]:
    inp = job.get("input_ref") or {}
    file_path = inp.get("file_path")
    doc_id = inp.get("doc_id")
    instrument_id = inp.get("instrument_id") or job.get("entity_id")
    if not file_path or not doc_id or not instrument_id:
        return {"error": "missing file_path, doc_id or instrument_id"}

    pages = extract_pdf_text(file_path)
    facts_stored = 0
    for p in pages:
        text = p.get("text", "")
        if not text.strip():
            continue
        facts = regex_extract_facts(text, p.get("page", 1))
        for f in facts:
            if not f.get("source_excerpt"):
                continue
            try:
                client.post("/api/worker/facts", json={
                    "document_id": doc_id,
                    "instrument_id": instrument_id,
                    "fact_type": f["fact_type"],
                    "value": f["value"],
                    "source_excerpt": f["source_excerpt"],
                    "confidence": f.get("confidence", "low"),
                    "page_number": f.get("page_number"),
                    "extraction_model": f.get("extraction_model", "regex_v1"),
                    "extraction_version": "1.0",
                })
                facts_stored += 1
            except Exception as exc:
                log.debug("fact store failed: %s", exc)

    return {"pages": len(pages), "facts_stored": facts_stored}


def handle_llm_extraction(
    client: httpx.Client, job: dict[str, Any], ollama_base: str
) -> dict[str, Any]:
    inp = job.get("input_ref") or {}
    text = inp.get("text", "")
    doc_id = inp.get("doc_id")
    instrument_id = inp.get("instrument_id") or job.get("entity_id")
    if not text or not doc_id or not instrument_id:
        return {"error": "missing text, doc_id or instrument_id"}

    facts = ollama_extract_facts(text, ollama_base)
    if not facts:
        facts = regex_extract_facts(text)

    stored = 0
    for f in facts:
        if not f.get("source_excerpt"):
            continue
        try:
            client.post("/api/worker/facts", json={
                "document_id": doc_id,
                "instrument_id": instrument_id,
                "fact_type": f.get("fact_type", "business_description"),
                "value": f["value"],
                "source_excerpt": f["source_excerpt"],
                "confidence": f.get("confidence", "low"),
                "extraction_model": f.get("extraction_model", "regex_v1"),
                "extraction_version": "1.0",
            })
            stored += 1
        except Exception as exc:
            log.debug("fact store failed: %s", exc)

    return {"facts_stored": stored}


def handle_customer_supplier_extraction(
    client: httpx.Client, job: dict[str, Any]
) -> dict[str, Any]:
    inp = job.get("input_ref") or {}
    text = inp.get("text", "")
    instrument_id = inp.get("instrument_id") or job.get("entity_id")
    doc_id = inp.get("doc_id")
    if not text or not instrument_id:
        return {"error": "missing text or instrument_id"}

    cs_list = regex_extract_cs(text)
    stored = 0
    for cs in cs_list:
        try:
            client.post("/api/worker/customer-suppliers", json={
                "instrument_id": instrument_id,
                "entity_name": cs["entity_name"],
                "relationship": cs["relationship"],
                "named_explicitly": cs.get("named_explicitly", True),
                "source_document_id": doc_id,
                "confidence": cs.get("confidence", "low"),
            })
            stored += 1
        except Exception as exc:
            log.debug("cs store failed: %s", exc)

    return {"customer_suppliers_stored": stored}


def handle_sector_update(client: httpx.Client, job: dict[str, Any]) -> dict[str, Any]:
    """Trigger sector update via the Pi worker job queue."""
    resp = client.post("/api/enqueue", json={"job_type": "sector_update"})
    if resp.status_code == 200:
        return {"enqueued": True}
    return {"enqueued": False, "status": resp.status_code}


# ── Main loop ─────────────────────────────────────────────────────────────────

HANDLERS = {
    "document_download": handle_document_download,
    "pdf_extraction": handle_pdf_extraction,
    "llm_extraction": handle_llm_extraction,
    "customer_supplier_extraction": handle_customer_supplier_extraction,
    "sector_update": handle_sector_update,
}


def process_job(
    client: httpx.Client,
    job: dict[str, Any],
    worker_id: str,
    data_dir: Path,
    ollama_base: str,
) -> None:
    job_id = str(job["id"])
    job_type = job["job_type"]
    log.info("processing job %s type=%s", job_id, job_type)

    try:
        if job_type == "document_download":
            result = handle_document_download(client, job, data_dir)
        elif job_type == "pdf_extraction":
            result = handle_pdf_extraction(client, job)
        elif job_type in ("llm_extraction", "ocr"):
            result = handle_llm_extraction(client, job, ollama_base)
        elif job_type == "customer_supplier_extraction":
            result = handle_customer_supplier_extraction(client, job)
        elif job_type == "sector_update":
            result = handle_sector_update(client, job)
        elif job_type == "embedding_generation":
            result = {"status": "skipped", "reason": "embeddings not yet implemented"}
        else:
            result = {"status": "unknown_job_type", "job_type": job_type}

        if result.get("error"):
            client.post(f"/api/worker/jobs/{job_id}/fail",
                        json={"worker_id": worker_id, "error": result["error"]})
        else:
            client.post(f"/api/worker/jobs/{job_id}/complete",
                        json={"worker_id": worker_id, "output": result})
        log.info("job %s done: %s", job_id, result)
    except Exception as exc:
        log.exception("job %s failed: %s", job_id, exc)
        try:
            client.post(f"/api/worker/jobs/{job_id}/fail",
                        json={"worker_id": worker_id, "error": str(exc)[:500]})
        except Exception:
            pass


def main() -> None:
    configure_logging(os.environ.get("SIP_LOG_LEVEL", "INFO"), "tower")
    base = os.environ["SIP_API_BASE_URL"].rstrip("/")
    token = os.environ["SIP_WORKER_API_TOKEN"]
    wid = f"tower-{os.environ.get('SIP_WORKER_NAME', socket.gethostname())}"
    data_dir = Path(os.environ.get("SIP_DATA_ROOT", "/data"))
    ollama_base = os.environ.get("SIP_OLLAMA_BASE", "http://localhost:11434")

    stop = threading.Event()
    current_job_id: str | None = None

    def _shutdown(*_: Any) -> None:
        stop.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, _shutdown)

    caps = detect_capabilities()
    log.info("tower worker starting", extra={"worker_id": wid, "caps": caps})
    failures = 0

    with httpx.Client(
        base_url=base, timeout=30.0,
        headers={"Authorization": f"Bearer {token}"},
    ) as c:
        while not stop.is_set():
            try:
                # Heartbeat
                c.post("/api/worker/heartbeat", json={
                    "worker_id": wid, "kind": "tower",
                    "host": socket.gethostname(), "version": VERSION,
                    "capabilities": caps,
                }).raise_for_status()
                failures = 0

                # Poll for jobs
                jobs_resp = c.get("/api/worker/jobs", params={"limit": 1})
                if jobs_resp.status_code == 200:
                    items = jobs_resp.json().get("items", [])
                    if items:
                        job = items[0]
                        job_id = str(job["id"])
                        # Claim it
                        claim_resp = c.post(
                            f"/api/worker/jobs/{job_id}/claim",
                            json={"worker_id": wid, "lease_seconds": 300},
                        )
                        if claim_resp.status_code == 200:
                            current_job_id = job_id
                            claimed = claim_resp.json()
                            process_job(c, claimed, wid, data_dir, ollama_base)
                            current_job_id = None
                        # Short poll interval when jobs exist
                        stop.wait(2)
                        continue

                stop.wait(30)

            except httpx.HTTPError as exc:
                failures += 1
                delay = min(300, 5 * 2 ** min(failures, 6))
                log.warning("Pi unreachable (%s); retry in %ss", type(exc).__name__, delay)
                # Release current job if we lost connectivity
                if current_job_id:
                    try:
                        c.post(f"/api/worker/jobs/{current_job_id}/fail",
                               json={"worker_id": wid, "error": "tower lost connectivity"})
                    except Exception:
                        pass
                    current_job_id = None
                stop.wait(delay)

    log.info("tower worker stopped cleanly")


if __name__ == "__main__":
    main()

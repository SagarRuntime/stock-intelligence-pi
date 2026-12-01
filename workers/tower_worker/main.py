"""Tower worker entrypoint: connects to Pi's PostgreSQL directly over LAN, polls the
tower job queue, and executes heavy analysis jobs locally (indicators, S/R zones,
LLM extraction, fundamentals, backtests).

Architecture
------------
- Pi (always on): collects data, stores in PostgreSQL, sends Telegram alerts.
- Tower (when on): picks up pending analysis jobs from the tower queue, writes
  results back to Pi's PostgreSQL directly over LAN (port 5432).
- When Tower is off: Pi continues normally; analysis jobs accumulate in the queue
  and are processed when the Tower next comes online.

Configuration (in .env.tower)
------------------------------
  SIP_DATABASE_URL   postgresql+psycopg://sip_app:PASSWORD@192.168.0.206:5432/stockintel
  SIP_API_BASE_URL   http://192.168.0.206:8000   (for heartbeat + job queue polling)
  SIP_WORKER_API_TOKEN  sip_xxx
  SIP_WORKER_JOBS    comma-separated list of job types to claim (default: all tower handlers)
  OLLAMA_BASE_URL    http://host.docker.internal:11434
  OLLAMA_MODEL       llama3.1:8b
"""

from __future__ import annotations

import logging
import os
import shutil
import socket
import subprocess
from typing import Any

from common.config import AppConfig, get_settings, load_app_config
from common.logging import configure_logging
from common.market_calendar import MarketCalendar
from database.session import make_engine, session_factory
from workers.runner import JobRunner
from workers.tower_worker.handlers import build_tower_handlers

log = logging.getLogger("sip.tower")
VERSION = "0.4.0-split"


# ── GPU / capability detection ────────────────────────────────────────────────

def detect_capabilities() -> dict[str, Any]:
    caps: dict[str, Any] = {
        "gpu": False,
        "cpu_count": os.cpu_count(),
        "ollama_base": os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434"),
        "ollama_model": os.environ.get("OLLAMA_MODEL", "llama3.1:8b"),
    }
    smi = shutil.which("nvidia-smi")
    if smi:
        try:
            out = subprocess.run(
                [smi, "--query-gpu=name,memory.total,driver_version",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=10, check=True,
            ).stdout.strip().splitlines()[0]
            name, mem, drv = [x.strip() for x in out.split(",")]
            caps.update(gpu=True, gpu_name=name, vram_mb=int(mem), driver=drv)
            log.info("GPU detected: %s (%s MB VRAM, driver %s)", name, mem, drv)
        except (subprocess.SubprocessError, ValueError, IndexError):
            log.warning("nvidia-smi present but failed; running CPU-only")
    else:
        log.info("No GPU detected (nvidia-smi not found); running CPU-only")
    return caps


# ── Config helpers ────────────────────────────────────────────────────────────

def _effective_config(engine) -> AppConfig:
    from sqlalchemy import text
    cfg = load_app_config()
    try:
        with session_factory(engine)() as s:
            overrides = {r.key: r.value for r in s.execute(text("SELECT key, value FROM system_settings"))}
        return cfg.merged(overrides) if overrides else cfg
    except Exception as exc:
        log.warning("Could not load system_settings from Pi DB (%s); using defaults", exc)
        return cfg


def _allowed_job_types(all_handlers: dict) -> list[str] | None:
    """Return filtered job type list from SIP_WORKER_JOBS env var, or None (= all handlers)."""
    raw = os.environ.get("SIP_WORKER_JOBS", "").strip()
    if not raw:
        return None
    allowed = [j.strip() for j in raw.split(",") if j.strip()]
    filtered = [j for j in allowed if j in all_handlers]
    unknown = [j for j in allowed if j not in all_handlers]
    if unknown:
        log.warning("SIP_WORKER_JOBS: unknown job types ignored: %s", unknown)
    log.info("Tower worker restricted to job types: %s", filtered)
    return filtered or None


# ── Main ──────────────────────────────────────────────────────────────────────

def main() -> None:
    st = get_settings()
    configure_logging(st.log_level, "tower_worker")

    # Tower connects to Pi's PostgreSQL directly over LAN.
    # SIP_DATABASE_URL must point to the Pi's IP, e.g.:
    #   postgresql+psycopg://sip_app:PASSWORD@192.168.0.206:5432/stockintel
    db_url = os.environ.get("SIP_DATABASE_URL", "")
    if not db_url:
        log.error(
            "SIP_DATABASE_URL is not set. "
            "Set it in .env.tower to point to the Pi's PostgreSQL, e.g.: "
            "postgresql+psycopg://sip_app:PASSWORD@192.168.0.206:5432/stockintel"
        )
        raise SystemExit(1)

    log.info("Tower worker connecting to Pi DB: %s",
             db_url.split("@")[-1] if "@" in db_url else db_url)

    engine = make_engine()   # uses SIP_DATABASE_URL from environment
    cfg = _effective_config(engine)
    calendar = MarketCalendar.from_yaml(st.config_dir / "holidays.yaml")

    caps = detect_capabilities()
    caps["version"] = VERSION
    caps["host"] = socket.gethostname()

    handlers = build_tower_handlers(engine, st, cfg, calendar)

    # Restrict to configured job types (SIP_WORKER_JOBS env var).
    job_types = _allowed_job_types(handlers)
    active_handlers = {
        k: v for k, v in handlers.items()
        if job_types is None or k in job_types
    }

    log.info(
        "Tower worker starting | queue=tower | handlers=%d | gpu=%s | host=%s",
        len(active_handlers), caps.get("gpu_name", "none"), caps["host"],
    )

    runner = JobRunner(
        engine,
        active_handlers,
        queue=os.environ.get("SIP_WORKER_QUEUE", "tower"),
        kind="tower",
        concurrency=int(os.environ.get("SIP_WORKER_CONCURRENCY", st.worker_concurrency)),
        lease_seconds=st.lease_seconds,
        poll_interval=st.poll_interval_seconds,
        capabilities={**caps, "job_types": job_types or list(handlers)},
        version=VERSION,
    )
    runner.install_signal_handlers()
    runner.run_forever()


if __name__ == "__main__":
    main()

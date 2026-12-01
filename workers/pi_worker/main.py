"""Pi worker entrypoint: job runner + APScheduler (enqueue only) in one container.

Job filtering: if SIP_WORKER_JOBS is set (comma-separated list), only those job types
are claimed from the queue.  This keeps the Pi lean — heavy analysis jobs stay in the
queue until the Tower comes online and claims them.
"""

from __future__ import annotations

import logging
import os
import threading
from datetime import date

from sqlalchemy import text

from common.config import AppConfig, get_settings, load_app_config
from common.logging import configure_logging
from common.market_calendar import MarketCalendar
from database.session import make_engine, session_factory
from providers.factory import build_provider
from workers.pi_worker.handlers import build_handlers
from workers.pi_worker.scheduler import bootstrap, build_scheduler, enqueue_ingestion
from workers.runner import JobRunner

log = logging.getLogger("sip.pi_worker")


def effective_config(engine) -> AppConfig:
    cfg = load_app_config()
    with session_factory(engine)() as s:
        overrides = {r.key: r.value for r in s.execute(text("SELECT key, value FROM system_settings"))}
    return cfg.merged(overrides) if overrides else cfg


def _allowed_job_types(all_handlers: dict) -> list[str] | None:
    """Return filtered job type list from SIP_WORKER_JOBS env var, or None (= all handlers)."""
    raw = os.environ.get("SIP_WORKER_JOBS", "").strip()
    if not raw:
        return None
    allowed = [j.strip() for j in raw.split(",") if j.strip()]
    # Only keep types that actually have a handler registered
    filtered = [j for j in allowed if j in all_handlers]
    unknown = [j for j in allowed if j not in all_handlers]
    if unknown:
        log.warning("SIP_WORKER_JOBS: unknown job types ignored: %s", unknown)
    log.info("Pi worker restricted to job types: %s", filtered)
    return filtered or None


def main() -> None:
    st = get_settings()
    configure_logging(st.log_level, "pi_worker")
    engine = make_engine()
    cfg = effective_config(engine)
    calendar = MarketCalendar.from_yaml(st.config_dir / "holidays.yaml")
    provider = build_provider(st, calendar, date.today())
    if provider.is_demo:
        log.warning("DEMO MODE: synthetic data only - configure SIP_PROVIDER for real data")
    handlers = build_handlers(engine, st, cfg, calendar, provider)

    # Restrict to collection-only jobs when SIP_WORKER_JOBS is set (Pi lean mode).
    job_types = _allowed_job_types(handlers)
    active_handlers = {k: v for k, v in handlers.items() if job_types is None or k in job_types}

    bootstrap(engine, cfg)
    with session_factory(engine)() as s:  # first run: queue the whole initial ingestion (priority ordered)
        done = s.execute(text("SELECT count(*) FROM instruments")).scalar()
    if done:
        enqueue_ingestion(engine, cfg)
    sch = build_scheduler(engine, cfg, calendar)
    threading.Thread(target=sch.start, daemon=True, name="scheduler").start()
    runner = JobRunner(
        engine,
        active_handlers,
        queue=os.environ.get("SIP_WORKER_QUEUE", "pi"),
        kind="pi",
        concurrency=st.worker_concurrency,
        lease_seconds=st.lease_seconds,
        poll_interval=st.poll_interval_seconds,
        capabilities={"provider": provider.name, "demo": provider.is_demo,
                      "job_types": job_types or list(handlers)},
    )
    runner.install_signal_handlers()
    runner.run_forever()
    sch.shutdown(wait=False)


if __name__ == "__main__":
    main()

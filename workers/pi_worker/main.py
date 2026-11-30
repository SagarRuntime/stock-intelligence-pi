"""Pi worker entrypoint: job runner + APScheduler (enqueue only) in one container."""

from __future__ import annotations

import logging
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
    bootstrap(engine, cfg)
    with session_factory(engine)() as s:  # first run: queue the whole initial ingestion (priority ordered)
        done = s.execute(text("SELECT count(*) FROM instruments")).scalar()
    if done:
        enqueue_ingestion(engine, cfg)
    sch = build_scheduler(engine, cfg, calendar)
    threading.Thread(target=sch.start, daemon=True, name="scheduler").start()
    runner = JobRunner(engine, handlers, queue="pi", kind="pi", concurrency=st.worker_concurrency,
                       lease_seconds=st.lease_seconds, poll_interval=st.poll_interval_seconds,
                       capabilities={"provider": provider.name, "demo": provider.is_demo})
    runner.install_signal_handlers()
    runner.run_forever()
    sch.shutdown(wait=False)


if __name__ == "__main__":
    main()

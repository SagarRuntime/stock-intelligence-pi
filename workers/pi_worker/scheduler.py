"""APScheduler process on the Pi: it only ENQUEUES jobs; actual work happens in the job runner.
Market hours come from the exchange calendar (never hard-coded).

Pi does ALL analysis (indicators, S/R zones, alerts, fundamentals, sector, performance).
Tower only does: llm_extraction, pdf_extraction, ocr, embedding_generation,
                 document_download, customer_supplier_extraction.
"""

from __future__ import annotations

import logging
from datetime import datetime

from apscheduler.schedulers.blocking import BlockingScheduler
from sqlalchemy import Engine, text

from backend.services import jobs
from common.config import AppConfig
from common.market_calendar import MarketCalendar
from common.timeutil import IST, utcnow
from database.session import session_factory

log = logging.getLogger("sip.scheduler")


def enqueue_ingestion(engine: Engine, cfg: AppConfig, only_watchlist: bool = False) -> int:
    """One historical/incremental download job per instrument, lower priority number = sooner.
    Job priority: 100 + instrument.priority*10 so the watchlist (1) always runs first."""
    sf = session_factory(engine)
    n = 0
    with sf() as s:
        q = ("SELECT id, priority FROM instruments WHERE listing_status='LISTED' AND trading_status='ACTIVE'"
             + (" AND priority = 1" if only_watchlist else "") + " ORDER BY priority, id")
        for r in s.execute(text(q)).all():
            if jobs.enqueue(s, "historical_price_download", entity_id=r.id, priority=100 + r.priority * 10,
                            dedupe_key=f"hist:{r.id}", algo_version=cfg.ind_version):
                n += 1
        s.commit()
    return n


def enqueue_analysis(engine: Engine, cfg: AppConfig) -> int:
    """Queue support_calculation for every active instrument after EOD price download.

    Pi does ALL analysis — indicators, S/R zones, alert scoring.
    Priority 200+ so analysis runs after all price downloads (100-190) complete.
    """
    sf = session_factory(engine)
    n = 0
    with sf() as s:
        rows = s.execute(
            text("SELECT id, priority FROM instruments WHERE listing_status='LISTED' AND trading_status='ACTIVE' ORDER BY priority, id")
        ).all()
        for r in rows:
            if jobs.enqueue(s, "support_calculation", entity_id=r.id,
                            priority=200 + r.priority * 10,
                            dedupe_key=f"support:{r.id}",
                            algo_version=cfg.algo_version):
                n += 1
        s.commit()
    log.info("scheduler: enqueued %d support_calculation jobs after EOD", n)
    return n


def enqueue_fundamentals(engine: Engine, cfg: AppConfig) -> int:
    """Queue financial_result_sync + shareholding_sync + dividend_sync for all instruments.
    Runs weekly (Sunday night). Priority 300+ so it runs after analysis.
    """
    sf = session_factory(engine)
    n = 0
    with sf() as s:
        rows = s.execute(
            text("SELECT id FROM instruments WHERE listing_status='LISTED' AND trading_status='ACTIVE' ORDER BY priority, id")
        ).all()
        for r in rows:
            for jtype, prio in [
                ("financial_result_sync", 300),
                ("shareholding_sync", 310),
                ("dividend_sync", 320),
            ]:
                if jobs.enqueue(s, jtype, entity_id=r.id,
                                priority=prio,
                                dedupe_key=f"{jtype}:{r.id}"):
                    n += 1
        s.commit()
    log.info("scheduler: enqueued %d fundamentals jobs", n)
    return n


def bootstrap(engine: Engine, cfg: AppConfig) -> None:
    sf = session_factory(engine)
    with sf() as s:
        jobs.enqueue(s, "instrument_sync", priority=1, dedupe_key="instrument_sync")
        # Queue screener ingestion if files exist
        import os
        screener_dir = os.environ.get("SIP_SCREENER_DIR", "/data/market-data/screener")
        if os.path.isdir(screener_dir) and any(
            f.endswith((".xlsx", ".xls")) for f in os.listdir(screener_dir)
        ):
            jobs.enqueue(s, "screener_excel_sync", priority=50, dedupe_key="screener_excel_sync")
        s.commit()


def build_scheduler(engine: Engine, cfg: AppConfig, calendar: MarketCalendar) -> BlockingScheduler:
    sf = session_factory(engine)
    sch = BlockingScheduler(timezone=IST)

    def watchlist_tick() -> None:
        if calendar.is_market_open(utcnow()):
            enqueue_ingestion(engine, cfg, only_watchlist=True)

    def eod_tick() -> None:
        """After market close: download prices for ALL instruments, then queue analysis."""
        if calendar.is_trading_day(datetime.now(IST).date()):
            enqueue_ingestion(engine, cfg)
            # Pi does all analysis — queue support_calculation right after EOD download.
            enqueue_analysis(engine, cfg)

    def notify_tick() -> None:
        with sf() as s:
            jobs.enqueue(s, "notify_pending", priority=5, dedupe_key="notify_pending")
            s.commit()

    def news_tick() -> None:
        """Enqueue news fetch: every 30 min during market hours, every 2 hours otherwise."""
        with sf() as s:
            jobs.enqueue(s, "news_fetch", priority=50, dedupe_key="news_fetch")
            s.commit()

    def announcement_tick() -> None:
        with sf() as s:
            jobs.enqueue(s, "announcement_sync", priority=55, dedupe_key="announcement_sync")
            s.commit()

    def sector_tick() -> None:
        """Update sector snapshots nightly after analysis completes."""
        with sf() as s:
            jobs.enqueue(s, "sector_update", priority=400, dedupe_key="sector_update")
            s.commit()

    def performance_tick() -> None:
        """Evaluate alert outcomes nightly."""
        with sf() as s:
            jobs.enqueue(s, "trigger_performance_update", priority=450, dedupe_key="trigger_performance_update")
            s.commit()

    def screener_tick() -> None:
        """Re-ingest Screener Excel files if present (weekly)."""
        import os
        screener_dir = os.environ.get("SIP_SCREENER_DIR", "/data/market-data/screener")
        if os.path.isdir(screener_dir) and any(
            f.endswith((".xlsx", ".xls")) for f in os.listdir(screener_dir)
        ):
            with sf() as s:
                jobs.enqueue(s, "screener_excel_sync", priority=350, dedupe_key="screener_excel_sync")
                s.commit()

    def nightly() -> None:
        with sf() as s:
            jobs.enqueue(s, "data_quality_scan", priority=900, dedupe_key="dq_scan")
            jobs.enqueue(s, "maintenance", priority=950, dedupe_key="maintenance")
            s.commit()
        sector_tick()
        performance_tick()

    def weekly_fundamentals() -> None:
        """Sunday night: refresh fundamentals for all instruments."""
        enqueue_fundamentals(engine, cfg)
        screener_tick()

    hh, mm = (int(x) for x in cfg.schedule.eod_run_after_ist.split(":"))
    qh, qm = (int(x) for x in cfg.schedule.data_quality_scan_ist.split(":"))

    sch.add_job(watchlist_tick, "interval", minutes=cfg.schedule.watchlist_refresh_minutes, id="watchlist",
                max_instances=1, coalesce=True)
    sch.add_job(eod_tick, "cron", day_of_week="mon-fri", hour=hh, minute=mm, id="eod",
                max_instances=1, coalesce=True)
    sch.add_job(notify_tick, "interval", minutes=1, id="notify", max_instances=1, coalesce=True)
    sch.add_job(nightly, "cron", hour=qh, minute=qm, id="nightly", max_instances=1, coalesce=True)
    sch.add_job(news_tick, "interval", minutes=30, id="news_fetch", max_instances=1, coalesce=True)
    sch.add_job(announcement_tick, "interval", minutes=60, id="announcement_sync", max_instances=1, coalesce=True)
    # Weekly fundamentals: Sunday at 01:00 IST
    sch.add_job(weekly_fundamentals, "cron", day_of_week="sun", hour=1, minute=0,
                id="weekly_fundamentals", max_instances=1, coalesce=True)
    return sch

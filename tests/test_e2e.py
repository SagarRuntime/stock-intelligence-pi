"""Sample end-to-end run: demo provider -> job queue -> candles -> indicators/zones -> alerts -> Telegram (mocked)."""

import os
from datetime import UTC, datetime

import httpx
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from backend.services import jobs as q
from backend.services.notify import DISCLAIMER, TelegramNotifier, dispatch_pending
from common.config import AppConfig, Settings
from providers.demo import DemoProvider
from workers.pi_worker.handlers import build_handlers
from workers.pi_worker.scheduler import bootstrap, enqueue_ingestion
from workers.runner import JobRunner

NOW = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)
CONC = int(os.environ.get("SIP_TEST_CONCURRENCY", "4"))  # lower only on thread-starved sandboxes


def test_full_pipeline(engine, calendar, monkeypatch):
    cfg = AppConfig()
    provider = DemoProvider(calendar, calendar.last_completed_session(NOW))
    settings = Settings(provider="demo", env="test")
    S = sessionmaker(bind=engine, expire_on_commit=False)
    # the analysis uses utcnow(); pin it so "data is current" is deterministic
    import backend.services.analysis as an
    monkeypatch.setattr(an, "utcnow", lambda: NOW)

    handlers = build_handlers(engine, settings, cfg, calendar, provider)
    runner = JobRunner(engine, handlers, concurrency=CONC, lease_seconds=60, poll_interval=0.05)

    bootstrap(engine, cfg)
    for _ in range(3):
        runner.process_once(limit=CONC)
        runner.drain(30)
    enqueue_ingestion(engine, cfg)  # instrument_sync already queued them; dedupe_key makes this a safe no-op
    for _ in range(400):
        if runner.process_once(limit=CONC) == 0 and not runner._inflight:
            with S() as s:
                if not s.execute(text("SELECT count(*) FROM jobs WHERE status IN ('pending','retry','leased','running')")).scalar():
                    break
        runner.drain(30)
    runner.drain(60)

    with S() as s:
        stats = q.stats(s)
        assert stats.get("dead-letter", 0) == 0 and stats.get("failed", 0) == 0, stats
        assert s.execute(text("SELECT count(DISTINCT instrument_id) FROM candles")).scalar() == 37
        assert s.execute(text("SELECT count(*) FROM sr_zones")).scalar() > 100
        assert s.execute(text("SELECT count(*) FROM indicators_daily")).scalar() >= 30
        ps = s.execute(text("SELECT status, is_demo FROM provider_state WHERE provider='demo'")).one()
        assert ps.status == "DEMO" and ps.is_demo
        alerts = s.execute(text("SELECT i.symbol, a.trigger_type, a.is_demo FROM alert_events a JOIN instruments i ON i.id=a.instrument_id")).all()
        print("ALERTS:", alerts)
        assert alerts and all(a.is_demo for a in alerts)

        # Telegram (mock): message content + disclaimer + demo banner, token never leaks into errors
        sent = []

        def h(req: httpx.Request):
            sent.append(req.read().decode())
            return httpx.Response(200, json={"ok": True})

        notifier = TelegramNotifier("123456:ABCDEFGHIJKLMNOPQRSTUVWXYZ012345", "42", transport=httpx.MockTransport(h))
        res = dispatch_pending(s, [notifier], "http://pi.local:8501", 50)
        s.commit()
        assert res["sent"] == len(alerts) and res["failed"] == 0
        assert all(DISCLAIMER in m and "DEMO DATA" in m for m in sent)
        assert s.execute(text("SELECT count(*) FROM alert_events WHERE notification_status='SENT'")).scalar() == len(alerts)
        # second dispatch sends nothing (no duplicates)
        assert dispatch_pending(s, [notifier], "http://pi.local:8501", 50) == {"sent": 0, "failed": 0}


def test_rerun_does_not_duplicate_alerts(engine, calendar, monkeypatch):
    import backend.services.analysis as an
    from backend.services import ingestion
    from backend.services.analysis import analyse_instrument
    monkeypatch.setattr(an, "utcnow", lambda: NOW)
    cfg = AppConfig()
    provider = DemoProvider(calendar, calendar.last_completed_session(NOW))
    S = sessionmaker(bind=engine, expire_on_commit=False)
    with S() as s:
        ingestion.sync_instruments(s, provider)
        iid = s.execute(text("SELECT id FROM instruments WHERE symbol='HDFCBANK'")).scalar()
        ingestion.ingest_instrument(s, provider, iid, "NSE", "HDFCBANK", calendar, 3, NOW)
        s.commit()
        analyse_instrument(s, iid, cfg, calendar, now=NOW)
        s.commit()
        n1 = s.execute(text("SELECT count(*) FROM alert_events")).scalar()
        for _ in range(3):
            analyse_instrument(s, iid, cfg, calendar, now=NOW)
            s.commit()
        assert s.execute(text("SELECT count(*) FROM alert_events")).scalar() == n1

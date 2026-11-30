"""Job handlers executed by the Pi worker. All idempotent (safe to re-run after a crash)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from sqlalchemy import Engine, text

from backend.services import ingestion, jobs
from backend.services.analysis import analyse_instrument, benchmark_series
from backend.services.dataquality import scan_instrument
from backend.services.notify import build_notifiers, dispatch_pending
from common.config import AppConfig, Settings
from common.market_calendar import MarketCalendar
from database.session import session_factory
from providers.base import MarketDataProvider, ProviderError
from workers.runner import JobContext, NonRetryable

log = logging.getLogger("sip.pi_worker")


def build_handlers(engine: Engine, settings: Settings, cfg: AppConfig, calendar: MarketCalendar,
                   provider: MarketDataProvider) -> dict[str, Callable[[JobContext], dict[str, Any] | None]]:
    sf = session_factory(engine)

    def _provider_state(ok: bool, err: str | None = None) -> None:
        with sf() as s:
            s.execute(text(
                """INSERT INTO provider_state (provider, status, is_demo, last_success_at, last_error_at, last_error, consecutive_failures)
                   VALUES (:p, :st, :d, CASE WHEN :ok THEN now() END, CASE WHEN :ok THEN NULL ELSE now() END, :e, CASE WHEN :ok THEN 0 ELSE 1 END)
                   ON CONFLICT (provider) DO UPDATE SET
                     status = CASE WHEN :ok THEN (CASE WHEN :d THEN 'DEMO' ELSE 'OK' END)
                                   WHEN provider_state.consecutive_failures + 1 >= 5 THEN 'DOWN' ELSE 'DEGRADED' END,
                     last_success_at = CASE WHEN :ok THEN now() ELSE provider_state.last_success_at END,
                     last_error_at = CASE WHEN :ok THEN provider_state.last_error_at ELSE now() END,
                     last_error = CASE WHEN :ok THEN provider_state.last_error ELSE :e END,
                     consecutive_failures = CASE WHEN :ok THEN 0 ELSE provider_state.consecutive_failures + 1 END,
                     is_demo = :d, updated_at = now()"""),
                {"p": provider.name, "st": "DEMO" if provider.is_demo else "OK", "d": provider.is_demo,
                 "ok": ok, "e": (err or "")[:300]})
            s.commit()

    def instrument_sync(ctx: JobContext) -> dict[str, Any]:
        try:
            provider.list_instruments()  # fail early (and record provider state) if unreachable
        except ProviderError as exc:
            _provider_state(False, str(exc))
            raise
        with sf() as s:
            res = ingestion.sync_instruments(s, provider)
            s.commit()
        _provider_state(True)
        from workers.pi_worker.scheduler import enqueue_ingestion

        res["ingestion_jobs_enqueued"] = enqueue_ingestion(engine, cfg)  # priority-ordered initial ingestion
        return res

    def historical_price_download(ctx: JobContext) -> dict[str, Any]:
        iid = ctx.entity_id
        if iid is None:
            raise NonRetryable("entity_id required")
        with sf() as s:
            inst = s.execute(text("SELECT exchange, symbol FROM instruments WHERE id=:i"), {"i": iid}).one_or_none()
        if inst is None:
            raise NonRetryable(f"unknown instrument {iid}")
        ctx.check()
        try:
            with sf() as s:
                res = ingestion.ingest_instrument(s, provider, iid, inst.exchange, inst.symbol, calendar,
                                                  cfg.schedule.history_years_demo if provider.is_demo else cfg.schedule.history_years)
                s.commit()
        except ProviderError as exc:
            with sf() as s:
                ingestion.record_failure(s, iid, str(exc))
                s.commit()
            _provider_state(False, str(exc))
            raise
        _provider_state(True)
        if res.get("stored", 0) > 0 or ctx.input.get("force_analysis"):
            with sf() as s:
                jobs.enqueue(s, "support_calculation", entity_id=iid, priority=ctx.job["priority"],
                             dedupe_key=f"support:{iid}", algo_version=cfg.algo_version)
                s.commit()
        return res

    def support_calculation(ctx: JobContext) -> dict[str, Any]:
        iid = ctx.entity_id
        if iid is None:
            raise NonRetryable("entity_id required")
        with sf() as s:
            bench = benchmark_series(s, cfg)
            res = analyse_instrument(s, iid, cfg, calendar, bench)
            s.commit()
        return res

    def data_quality_scan(ctx: JobContext) -> dict[str, Any]:
        with sf() as s:
            ids = [r[0] for r in s.execute(text("SELECT id FROM instruments WHERE instrument_type='EQUITY' AND listing_status='LISTED'"))]
        found = 0
        for n, iid in enumerate(ids):
            ctx.check()
            with sf() as s:
                found += scan_instrument(s, iid, calendar, cfg)
                s.commit()
            if n % 25 == 0:
                ctx.progress(int(100 * n / max(len(ids), 1)))
        return {"instruments": len(ids), "issues": found}

    def notify_pending(ctx: JobContext) -> dict[str, Any]:
        with sf() as s:
            res = dispatch_pending(s, build_notifiers(settings), settings.dashboard_url, cfg.alerts.max_alerts_per_run)
            s.commit()
        return res

    def maintenance(ctx: JobContext) -> dict[str, Any]:
        with sf() as s:
            n = jobs.purge_old(s, cfg.retention.job_history_days)
            s.execute(text("DELETE FROM provider_request_log WHERE requested_at < now() - make_interval(days => :d)"),
                      {"d": cfg.retention.provider_audit_days})
            s.execute(text("DELETE FROM audit_log WHERE at < now() - make_interval(days => :d)"), {"d": cfg.retention.audit_log_days})
            s.execute(text("DELETE FROM health_checks WHERE checked_at < now() - interval '14 days'"))
            s.execute(text("DELETE FROM candles WHERE timeframe <> '1d' AND ts < now() - make_interval(days => :d)"),
                      {"d": cfg.retention.intraday_days})
            s.commit()
        return {"purged_jobs": n}

    return {
        "instrument_sync": instrument_sync,
        "historical_price_download": historical_price_download,
        "support_calculation": support_calculation,
        "indicator_calculation": support_calculation,
        "data_quality_scan": data_quality_scan,
        "notify_pending": notify_pending,
        "maintenance": maintenance,
    }

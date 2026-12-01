"""Job handlers executed by the Pi worker. All idempotent (safe to re-run after a crash)."""

from __future__ import annotations

import logging
import os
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

    phase2 = _build_phase2_handlers(engine, settings, cfg, calendar, provider)
    phase34 = _build_phase34_handlers(engine, settings, cfg, calendar, provider)
    phase5 = _build_news_handlers(engine, settings, cfg)
    return {**phase2, **phase34, **phase5, **{
        "instrument_sync": instrument_sync,
        "historical_price_download": historical_price_download,
        "support_calculation": support_calculation,
        "indicator_calculation": support_calculation,
        "data_quality_scan": data_quality_scan,
        "notify_pending": notify_pending,
        "maintenance": maintenance,
        # Analysis aliases — Pi does ALL analysis; Tower only does LLM/OCR/PDF/embeddings.
        "bhavcopy_ingest": historical_price_download,
    }}


# ── Phase 2 handlers ──────────────────────────────────────────────────────────
def _build_phase2_handlers(engine, settings, cfg, calendar, provider):
    """Returns Phase 2 handler dict; merged into the main handlers dict."""
    from backend.services.fundamentals import (
        compute_sector_snapshot,
        ingest_dividends,
        ingest_shareholding,
        ingest_statements,
        upsert_sector_snapshot,
    )
    from providers.demo_fundamentals import (
        generate_annual_statements,
        generate_dividends,
        generate_quarterly_statements,
        generate_shareholding,
    )
    sf2 = session_factory(engine)

    def financial_result_sync(ctx: JobContext) -> dict:
        iid = ctx.entity_id
        if iid is None:
            raise NonRetryable("entity_id required")
        with sf2() as s:
            inst = s.execute(
                text("SELECT symbol, sector, is_demo FROM instruments WHERE id=:i"), {"i": iid}
            ).mappings().one_or_none()
        if not inst:
            raise NonRetryable(f"unknown instrument {iid}")
        ctx.check()
        # Phase 1: demo only. Phase 2+ will call real provider APIs here.
        ann = generate_annual_statements(inst["symbol"], inst["sector"])
        qtr = generate_quarterly_statements(inst["symbol"], inst["sector"])
        with sf2() as s:
            r1 = ingest_statements(s, iid, ann, is_demo=True)
            r2 = ingest_statements(s, iid, qtr, is_demo=True)
            s.commit()
        return {"annual": r1["stored"], "quarterly": r2["stored"]}

    def shareholding_sync(ctx: JobContext) -> dict:
        iid = ctx.entity_id
        if iid is None:
            raise NonRetryable("entity_id required")
        with sf2() as s:
            sym = s.execute(text("SELECT symbol FROM instruments WHERE id=:i"), {"i": iid}).scalar()
        rows = generate_shareholding(sym)
        with sf2() as s:
            n = ingest_shareholding(s, iid, rows, is_demo=True)
            s.commit()
        return {"stored": n}

    def dividend_sync(ctx: JobContext) -> dict:
        iid = ctx.entity_id
        if iid is None:
            raise NonRetryable("entity_id required")
        with sf2() as s:
            sym = s.execute(text("SELECT symbol FROM instruments WHERE id=:i"), {"i": iid}).scalar()
        rows = generate_dividends(sym)
        with sf2() as s:
            n = ingest_dividends(s, iid, rows, is_demo=True)
            s.commit()
        return {"stored": n}

    def sector_update(ctx: JobContext) -> dict:
        with sf2() as s:
            sectors = [r[0] for r in s.execute(
                text("SELECT DISTINCT sector FROM instruments WHERE sector IS NOT NULL AND listing_status='LISTED'")
            )]
        updated = 0
        for sec in sectors:
            ctx.check()
            with sf2() as s:
                snap = compute_sector_snapshot(s, sec)
                if snap:
                    upsert_sector_snapshot(s, snap)
                    s.commit()
                    updated += 1
        return {"sectors_updated": updated}

    def screener_excel_sync(ctx: JobContext) -> dict:
        """Ingest Screener.in Excel files from SIP_SCREENER_DIR."""
        from pathlib import Path
        screener_dir = Path(settings.screener_dir if hasattr(settings, "screener_dir") else
                           os.environ.get("SIP_SCREENER_DIR", "/data/market-data/screener"))
        if not screener_dir.exists():
            return {"status": "screener_dir_not_found", "path": str(screener_dir)}
        files = list(screener_dir.glob("*.xlsx")) + list(screener_dir.glob("*.xls"))
        if not files:
            return {"status": "no_files", "path": str(screener_dir)}
        from backend.services.fundamentals import ingest_statements
        from providers.screener_excel import ScreenerExcelProvider
        provider = ScreenerExcelProvider(screener_dir)
        processed = 0
        for f in files:
            sym = f.stem.upper()
            with sf2() as s:
                iid = s.execute(text("SELECT id FROM instruments WHERE symbol=:s AND exchange='NSE'"), {"s": sym}).scalar()
                if not iid:
                    iid = s.execute(text("SELECT id FROM instruments WHERE symbol=:s"), {"s": sym}).scalar()
            if not iid:
                log.debug("screener: no instrument found for %s", sym)
                continue
            try:
                stmts = provider.fetch_fundamentals(sym)
                if stmts:
                    with sf2() as s:
                        ingest_statements(s, iid, stmts, is_demo=False)
                        s.commit()
                    processed += 1
            except Exception as exc:
                log.warning("screener ingest failed for %s: %s", sym, exc)
            ctx.check()
        return {"processed": processed, "total_files": len(files)}

    return {
        "screener_excel_sync": screener_excel_sync,
        "financial_result_sync": financial_result_sync,
        "shareholding_sync": shareholding_sync,
        "dividend_sync": dividend_sync,
        "sector_update": sector_update,
    }


# ── Phase 3+4 handlers ────────────────────────────────────────────────────────
def _build_phase34_handlers(engine, settings, cfg, calendar, provider):
    """Returns Phase 3+4 handler dict; merged into the main handlers dict."""
    from backend.services.documents import generate_demo_intelligence
    from backend.services.outcomes import run_pending_outcome_evaluations
    from common.timeutil import utcnow

    sf34 = session_factory(engine)

    def demo_intelligence_sync(ctx: JobContext) -> dict:
        iid = ctx.entity_id
        if iid is None:
            raise NonRetryable("entity_id required")
        with sf34() as s:
            sym = s.execute(text("SELECT symbol FROM instruments WHERE id=:i"), {"i": iid}).scalar()
        if not sym:
            raise NonRetryable(f"unknown instrument {iid}")
        with sf34() as s:
            result = generate_demo_intelligence(s, iid, sym)
            s.commit()
        return result

    def trigger_performance_update(ctx: JobContext) -> dict:
        """Evaluate outcomes for all alerts that have enough data."""
        as_of = utcnow().date()
        with sf34() as s:
            result = run_pending_outcome_evaluations(s, as_of)
            s.commit()
        return result

    def backtest(ctx: JobContext) -> dict:
        """Run a backtest for an instrument."""
        from datetime import date as _date

        from analytics.backtest import backtest_strategy
        from backend.services.analysis import load_candles

        iid = ctx.entity_id
        if iid is None:
            raise NonRetryable("entity_id required")
        inp = ctx.input or {}
        start_date = _date.fromisoformat(inp["start_date"]) if inp.get("start_date") else None
        end_date = _date.fromisoformat(inp["end_date"]) if inp.get("end_date") else None

        with sf34() as s:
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

    return {
        "demo_intelligence_sync": demo_intelligence_sync,
        "trigger_performance_update": trigger_performance_update,
        "backtest": backtest,
    }


# ── Phase 5 news handlers ─────────────────────────────────────────────────────
def _build_news_handlers(engine, settings, cfg):
    """Returns Phase 5 news/announcement handler dict."""
    from backend.services.news import ingest_announcements, ingest_news

    sf5 = session_factory(engine)

    def news_fetch(ctx: JobContext) -> dict:
        """Fetch RSS news for all watchlist instruments."""
        if not settings.news_enabled:
            return {"skipped": True, "reason": "news_enabled=false"}
        try:
            from providers.news_feeds import NewsFeedsProvider
        except ImportError as exc:
            log.warning("news_fetch: import error: %s", exc)
            return {"error": str(exc)}

        sources = [s.strip() for s in settings.news_sources.split(",") if s.strip()]
        provider = NewsFeedsProvider(sources=sources)

        with sf5() as s:
            rows = s.execute(
                text("SELECT id, symbol FROM instruments WHERE priority = 1 AND listing_status='LISTED'")
            ).all()

        total = 0
        for iid, symbol in rows:
            ctx.check()
            try:
                items = provider.fetch_news(symbol, days=settings.news_lookback_days)
                with sf5() as s:
                    n = ingest_news(s, iid, items, is_demo=False)
                    s.commit()
                total += n
            except Exception as exc:
                log.warning("news_fetch: failed for %s: %s", symbol, exc)
        return {"instruments": len(rows), "stored": total}

    def announcement_sync(ctx: JobContext) -> dict:
        """Fetch NSE/BSE corporate announcements for all instruments."""
        if not settings.news_enabled:
            return {"skipped": True, "reason": "news_enabled=false"}
        try:
            from providers.news_feeds import NewsFeedsProvider
        except ImportError as exc:
            log.warning("announcement_sync: import error: %s", exc)
            return {"error": str(exc)}

        sources = [s.strip() for s in settings.news_sources.split(",") if s.strip()]
        provider = NewsFeedsProvider(sources=sources)

        try:
            announcements = provider.fetch_all_announcements(days=1)
        except Exception as exc:
            log.warning("announcement_sync: fetch failed: %s", exc)
            return {"error": str(exc)}

        with sf5() as s:
            n = ingest_announcements(s, announcements)
            s.commit()
        return {"stored": n, "fetched": len(announcements)}

    return {
        "news_fetch": news_fetch,
        "announcement_sync": announcement_sync,
    }

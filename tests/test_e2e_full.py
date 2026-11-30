"""Full end-to-end pipeline test: instrument sync -> candles -> indicators -> zones ->
alerts -> fundamentals -> outcomes -> tower worker heartbeat/job cycle.

Uses the shared `engine` fixture (real PostgreSQL via pgserver).
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import text

# ── Helpers ───────────────────────────────────────────────────────────────────

def _insert_demo_instrument(session, symbol: str = "E2ETEST", sector: str = "Technology") -> int:
    session.execute(text(
        "INSERT INTO instruments (exchange, symbol, name, instrument_type, sector, is_demo) "
        "VALUES ('NSE',:sym,:sym,'EQUITY',:sec,true)"
    ), {"sym": symbol, "sec": sector})
    session.commit()
    return session.execute(
        text("SELECT id FROM instruments WHERE symbol=:s"), {"s": symbol}
    ).scalar()


def _insert_candles(session, iid: int, n: int = 250, base_price: float = 100.0) -> None:
    """Insert n daily candles with a simple trending price."""
    import numpy as np
    rng = [datetime(2023, 1, 2, 3, 30, tzinfo=UTC) + timedelta(days=i) for i in range(n)]
    np.random.seed(99)
    prices = base_price + np.cumsum(np.random.randn(n) * 0.5)
    prices = np.maximum(prices, 10.0)
    for ts, price in zip(rng, prices, strict=False):
        session.execute(text(
            "INSERT INTO candles (instrument_id, timeframe, ts, open, high, low, close, volume, provider, is_demo) "
            "VALUES (:i,'1d',:ts,:p,:ph,:pl,:p,500000,'demo',true) ON CONFLICT DO NOTHING"
        ), {"i": iid, "ts": ts, "p": float(price),
            "ph": float(price * 1.01), "pl": float(price * 0.99)})
    session.commit()


def _insert_alert(session, iid: int, trigger_date: date, price: float,
                  invalidation: float | None = None) -> str:
    alert_id = uuid.uuid4()
    ts = datetime(trigger_date.year, trigger_date.month, trigger_date.day, 10, 0, tzinfo=UTC)
    dk = f"e2e:{alert_id}"
    session.execute(text(
        "INSERT INTO alert_events "
        "(id, instrument_id, exchange, trigger_type, triggered_at, trigger_price, "
        "invalidation_level, reasons, indicator_snapshot, algo_version, config_hash, "
        "is_demo, dedupe_key, notification_status) "
        "VALUES (:id,:iid,'NSE','ENTERING_SUPPORT',:ts,:tp,:inv,'[]'::jsonb,'{}'::jsonb,"
        "'v1','abc123',true,:dk,'PENDING')"
    ), {"id": alert_id, "iid": iid, "ts": ts, "tp": price, "inv": invalidation, "dk": dk})
    session.commit()
    return str(alert_id)


# ── E2E: Full pipeline ────────────────────────────────────────────────────────

class TestFullPipeline:
    def test_instrument_candle_indicator_zone_alert_chain(self, session, calendar):
        """Full chain: instrument -> candles -> indicators -> zones -> alerts."""
        from backend.services.analysis import analyse_instrument
        from common.config import AppConfig

        cfg = AppConfig()
        iid = _insert_demo_instrument(session, "CHAIN01")
        _insert_candles(session, iid, n=250)

        result = analyse_instrument(session, iid, cfg, calendar, bench=None)
        session.commit()

        assert result["status"] == "ok"
        assert result["zones"] >= 0

    def test_fundamentals_ingestion(self, session):
        """Financial statements and ratios are stored for demo instruments."""
        from backend.services.fundamentals import ingest_statements
        from providers.demo_fundamentals import generate_annual_statements

        iid = _insert_demo_instrument(session, "FUND01")
        stmts = generate_annual_statements("FUND01", "Technology")
        result = ingest_statements(session, iid, stmts, is_demo=True)
        session.commit()
        assert result["stored"] >= 1

    def test_demo_intelligence_generation(self, session):
        """Demo document intelligence generates facts with source excerpts."""
        from backend.services.documents import generate_demo_intelligence, list_facts

        iid = _insert_demo_instrument(session, "INTEL01")
        result = generate_demo_intelligence(session, iid, "INTEL01")
        session.commit()

        assert result["doc_id"] > 0
        facts = list_facts(session, iid)
        assert len(facts) >= 1
        assert all(f["source_excerpt"] for f in facts)

    def test_outcome_evaluation_after_time_passage(self, session):
        """Outcomes computed after simulated time passage (no look-ahead)."""
        from backend.services.outcomes import evaluate_alert_outcomes, upsert_outcomes

        iid = _insert_demo_instrument(session, "OUTC01")
        _insert_candles(session, iid, n=150, base_price=200.0)

        trigger_date = date(2023, 1, 2)
        alert_id = _insert_alert(session, iid, trigger_date, price=200.0, invalidation=190.0)

        # Simulate 30 days passing
        as_of = date(2023, 2, 15)
        outcomes = evaluate_alert_outcomes(
            session, alert_id, iid,
            trigger_date=trigger_date,
            trigger_price=Decimal("200.0"),
            invalidation_level=Decimal("190.0"),
            nifty_instrument_id=None,
            as_of_date=as_of,
        )
        assert len(outcomes) >= 1
        upsert_outcomes(session, outcomes)
        session.commit()

        # Verify stored
        stored = session.execute(
            text("SELECT COUNT(*) FROM alert_outcomes WHERE alert_id=:a"), {"a": alert_id}
        ).scalar()
        assert stored >= 1

    def test_performance_stats_non_empty(self, session):
        """Performance stats are non-empty after outcomes are stored."""
        from backend.services.outcomes import aggregate_performance, upsert_outcomes

        iid = _insert_demo_instrument(session, "PERF01")
        alert_id = _insert_alert(session, iid, date(2024, 1, 2), 100.0, invalidation=95.0)
        upsert_outcomes(session, [{
            "alert_id": alert_id, "horizon_days": 5,
            "evaluated_on": date(2024, 1, 9),
            "return_pct": Decimal("2.0"), "mfe_pct": Decimal("3.0"),
            "mae_pct": Decimal("-1.0"), "support_held": True,
            "invalidated": False, "vs_nifty_pct": Decimal("0.5"),
        }])
        session.commit()

        result = aggregate_performance(session)
        assert result["total_evaluated"] >= 1


# ── E2E: Tower worker heartbeat + job cycle ───────────────────────────────────

class TestTowerWorkerE2E:
    def _login(self, client) -> str:
        r = client.post("/api/auth/login", json={"username": "admin", "password": "correct-horse-battery"})
        assert r.status_code == 200
        return r.json()["token"]

    def test_heartbeat_registers(self, client):
        """Tower worker heartbeat registers in worker_heartbeats table."""
        token = self._login(client)
        r = client.post(
            "/api/worker/heartbeat",
            json={
                "worker_id": "tower-e2e-01",
                "kind": "tower",
                "host": "e2e-host",
                "version": "0.3.0",
                "capabilities": {"gpu": False, "cpu_count": 4},
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r.status_code == 200
        assert r.json()["ok"] is True

    def test_job_claim_complete_via_api(self, client, session):
        """Full job claim -> complete cycle via API endpoints."""
        from backend.services.jobs import enqueue

        jid = enqueue(
            session, "pdf_extraction", queue="tower", priority=5,
            input_ref={"doc_id": 99, "instrument_id": 1, "file_path": "/tmp/e2e.pdf"},
        )
        session.commit()
        assert jid is not None

        token = self._login(client)

        # List jobs
        r = client.get("/api/worker/jobs", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200
        items = r.json()["items"]
        assert any(str(item["id"]) == str(jid) for item in items)

        # Claim
        r2 = client.post(
            f"/api/worker/jobs/{jid}/claim",
            json={"worker_id": "tower-e2e-01", "lease_seconds": 120},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r2.status_code == 200

        # Complete
        r3 = client.post(
            f"/api/worker/jobs/{jid}/complete",
            json={"worker_id": "tower-e2e-01", "output": {"pages": 10, "facts_stored": 5}},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r3.status_code == 200

        # Verify
        status = session.execute(
            text("SELECT status FROM jobs WHERE id=:i"), {"i": jid}
        ).scalar()
        assert status == "completed"

    def test_renew_lease(self, client, session):
        """Lease renewal extends the lease expiry."""
        from backend.services.jobs import enqueue

        jid = enqueue(session, "llm_extraction", queue="tower", priority=10,
                      input_ref={"text": "test", "doc_id": 1, "instrument_id": 1})
        session.commit()

        token = self._login(client)

        # Claim
        client.post(
            f"/api/worker/jobs/{jid}/claim",
            json={"worker_id": "tower-e2e-02", "lease_seconds": 60},
            headers={"Authorization": f"Bearer {token}"},
        )

        # Renew
        r = client.post(
            f"/api/worker/jobs/{jid}/renew",
            json={"worker_id": "tower-e2e-02", "lease_seconds": 300},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r.status_code == 200
        assert r.json()["ok"] is True

    def test_document_and_fact_api_cycle(self, client, session):
        """Create document -> create fact -> list facts via API."""
        session.execute(text(
            "INSERT INTO instruments (exchange, symbol, name, instrument_type, is_demo) "
            "VALUES ('NSE','E2EDOC','E2E Doc Test','EQUITY',true)"
        ))
        session.commit()
        iid = session.execute(text("SELECT id FROM instruments WHERE symbol='E2EDOC'")).scalar()

        token = self._login(client)

        # Create document
        r1 = client.post(
            "/api/worker/documents",
            json={"instrument_id": iid, "doc_type": "annual_report",
                  "title": "E2E Test Annual Report", "is_demo": True},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r1.status_code == 200
        doc_id = r1.json()["id"]
        assert doc_id > 0

        # Create fact with source_excerpt
        r2 = client.post(
            "/api/worker/facts",
            json={
                "document_id": doc_id,
                "instrument_id": iid,
                "fact_type": "business_description",
                "value": "E2E test company manufactures widgets.",
                "source_excerpt": "The company is engaged in the manufacture of precision widgets.",
                "confidence": "high",
                "extraction_model": "test",
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r2.status_code == 200
        assert r2.json()["id"] > 0

        # List facts
        r3 = client.get(f"/api/facts/{iid}", headers={"Authorization": f"Bearer {token}"})
        assert r3.status_code == 200
        facts = r3.json()["items"]
        assert len(facts) >= 1
        assert facts[0]["source_excerpt"] != ""

    def test_sector_intelligence_endpoint(self, client, session):
        """Sector intelligence endpoint returns valid structure."""
        session.execute(text(
            "INSERT INTO instruments (exchange, symbol, name, instrument_type, sector, is_demo) "
            "VALUES ('NSE','SECTEST','Sector Test Co','EQUITY','Technology',true)"
        ))
        session.commit()

        token = self._login(client)
        r = client.get("/api/sectors", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200
        # /api/sectors returns a list of sector strings (from fundamentals router)
        sectors = r.json()
        assert isinstance(sectors, list)
        assert "Technology" in sectors

        r2 = client.get("/api/sectors/Technology/intelligence",
                        headers={"Authorization": f"Bearer {token}"})
        assert r2.status_code == 200
        data = r2.json()
        assert data["sector"] == "Technology"
        assert "snapshot" in data
        assert "top_constituents" in data

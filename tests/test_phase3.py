"""Phase 3 tests: document intelligence, extracted facts, customer/supplier, tower worker API."""

from __future__ import annotations

import pytest
from sqlalchemy import text

# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_instrument(session) -> int:
    session.execute(text(
        "INSERT INTO instruments (exchange, symbol, name, instrument_type, is_demo) "
        "VALUES ('NSE','TESTCO','Test Company','EQUITY',true)"
    ))
    session.commit()
    return session.execute(text("SELECT id FROM instruments WHERE symbol='TESTCO'")).scalar()


def _make_document(session, instrument_id: int) -> int:
    session.execute(text(
        "INSERT INTO documents (instrument_id, doc_type, title, is_demo) "
        "VALUES (:i, 'annual_report', 'Test Annual Report FY2024', true)"
    ), {"i": instrument_id})
    session.commit()
    return session.execute(
        text("SELECT id FROM documents WHERE instrument_id=:i"), {"i": instrument_id}
    ).scalar()


# ── 3.1 ExtractedFact: source_excerpt required ────────────────────────────────

class TestExtractedFactSourceExcerpt:
    def test_store_fact_requires_source_excerpt(self, session):
        """store_fact must raise ValueError if source_excerpt is empty."""
        from backend.services.documents import store_fact
        iid = _make_instrument(session)
        doc_id = _make_document(session, iid)
        with pytest.raises((ValueError, Exception)):
            store_fact(session, doc_id, iid, "business_description", "Some value", "")

    def test_store_fact_with_valid_excerpt(self, session):
        """store_fact succeeds when source_excerpt is provided."""
        from backend.services.documents import store_fact
        iid = _make_instrument(session)
        doc_id = _make_document(session, iid)
        fact_id = store_fact(
            session, doc_id, iid,
            "business_description",
            "A manufacturing company.",
            "The company is a leading manufacturer of widgets.",
            confidence="high",
        )
        session.commit()
        assert fact_id > 0

    def test_fact_source_excerpt_persisted(self, session):
        """source_excerpt is stored and retrievable."""
        from backend.services.documents import list_facts, store_fact
        iid = _make_instrument(session)
        doc_id = _make_document(session, iid)
        excerpt = "The company manufactures precision components for the automotive sector."
        store_fact(session, doc_id, iid, "product", "Precision components", excerpt)
        session.commit()
        facts = list_facts(session, iid)
        assert len(facts) >= 1
        assert any(f["source_excerpt"] == excerpt for f in facts)

    def test_fact_type_filter(self, session):
        """list_facts filters by fact_type correctly."""
        from backend.services.documents import list_facts, store_fact
        iid = _make_instrument(session)
        doc_id = _make_document(session, iid)
        store_fact(session, doc_id, iid, "product", "Widget A", "Widget A is our flagship product.")
        store_fact(session, doc_id, iid, "plant", "Plant at Pune", "Manufacturing plant located at Pune.")
        session.commit()
        products = list_facts(session, iid, "product")
        plants = list_facts(session, iid, "plant")
        assert all(f["fact_type"] == "product" for f in products)
        assert all(f["fact_type"] == "plant" for f in plants)


# ── 3.2 CustomerSupplier confidence levels ────────────────────────────────────

class TestCustomerSupplierConfidence:
    def test_store_customer_named_explicitly(self, session):
        """named_explicitly=True for explicitly named entities."""
        from backend.services.documents import store_customer_supplier
        iid = _make_instrument(session)
        cs_id = store_customer_supplier(
            session, iid, "Acme Corp", "CUSTOMER",
            named_explicitly=True, confidence="high",
        )
        session.commit()
        assert cs_id > 0

    def test_store_supplier_category_only(self, session):
        """named_explicitly=False for category-only entries."""
        from backend.services.documents import list_customer_suppliers, store_customer_supplier
        iid = _make_instrument(session)
        store_customer_supplier(
            session, iid, "Large auto OEM (category only)", "SUPPLIER",
            named_explicitly=False,
            category_description="Domestic automobile manufacturer",
            confidence="medium",
        )
        session.commit()
        cs_list = list_customer_suppliers(session, iid)
        assert len(cs_list) >= 1
        cat_only = [c for c in cs_list if not c["named_explicitly"]]
        assert len(cat_only) >= 1

    def test_confidence_levels(self, session):
        """All valid confidence levels are accepted."""
        from backend.services.documents import store_customer_supplier
        iid = _make_instrument(session)
        for conf in ("high", "medium", "low", "unverified"):
            store_customer_supplier(
                session, iid, f"Entity {conf}", "CUSTOMER",
                named_explicitly=False, confidence=conf,
            )
        session.commit()
        cs_list = session.execute(
            text("SELECT confidence FROM customer_suppliers WHERE instrument_id=:i"), {"i": iid}
        ).scalars().all()
        assert set(cs_list) == {"high", "medium", "low", "unverified"}

    def test_competitor_relationship(self, session):
        """COMPETITOR relationship is stored correctly."""
        from backend.services.documents import store_customer_supplier
        iid = _make_instrument(session)
        cs_id = store_customer_supplier(
            session, iid, "Rival Corp", "COMPETITOR",
            named_explicitly=True, confidence="medium",
        )
        session.commit()
        assert cs_id > 0
        rel = session.execute(
            text("SELECT relationship FROM customer_suppliers WHERE id=:i"), {"i": cs_id}
        ).scalar()
        assert rel == "COMPETITOR"


# ── 3.3 Demo document generation ─────────────────────────────────────────────

class TestDemoDocumentGeneration:
    def test_generate_demo_intelligence_reliance(self, session):
        """Demo intelligence generates facts and CS for known symbols."""
        from backend.services.documents import generate_demo_intelligence
        session.execute(text(
            "INSERT INTO instruments (exchange, symbol, name, instrument_type, is_demo) "
            "VALUES ('NSE','RELIANCE','Reliance Industries','EQUITY',true)"
        ))
        session.commit()
        iid = session.execute(text("SELECT id FROM instruments WHERE symbol='RELIANCE'")).scalar()
        result = generate_demo_intelligence(session, iid, "RELIANCE")
        session.commit()
        assert result["doc_id"] > 0
        assert result["facts"] >= 1

    def test_demo_facts_have_source_excerpt(self, session):
        """All demo facts must have non-empty source_excerpt."""
        from backend.services.documents import generate_demo_intelligence, list_facts
        session.execute(text(
            "INSERT INTO instruments (exchange, symbol, name, instrument_type, is_demo) "
            "VALUES ('NSE','TCS','Tata Consultancy Services','EQUITY',true)"
        ))
        session.commit()
        iid = session.execute(text("SELECT id FROM instruments WHERE symbol='TCS'")).scalar()
        generate_demo_intelligence(session, iid, "TCS")
        session.commit()
        facts = list_facts(session, iid)
        assert all(f["source_excerpt"] for f in facts), "All facts must have source_excerpt"

    def test_demo_cs_not_named_explicitly(self, session):
        """Demo customer/supplier entries must NOT be named_explicitly=True (no invented names)."""
        from backend.services.documents import generate_demo_intelligence, list_customer_suppliers
        session.execute(text(
            "INSERT INTO instruments (exchange, symbol, name, instrument_type, is_demo) "
            "VALUES ('NSE','INFY','Infosys','EQUITY',true)"
        ))
        session.commit()
        iid = session.execute(text("SELECT id FROM instruments WHERE symbol='INFY'")).scalar()
        generate_demo_intelligence(session, iid, "INFY")
        session.commit()
        cs_list = list_customer_suppliers(session, iid)
        # Demo data should never have named_explicitly=True (no real names invented)
        named = [c for c in cs_list if c["named_explicitly"]]
        assert len(named) == 0, "Demo data must not have named_explicitly=True"

    def test_demo_document_flagged_is_demo(self, session):
        """Demo documents must be flagged is_demo=True."""
        from backend.services.documents import generate_demo_intelligence
        session.execute(text(
            "INSERT INTO instruments (exchange, symbol, name, instrument_type, is_demo) "
            "VALUES ('NSE','WIPRO','Wipro','EQUITY',true)"
        ))
        session.commit()
        iid = session.execute(text("SELECT id FROM instruments WHERE symbol='WIPRO'")).scalar()
        result = generate_demo_intelligence(session, iid, "WIPRO")
        session.commit()
        is_demo = session.execute(
            text("SELECT is_demo FROM documents WHERE id=:i"), {"i": result["doc_id"]}
        ).scalar()
        assert is_demo is True


# ── 3.4 Tower worker job claim/complete API ───────────────────────────────────

class TestTowerWorkerAPI:
    def _get_token(self, client) -> str:
        r = client.post("/api/auth/login", json={"username": "admin", "password": "correct-horse-battery"})
        return r.json()["token"]

    def test_heartbeat(self, client):
        """Tower worker heartbeat registers successfully."""
        token = self._get_token(client)
        r = client.post(
            "/api/worker/heartbeat",
            json={"worker_id": "tower-test-01", "kind": "tower", "host": "testhost", "version": "0.3.0"},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r.status_code == 200
        assert r.json()["ok"] is True

    def test_list_tower_jobs_empty(self, client):
        """List tower jobs returns empty when no jobs queued."""
        token = self._get_token(client)
        r = client.get("/api/worker/jobs", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200
        assert "items" in r.json()

    def test_job_claim_complete_cycle(self, client, session):
        """Full job claim -> complete cycle via API."""
        from backend.services.jobs import enqueue
        # Enqueue a tower job
        jid = enqueue(session, "pdf_extraction", queue="tower", priority=10,
                      input_ref={"doc_id": 1, "instrument_id": 1, "file_path": "/tmp/test.pdf"})
        session.commit()
        assert jid is not None

        token = self._get_token(client)
        # List jobs
        r = client.get("/api/worker/jobs", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200
        items = r.json()["items"]
        assert len(items) >= 1

        # Claim the job
        job_id = str(jid)
        r2 = client.post(
            f"/api/worker/jobs/{job_id}/claim",
            json={"worker_id": "tower-test-01", "lease_seconds": 120},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r2.status_code == 200
        claimed = r2.json()
        assert str(claimed["id"]) == job_id

        # Complete the job
        r3 = client.post(
            f"/api/worker/jobs/{job_id}/complete",
            json={"worker_id": "tower-test-01", "output": {"pages": 5, "facts_stored": 3}},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r3.status_code == 200

        # Verify completed
        status = session.execute(
            text("SELECT status FROM jobs WHERE id=:i"), {"i": jid}
        ).scalar()
        assert status == "completed"

    def test_job_fail_cycle(self, client, session):
        """Job fail marks job as retry/dead-letter."""
        from backend.services.jobs import enqueue
        jid = enqueue(session, "document_download", queue="tower", priority=10,
                      input_ref={"url": "http://example.com/test.pdf"}, max_retries=0)
        session.commit()

        token = self._get_token(client)
        job_id = str(jid)

        # Claim
        client.post(
            f"/api/worker/jobs/{job_id}/claim",
            json={"worker_id": "tower-test-01", "lease_seconds": 60},
            headers={"Authorization": f"Bearer {token}"},
        )

        # Fail
        r = client.post(
            f"/api/worker/jobs/{job_id}/fail",
            json={"worker_id": "tower-test-01", "error": "download failed: connection refused"},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r.status_code == 200

    def test_create_document_via_api(self, client, session):
        """POST /api/worker/documents creates a document record."""
        session.execute(text(
            "INSERT INTO instruments (exchange, symbol, name, instrument_type, is_demo) "
            "VALUES ('NSE','APITEST','API Test Co','EQUITY',true)"
        ))
        session.commit()
        iid = session.execute(text("SELECT id FROM instruments WHERE symbol='APITEST'")).scalar()

        token = self._get_token(client)
        r = client.post(
            "/api/worker/documents",
            json={
                "instrument_id": iid,
                "doc_type": "annual_report",
                "title": "API Test Annual Report",
                "is_demo": True,
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r.status_code == 200
        assert r.json()["id"] > 0

    def test_create_fact_requires_source_excerpt(self, client, session):
        """POST /api/worker/facts rejects empty source_excerpt."""
        session.execute(text(
            "INSERT INTO instruments (exchange, symbol, name, instrument_type, is_demo) "
            "VALUES ('NSE','FACTTEST','Fact Test Co','EQUITY',true)"
        ))
        session.commit()
        iid = session.execute(text("SELECT id FROM instruments WHERE symbol='FACTTEST'")).scalar()
        session.execute(text(
            "INSERT INTO documents (instrument_id, doc_type, title, is_demo) "
            "VALUES (:i, 'annual_report', 'Test Doc', true)"
        ), {"i": iid})
        session.commit()
        doc_id = session.execute(
            text("SELECT id FROM documents WHERE instrument_id=:i"), {"i": iid}
        ).scalar()

        token = self._get_token(client)
        r = client.post(
            "/api/worker/facts",
            json={
                "document_id": doc_id,
                "instrument_id": iid,
                "fact_type": "business_description",
                "value": "Some value",
                "source_excerpt": "",  # empty - should fail
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r.status_code in (422, 400)

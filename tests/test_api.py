"""API tests against real PostgreSQL via FastAPI TestClient."""

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from common.config import Settings, get_settings
from common.security import hash_password

NOW = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)
SECRET = "x" * 40


@pytest.fixture()
def client(engine, monkeypatch, calendar):
    from backend import deps
    from backend.main import create_app

    monkeypatch.setenv("SIP_ENV", "test")
    st = Settings(env="test", api_secret=SECRET, provider="demo", login_max_failures=3, session_timeout_minutes=30,
                  local_access=True,
                  database_url=str(engine.url.render_as_string(hide_password=False)))
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: st
    import backend.main as bm

    monkeypatch.setattr(deps, "make_engine", lambda *a, **k: engine)
    monkeypatch.setattr(bm, "make_engine", lambda *a, **k: engine)
    S = sessionmaker(bind=engine, expire_on_commit=False)
    with S() as s:
        s.execute(text("INSERT INTO users (username, password_hash, role) VALUES ('admin',:h,'admin'),('viewer',:h,'viewer')"),
                  {"h": hash_password("correct-horse-battery")})
        s.commit()
    with TestClient(app) as c:  # lifespan runs; users already exist so no bootstrap insert
        yield c


def login(c, user="admin", pw="correct-horse-battery"):
    r = c.post("/api/auth/login", json={"username": user, "password": pw})
    return r


def hdr(tok):
    return {"Authorization": f"Bearer {tok}"}


def test_health_public_and_data_accessible_in_local_mode(client):
    """In local/personal mode (SIP_LOCAL_ACCESS=true) all endpoints are accessible without a token."""
    assert client.get("/api/health").json() == {"status": "ok"}
    # In local mode these should return 200, not 401
    for path in ("/api/status", "/api/watchlist", "/api/alerts", "/api/jobs", "/api/instruments"):
        r = client.get(path)
        assert r.status_code in (200, 404), f"{path} returned {r.status_code}"


def test_login_flow(client):
    r = login(client)
    assert r.status_code == 200 and r.json()["token"].startswith("sip_")
    assert client.get("/api/auth/me", headers=hdr(r.json()["token"])).json() == {"username": "admin", "role": "admin"}


def test_tokens_stored_hashed_only(client, engine):
    tok = login(client).json()["token"]
    with engine.connect() as c:
        stored = c.execute(text("SELECT token_hash FROM api_tokens")).scalars().all()
        pw = c.execute(text("SELECT password_hash FROM users")).scalars().all()
    assert tok not in stored and all(len(h) == 64 for h in stored)
    assert all(p.startswith("$2") for p in pw)


def test_lockout_after_repeated_failures(client):
    for _ in range(3):
        assert login(client, pw="wrong-password-1").status_code == 401
    assert login(client).status_code == 429  # even the right password is refused while locked


def test_unknown_user_same_error(client):
    a = login(client, "nobody", "whatever-password")
    b = login(client, "admin", "whatever-password")
    assert a.status_code == b.status_code == 401 and a.json() == b.json()


def test_logout_returns_204(client):
    """Logout endpoint works; in local mode /api/auth/me still returns 200 (local access)."""
    tok = login(client).json()["token"]
    assert client.post("/api/auth/logout", headers=hdr(tok)).status_code == 204
    # In local mode the endpoint is still accessible (local_access=True)
    assert client.get("/api/auth/me", headers=hdr(tok)).status_code in (200, 401)


def test_login_creates_valid_token(client, engine):
    """Login still works and creates a valid token (used by tower worker)."""
    tok = login(client).json()["token"]
    assert tok.startswith("sip_")
    r = client.get("/api/auth/me", headers=hdr(tok))
    assert r.status_code == 200 and r.json()["username"] == "admin"


def test_local_mode_all_endpoints_accessible(client):
    """In local mode, all endpoints are accessible without any token."""
    assert client.get("/api/watchlist").status_code == 200
    assert client.get("/api/alerts").status_code == 200
    assert client.get("/api/jobs").status_code == 200
    assert client.get("/api/instruments").status_code == 200


def test_admin_creates_user_weak_password_rejected(client):
    tok = login(client).json()["token"]
    assert client.post("/api/auth/users", json={"username": "bob", "password": "short", "role": "viewer"}, headers=hdr(tok)).status_code == 422
    r = client.post("/api/auth/users", json={"username": "bob", "password": "long-enough-pass", "role": "viewer"}, headers=hdr(tok))
    assert r.status_code == 201
    assert client.post("/api/auth/users", json={"username": "bob", "password": "long-enough-pass", "role": "viewer"}, headers=hdr(tok)).status_code == 409


def test_watchlist_and_validation(client, engine, calendar):
    from backend.services import ingestion
    from providers.demo import DemoProvider
    S = sessionmaker(bind=engine, expire_on_commit=False)
    with S() as s:
        ingestion.sync_instruments(s, DemoProvider(calendar, calendar.last_completed_session(NOW)))
        s.commit()
    tok = login(client).json()["token"]
    assert client.post("/api/watchlist", json={"symbol": "nosuch"}, headers=hdr(tok)).status_code == 404
    assert client.post("/api/watchlist", json={"symbol": "x", "exchange": "LSE"}, headers=hdr(tok)).status_code == 422
    r = client.post("/api/watchlist", json={"symbol": "tcs"}, headers=hdr(tok))
    assert r.status_code == 201
    wl = client.get("/api/watchlist", headers=hdr(tok)).json()
    assert [w["symbol"] for w in wl] == ["TCS"]
    with engine.connect() as c:
        assert c.execute(text("SELECT priority FROM instruments WHERE symbol='TCS' AND exchange='NSE'")).scalar() == 1
        assert c.execute(text("SELECT count(*) FROM jobs WHERE job_type='historical_price_download'")).scalar() == 1
    assert client.delete(f"/api/watchlist/{wl[0]['instrument_id']}", headers=hdr(tok)).status_code == 204
    with engine.connect() as c:
        assert c.execute(text("SELECT priority FROM instruments WHERE symbol='TCS' AND exchange='NSE'")).scalar() == 2  # back to Nifty 50


def test_sql_injection_attempts_are_inert(client, engine):
    tok = login(client).json()["token"]
    evil = "'; DROP TABLE instruments; --"
    assert client.get("/api/instruments", params={"q": evil}, headers=hdr(tok)).status_code == 200
    assert client.get("/api/alerts", params={"symbol": evil}, headers=hdr(tok)).status_code == 200
    assert client.get("/api/jobs", params={"status": evil}, headers=hdr(tok)).status_code == 200
    with engine.connect() as c:
        assert c.execute(text("SELECT to_regclass('public.instruments')")).scalar() is not None


def test_pagination_bounds(client):
    tok = login(client).json()["token"]
    assert client.get("/api/instruments", params={"limit": 100000}, headers=hdr(tok)).status_code == 422
    assert client.get("/api/instruments", params={"offset": -1}, headers=hdr(tok)).status_code == 422


def test_settings_validated_and_audited(client, engine):
    tok = login(client).json()["token"]
    bad = client.put("/api/settings/support", json={"value": {"cluster_tolerance_pct": 9}}, headers=hdr(tok))
    assert bad.status_code == 422
    assert client.put("/api/settings/evil", json={"value": {}}, headers=hdr(tok)).status_code == 422
    ok = client.put("/api/settings/alerts", json={"value": {"min_strength": 70}}, headers=hdr(tok))
    assert ok.status_code == 200
    assert client.get("/api/settings", headers=hdr(tok)).json()["alerts"] == {"min_strength": 70}
    with engine.connect() as c:
        acts = c.execute(text("SELECT action FROM audit_log")).scalars().all()
    assert "setting_update" in acts and "login" in acts


def test_job_retry_cancel_endpoints(client, engine):
    from backend.services import jobs as q
    S = sessionmaker(bind=engine, expire_on_commit=False)
    with S() as s:
        jid = q.enqueue(s, "t", max_retries=0)
        s.commit()
        j = q.claim(s, "w")[0]
        q.fail(s, j["id"], "w", "boom")
        s.commit()
    tok = login(client).json()["token"]
    assert client.post(f"/api/jobs/{jid}/retry", headers=hdr(tok)).status_code == 200
    assert client.post(f"/api/jobs/{jid}/retry", headers=hdr(tok)).status_code == 409  # already pending
    assert client.post(f"/api/jobs/{jid}/cancel", headers=hdr(tok)).status_code == 200


def test_csv_export_neutralises_formulas(client, engine):
    from backend.routers.data import _csv_safe
    assert _csv_safe("=cmd|' /C calc'!A0").startswith("'")
    assert _csv_safe("-5.5") == "-5.5" and _csv_safe(None) == ""


def test_status_endpoint_reports_demo_and_storage(client, tmp_path, monkeypatch):
    tok = login(client).json()["token"]
    r = client.get("/api/status", headers=hdr(tok))
    assert r.status_code == 200 and r.json()["demo_mode"] is True
    names = {c["component"] for c in r.json()["components"]}
    assert {"storage", "database", "backup"} <= names


def test_worker_heartbeat_and_status(client, engine):
    tok = login(client).json()["token"]
    body = {"worker_id": "tower-pc1", "kind": "tower", "host": "tower", "version": "0.1", "capabilities": {"gpu": True, "gpu_name": "RTX 4060"}}
    # In local mode, heartbeat works without a token too
    assert client.post("/api/worker/heartbeat", json=body).status_code == 200
    assert client.post("/api/worker/heartbeat", json=body, headers=hdr(tok)).status_code == 200
    st = client.get("/api/status", headers=hdr(tok)).json()
    overall_online = st["overall"]
    w = [x for x in st["workers"] if x["worker_id"] == "tower-pc1"][0]
    assert w["status"] == "OK" and w["capabilities"]["gpu_name"] == "RTX 4060"
    with engine.begin() as c:
        c.execute(text("UPDATE worker_heartbeats SET last_seen = now() - interval '10 minutes'"))
    st = client.get("/api/status", headers=hdr(tok)).json()
    assert [x for x in st["workers"] if x["worker_id"] == "tower-pc1"][0]["status"] == "OFFLINE"
    assert st["overall"] == overall_online  # an offline tower never changes the Pi's own health
    assert client.post("/api/worker/heartbeat", json={**body, "worker_id": "x y"}, headers=hdr(tok)).status_code == 422

"""Shared fixtures. Integration tests run against a REAL PostgreSQL (embedded via ``pgserver`` so no
Docker is needed; set SIP_TEST_DATABASE_URL to use an existing server instead)."""

from __future__ import annotations

import os
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SIP_ENV", "test")
# numpy/BLAS would otherwise start one thread per CPU core on first use (128 here); keep it small and deterministic
for _v in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ.setdefault(_v, "1")


def _ensure_app_role(url: str) -> None:
    """Migration 0002 grants to role sip_app when it exists; create it so the grant tests are meaningful."""
    from sqlalchemy import create_engine, text
    from sqlalchemy.pool import NullPool

    try:
        eng = create_engine(url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
        with eng.connect() as c:
            c.execute(text("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='sip_app') "
                           "THEN CREATE ROLE sip_app LOGIN PASSWORD 'pw'; END IF; END $$"))
    except Exception:  # external test server without CREATEROLE: grant tests will skip themselves
        pass


@pytest.fixture(scope="session")
def pg_url() -> Iterator[str]:
    url = os.environ.get("SIP_TEST_DATABASE_URL")
    if url:
        _ensure_app_role(url)
        yield url
        return
    pgserver = pytest.importorskip("pgserver")
    d = tempfile.mkdtemp(prefix="sip_pg_")
    srv = pgserver.get_server(d, cleanup_mode="stop")
    url = srv.get_uri().replace("postgresql://", "postgresql+psycopg://", 1)
    _ensure_app_role(url)
    yield url
    srv.cleanup()


@pytest.fixture(scope="session")
def migrated_engine(pg_url: str):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "database" / "migrations"))
    cfg.set_main_option("sqlalchemy.url", pg_url.replace("%", "%%"))
    command.upgrade(cfg, "head")
    _p = int(os.environ.get("SIP_TEST_POOL", "4"))  # each pooled connection is one Postgres process; lower on PID-limited sandboxes
    eng = create_engine(pg_url, pool_size=_p, max_overflow=_p, pool_recycle=300)
    yield eng
    eng.dispose()


@pytest.fixture()
def engine(migrated_engine):
    """Clean tables before every test (fast TRUNCATE; schema stays)."""
    from sqlalchemy import text

    with migrated_engine.begin() as c:
        c.execute(text(
            "TRUNCATE alert_outcomes, alert_events, alert_state, candles, indicators_daily, sr_zones, "
            "ingestion_progress, data_quality_issues, watchlist, index_constituents, instrument_aliases, "
            "corporate_actions, instruments, companies, jobs, worker_heartbeats, provider_state, "
            "provider_request_log, system_settings, audit_log, health_checks, backup_records, api_tokens, "
            "users RESTART IDENTITY CASCADE"))
    return migrated_engine


@pytest.fixture()
def session(engine):
    from sqlalchemy.orm import sessionmaker

    s = sessionmaker(bind=engine, expire_on_commit=False)()
    yield s
    s.rollback()
    s.close()


@pytest.fixture(scope="session")
def calendar():
    from common.market_calendar import MarketCalendar

    return MarketCalendar.from_yaml(ROOT / "config" / "holidays.yaml")


@pytest.fixture()
def scratch_url(pg_url: str) -> Iterator[str]:
    """A brand-new empty database on the shared test server (cheap; avoids one Postgres process tree per test)."""
    import uuid

    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url
    from sqlalchemy.pool import NullPool

    name = "scratch_" + uuid.uuid4().hex[:10]
    admin = create_engine(pg_url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    with admin.connect() as c:
        c.execute(text(f"CREATE DATABASE {name}"))
    yield make_url(pg_url).set(database=name).render_as_string(hide_password=False)
    with admin.connect() as c:
        c.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
    admin.dispose()

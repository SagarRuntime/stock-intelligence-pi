"""Migration tests: upgrade/downgrade round trip, model/migration drift, least-privilege grants."""

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect, text

from database.models.base import Base
from tests.conftest import ROOT


@pytest.fixture()
def fresh_url(scratch_url):
    return scratch_url


def cfg_for(url):
    c = Config(str(ROOT / "alembic.ini"))
    c.set_main_option("script_location", str(ROOT / "database" / "migrations"))
    c.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return c


def test_upgrade_downgrade_upgrade(fresh_url):
    c = cfg_for(fresh_url)
    command.upgrade(c, "head")
    e = create_engine(fresh_url)
    assert {"instruments", "candles", "jobs", "alert_events", "sr_zones"} <= set(inspect(e).get_table_names())
    command.downgrade(c, "base")
    assert inspect(e).get_table_names() == ["alembic_version"]
    command.upgrade(c, "head")
    e.dispose()


def test_models_match_migrations_no_drift(fresh_url):
    command.upgrade(cfg_for(fresh_url), "head")
    e = create_engine(fresh_url)
    with e.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == [], f"models and migrations differ: {diff}"


def test_app_role_is_dml_only(fresh_url):
    command.upgrade(cfg_for(fresh_url), "head")
    e = create_engine(fresh_url)
    with e.connect() as c:
        q = lambda priv, tbl: c.execute(text(f"SELECT has_table_privilege('sip_app','{tbl}','{priv}')")).scalar()  # noqa: E731
        assert q("SELECT", "jobs") and q("INSERT", "jobs") and q("UPDATE", "jobs")
        assert not q("TRUNCATE", "jobs") and not q("REFERENCES", "jobs") and not q("TRIGGER", "jobs")
        assert not c.execute(text("SELECT has_schema_privilege('sip_app','public','CREATE')")).scalar()
        assert not q("UPDATE", "audit_log")  # audit log is append-only for the app role

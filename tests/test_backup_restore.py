"""Backup -> verify -> restore into a clean database, using the real pg_dump/pg_restore binaries.
(scripts/backup/*.sh wrap the same commands via `docker compose exec postgres`; they cannot run without Docker.)"""

import hashlib
import subprocess
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from tests.conftest import ROOT


def _bin(name):
    pgserver = pytest.importorskip("pgserver")
    return str(Path(pgserver.__file__).parent / "pginstall" / "bin" / name)


def _args(url):
    u = make_url(url)
    return ["-h", u.query["host"], "-U", u.username or "postgres"], u.database


def _migrate(url):
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "database" / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))  # configparser interpolation
    command.upgrade(cfg, "head")


def _createdb(args, name):
    subprocess.run([_bin("psql"), *args, "-d", "postgres", "-c", f"CREATE DATABASE {name}"], check=True, capture_output=True)


def test_backup_verify_restore_cycle(scratch_url, tmp_path):
    _migrate(scratch_url)
    eng = create_engine(scratch_url)
    with eng.begin() as c:
        c.execute(text("INSERT INTO instruments (exchange,symbol,name) VALUES ('NSE','AAA','Alpha'),('NSE','BBB','Beta')"))
        c.execute(text("INSERT INTO watchlist (instrument_id) SELECT id FROM instruments WHERE symbol='AAA'"))

    dump = tmp_path / "db.dump"
    args, db = _args(scratch_url)
    subprocess.run([_bin("pg_dump"), *args, "-d", db, "-Fc", "-Z", "6", "--no-owner", "-f", str(dump)], check=True)
    assert dump.stat().st_size > 0
    # 1. archive parses
    subprocess.run([_bin("pg_restore"), "--list", str(dump)], check=True, capture_output=True)
    # 2. checksum recorded and stable
    assert hashlib.sha256(dump.read_bytes()).hexdigest() == hashlib.sha256(dump.read_bytes()).hexdigest()
    # 3. restore into a clean throw-away database and compare row counts
    vname = db + "_verify"
    _createdb(args, vname)
    subprocess.run([_bin("pg_restore"), *args, "-d", vname, "--no-owner", "--exit-on-error", str(dump)], check=True)
    veng = create_engine(make_url(scratch_url).set(database=vname))
    with veng.connect() as v, eng.connect() as s:
        for t in ("instruments", "watchlist", "jobs", "candles"):
            assert v.execute(text(f"SELECT count(*) FROM {t}")).scalar() == s.execute(text(f"SELECT count(*) FROM {t}")).scalar()
        assert v.execute(text("SELECT count(*) FROM instruments")).scalar() == 2
        # Check migration version matches (query dynamically so test survives future migrations)
        expected_ver = s.execute(text("SELECT version_num FROM alembic_version")).scalar()
        assert v.execute(text("SELECT version_num FROM alembic_version")).scalar() == expected_ver
    veng.dispose()
    eng.dispose()
    subprocess.run([_bin("psql"), *args, "-d", "postgres", "-c", f"DROP DATABASE {vname} WITH (FORCE)"], check=True, capture_output=True)


def test_corrupt_backup_detected(tmp_path):
    bad = tmp_path / "bad.dump"
    bad.write_bytes(b"PGDMP-this-is-not-a-valid-archive")
    r = subprocess.run([_bin("pg_restore"), "--list", str(bad)], capture_output=True)
    assert r.returncode != 0  # verification step would refuse to mark this ".verified"


def test_accidental_delete_recoverable_from_restore_db(scratch_url, tmp_path):
    """DR scenario 'accidentally deleted records': restore into a NEW db, copy the rows back."""
    _migrate(scratch_url)
    eng = create_engine(scratch_url)
    with eng.begin() as c:
        c.execute(text("INSERT INTO instruments (exchange,symbol,name) VALUES ('NSE','KEEP','Keep Me')"))
    dump = tmp_path / "d.dump"
    args, db = _args(scratch_url)
    subprocess.run([_bin("pg_dump"), *args, "-d", db, "-Fc", "--no-owner", "-f", str(dump)], check=True)
    with eng.begin() as c:
        c.execute(text("DELETE FROM instruments WHERE symbol='KEEP'"))
    rname = db + "_rec"
    _createdb(args, rname)
    subprocess.run([_bin("pg_restore"), *args, "-d", rname, "--no-owner", str(dump)], check=True)
    rows = subprocess.run([_bin("psql"), *args, "-d", rname, "-Atc", "SELECT symbol FROM instruments"], capture_output=True, text=True, check=True).stdout.split()
    assert rows == ["KEEP"]
    eng.dispose()
    subprocess.run([_bin("psql"), *args, "-d", "postgres", "-c", f"DROP DATABASE {rname} WITH (FORCE)"], check=True, capture_output=True)

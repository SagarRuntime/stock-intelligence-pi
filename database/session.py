"""Engine/session factory. Small pool: a Raspberry Pi should not hold dozens of connections."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from common.config import get_settings


@lru_cache(maxsize=4)
def make_engine(url: str | None = None) -> Engine:
    # Pi pool: keep connections small — max_connections=50 in pg-8gb.conf.
    # pool_size=3 + max_overflow=2 → at most 5 connections per process.
    # pool_recycle=1800 avoids stale connections after long idle periods.
    return create_engine(
        url or get_settings().database_url,
        pool_size=3,
        max_overflow=2,
        pool_pre_ping=True,
        pool_recycle=1800,
        connect_args={"options": "-c statement_timeout=120000 -c idle_in_transaction_session_timeout=300000"},
    )


def session_factory(engine: Engine | None = None) -> sessionmaker[Session]:
    return sessionmaker(bind=engine or make_engine(), expire_on_commit=False, autoflush=False)


@contextmanager
def session_scope(engine: Engine | None = None) -> Iterator[Session]:
    s = session_factory(engine)()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()

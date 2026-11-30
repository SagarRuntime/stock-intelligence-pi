"""Alembic environment. Uses the OWNER role (SIP_MIGRATION_DATABASE_URL) when provided so the
runtime role ``sip_app`` can stay least-privilege (DML only, no DDL)."""

from __future__ import annotations

import os

from alembic import context
from sqlalchemy import create_engine, pool

import database.models  # noqa: F401  (registers tables on Base.metadata)
from database.models.base import Base

config = context.config
target_metadata = Base.metadata


def _url() -> str:
    explicit = config.get_main_option("sqlalchemy.url")
    if explicit:  # tests pass the URL programmatically
        return explicit
    url = (
        os.environ.get("SIP_MIGRATION_DATABASE_URL")
        or os.environ.get("SIP_DATABASE_URL")
        or "postgresql+psycopg://sip_owner@localhost:5432/stockintel"
    )
    return url


def run_migrations_offline() -> None:
    context.configure(url=_url(), target_metadata=target_metadata, literal_binds=True, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

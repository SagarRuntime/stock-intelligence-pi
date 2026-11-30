"""FastAPI application. Bootstraps the first admin (from env) and refuses to start with insecure secrets."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from backend.routers import auth, data, workers
from backend.routers import fundamentals as fund_router
from backend.routers import intelligence as intel_router
from backend.routers import news as news_router
from common.config import get_settings
from common.logging import configure_logging
from common.security import hash_password
from database.session import make_engine, session_factory

log = logging.getLogger("sip.api")


def bootstrap_admin() -> None:
    st = get_settings()
    pw = st.admin_password.get_secret_value()
    with session_factory(make_engine())() as s:
        n = s.execute(text("SELECT count(*) FROM users")).scalar()
        if n == 0:
            if len(pw) < 10:
                log.warning("no users exist and SIP_ADMIN_PASSWORD is unset/short - cannot create the first admin")
                return
            s.execute(text("INSERT INTO users (username, password_hash, role) VALUES (:u,:h,'admin')"),
                      {"u": st.admin_user, "h": hash_password(pw)})
            s.commit()
            log.info("bootstrap admin created", extra={"username": st.admin_user})


@asynccontextmanager
async def lifespan(app: FastAPI):
    st = get_settings()
    configure_logging(st.log_level, "api")
    st.assert_production_safe()
    bootstrap_admin()
    yield


def create_app() -> FastAPI:
    st = get_settings()
    app = FastAPI(title="Stock Intelligence Pi", version="0.1.0", lifespan=lifespan,
                  docs_url="/api/docs" if st.env != "production" else None, redoc_url=None, openapi_url="/api/openapi.json" if st.env != "production" else None)
    origins = [o.strip() for o in st.cors_origins.split(",") if o.strip()]
    if origins:
        app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["GET", "POST", "PUT", "DELETE"],
                           allow_headers=["Authorization", "Content-Type"])
    app.include_router(auth.router)
    app.include_router(data.router)
    app.include_router(workers.router)
    app.include_router(fund_router.router)
    app.include_router(intel_router.router)
    app.include_router(news_router.router)
    return app


app = create_app()

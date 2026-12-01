"""Shared dashboard helpers. No auth/role logic — single-user personal tool."""

from __future__ import annotations

import os
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

from dashboard.api_client import ApiClient, ApiError

IST = ZoneInfo("Asia/Kolkata")
DISCLAIMER = "Research tool only — scores and alerts are NOT investment advice."
API_URL = os.environ.get("SIP_API_BASE_URL", "http://backend:8000")

# Tower dashboard: direct PostgreSQL connection for heavy queries (scanner, charts).
# Set SIP_DATABASE_URL in .env.tower to enable; falls back to API-only mode.
_db_engine = None


def get_db_engine():
    """Return a SQLAlchemy engine for direct DB access (Tower dashboard only).

    When running on the Tower, SIP_DATABASE_URL points to the Pi's PostgreSQL over LAN.
    This avoids the API bottleneck for large data reads (scanner, bulk candles, etc.).
    Returns None when running on the Pi (API-only mode).
    """
    global _db_engine
    if _db_engine is not None:
        return _db_engine
    url = os.environ.get("SIP_DATABASE_URL", "").strip()
    if not url:
        return None
    try:
        from sqlalchemy import create_engine
        _db_engine = create_engine(url, pool_size=3, max_overflow=2, pool_pre_ping=True)
        return _db_engine
    except Exception:
        return None


def client() -> ApiClient:
    """Return the shared API client. Always available (auto-connected in app.py)."""
    if "api" not in st.session_state:
        st.session_state["api"] = ApiClient(API_URL)
        st.session_state["role"] = "admin"
        st.session_state["user"] = "local"
    return st.session_state["api"]


def fmt_ist(v: str | datetime | None) -> str:
    if not v:
        return "-"
    dt = datetime.fromisoformat(str(v)) if isinstance(v, str) else v
    return dt.astimezone(IST).strftime("%d-%m-%Y %H:%M IST")


def safe(fn, *a, default=None, **kw):
    """Call the API; show a friendly error instead of a stack trace."""
    try:
        return fn(*a, **kw)
    except ApiError as exc:
        st.error(f"API error {exc.status}: {exc}")
        return default
    except Exception as exc:
        st.error(f"Error: {exc}")
        return default


def demo_banner(show: bool) -> None:
    if show:
        st.warning(
            "⚠️ DEMO MODE — all prices are SYNTHETIC sample data, not live market data. "
            "Set SIP_PROVIDER and credentials in .env to use real data.",
            icon="⚠️",
        )


def df_or_info(rows: list | None, empty: str = "No data yet.") -> pd.DataFrame | None:
    if not rows:
        st.info(empty)
        return None
    return pd.DataFrame(rows)


def status_icon(s: str) -> str:
    return {
        "OK": "🟢", "WARN": "🟠", "FAIL": "🔴",
        "OFFLINE": "⚫", "DEMO": "🟣", "DEGRADED": "🟠",
        "DOWN": "🔴",
    }.get(s, "⚪")

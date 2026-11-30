"""Streamlit entrypoint: login gate + navigation. Responsive by default (single-column friendly layouts)."""

from __future__ import annotations

from datetime import UTC, datetime

import streamlit as st

from dashboard.api_client import ApiClient, ApiError
from dashboard.common import API_URL, DISCLAIMER

st.set_page_config(page_title="Stock Intelligence Pi", page_icon="📈", layout="wide", initial_sidebar_state="auto")


def login_view() -> None:
    st.title("📈 Stock Intelligence Pi")
    st.caption(DISCLAIMER)
    with st.form("login"):
        u = st.text_input("Username", autocomplete="username")
        p = st.text_input("Password", type="password", autocomplete="current-password")
        if st.form_submit_button("Sign in", use_container_width=True):
            api = ApiClient(API_URL)
            try:
                out = api.login(u, p)
            except ApiError as exc:
                st.error("Too many attempts - try again later." if exc.status == 429 else
                         "Invalid credentials." if exc.status == 401 else f"Cannot sign in: {exc}")
                return
            st.session_state.update(api=api, user=out["username"], role=out["role"], expires_at=out["expires_at"])
            st.rerun()


def session_expired() -> bool:
    exp = st.session_state.get("expires_at")
    return bool(exp) and datetime.fromisoformat(exp) <= datetime.now(UTC)


if "api" not in st.session_state or session_expired():
    st.session_state.clear()
    login_view()
    st.stop()

pages = [
    st.Page("views/home.py", title="Home", icon="🏠", default=True),
    st.Page("views/scanner.py", title="Scanner", icon="🔎"),
    st.Page("views/stock.py", title="Stock", icon="📊"),
    st.Page("views/triggers.py", title="Trigger history", icon="🔔"),
    st.Page("views/performance.py", title="Performance", icon="📈"),
    st.Page("views/jobs.py", title="Job monitor", icon="⚙️"),
    st.Page("views/health.py", title="System health", icon="🩺"),
    st.Page("views/settings.py", title="Settings", icon="🛠️"),
    st.Page("views/phase3.py", title="Sector & intelligence", icon="🏭"),
]
with st.sidebar:
    st.caption(f"Signed in as **{st.session_state['user']}** ({st.session_state['role']})")
    if st.button("Sign out", use_container_width=True):
        try:
            st.session_state["api"].logout()
        except ApiError:
            pass
        st.session_state.clear()
        st.rerun()
    st.caption(DISCLAIMER)
st.navigation(pages).run()

"""Streamlit entrypoint — no login required.

Personal self-hosted tool. Access is controlled at the network level
(SIP_BIND_ADDR in .env). Set SIP_LOCAL_ACCESS=true in .env (default).
"""

from __future__ import annotations

import streamlit as st

from dashboard.api_client import ApiClient
from dashboard.common import API_URL, DISCLAIMER

st.set_page_config(
    page_title="Stock Intelligence Pi",
    page_icon="📈",
    layout="wide",
    initial_sidebar_state="auto",
)

# Auto-connect once per session — no login form
if "api" not in st.session_state:
    st.session_state["api"]  = ApiClient(API_URL)
    st.session_state["role"] = "admin"
    st.session_state["user"] = "local"

pages = [
    st.Page("views/home.py",        title="Home",           icon="🏠", default=True),
    st.Page("views/scanner.py",     title="Scanner",        icon="🔎"),
    st.Page("views/stock.py",       title="Stock",          icon="📊"),
    st.Page("views/news.py",        title="News & Events",  icon="📰"),
    st.Page("views/triggers.py",    title="Trigger history",icon="🔔"),
    st.Page("views/performance.py", title="Performance",    icon="📈"),
    st.Page("views/phase3.py",      title="Sector & Intel", icon="🏭"),
    st.Page("views/jobs.py",        title="Job monitor",    icon="⚙️"),
    st.Page("views/health.py",      title="System health",  icon="🩺"),
    st.Page("views/settings.py",    title="Settings",       icon="🛠️"),
]

with st.sidebar:
    st.caption("📈 **Stock Intelligence Pi**")
    st.caption(DISCLAIMER)

st.navigation(pages).run()

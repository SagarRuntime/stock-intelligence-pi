import json

import streamlit as st

from dashboard.common import client, safe

st.title("Settings")
st.caption("Secrets (provider credentials, Telegram token) are configured in `.env` on the Pi - never through the browser.")
if st.session_state["role"] != "admin":
    st.info("Read-only for your role.")
cur = safe(client().get, "/api/settings", default={})
t1, t2 = st.tabs(["Tunables", "Watchlist"])
with t1:
    sec = st.selectbox("Section", ["alerts", "support", "indicators", "schedule", "retention"])
    st.write("Only the fields you list are overridden; everything else keeps its default.")
    txt = st.text_area("JSON overrides", value=json.dumps(cur.get(sec, {}), indent=2), height=200)
    if st.button("Save", disabled=st.session_state["role"] != "admin"):
        try:
            val = json.loads(txt)
        except ValueError:
            st.error("Invalid JSON")
        else:
            if safe(client().put, f"/api/settings/{sec}", {"value": val}) is not None:
                st.success("Saved (workers pick it up on their next restart).")
    st.caption("Examples: alerts {\"min_strength\": 70}; support {\"cluster_tolerance_pct\": 1.2}; indicators {\"rsi_period\": 10}")
with t2:
    wl = safe(client().get, "/api/watchlist", default=[])
    for w in wl:
        c1, c2 = st.columns([4, 1])
        c1.write(f"**{w['exchange']}:{w['symbol']}** {w['name']}  (last close {w['last_close']})")
        if st.session_state["role"] == "admin" and c2.button("Remove", key=f"rm{w['instrument_id']}"):
            safe(client().delete, f"/api/watchlist/{w['instrument_id']}")
            st.rerun()
    if st.session_state["role"] == "admin":
        with st.form("add"):
            s = st.text_input("Symbol")
            e = st.selectbox("Exchange", ["NSE", "BSE"])
            if st.form_submit_button("Add") and s:
                if safe(client().post, "/api/watchlist", {"symbol": s, "exchange": e}) is not None:
                    st.rerun()

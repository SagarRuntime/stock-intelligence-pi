import streamlit as st

from dashboard.common import client, demo_banner, df_or_info, safe

st.title("Scanner")
st.caption("Phase 1 filters: support distance/strength, RSI, relative volume, sector, exchange. "
           "Fundamental filters (ROE, ROCE, growth, valuation, ownership) arrive in Phase 2.")
with st.form("scan"):
    c1, c2, c3 = st.columns(3)
    dist = c1.slider("Max distance from support (%)", 0.0, 10.0, 3.0, 0.1)
    strength = c2.slider("Min support strength", 0, 100, 65)
    rsi = c3.slider("Max RSI", 0, 100, 100)
    c4, c5, c6 = st.columns(3)
    relv = c4.number_input("Min relative volume", 0.0, 20.0, 0.0, 0.1)
    sector = c5.text_input("Sector (exact)")
    exch = c6.selectbox("Exchange", ["", "NSE", "BSE"])
    wl = st.checkbox("Watchlist only")
    go = st.form_submit_button("Scan", use_container_width=True)
rows = safe(client().get, "/api/scanner", max_distance_pct=dist, min_strength=strength,
            max_rsi=rsi if rsi < 100 else None, min_rel_volume=relv or None, sector=sector or None,
            exchange=exch or None, watchlist_only=wl or None, limit=200, default=[])
d = df_or_info(rows, "No matches.")
if d is not None:
    demo_banner(bool(d["is_demo"].any()))
    st.dataframe(d.drop(columns=["instrument_id", "rn", "is_demo"], errors="ignore").round(2), hide_index=True, use_container_width=True)
    st.caption(f"{len(d)} matches")

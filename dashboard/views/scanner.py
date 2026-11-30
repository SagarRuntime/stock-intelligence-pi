"""Scanner page - Phase 2: adds fundamental filters."""

import streamlit as st

from dashboard.common import client, demo_banner, df_or_info, safe

st.title("Scanner")
with st.form("scan"):
    st.subheader("Technical filters")
    c1, c2, c3 = st.columns(3)
    dist = c1.slider("Max distance from support (%)", 0.0, 10.0, 3.0, 0.1)
    strength = c2.slider("Min support strength", 0, 100, 65)
    rsi = c3.slider("Max RSI", 0, 100, 100)
    c4, c5, c6 = st.columns(3)
    relv = c4.number_input("Min relative volume", 0.0, 20.0, 0.0, 0.1)
    sector = c5.text_input("Sector (exact)")
    exch = c6.selectbox("Exchange", ["", "NSE", "BSE"])

    st.subheader("Fundamental filters (Phase 2)")
    f1, f2, f3 = st.columns(3)
    min_roe = f1.number_input("Min ROE %", 0.0, 100.0, 0.0, 1.0)
    max_pe = f2.number_input("Max P/E (0 = no filter)", 0.0, 500.0, 0.0, 1.0)
    max_de = f3.number_input("Max Debt/Equity (0 = no filter)", 0.0, 20.0, 0.0, 0.1)
    f4, f5, _ = st.columns(3)
    min_pr = f4.number_input("Min promoter holding %", 0.0, 100.0, 0.0, 1.0)
    max_pp = f5.number_input("Max promoter pledge %", 0.0, 100.0, 100.0, 1.0)

    wl = st.checkbox("Watchlist only")
    go = st.form_submit_button("Scan", use_container_width=True)

rows = safe(
    client().get, "/api/scanner",
    max_distance_pct=dist, min_strength=strength,
    max_rsi=rsi if rsi < 100 else None,
    min_rel_volume=relv or None,
    sector=sector or None, exchange=exch or None,
    watchlist_only=wl or None,
    min_roe=min_roe or None,
    max_pe=max_pe or None,
    max_debt_equity=max_de or None,
    min_promoter_pct=min_pr or None,
    max_promoter_pledge=max_pp if max_pp < 100 else None,
    limit=200, default=[],
)
d = df_or_info(rows, "No matches.")
if d is not None:
    demo_banner(bool(d["is_demo"].any()))
    st.dataframe(
        d.drop(columns=["instrument_id", "rn", "is_demo"], errors="ignore").round(2),
        hide_index=True, use_container_width=True,
    )
    st.caption(f"{len(d)} matches")

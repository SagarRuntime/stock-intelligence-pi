import streamlit as st

from dashboard.common import client, demo_banner, df_or_info, fmt_ist, safe

st.title("Trigger history")
c1, c2 = st.columns(2)
tt = c1.selectbox("Trigger type", ["", "APPROACHING_SUPPORT", "ENTERING_SUPPORT", "REVERSAL_CONFIRMATION", "SUPPORT_BROKEN",
                                   "SUPPORT_RECLAIMED", "APPROACHING_RESISTANCE", "RESISTANCE_BREAKOUT"])
sym = c2.text_input("Symbol")
page = st.number_input("Page", 1, 1000, 1)
res = safe(client().get, "/api/alerts", trigger_type=tt or None, symbol=sym or None, limit=50, offset=(page - 1) * 50,
           default={"items": [], "total": 0})
d = df_or_info(res["items"], "No triggers match.")
if d is not None:
    demo_banner(bool(d["is_demo"].any()))
    d["when"] = d["triggered_at"].map(fmt_ist)
    d["reasons"] = d["reasons"].map("; ".join)
    st.dataframe(d.drop(columns=["id", "triggered_at"]), hide_index=True, use_container_width=True)
    st.caption(f"{res['total']} total")
csv = safe(client().get, "/api/alerts/export.csv")
if csv:
    st.download_button("Download CSV", csv, "alerts.csv", "text/csv")
st.info("Forward performance (1/5/20/60/120-day, MFE/MAE, vs Nifty/sector) and strategy comparison arrive in Phase 4; "
        "the alert_outcomes table already exists.")

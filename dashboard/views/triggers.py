"""Trigger history with Phase 4 outcome columns."""

from __future__ import annotations

import streamlit as st

from dashboard.common import client, demo_banner, df_or_info, fmt_ist, safe

st.title("Trigger history")
c1, c2 = st.columns(2)
tt = c1.selectbox("Trigger type", [
    "", "APPROACHING_SUPPORT", "ENTERING_SUPPORT", "REVERSAL_CONFIRMATION",
    "SUPPORT_BROKEN", "SUPPORT_RECLAIMED", "APPROACHING_RESISTANCE", "RESISTANCE_BREAKOUT",
])
sym = c2.text_input("Symbol")
page = st.number_input("Page", 1, 1000, 1)
res = safe(
    client().get, "/api/alerts",
    trigger_type=tt or None, symbol=sym or None,
    limit=50, offset=(page - 1) * 50,
    default={"items": [], "total": 0},
)
d = df_or_info(res["items"], "No triggers match.")
if d is not None:
    demo_banner(bool(d["is_demo"].any()))
    d["when"] = d["triggered_at"].map(fmt_ist)
    d["reasons"] = d["reasons"].map("; ".join)

    # Fetch outcomes for each alert and add columns
    import pandas as pd
    outcome_cols = {"1d": None, "5d": None, "20d": None, "support_held": None, "vs_nifty": None}
    rows_with_outcomes = []
    for _, row in d.iterrows():
        alert_id = row.get("id")
        outcomes = safe(client().get, f"/api/alerts/{alert_id}/outcomes", default={"items": []})
        outcome_items = outcomes.get("items", []) if isinstance(outcomes, dict) else []
        items = {str(o["horizon_days"]): o for o in outcome_items}
        row_dict = row.to_dict()
        row_dict["1d_ret%"] = items.get("1", {}).get("return_pct")
        row_dict["5d_ret%"] = items.get("5", {}).get("return_pct")
        row_dict["20d_ret%"] = items.get("20", {}).get("return_pct")
        row_dict["held"] = items.get("20", {}).get("support_held")
        row_dict["vs_nifty%"] = items.get("20", {}).get("vs_nifty_pct")
        rows_with_outcomes.append(row_dict)

    display_df = pd.DataFrame(rows_with_outcomes)
    show_cols = ["symbol", "exchange", "trigger_type", "when", "trigger_price",
                 "1d_ret%", "5d_ret%", "20d_ret%", "held", "vs_nifty%", "reasons"]
    show_cols = [c for c in show_cols if c in display_df.columns]
    st.dataframe(display_df[show_cols], hide_index=True, use_container_width=True)
    st.caption(f"{res['total']} total")

csv = safe(client().get, "/api/alerts/export.csv")
if csv:
    st.download_button("Download CSV", csv, "alerts.csv", "text/csv")

# ── Performance summary ───────────────────────────────────────────────────────
st.divider()
st.subheader("Strategy performance summary")
perf = safe(client().get, "/api/performance", default={"by_trigger_type": {}, "total_evaluated": 0})
if not isinstance(perf, dict):
    perf = {"by_trigger_type": {}, "total_evaluated": 0}
if perf.get("total_evaluated", 0) == 0:
    st.info("No outcome evaluations yet. Run trigger_performance_update job to populate.")
else:
    import pandas as pd
    rows = []
    for ttype, horizons in perf.get("by_trigger_type", {}).items():
        for h in horizons:
            rows.append({"trigger_type": ttype, **h})
    if rows:
        perf_df = pd.DataFrame(rows)
        st.dataframe(perf_df, hide_index=True, use_container_width=True)
        st.caption(f"Total outcome evaluations: {perf['total_evaluated']}")

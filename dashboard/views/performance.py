"""Phase 4: Strategy performance dashboard page."""

from __future__ import annotations

import io

import pandas as pd
import plotly.express as px
import streamlit as st

from dashboard.common import client, safe

st.title("Strategy Performance")
st.caption("Forward performance of alert triggers: win rate, return distribution, vs Nifty.")

perf = safe(client().get, "/api/performance", default={"by_trigger_type": {}, "total_evaluated": 0})
total = perf.get("total_evaluated", 0)

if total == 0:
    st.info(
        "No outcome evaluations yet. "
        "Run the **trigger_performance_update** job from the Jobs page to populate this."
    )
    st.stop()

st.metric("Total outcome evaluations", total)

rows = []
for ttype, horizons in perf.get("by_trigger_type", {}).items():
    for h in horizons:
        rows.append({"trigger_type": ttype, **h})

if not rows:
    st.info("No data.")
    st.stop()

df = pd.DataFrame(rows)

# ── Win rate chart ────────────────────────────────────────────────────────────
st.subheader("Win Rate by Trigger Type")
wr_df = df[df["horizon_days"] == 20].copy() if 20 in df["horizon_days"].values else df.copy()
if not wr_df.empty and "win_rate_pct" in wr_df.columns:
    fig = px.bar(
        wr_df.dropna(subset=["win_rate_pct"]),
        x="trigger_type", y="win_rate_pct",
        color="trigger_type",
        labels={"win_rate_pct": "Win Rate (%)", "trigger_type": "Trigger Type"},
        title="Win Rate at 20-day horizon (support_held=True)",
    )
    fig.add_hline(y=50, line_dash="dash", line_color="gray", annotation_text="50%")
    st.plotly_chart(fig, use_container_width=True)

# ── Return distribution ───────────────────────────────────────────────────────
st.subheader("Average Return by Horizon")
ret_df = df[["trigger_type", "horizon_days", "avg_return_pct"]].dropna()
if not ret_df.empty:
    fig2 = px.line(
        ret_df, x="horizon_days", y="avg_return_pct",
        color="trigger_type",
        markers=True,
        labels={"avg_return_pct": "Avg Return (%)", "horizon_days": "Horizon (trading days)"},
        title="Average Return by Horizon",
    )
    fig2.add_hline(y=0, line_dash="dash", line_color="gray")
    st.plotly_chart(fig2, use_container_width=True)

# ── Full table ────────────────────────────────────────────────────────────────
st.subheader("Full Performance Table")
st.dataframe(df, hide_index=True, use_container_width=True)

# ── Export ────────────────────────────────────────────────────────────────────
csv_data = df.to_csv(index=False)
st.download_button("Download CSV", csv_data, "performance.csv", "text/csv")

try:
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="Performance")
    st.download_button("Download Excel", buf.getvalue(), "performance.xlsx",
                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
except Exception:
    pass

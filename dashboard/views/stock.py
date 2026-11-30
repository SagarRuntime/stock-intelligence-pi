import plotly.graph_objects as go
import streamlit as st

from dashboard.common import client, demo_banner, df_or_info, fmt_ist, safe

st.title("Stock")
q = st.text_input("Search symbol or name", value=st.query_params.get("symbol", ""))
if not q:
    st.info("Enter a symbol (e.g. TCS).")
    st.stop()
res = safe(client().get, "/api/instruments", q=q, limit=20, default={"items": []})["items"]
if not res:
    st.warning("No match.")
    st.stop()
label = {f"{r['exchange']}:{r['symbol']} - {r['name']}": r for r in res}
inst = label[st.selectbox("Instrument", list(label))]
iid = inst["id"]
demo_banner(inst["is_demo"])

bars = safe(client().get, f"/api/instruments/{iid}/candles", limit=300, default=[])
zones = safe(client().get, f"/api/instruments/{iid}/zones", default=[])
ind = safe(client().get, f"/api/instruments/{iid}/indicators", default={})
if not bars:
    st.info("No price data ingested yet for this instrument.")
    st.stop()
df = df_or_info(bars)
fig = go.Figure(go.Candlestick(x=df["ts"], open=df["open"].astype(float), high=df["high"].astype(float),
                               low=df["low"].astype(float), close=df["close"].astype(float), name="Price"))
for z in zones:
    colour = "rgba(0,160,0,0.18)" if z["kind"] == "SUPPORT" else "rgba(200,0,0,0.15)"
    fig.add_hrect(y0=float(z["zone_low"]), y1=float(z["zone_high"]), fillcolor=colour, line_width=0,
                  annotation_text=f"{z['kind'][:3]} {float(z['strength']):.0f}", annotation_position="right")
fig.update_layout(height=520, margin=dict(l=0, r=0, t=10, b=0), xaxis_rangeslider_visible=False)
st.plotly_chart(fig, use_container_width=True)
st.caption(f"Latest bar: {fmt_ist(bars[-1]['ts'])} | provider data is {'DEMO (synthetic)' if inst['is_demo'] else 'live'}")

t1, t2, t3 = st.tabs(["Zones", "Indicators", "Trigger history"])
with t1:
    zd = df_or_info(zones, "No zones computed yet.")
    if zd is not None:
        zd["methods"] = zd["methods"].map(lambda m: ", ".join(m))
        st.dataframe(zd.drop(columns=["score_breakdown"], errors="ignore"), hide_index=True, use_container_width=True)
        with st.expander("Score breakdown"):
            for z in zones:
                st.write(f"**{z['kind']} {z['zone_low']}-{z['zone_high']}**", z.get("score_breakdown"))
with t2:
    vals = (ind or {}).get("values", {})
    if vals:
        st.caption(f"As of {ind['trade_date']} (version {ind['ind_version']})")
        st.dataframe([{"indicator": k, "value": v} for k, v in vals.items()], hide_index=True, use_container_width=True)
    else:
        st.info("Indicators not computed yet.")
with t3:
    al = safe(client().get, "/api/alerts", symbol=inst["symbol"], limit=50, default={"items": []})["items"]
    ad = df_or_info(al, "No triggers for this stock.")
    if ad is not None:
        ad["when"] = ad["triggered_at"].map(fmt_ist)
        st.dataframe(ad[["trigger_type", "trigger_price", "zone_low", "zone_high", "strength", "when", "notification_status"]],
                     hide_index=True, use_container_width=True)
st.info("Financials, ratios, ownership, dividends, company intelligence, customers/suppliers: Phases 2-3.")

if st.session_state["role"] == "admin" and st.button("Add to watchlist"):
    if safe(client().post, "/api/watchlist", {"symbol": inst["symbol"], "exchange": inst["exchange"]}) is not None:
        st.success("Added; price download queued.")

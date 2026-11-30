"""Home page - Phase 2: adds upcoming dividends and sector breadth."""

import streamlit as st

from dashboard.common import client, demo_banner, df_or_info, fmt_ist, safe, status_icon

st.title("Home")
stt = safe(client().get, "/api/status", default={})
if not stt:
    st.stop()
demo_banner(stt.get("demo_mode", False))

bad = [c for c in stt["components"] if c["status"] != "OK"]
st.subheader(f"{status_icon(stt['overall'])} System: {stt['overall']}")
for c in bad:
    st.warning(f"{c['component']}: {c.get('detail', c['status'])}")

ing = stt["ingestion"]
c1, c2, c3, c4 = st.columns(4)
c1.metric("Instruments", ing["total"])
c2.metric("Ingested", f"{ing['done']}/{ing['total']}")
c3.metric("Failed", ing["failed"])
c4.metric("ETA (h)", ing["eta_hours"] if ing["eta_hours"] is not None else "-")
if ing["total"]:
    st.progress(min(ing["done"] / ing["total"], 1.0), text="Initial ingestion progress")

left, right = st.columns(2)
with left:
    st.subheader("Approaching / inside support")
    rows = safe(client().get, "/api/scanner", max_distance_pct=2.0, min_strength=65,
                limit=15, default=[])
    d = df_or_info(rows, "No stock currently near a strong support zone.")
    if d is not None:
        d["demo"] = d["is_demo"].map({True: "DEMO", False: ""})
        st.dataframe(
            d[["symbol", "price", "zone_low", "zone_high", "strength", "distance_pct", "rsi", "demo"]]
            .round(2),
            hide_index=True, use_container_width=True,
        )
with right:
    st.subheader("Recent triggers")
    al = safe(client().get, "/api/alerts", limit=10, default={"items": []})["items"]
    d = df_or_info(al, "No triggers yet.")
    if d is not None:
        d["when"] = d["triggered_at"].map(fmt_ist)
        st.dataframe(d[["symbol", "trigger_type", "trigger_price", "strength", "when"]],
                     hide_index=True, use_container_width=True)

# ── Phase 2 additions ────────────────────────────────────────────────────────
st.subheader("Upcoming dividends (next 30 days)")
divs = safe(client().get, "/api/dividends/upcoming", days=30, default=[])
d = df_or_info(divs, "No upcoming dividends in the next 30 days.")
if d is not None:
    st.dataframe(d.drop(columns=["is_demo"], errors="ignore"),
                 hide_index=True, use_container_width=True)

st.subheader("Jobs")
jb = stt["jobs"]
cols = st.columns(5)
for col, k in zip(cols, ["pending", "running", "completed", "retry", "dead-letter"], strict=True):
    col.metric(k, jb.get(k, 0))

# ── Phase 5: Recent news ──────────────────────────────────────────────────────
st.subheader("Recent news (watchlist)")
_SENTIMENT_BADGE = {"positive": "🟢", "negative": "🔴", "neutral": "⚪"}
_CATEGORY_COLOR = {"order_win": "🟠", "expansion": "🟠", "results": "🔵",
                   "management": "🟣", "regulatory": "🟡", "other": "⚫"}

recent_news = safe(
    client().get, "/api/news/recent", limit=10, watchlist_only=True,
    default={"items": []},
)
news_items = recent_news.get("items", []) if isinstance(recent_news, dict) else []
if not news_items:
    st.caption("No recent news. News is fetched every 30 minutes during market hours.")
else:
    for item in news_items:
        badge = _SENTIMENT_BADGE.get(item.get("sentiment", "neutral"), "⚪")
        cat = item.get("category", "other")
        cat_icon = _CATEGORY_COLOR.get(cat, "⚫")
        sym = item.get("symbol", "")
        headline = item.get("headline", "")
        url = item.get("url", "#")
        pub = item.get("published_at", "")[:16].replace("T", " ")
        src = item.get("source", "")
        st.markdown(
            f"{badge} {cat_icon} **{sym}** — [{headline}]({url})  \n"
            f"<small>{src} · {pub}</small>",
            unsafe_allow_html=True,
        )

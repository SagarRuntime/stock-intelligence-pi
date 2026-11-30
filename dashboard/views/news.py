"""News feed page - filter by category, sentiment, date range.

Highlights order wins and expansions. Links to source articles.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import streamlit as st

from dashboard.common import client, safe

st.title("News Feed")

_SENTIMENT_BADGE = {"positive": "🟢", "negative": "🔴", "neutral": "⚪"}
_CATEGORY_COLOR = {
    "order_win": "🟠",
    "expansion": "🟠",
    "results": "🔵",
    "management": "🟣",
    "regulatory": "🟡",
    "other": "⚫",
}
_CATEGORIES = ["all", "order_win", "expansion", "results", "management", "regulatory", "other"]
_SENTIMENTS = ["all", "positive", "negative", "neutral"]

# ── sidebar filters ───────────────────────────────────────────────────────────
with st.sidebar:
    st.header("Filters")
    category_filter = st.selectbox("Category", _CATEGORIES, index=0)
    sentiment_filter = st.selectbox("Sentiment", _SENTIMENTS, index=0)
    days_back = st.slider("Days back", min_value=1, max_value=30, value=7)
    watchlist_only = st.checkbox("Watchlist stocks only", value=True)
    limit = st.slider("Max items", min_value=10, max_value=100, value=30, step=10)

# ── summary stats ─────────────────────────────────────────────────────────────
summary = safe(client().get, "/api/news/summary", default={})
if summary and isinstance(summary, dict):
    by_cat = summary.get("by_category", {})
    total = summary.get("total", 0)
    st.caption(f"Total news items in DB: **{total}**")
    if by_cat:
        cols = st.columns(min(len(by_cat), 6))
        for col, (cat, cnt) in zip(cols, list(by_cat.items())[:6], strict=False):
            icon = _CATEGORY_COLOR.get(cat, "⚫")
            col.metric(f"{icon} {cat}", cnt)

st.divider()

# ── fetch news ────────────────────────────────────────────────────────────────
raw = safe(
    client().get,
    "/api/news/recent",
    limit=limit,
    watchlist_only=watchlist_only,
    default={"items": []},
)
items = raw.get("items", []) if isinstance(raw, dict) else []

# Apply client-side filters
cutoff = datetime.utcnow() - timedelta(days=days_back)
filtered = []
for item in items:
    pub_str = item.get("published_at", "")
    try:
        pub_dt = datetime.fromisoformat(pub_str.replace("Z", "+00:00").replace("+00:00", ""))
    except (ValueError, AttributeError):
        pub_dt = datetime.utcnow()

    if pub_dt < cutoff:
        continue
    if category_filter != "all" and item.get("category") != category_filter:
        continue
    if sentiment_filter != "all" and item.get("sentiment") != sentiment_filter:
        continue
    filtered.append(item)

if not filtered:
    st.info("No news items match the current filters.")
    st.stop()

st.subheader(f"{len(filtered)} items")

# ── order wins / expansions highlighted ──────────────────────────────────────
order_items = [i for i in filtered if i.get("category") in ("order_win", "expansion")]
if order_items:
    with st.expander(f"🟠 Order Wins & Expansions ({len(order_items)})", expanded=True):
        for item in order_items:
            badge = _SENTIMENT_BADGE.get(item.get("sentiment", "neutral"), "⚪")
            sym = item.get("symbol", "")
            headline = item.get("headline", "")
            url = item.get("url", "#")
            pub = item.get("published_at", "")[:16].replace("T", " ")
            src = item.get("source", "")
            cat = item.get("category", "")
            st.markdown(
                f"🟠 {badge} **{sym}** — [{headline}]({url})  \n"
                f"<small>{src} · {pub} · **{cat}**</small>",
                unsafe_allow_html=True,
            )
    st.divider()

# ── all filtered news ─────────────────────────────────────────────────────────
for item in filtered:
    badge = _SENTIMENT_BADGE.get(item.get("sentiment", "neutral"), "⚪")
    cat = item.get("category", "other")
    cat_icon = _CATEGORY_COLOR.get(cat, "⚫")
    sym = item.get("symbol", "")
    headline = item.get("headline", "")
    url = item.get("url", "#")
    pub = item.get("published_at", "")[:16].replace("T", " ")
    src = item.get("source", "")
    summary_text = item.get("summary", "")

    st.markdown(
        f"{badge} {cat_icon} **{sym}** — [{headline}]({url})  \n"
        f"<small>{src} · {pub} · {cat}</small>",
        unsafe_allow_html=True,
    )
    if summary_text:
        st.caption(summary_text[:250])
    st.divider()

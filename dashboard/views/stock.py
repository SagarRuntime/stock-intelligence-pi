"""Stock detail page - Phase 2: adds financials, ratios, ownership, dividends."""

from __future__ import annotations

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

# ── price chart ──────────────────────────────────────────────────────────────
bars = safe(client().get, f"/api/instruments/{iid}/candles", limit=300, default=[])
zones = safe(client().get, f"/api/instruments/{iid}/zones", default=[])
ind = safe(client().get, f"/api/instruments/{iid}/indicators", default={})

if bars:
    df = df_or_info(bars)
    fig = go.Figure(go.Candlestick(
        x=df["ts"], open=df["open"].astype(float), high=df["high"].astype(float),
        low=df["low"].astype(float), close=df["close"].astype(float), name="Price",
    ))
    for z in zones:
        colour = "rgba(0,160,0,0.18)" if z["kind"] == "SUPPORT" else "rgba(200,0,0,0.15)"
        fig.add_hrect(
            y0=float(z["zone_low"]), y1=float(z["zone_high"]),
            fillcolor=colour, line_width=0,
            annotation_text=f"{z['kind'][:3]} {float(z['strength']):.0f}",
            annotation_position="right",
        )
    fig.update_layout(height=520, margin=dict(l=0, r=0, t=10, b=0), xaxis_rangeslider_visible=False)
    st.plotly_chart(fig, use_container_width=True)
    st.caption(
        f"Latest bar: {fmt_ist(bars[-1]['ts'])} | "
        f"{'DEMO (synthetic)' if inst['is_demo'] else 'live'}"
    )
else:
    st.info("No price data ingested yet.")

# ── tabs ─────────────────────────────────────────────────────────────────────
t1, t2, t3, t4, t5, t6, t7, t8, t9 = st.tabs([
    "Zones & Indicators", "Financials", "Ratios", "Ownership", "Dividends",
    "Corporate Actions", "Trigger history", "Company Intelligence",
    "News & Announcements",
])

with t1:
    c1, c2 = st.columns(2)
    with c1:
        st.subheader("Support / Resistance zones")
        zd = df_or_info(zones, "No zones computed yet.")
        if zd is not None:
            zd["methods"] = zd["methods"].map(lambda m: ", ".join(m))
            st.dataframe(
                zd.drop(columns=["score_breakdown"], errors="ignore"),
                hide_index=True, use_container_width=True,
            )
    with c2:
        st.subheader("Latest indicators")
        vals = (ind or {}).get("values", {})
        if vals:
            st.caption(f"As of {ind['trade_date']} (v{ind['ind_version']})")
            st.dataframe(
                [{"indicator": k, "value": round(float(v), 4) if v is not None else None}
                 for k, v in vals.items()],
                hide_index=True, use_container_width=True,
            )
        else:
            st.info("Indicators not computed yet.")

with t2:
    st.subheader("Financial statements")
    col1, col2 = st.columns(2)
    ptype = col1.selectbox("Period", ["annual", "quarterly"], key="fs_ptype")
    sa = col2.checkbox("Standalone", value=True, key="fs_sa")
    stmts = safe(client().get, f"/api/instruments/{iid}/statements",
                 period_type=ptype, standalone=sa, limit=12, default=[])
    if stmts:
        if stmts[0].get("is_demo"):
            st.warning("⚠️ DEMO DATA — synthetic financials, not real company results.", icon="⚠️")
        # Pivot: rows = metric, cols = period
        import pandas as pd
        periods = [str(r["period_end"]) for r in stmts]
        all_keys = sorted({k for r in stmts for k in r.get("data", {}) if not k.startswith("_")})
        rows = []
        for k in all_keys:
            row = {"metric": k}
            for r in stmts:
                row[str(r["period_end"])] = r.get("data", {}).get(k)
            rows.append(row)
        st.dataframe(pd.DataFrame(rows).set_index("metric"), use_container_width=True)
        st.caption(f"Source: {stmts[0].get('source','?')} | Confidence: {stmts[0].get('confidence','?')} | "
                   f"{'Standalone' if sa else 'Consolidated'}")
    else:
        st.info("No financial statements yet. The financial_result_sync job will populate this.")

with t3:
    st.subheader("Financial ratios")
    col1, col2 = st.columns(2)
    ptype2 = col1.selectbox("Period", ["annual", "quarterly"], key="r_ptype")
    sa2 = col2.checkbox("Standalone", value=True, key="r_sa")
    rat = safe(client().get, f"/api/instruments/{iid}/ratios",
               period_type=ptype2, standalone=sa2, limit=12, default=[])
    if rat:
        import pandas as pd
        periods = [str(r["period_end"]) for r in rat]
        all_keys = sorted({k for r in rat for k in r.get("ratios", {})})
        rows = []
        for k in all_keys:
            row = {"ratio": k}
            for r in rat:
                v = r.get("ratios", {}).get(k)
                row[str(r["period_end"])] = round(float(v), 3) if v is not None else None
            rows.append(row)
        st.dataframe(pd.DataFrame(rows).set_index("ratio"), use_container_width=True)
        st.caption(f"Algorithm version: {rat[0].get('algo_version','?')}")
    else:
        st.info("No ratios computed yet.")

with t4:
    st.subheader("Shareholding pattern")
    sh = safe(client().get, f"/api/instruments/{iid}/shareholding", limit=12, default=[])
    if sh:
        import pandas as pd
        import plotly.express as px
        df_sh = pd.DataFrame(sh)
        df_sh["quarter_end"] = df_sh["quarter_end"].astype(str)
        if sh[0].get("is_demo"):
            st.warning("⚠️ DEMO DATA — synthetic shareholding.", icon="⚠️")
        cols = ["promoter_pct", "fii_fpi_pct", "dii_pct", "public_pct"]
        cols = [c for c in cols if c in df_sh.columns]
        fig2 = px.bar(df_sh, x="quarter_end", y=cols, barmode="stack",
                      labels={"value": "%", "quarter_end": "Quarter"},
                      title="Shareholding pattern (%)")
        st.plotly_chart(fig2, use_container_width=True)
        st.dataframe(df_sh.drop(columns=["is_demo", "source"], errors="ignore"),
                     hide_index=True, use_container_width=True)
    else:
        st.info("No shareholding data yet.")

with t5:
    st.subheader("Dividend history")
    divs = safe(client().get, f"/api/instruments/{iid}/dividends", limit=20, default=[])
    d = df_or_info(divs, "No dividend history yet.")
    if d is not None:
        if divs[0].get("is_demo"):
            st.warning("⚠️ DEMO DATA — synthetic dividends.", icon="⚠️")
        st.dataframe(d.drop(columns=["is_demo"], errors="ignore"),
                     hide_index=True, use_container_width=True)

with t6:
    st.subheader("Corporate actions")
    st.info("Corporate actions (splits, bonuses, rights, buybacks) are stored in the database. "
            "A dedicated UI and provider adapter arrive in Phase 2 final. "
            "The schema and table already exist.")

with t7:
    al = safe(client().get, "/api/alerts", symbol=inst["symbol"], limit=50,
              default={"items": []})["items"]
    ad = df_or_info(al, "No triggers for this stock.")
    if ad is not None:
        ad["when"] = ad["triggered_at"].map(fmt_ist)
        st.dataframe(
            ad[["trigger_type", "trigger_price", "zone_low", "zone_high",
                "strength", "when", "notification_status"]],
            hide_index=True, use_container_width=True,
        )

with t8:
    st.subheader("Company Intelligence")

    # Documents
    docs = safe(client().get, f"/api/documents/{iid}", default={"items": []})
    doc_list = docs.get("items", []) if isinstance(docs, dict) else []
    if doc_list:
        import pandas as pd
        st.markdown("**Documents**")
        ddf = pd.DataFrame(doc_list)
        show_cols = [c for c in ["doc_type", "title", "published_date", "fiscal_year",
                                  "pages", "fact_count", "is_demo"] if c in ddf.columns]
        st.dataframe(ddf[show_cols], hide_index=True, use_container_width=True)
    else:
        st.info("No documents yet. Tower worker downloads PDFs automatically.")

    # Extracted facts
    facts = safe(client().get, f"/api/facts/{iid}", default={"items": []})
    fact_list = facts.get("items", []) if isinstance(facts, dict) else []
    if fact_list:
        import pandas as pd
        st.markdown("**Extracted Facts** (with source evidence)")
        fdf = pd.DataFrame(fact_list)
        show_cols = [c for c in ["fact_type", "value", "confidence", "source_excerpt",
                                  "page_number", "extraction_model"] if c in fdf.columns]
        st.dataframe(fdf[show_cols], hide_index=True, use_container_width=True)
        st.caption("Every fact has a source_excerpt (verbatim quote). No AI-generated content without evidence.")
    else:
        st.info("No extracted facts yet.")

    # Customers / Suppliers
    cs = safe(client().get, f"/api/customers-suppliers/{iid}", default={"items": []})
    cs_list = cs.get("items", []) if isinstance(cs, dict) else []
    if cs_list:
        import pandas as pd
        st.markdown("**Customers / Suppliers / Competitors**")
        csdf = pd.DataFrame(cs_list)
        show_cols = [c for c in ["entity_name", "relationship", "named_explicitly",
                                  "category_description", "confidence"] if c in csdf.columns]
        st.dataframe(csdf[show_cols], hide_index=True, use_container_width=True)

with t9:
    st.subheader("News & Announcements")

    _SENTIMENT_BADGE = {"positive": "🟢", "negative": "🔴", "neutral": "⚪"}
    _CATEGORY_COLOR = {"order_win": "🟠", "expansion": "🟠", "results": "🔵",
                       "management": "🟣", "regulatory": "🟡", "other": "⚫"}

    sub1, sub2, sub3 = st.tabs(["Latest News", "Order Wins & Expansions", "Corporate Announcements"])

    with sub1:
        _news_raw = safe(client().get, f"/api/instruments/{iid}/news", limit=20, default={"items": []})
        news = _news_raw.get("items", []) if isinstance(_news_raw, dict) else (_news_raw or [])
        if not news:
            st.info("No news available. News is fetched every 30 minutes during market hours.")
        for item in news:
            badge = _SENTIMENT_BADGE.get(item.get("sentiment", "neutral"), "⚪")
            cat = item.get("category", "other")
            cat_icon = _CATEGORY_COLOR.get(cat, "⚫")
            pub = item.get("published_at", "")[:16].replace("T", " ")
            src = item.get("source", "")
            url = item.get("url", "#")
            headline = item.get("headline", "")
            summary = item.get("summary", "")
            st.markdown(
                f"{badge} {cat_icon} **[{headline}]({url})**  \n"
                f"<small>{src} · {pub} · {cat}</small>",
                unsafe_allow_html=True,
            )
            if summary:
                st.caption(summary[:200])
            st.divider()

    with sub2:
        _orders_raw = safe(client().get, f"/api/instruments/{iid}/orders", limit=20, default={"items": []})
        orders = _orders_raw.get("items", []) if isinstance(_orders_raw, dict) else (_orders_raw or [])
        if not orders:
            st.info("No order wins or expansion news found.")
        for item in orders:
            badge = _SENTIMENT_BADGE.get(item.get("sentiment", "neutral"), "⚪")
            pub = item.get("published_at", "")[:16].replace("T", " ")
            src = item.get("source", "")
            url = item.get("url", "#")
            headline = item.get("headline", "")
            cat = item.get("category", "")
            st.markdown(
                f"🟠 {badge} **[{headline}]({url})**  \n"
                f"<small>{src} · {pub} · **{cat}**</small>",
                unsafe_allow_html=True,
            )
            st.divider()

    with sub3:
        _ann_raw = safe(client().get, f"/api/instruments/{iid}/announcements", limit=20, default={"items": []})
        ann = _ann_raw.get("items", []) if isinstance(_ann_raw, dict) else (_ann_raw or [])
        if not ann:
            st.info("No corporate announcements found.")
        for item in ann:
            exch = item.get("exchange", "")
            subject = item.get("subject", "")
            cat = item.get("category", "other")
            cat_icon = _CATEGORY_COLOR.get(cat, "⚫")
            announced = item.get("announced_at", "")[:16].replace("T", " ")
            attach = item.get("attachment_url", "")
            attach_link = f" · [📎 Attachment]({attach})" if attach else ""
            st.markdown(
                f"{cat_icon} **{subject}**  \n"
                f"<small>{exch} · {announced}{attach_link}</small>",
                unsafe_allow_html=True,
            )
            st.divider()
        st.caption("named_explicitly=False: only a category is known; no name was invented.")

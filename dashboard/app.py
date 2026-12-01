"""Stock Intelligence Pi — simplified single-page dashboard.

Personal self-hosted research tool. No login required (SIP_LOCAL_ACCESS=true).
Access is controlled at the network level (SIP_BIND_ADDR in .env).

Layout (single page, no sub-navigation):
  Section 1 — Alert List / Watchlist  (stocks near support, sorted by strength)
  Section 2 — Recently Analysed Stocks (all stocks with indicators computed)
  Section 3 — Full Stock Details       (shown when a stock is clicked/selected)
"""

from __future__ import annotations

import pandas as pd
import streamlit as st

from dashboard.api_client import ApiClient, ApiError
from dashboard.common import API_URL, DISCLAIMER, fmt_ist, get_db_engine

# ── Page config ───────────────────────────────────────────────────────────────
st.set_page_config(
    page_title="Stock Intelligence Pi",
    page_icon="📈",
    layout="wide",
    initial_sidebar_state="collapsed",
)

# ── Auto-connect (no login form) ──────────────────────────────────────────────
if "api" not in st.session_state:
    st.session_state["api"] = ApiClient(API_URL)
    st.session_state["role"] = "admin"
    st.session_state["user"] = "local"

api: ApiClient = st.session_state["api"]

# ── Helpers ───────────────────────────────────────────────────────────────────

def _get(path: str, **kw):
    try:
        return api.get(path, **kw)
    except ApiError as exc:
        st.error(f"API {exc.status}: {exc}")
        return None
    except Exception as exc:
        st.error(f"Error: {exc}")
        return None


@st.cache_data(ttl=300, show_spinner=False)
def fetch_scanner(max_dist: float, min_str: float) -> list[dict]:
    try:
        return ApiClient(API_URL).get("/api/scanner", max_distance_pct=max_dist, min_strength=min_str, limit=200) or []
    except Exception:
        return []


@st.cache_data(ttl=300, show_spinner=False)
def fetch_analysed(sector: str | None, exchange: str | None) -> list[dict]:
    """All instruments that have at least one indicator row computed."""
    engine = get_db_engine()
    if engine:
        # Direct DB query (Tower mode) — much faster than API for bulk reads
        try:
            from sqlalchemy import text
            with engine.connect() as conn:
                sql = text("""
                    SELECT i.id AS instrument_id, i.symbol, i.exchange, i.sector,
                           i.name, i.is_demo,
                           ind.trade_date AS last_analysed,
                           px.close AS price,
                           (ind.values->>'high_52w')::numeric AS high_52w,
                           (ind.values->>'low_52w')::numeric  AS low_52w,
                           (ind.values->>'rsi_14')::numeric   AS rsi,
                           CASE
                             WHEN (ind.values->>'sma_50')::numeric IS NOT NULL
                              AND px.close > (ind.values->>'sma_50')::numeric THEN 'up'
                             WHEN (ind.values->>'sma_50')::numeric IS NOT NULL
                              AND px.close < (ind.values->>'sma_50')::numeric THEN 'down'
                             ELSE 'flat'
                           END AS trend
                    FROM instruments i
                    JOIN LATERAL (
                        SELECT trade_date, values
                        FROM indicators_daily
                        WHERE instrument_id = i.id
                        ORDER BY trade_date DESC LIMIT 1
                    ) ind ON true
                    JOIN LATERAL (
                        SELECT close FROM candles
                        WHERE instrument_id = i.id AND timeframe = '1d'
                        ORDER BY ts DESC LIMIT 1
                    ) px ON true
                    WHERE i.listing_status = 'LISTED'
                      AND (:sector IS NULL OR i.sector = :sector)
                      AND (:exchange IS NULL OR i.exchange = :exchange)
                    ORDER BY ind.trade_date DESC, i.symbol
                    LIMIT 500
                """)
                rows = conn.execute(sql, {"sector": sector, "exchange": exchange}).mappings().all()
                return [dict(r) for r in rows]
        except Exception:
            pass
    # Fallback: API instruments list (no indicator filter)
    try:
        result = ApiClient(API_URL).get("/api/instruments",
                                        sector=sector, exchange=exchange, limit=200) or {}
        return result.get("items", [])
    except Exception:
        return []


@st.cache_data(ttl=60, show_spinner=False)
def fetch_candles(instrument_id: int, limit: int = 180) -> list[dict]:
    try:
        return ApiClient(API_URL).get(f"/api/instruments/{instrument_id}/candles",
                                      timeframe="1d", limit=limit) or []
    except Exception:
        return []


@st.cache_data(ttl=120, show_spinner=False)
def fetch_zones(instrument_id: int) -> list[dict]:
    try:
        return ApiClient(API_URL).get(f"/api/instruments/{instrument_id}/zones") or []
    except Exception:
        return []


@st.cache_data(ttl=120, show_spinner=False)
def fetch_indicators(instrument_id: int) -> dict:
    try:
        return ApiClient(API_URL).get(f"/api/instruments/{instrument_id}/indicators") or {}
    except Exception:
        return {}


@st.cache_data(ttl=300, show_spinner=False)
def fetch_alerts(symbol: str) -> list[dict]:
    try:
        result = ApiClient(API_URL).get("/api/alerts", symbol=symbol, limit=10) or {}
        return result.get("items", [])
    except Exception:
        return []


@st.cache_data(ttl=600, show_spinner=False)
def fetch_fundamentals(instrument_id: int) -> dict:
    try:
        return ApiClient(API_URL).get(f"/api/instruments/{instrument_id}/fundamentals") or {}
    except Exception:
        return {}


@st.cache_data(ttl=300, show_spinner=False)
def fetch_news(instrument_id: int) -> list[dict]:
    try:
        return ApiClient(API_URL).get(f"/api/instruments/{instrument_id}/news", limit=5) or []
    except Exception:
        return []


@st.cache_data(ttl=600, show_spinner=False)
def fetch_sectors() -> list[str]:
    try:
        engine = get_db_engine()
        if engine:
            from sqlalchemy import text
            with engine.connect() as conn:
                rows = conn.execute(text(
                    "SELECT DISTINCT sector FROM instruments WHERE sector IS NOT NULL AND listing_status='LISTED' ORDER BY sector"
                )).scalars().all()
                return list(rows)
    except Exception:
        pass
    return []


@st.cache_data(ttl=60, show_spinner=False)
def fetch_status() -> dict:
    try:
        return ApiClient(API_URL).get("/api/status") or {}
    except Exception:
        return {}


def _trend_arrow(trend: str | None) -> str:
    return {"up": "↑", "down": "↓", "flat": "→"}.get(str(trend).lower(), "→")


def _strength_color(strength: float | None) -> str:
    if strength is None:
        return ""
    if strength > 75:
        return "🟢"
    if strength >= 65:
        return "🟠"
    return "🔴"


def _fmt_num(v, decimals: int = 1, suffix: str = "") -> str:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return "-"
    return f"{float(v):.{decimals}f}{suffix}"


# ── Candlestick chart ─────────────────────────────────────────────────────────

def _candlestick_chart(candles: list[dict], zones: list[dict], symbol: str) -> None:
    if not candles:
        st.info("No price data available.")
        return
    try:
        import plotly.graph_objects as go
    except ImportError:
        st.info("Install plotly for charts: pip install plotly")
        return

    df = pd.DataFrame(candles)
    df["ts"] = pd.to_datetime(df["ts"])

    fig = go.Figure()
    fig.add_trace(go.Candlestick(
        x=df["ts"], open=df["open"], high=df["high"],
        low=df["low"], close=df["close"],
        name=symbol,
        increasing_line_color="#26a69a",
        decreasing_line_color="#ef5350",
    ))

    # Draw S/R zones
    for z in zones:
        color = "rgba(38,166,154,0.15)" if z.get("kind") == "SUPPORT" else "rgba(239,83,80,0.15)"
        line_color = "#26a69a" if z.get("kind") == "SUPPORT" else "#ef5350"
        fig.add_hrect(
            y0=z["zone_low"], y1=z["zone_high"],
            fillcolor=color, line_width=0,
            annotation_text=f"{z.get('kind','')[0]} {z.get('strength',0):.0f}",
            annotation_position="right",
            annotation_font_size=10,
        )
        fig.add_hline(y=(z["zone_low"] + z["zone_high"]) / 2,
                      line_dash="dot", line_color=line_color, line_width=1)

    fig.update_layout(
        title=f"{symbol} — Last 6 months",
        xaxis_rangeslider_visible=False,
        height=420,
        margin=dict(l=0, r=60, t=40, b=0),
        paper_bgcolor="#0e1117",
        plot_bgcolor="#0e1117",
        font_color="#fafafa",
        xaxis=dict(gridcolor="#1e2130"),
        yaxis=dict(gridcolor="#1e2130"),
    )
    st.plotly_chart(fig, use_container_width=True)


# ── Stock detail panel ────────────────────────────────────────────────────────

def _show_stock_detail(row: dict) -> None:
    iid = row.get("instrument_id") or row.get("id")
    symbol = row.get("symbol", "?")
    exchange = row.get("exchange", "")

    st.markdown(f"### 📊 {exchange}:{symbol}")

    candles = fetch_candles(iid, limit=180)
    zones = fetch_zones(iid)
    ind = fetch_indicators(iid)
    alerts = fetch_alerts(symbol)
    news = fetch_news(iid)
    fund = fetch_fundamentals(iid)

    # Chart
    _candlestick_chart(candles, zones, symbol)

    # Indicators panel
    ind_vals = ind.get("values", {}) if ind else {}
    col1, col2, col3, col4, col5 = st.columns(5)
    col1.metric("RSI (14)", _fmt_num(ind_vals.get("rsi_14"), 1))
    col2.metric("ATR (14)", _fmt_num(ind_vals.get("atr_14"), 2))
    macd_v = ind_vals.get("macd")
    macd_s = ind_vals.get("macd_signal")
    col3.metric("MACD", _fmt_num(macd_v, 3),
                delta=_fmt_num((macd_v or 0) - (macd_s or 0), 3) if macd_v and macd_s else None)
    col4.metric("Rel Volume", _fmt_num(ind_vals.get("rel_volume"), 2) + "x"
                if ind_vals.get("rel_volume") else "-")
    col5.metric("52w High", _fmt_num(ind_vals.get("high_52w"), 1))

    # S/R Zones table
    if zones:
        st.markdown("**Support / Resistance Zones**")
        zdf = pd.DataFrame(zones)[["kind", "zone_low", "zone_high", "strength", "test_count",
                                    "latest_test_date", "invalidation_level"]].round(2)
        zdf.columns = ["Kind", "Low", "High", "Strength", "Tests", "Last Test", "Invalidation"]
        st.dataframe(zdf, hide_index=True, use_container_width=True)

    # Fundamentals
    if fund and (fund.get("annual") or fund.get("ratios")):
        st.markdown("**Fundamentals**")
        ratios = fund.get("ratios", {})
        fc1, fc2, fc3, fc4, fc5, fc6 = st.columns(6)
        fc1.metric("Revenue", _fmt_num(ratios.get("revenue_cr"), 0, " Cr"))
        fc2.metric("PAT", _fmt_num(ratios.get("pat_cr"), 0, " Cr"))
        fc3.metric("ROE %", _fmt_num(ratios.get("roe"), 1, "%"))
        fc4.metric("ROCE %", _fmt_num(ratios.get("roce"), 1, "%"))
        fc5.metric("D/E", _fmt_num(ratios.get("debt_to_equity"), 2))
        fc6.metric("P/E", _fmt_num(ratios.get("pe"), 1))

    # Shareholding
    sh = fund.get("shareholding", {}) if fund else {}
    if sh:
        st.markdown("**Shareholding**")
        sc1, sc2, sc3 = st.columns(3)
        sc1.metric("Promoter %", _fmt_num(sh.get("promoter_pct"), 1, "%"))
        sc2.metric("FII %", _fmt_num(sh.get("fii_pct"), 1, "%"))
        sc3.metric("DII %", _fmt_num(sh.get("dii_pct"), 1, "%"))

    # Recent news
    if news:
        st.markdown("**Recent News / Announcements**")
        for item in news[:5]:
            title = item.get("title") or item.get("headline") or "News item"
            url = item.get("url") or item.get("link") or ""
            pub = fmt_ist(item.get("published_at") or item.get("pub_date") or "")
            if url:
                st.markdown(f"- [{title}]({url}) — *{pub}*")
            else:
                st.markdown(f"- {title} — *{pub}*")

    # Alert history
    if alerts:
        st.markdown("**Alert History**")
        adf = pd.DataFrame(alerts)
        cols = [c for c in ["trigger_type", "triggered_at", "trigger_price",
                             "zone_low", "zone_high", "strength", "distance_pct",
                             "notification_status"] if c in adf.columns]
        if "triggered_at" in adf.columns:
            adf["triggered_at"] = adf["triggered_at"].map(fmt_ist)
        st.dataframe(adf[cols].round(2), hide_index=True, use_container_width=True)

    # Data freshness
    if ind:
        st.caption(f"Last analysed: {ind.get('trade_date', '-')} | "
                   f"Indicator version: {ind.get('ind_version', '-')}")


# ═══════════════════════════════════════════════════════════════════════════════
# MAIN PAGE
# ═══════════════════════════════════════════════════════════════════════════════

# ── Header ────────────────────────────────────────────────────────────────────
st.markdown("## 📈 Stock Intelligence Pi")
st.error("⚠️ RESEARCH ONLY — NOT INVESTMENT ADVICE. Scores and alerts are analytical outputs only.")

# Demo mode banner
status = fetch_status()
if status.get("demo_mode"):
    st.warning("⚠️ DEMO MODE — all prices are SYNTHETIC sample data, not live market data. "
               "Set SIP_PROVIDER and credentials in .env to use real data.")

# Quick system status in sidebar
with st.sidebar:
    st.caption("📈 **Stock Intelligence Pi**")
    overall = status.get("overall", "?")
    icons = {"OK": "🟢", "WARN": "🟠", "FAIL": "🔴", "DEGRADED": "🟠", "DOWN": "🔴"}
    st.caption(f"{icons.get(overall,'⚪')} System: {overall}")
    ing = status.get("ingestion", {})
    if ing.get("total"):
        pct = min(ing.get("done", 0) / ing["total"], 1.0)
        st.progress(pct, text=f"Ingestion: {ing.get('done',0)}/{ing['total']}")
    jb = status.get("jobs", {})
    if jb:
        st.caption(f"Jobs — pending: {jb.get('pending',0)} | running: {jb.get('running',0)}")
    st.caption(DISCLAIMER)
    if st.button("🔄 Refresh data"):
        st.cache_data.clear()
        st.rerun()

# ── Selected stock state ──────────────────────────────────────────────────────
if "selected_stock" not in st.session_state:
    st.session_state["selected_stock"] = None

# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 1: Alert List — stocks near support with high probability of moving up
# ═══════════════════════════════════════════════════════════════════════════════
st.markdown("---")
st.markdown("### 🎯 Section 1 — Stocks Near Support")
st.caption("Stocks currently near a strong support zone. "
           "**Probability of moving up** is a research estimate based on historical zone strength — "
           "NOT a guarantee or investment advice.")

s1c1, s1c2, s1c3 = st.columns([2, 2, 1])
with s1c1:
    max_dist = st.slider("Max distance from support (%)", 0.5, 10.0, 3.0, 0.5, key="s1_dist")
with s1c2:
    min_str = st.slider("Min zone strength", 0, 100, 60, 5, key="s1_str")
with s1c3:
    st.markdown("<br>", unsafe_allow_html=True)
    show_all_alerts = st.checkbox("Show weak zones too", value=False, key="s1_all")

with st.spinner("Loading alert list..."):
    scanner_rows = fetch_scanner(max_dist, 0 if show_all_alerts else min_str)

if not scanner_rows:
    st.info("No stocks currently near a support zone with the selected filters. "
            "Try increasing max distance or lowering min strength.")
else:
    # Build display dataframe
    df_scan = pd.DataFrame(scanner_rows)
    df_scan["Strength"] = df_scan.get("strength", pd.Series(dtype=float))
    df_scan["Distance%"] = df_scan.get("distance_pct", pd.Series(dtype=float))

    # Sort: strength DESC, distance ASC
    df_scan = df_scan.sort_values(
        ["strength", "distance_pct"], ascending=[False, True]
    ).reset_index(drop=True)

    # Color indicator column
    df_scan["Signal"] = df_scan["strength"].apply(
        lambda s: "🟢 Strong" if s > 75 else ("🟠 Medium" if s >= 65 else "🔴 Weak")
    )
    df_scan["Prob↑"] = df_scan["strength"].apply(
        lambda s: f"~{min(int(s * 0.85), 95)}%"
    )

    # Trend from indicators (if available)
    df_scan["Trend"] = df_scan.get("trend", pd.Series(["→"] * len(df_scan))).fillna("→")

    # RSI
    df_scan["RSI"] = df_scan.get("rsi", pd.Series(dtype=float))

    display_cols = {
        "symbol": "Symbol",
        "exchange": "Exchange",
        "Signal": "Signal",
        "price": "Price",
        "zone_low": "Support Low",
        "zone_high": "Support High",
        "strength": "Strength",
        "RSI": "RSI",
        "Distance%": "Dist%",
        "Trend": "Trend",
        "Prob↑": "Prob↑ (est.)",
    }
    available = [c for c in display_cols if c in df_scan.columns or c in ("Signal", "RSI", "Distance%", "Trend", "Prob↑")]
    df_display = df_scan[[c for c in display_cols if c in df_scan.columns]].rename(columns=display_cols)

    # Round numeric columns
    for col in ["Price", "Support Low", "Support High", "Strength", "RSI", "Dist%"]:
        if col in df_display.columns:
            df_display[col] = pd.to_numeric(df_display[col], errors="coerce").round(2)

    # Row selection
    sel_event = st.dataframe(
        df_display,
        hide_index=True,
        use_container_width=True,
        on_select="rerun",
        selection_mode="single-row",
        key="scanner_table",
    )

    selected_rows = sel_event.selection.get("rows", []) if sel_event else []
    if selected_rows:
        idx = selected_rows[0]
        row = df_scan.iloc[idx].to_dict()
        st.session_state["selected_stock"] = row
        st.success(f"Selected: **{row.get('exchange','?')}:{row.get('symbol','?')}** — scroll down for full details ↓")

# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 2: Recently Analysed Stocks
# ═══════════════════════════════════════════════════════════════════════════════
st.markdown("---")
st.markdown("### 🔬 Section 2 — Recently Analysed Stocks")
st.caption("All stocks that have been analysed (indicators + S/R zones computed).")

s2c1, s2c2 = st.columns(2)
with s2c1:
    sectors = fetch_sectors()
    sector_filter = st.selectbox("Filter by sector", ["All"] + sectors, key="s2_sector")
with s2c2:
    exchange_filter = st.selectbox("Filter by exchange", ["All", "NSE", "BSE"], key="s2_exchange")

sec = None if sector_filter == "All" else sector_filter
exc = None if exchange_filter == "All" else exchange_filter

with st.spinner("Loading analysed stocks..."):
    analysed = fetch_analysed(sec, exc)

if not analysed:
    st.info("No analysed stocks found. Run instrument_sync + historical_price_download + support_calculation jobs.")
else:
    df_an = pd.DataFrame(analysed)

    # Trend arrow
    if "trend" in df_an.columns:
        df_an["Trend"] = df_an["trend"].apply(_trend_arrow)
    else:
        df_an["Trend"] = "→"

    an_cols = {
        "symbol": "Symbol",
        "exchange": "Exchange",
        "sector": "Sector",
        "last_analysed": "Last Analysed",
        "price": "Price",
        "high_52w": "52w High",
        "low_52w": "52w Low",
        "rsi": "RSI",
        "Trend": "Trend",
    }
    df_an_display = df_an[[c for c in an_cols if c in df_an.columns]].rename(columns=an_cols)
    for col in ["Price", "52w High", "52w Low", "RSI"]:
        if col in df_an_display.columns:
            df_an_display[col] = pd.to_numeric(df_an_display[col], errors="coerce").round(2)

    sel2 = st.dataframe(
        df_an_display,
        hide_index=True,
        use_container_width=True,
        on_select="rerun",
        selection_mode="single-row",
        key="analysed_table",
    )

    sel2_rows = sel2.selection.get("rows", []) if sel2 else []
    if sel2_rows:
        idx2 = sel2_rows[0]
        row2 = df_an.iloc[idx2].to_dict()
        # Map id/instrument_id
        if "instrument_id" not in row2 and "id" in row2:
            row2["instrument_id"] = row2["id"]
        st.session_state["selected_stock"] = row2
        st.success(f"Selected: **{row2.get('exchange','?')}:{row2.get('symbol','?')}** — scroll down for full details ↓")

# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 3: Full Stock Details
# ═══════════════════════════════════════════════════════════════════════════════
st.markdown("---")
st.markdown("### 📋 Section 3 — Full Stock Details")

selected = st.session_state.get("selected_stock")
if selected is None:
    st.info("👆 Click any row in Section 1 or Section 2 to see full details here.")
else:
    symbol = selected.get("symbol", "?")
    exchange = selected.get("exchange", "?")
    col_hdr, col_clear = st.columns([8, 1])
    with col_hdr:
        st.markdown(f"**Showing details for: {exchange}:{symbol}**")
    with col_clear:
        if st.button("✕ Clear", key="clear_detail"):
            st.session_state["selected_stock"] = None
            st.rerun()
    _show_stock_detail(selected)

"""Phase 3: Sector & Company Intelligence dashboard page."""

from __future__ import annotations

import streamlit as st

from dashboard.common import client, safe

st.title("Sector & Company Intelligence")

tab1, tab2 = st.tabs(["Sector Intelligence", "Document Library"])

# ── Tab 1: Sector Intelligence ────────────────────────────────────────────────
with tab1:
    sectors_res = safe(client().get, "/api/sectors", default=[])
    # /api/sectors returns a list of strings
    sectors = sectors_res if isinstance(sectors_res, list) else sectors_res.get("items", [])

    if not sectors:
        st.info("No sector data available yet. Run sector_update job to populate.")
    else:
        selected = st.selectbox("Select sector", sectors)
        if selected:
            intel = safe(
                client().get, f"/api/sectors/{selected}/intelligence",
                default={"sector": selected, "snapshot": None, "top_constituents": [], "intelligence_metrics": []},
            )

            snap = intel.get("snapshot")
            if snap:
                st.subheader(f"{selected} — Latest Snapshot ({snap.get('snap_date', 'N/A')})")
                col1, col2, col3, col4 = st.columns(4)
                col1.metric("Constituents", snap.get("constituent_count", "—"))
                col2.metric("Above 50 DMA", f"{snap.get('above_50dma_pct') or '—'}%")
                col3.metric("Median PE", snap.get("median_pe") or "—")
                col4.metric("Median PB", snap.get("median_pb") or "—")

                col5, col6, col7, col8 = st.columns(4)
                col5.metric("1M Perf", f"{snap.get('perf_1m_pct') or '—'}%")
                col6.metric("3M Perf", f"{snap.get('perf_3m_pct') or '—'}%")
                col7.metric("1Y Perf", f"{snap.get('perf_1y_pct') or '—'}%")
                col8.metric("vs Nifty 1Y", f"{snap.get('perf_vs_nifty_1y_pct') or '—'}%")
            else:
                st.info("No snapshot available for this sector.")

            # Top constituents
            constituents = intel.get("top_constituents", [])
            if constituents:
                st.subheader("Top 5 Constituents by Market Cap")
                import pandas as pd
                df = pd.DataFrame(constituents)
                st.dataframe(df, hide_index=True, use_container_width=True)

            # Intelligence metrics
            metrics = intel.get("intelligence_metrics", [])
            if metrics:
                st.subheader("Sector Intelligence Metrics")
                import pandas as pd
                mdf = pd.DataFrame(metrics)
                st.dataframe(mdf, hide_index=True, use_container_width=True)

# ── Tab 2: Document Library ───────────────────────────────────────────────────
with tab2:
    st.subheader("Document Library")
    sym_input = st.text_input("Symbol (e.g. TCS)", key="doc_sym")
    if sym_input:
        res = safe(client().get, "/api/instruments", q=sym_input, limit=5, default={"items": []})
        items = res.get("items", [])
        if not items:
            st.warning("No instrument found.")
        else:
            label = {f"{r['exchange']}:{r['symbol']} - {r['name']}": r for r in items}
            inst = label[st.selectbox("Instrument", list(label), key="doc_inst")]
            iid = inst["id"]

            docs = safe(client().get, f"/api/documents/{iid}", default={"items": []})
            doc_list = docs.get("items", [])
            if not doc_list:
                st.info("No documents found. Tower worker downloads PDFs automatically.")
            else:
                import pandas as pd
                df = pd.DataFrame(doc_list)
                st.dataframe(
                    df[["id", "doc_type", "title", "published_date", "fiscal_year",
                         "pages", "fact_count", "is_demo"]],
                    hide_index=True, use_container_width=True,
                )

            # Facts
            facts = safe(client().get, f"/api/facts/{iid}", default={"items": []})
            fact_list = facts.get("items", [])
            if fact_list:
                st.subheader("Extracted Facts")
                import pandas as pd
                fdf = pd.DataFrame(fact_list)
                st.dataframe(
                    fdf[["fact_type", "value", "confidence", "source_excerpt",
                          "page_number", "extraction_model", "document_title"]],
                    hide_index=True, use_container_width=True,
                )
                st.caption("⚠️ Every fact shown has a source_excerpt (verbatim quote). "
                           "No AI-generated content is stored without evidence.")

            # Customer/Supplier
            cs = safe(client().get, f"/api/customers-suppliers/{iid}", default={"items": []})
            cs_list = cs.get("items", [])
            if cs_list:
                st.subheader("Customers / Suppliers / Competitors")
                import pandas as pd
                csdf = pd.DataFrame(cs_list)
                st.dataframe(
                    csdf[["entity_name", "relationship", "named_explicitly",
                           "category_description", "confidence"]],
                    hide_index=True, use_container_width=True,
                )
                st.caption("named_explicitly=False means only a category is known; no name was invented.")

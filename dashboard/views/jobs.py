"""Job monitor page — no auth required (personal tool)."""

import streamlit as st

from dashboard.common import client, df_or_info, fmt_ist, safe, status_icon

st.title("Job monitor")
status = st.selectbox(
    "Status",
    ["", "pending", "leased", "running", "completed",
     "failed", "retry", "cancelled", "dead-letter"],
)
rows = safe(client().get, "/api/jobs", status=status or None, limit=200, default=[])
d = df_or_info(rows, "No jobs.")
if d is not None:
    d["created"] = d["created_at"].map(fmt_ist)
    st.dataframe(
        d[["id", "job_type", "queue", "status", "progress",
           "retry_count", "worker_id", "created", "last_error"]],
        hide_index=True, use_container_width=True,
    )
    failed = [r for r in rows if r["status"] in ("dead-letter", "failed", "cancelled")]
    if failed:
        pick = st.selectbox("Retry job", [f"{r['id']} {r['job_type']}" for r in failed])
        if st.button("Retry selected"):
            if safe(client().post, f"/api/jobs/{pick.split()[0]}/retry") is not None:
                st.success("Re-queued")
    active = [r for r in rows if r["status"] in ("pending", "retry", "leased", "running")]
    if active:
        pick2 = st.selectbox("Cancel job", [f"{r['id']} {r['job_type']}" for r in active])
        if st.button("Cancel selected"):
            if safe(client().post, f"/api/jobs/{pick2.split()[0]}/cancel") is not None:
                st.success("Cancelled")

stt = safe(client().get, "/api/status", default={})
st.subheader("Workers")
for w in stt.get("workers", []):
    st.write(
        f"{status_icon(w['status'])} **{w['worker_id']}** ({w['kind']}) "
        f"last seen {fmt_ist(str(w['last_seen']))}"
    )
if not any(w["kind"] == "tower" for w in stt.get("workers", [])):
    st.caption(
        "Tower worker offline — the Pi continues normally; "
        "heavy jobs wait in the 'tower' queue (Phase 3)."
    )

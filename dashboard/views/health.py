import streamlit as st

from dashboard.common import client, demo_banner, fmt_ist, safe, status_icon

st.title("System health")
stt = safe(client().get, "/api/status", default={})
if not stt:
    st.stop()
demo_banner(stt["demo_mode"])
st.subheader(f"{status_icon(stt['overall'])} Overall: {stt['overall']}")
for c in stt["components"]:
    with st.container(border=True):
        st.write(f"{status_icon(c['status'])} **{c['component']}** - {c.get('detail', c['status'])}")
        extra = {k: v for k, v in c.items() if k not in ("component", "status", "detail")}
        if extra:
            st.json(extra, expanded=False)
st.subheader("Data providers")
if stt["providers"]:
    for p in stt["providers"]:
        st.write(f"{status_icon(p['status'])} **{p['provider']}** {p['status']} - last success {fmt_ist(str(p['last_success_at']) if p['last_success_at'] else None)}"
                 + (f" - last error: {p['last_error']}" if p["last_error"] else ""))
else:
    st.info("No provider activity yet.")
st.subheader("Data quality (open issues)")
st.dataframe(stt["data_quality"], hide_index=True, use_container_width=True) if stt["data_quality"] else st.success("No open issues")

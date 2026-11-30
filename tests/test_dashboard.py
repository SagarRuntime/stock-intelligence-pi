"""Render every Streamlit page headlessly against a stubbed API (catches import/runtime errors in the UI)."""

import pytest

from tests.conftest import ROOT

st_testing = pytest.importorskip("streamlit.testing.v1")

ROWS = {
    "/api/status": {"overall": "OK", "demo_mode": True, "components": [{"component": "storage", "status": "OK", "detail": "mounted"}],
                    "providers": [], "workers": [], "jobs": {"completed": 3}, "data_quality": [],
                    "ingestion": {"total": 36, "done": 10, "failed": 0, "remaining": 26, "rate_per_hour": 10, "eta_hours": 2.6}},
    "/api/scanner": [], "/api/alerts": {"items": [], "total": 0, "limit": 50, "offset": 0}, "/api/jobs": [],
    "/api/instruments": {"items": [], "total": 0, "limit": 20, "offset": 0}, "/api/watchlist": [], "/api/settings": {},
}


class FakeApi:
    def get(self, path, **kw):
        return ROWS.get(path, [])

    def post(self, *a, **k):
        return {}

    put = delete = post


@pytest.mark.parametrize("page", ["home", "scanner", "stock", "triggers", "jobs", "health", "settings", "phase3"])
def test_page_renders_without_exception(page, monkeypatch):
    import dashboard.common as common

    monkeypatch.setattr(common, "client", lambda: FakeApi())
    at = st_testing.AppTest.from_file(str(ROOT / "dashboard" / "views" / f"{page}.py"), default_timeout=30)
    at.session_state["role"] = "admin"
    at.session_state["api"] = FakeApi()
    at.run()
    assert not at.exception, [e.value for e in at.exception]


def test_pages_render_with_data(monkeypatch):
    """Home / Scanner / Stock / Triggers / Jobs with realistic rows (tables, chart, demo banner)."""
    import dashboard.common as common

    ts = "2026-11-24T04:00:00+00:00"
    alert = {"id": "a", "symbol": "ITC", "exchange": "NSE", "trigger_type": "ENTERING_SUPPORT", "triggered_at": ts, "trigger_price": 779.0,
             "zone_low": 778.8, "zone_high": 781.1, "strength": 66.7, "distance_pct": 0.0, "invalidation_level": 773.6,
             "reasons": ["repeated historical reactions (4 tests)"], "notification_status": "SENT", "is_demo": True, "algo_version": "sr-1.0.0"}
    scan = {"instrument_id": 1, "symbol": "ITC", "exchange": "NSE", "sector": "FMCG", "is_demo": True, "price": 779.0, "zone_low": 778.8,
            "zone_high": 781.1, "strength": 66.7, "test_count": 4, "invalidation_level": 773.6, "distance_pct": 0.0, "rsi": 33.0, "rel_volume": 1.4, "rn": 1}
    bars = [{"ts": f"2026-11-{d:02d}T00:00:00+00:00", "open": 100 + d, "high": 103 + d, "low": 99 + d, "close": 101 + d, "volume": 1000, "is_demo": True} for d in range(1, 20)]

    class Rich(FakeApi):
        def get(self, path, **kw):
            if path.endswith("/candles"):
                return bars
            if path.endswith("/zones"):
                return [{"kind": "SUPPORT", "calc_date": "2026-11-24", "zone_low": 100, "zone_high": 102, "strength": 70, "methods": ["PIVOT_LOW"],
                         "test_count": 4, "latest_test_date": "2026-11-10", "invalidation_level": 98, "score_breakdown": {"tests": 24}, "algo_version": "x"}]
            if path.endswith("/indicators"):
                return {"trade_date": "2026-11-24", "ind_version": "ind-1.0.0", "values": {"rsi_14": 33.0}}
            if path == "/api/instruments":
                return {"items": [{"id": 1, "exchange": "NSE", "symbol": "ITC", "name": "ITC (DEMO DATA)", "is_demo": True}], "total": 1, "limit": 20, "offset": 0}
            if path == "/api/alerts":
                return {"items": [alert], "total": 1, "limit": 50, "offset": 0}
            if path == "/api/scanner":
                return [scan]
            if path == "/api/jobs":
                return [{"id": "j1", "job_type": "x", "queue": "pi", "status": "dead-letter", "progress": 0, "retry_count": 5, "worker_id": None,
                         "created_at": ts, "last_error": "boom"}]
            if path == "/api/status":
                return {**ROWS["/api/status"], "workers": [{"worker_id": "tower-1", "kind": "tower", "status": "OFFLINE", "last_seen": ts}]}
            return super().get(path, **kw)

    monkeypatch.setattr(common, "client", lambda: Rich())
    for page in ("home", "scanner", "stock", "triggers", "jobs", "health", "settings"):
        at = st_testing.AppTest.from_file(str(ROOT / "dashboard" / "views" / f"{page}.py"), default_timeout=30)
        at.session_state["role"] = "admin"
        at.session_state["api"] = Rich()
        if page == "stock":
            at.query_params["symbol"] = "ITC"
        at.run()
        assert not at.exception, (page, [e.value for e in at.exception])
        if page in ("home", "scanner", "stock"):
            assert any("DEMO MODE" in w.value for w in at.warning), f"{page}: demo banner missing"

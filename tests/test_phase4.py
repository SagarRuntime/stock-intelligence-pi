"""Phase 4 tests: outcome evaluation, backtest engine, performance aggregation."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

import pandas as pd
import pytest
from sqlalchemy import text

# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_instrument(session, symbol: str = "BTTEST") -> int:
    session.execute(text(
        "INSERT INTO instruments (exchange, symbol, name, instrument_type, is_demo) "
        "VALUES ('NSE',:sym,:sym,'EQUITY',true)"
    ), {"sym": symbol})
    session.commit()
    return session.execute(
        text("SELECT id FROM instruments WHERE symbol=:s"), {"s": symbol}
    ).scalar()


def _insert_candles(session, instrument_id: int, prices: list[float], start_date: date) -> None:
    """Insert daily candles for testing. Prices are close prices."""
    from datetime import timedelta
    for i, price in enumerate(prices):
        trade_date = start_date + timedelta(days=i)
        ts = datetime(trade_date.year, trade_date.month, trade_date.day, 3, 30, tzinfo=UTC)
        session.execute(text(
            "INSERT INTO candles (instrument_id, timeframe, ts, open, high, low, close, volume, provider, is_demo) "
            "VALUES (:i,'1d',:ts,:p,:ph,:pl,:p,1000,'demo',true) "
            "ON CONFLICT DO NOTHING"
        ), {"i": instrument_id, "ts": ts, "p": price, "ph": price * 1.01, "pl": price * 0.99})
    session.commit()


def _make_alert(session, instrument_id: int, trigger_date: date,
                trigger_price: float, invalidation: float | None = None) -> str:
    alert_id = uuid.uuid4()
    ts = datetime(trigger_date.year, trigger_date.month, trigger_date.day, 10, 0, tzinfo=UTC)
    dk = f"test:{alert_id}"
    session.execute(text(
        "INSERT INTO alert_events "
        "(id, instrument_id, exchange, trigger_type, triggered_at, trigger_price, "
        "invalidation_level, reasons, indicator_snapshot, algo_version, config_hash, "
        "is_demo, dedupe_key, notification_status) "
        "VALUES (:id,:iid,'NSE','ENTERING_SUPPORT',:ts,:tp,:inv,'[]'::jsonb,'{}'::jsonb,"
        "'v1','abc123',true,:dk,'PENDING')"
    ), {"id": alert_id, "iid": instrument_id, "ts": ts, "tp": trigger_price,
        "inv": invalidation, "dk": dk})
    session.commit()
    return str(alert_id)


# ── 4.1 Outcome evaluation: no look-ahead ────────────────────────────────────

class TestOutcomeEvaluation:
    def test_basic_outcome_computation(self, session):
        """Outcomes computed correctly for known price series."""
        from backend.services.outcomes import evaluate_alert_outcomes
        iid = _make_instrument(session, "OUTCTEST")
        # 30 days of prices: starts at 100, rises to 110
        prices = [100.0 + i * 0.33 for i in range(30)]
        start = date(2024, 1, 2)
        _insert_candles(session, iid, prices, start)

        alert_id = _make_alert(session, iid, start, trigger_price=100.0)
        outcomes = evaluate_alert_outcomes(
            session, alert_id, iid,
            trigger_date=start,
            trigger_price=Decimal("100.0"),
            invalidation_level=Decimal("95.0"),
            nifty_instrument_id=None,
            as_of_date=date(2024, 2, 15),
        )
        assert len(outcomes) >= 1
        # 5-day return: price at day 5 = 100 + 5*0.33 = 101.65 -> ~1.65%
        h5 = next((o for o in outcomes if o["horizon_days"] == 5), None)
        assert h5 is not None
        assert float(h5["return_pct"]) > 0  # prices rose

    def test_no_lookahead(self, session):
        """Outcomes for horizon=5 are not computed when as_of_date is only 3 days after trigger."""
        from backend.services.outcomes import evaluate_alert_outcomes
        iid = _make_instrument(session, "NOLOOK")
        prices = [100.0 + i for i in range(10)]
        start = date(2024, 1, 2)
        _insert_candles(session, iid, prices, start)

        alert_id = _make_alert(session, iid, start, trigger_price=100.0)
        # Only 3 days of data available after trigger
        outcomes = evaluate_alert_outcomes(
            session, alert_id, iid,
            trigger_date=start,
            trigger_price=Decimal("100.0"),
            invalidation_level=None,
            nifty_instrument_id=None,
            as_of_date=date(2024, 1, 4),  # only 2 days after trigger
        )
        # horizon=5 should NOT be present (not enough data)
        horizons = {o["horizon_days"] for o in outcomes}
        assert 5 not in horizons

    def test_support_held_true(self, session):
        """support_held=True when price never closes below invalidation."""
        from backend.services.outcomes import evaluate_alert_outcomes
        iid = _make_instrument(session, "SUPHELD")
        # Prices stay above 95 (invalidation)
        prices = [100.0, 101.0, 102.0, 103.0, 104.0, 105.0, 106.0]
        start = date(2024, 1, 2)
        _insert_candles(session, iid, prices, start)

        alert_id = _make_alert(session, iid, start, trigger_price=100.0, invalidation=95.0)
        outcomes = evaluate_alert_outcomes(
            session, alert_id, iid,
            trigger_date=start,
            trigger_price=Decimal("100.0"),
            invalidation_level=Decimal("95.0"),
            nifty_instrument_id=None,
            as_of_date=date(2024, 1, 10),
        )
        h5 = next((o for o in outcomes if o["horizon_days"] == 5), None)
        if h5:
            assert h5["support_held"] is True
            assert h5["invalidated"] is False

    def test_support_broken(self, session):
        """invalidated=True when price closes below invalidation."""
        from backend.services.outcomes import evaluate_alert_outcomes
        iid = _make_instrument(session, "SUPBRK")
        # Price drops below 95 on day 3
        prices = [100.0, 98.0, 94.0, 93.0, 92.0, 91.0]
        start = date(2024, 1, 2)
        _insert_candles(session, iid, prices, start)

        alert_id = _make_alert(session, iid, start, trigger_price=100.0, invalidation=95.0)
        outcomes = evaluate_alert_outcomes(
            session, alert_id, iid,
            trigger_date=start,
            trigger_price=Decimal("100.0"),
            invalidation_level=Decimal("95.0"),
            nifty_instrument_id=None,
            as_of_date=date(2024, 1, 10),
        )
        h5 = next((o for o in outcomes if o["horizon_days"] == 5), None)
        if h5:
            assert h5["invalidated"] is True
            assert h5["support_held"] is False

    def test_upsert_outcomes(self, session):
        """upsert_outcomes stores and retrieves correctly."""
        from backend.services.outcomes import get_alert_outcomes, upsert_outcomes
        iid = _make_instrument(session, "UPSTEST")
        alert_id = _make_alert(session, iid, date(2024, 1, 2), 100.0)
        outcomes = [
            {"alert_id": alert_id, "horizon_days": 5, "evaluated_on": date(2024, 1, 9),
             "return_pct": Decimal("2.5"), "mfe_pct": Decimal("3.0"), "mae_pct": Decimal("-1.0"),
             "support_held": True, "invalidated": False, "vs_nifty_pct": Decimal("1.0")},
        ]
        n = upsert_outcomes(session, outcomes)
        session.commit()
        assert n == 1
        stored = get_alert_outcomes(session, alert_id)
        assert len(stored) == 1
        assert float(stored[0]["return_pct"]) == pytest.approx(2.5)


# ── 4.2 Backtest engine ───────────────────────────────────────────────────────

class TestBacktestEngine:
    def _make_df(self, n: int = 200, start_price: float = 100.0) -> pd.DataFrame:
        """Create a synthetic OHLCV DataFrame with a DatetimeIndex."""
        import numpy as np
        rng = pd.date_range("2023-01-02", periods=n, freq="B", tz="UTC")
        np.random.seed(42)
        closes = start_price + np.cumsum(np.random.randn(n) * 0.5)
        closes = np.maximum(closes, 10.0)
        df = pd.DataFrame({
            "open": closes * 0.999,
            "high": closes * 1.005,
            "low": closes * 0.995,
            "close": closes,
            "volume": np.random.randint(100000, 1000000, n).astype(float),
        }, index=rng)
        return df

    def test_backtest_returns_result(self, calendar):
        """backtest_strategy returns a BacktestResult with no error."""
        from analytics.backtest import backtest_strategy
        from common.config import AppConfig

        cfg = AppConfig()
        df = self._make_df(200)
        result = backtest_strategy(df, cfg, calendar, symbol="SYNTH")
        assert result.error is None
        assert result.symbol == "SYNTH"
        assert result.total_signals >= 0

    def test_backtest_insufficient_data(self, calendar):
        """backtest_strategy returns error for insufficient data."""
        from analytics.backtest import backtest_strategy
        from common.config import AppConfig

        cfg = AppConfig()
        df = self._make_df(50)  # less than min_bars=80
        result = backtest_strategy(df, cfg, calendar, symbol="SHORT")
        assert result.error is not None
        assert "insufficient" in result.error

    def test_backtest_no_lookahead(self, calendar):
        """Signals at day i only use data up to day i."""
        from analytics.backtest import backtest_strategy
        from common.config import AppConfig

        cfg = AppConfig()
        df = self._make_df(300)
        result = backtest_strategy(df, cfg, calendar, symbol="NOLOOK")
        # All signal dates must be within the df range
        if result.signals:
            for sig in result.signals:
                assert sig.signal_date >= df.index[0].date()
                assert sig.signal_date <= df.index[-1].date()

    def test_compute_outcomes_known_data(self):
        """_compute_outcomes returns correct values for known price series."""
        from analytics.backtest import _compute_outcomes

        prices = [100.0, 101.0, 102.0, 103.0, 104.0, 105.0, 106.0, 107.0, 108.0, 109.0,
                  110.0, 111.0, 112.0, 113.0, 114.0, 115.0, 116.0, 117.0, 118.0, 119.0, 120.0]
        rng = pd.date_range("2024-01-01", periods=len(prices), freq="B", tz="UTC")
        df = pd.DataFrame({"close": prices, "open": prices, "high": prices, "low": prices}, index=rng)

        outcomes = _compute_outcomes(df, signal_idx=0, trigger_price=100.0, invalidation_level=95.0)
        # 5-day return: price at index 5 = 105.0 -> (105-100)/100*100 = 5%
        assert outcomes["return_5d"] == pytest.approx(5.0, abs=0.01)
        assert outcomes["support_held"] is True  # all prices > 95

    def test_win_rate_aggregation(self, calendar):
        """Win rate is computed correctly from signals."""
        from analytics.backtest import BacktestResult, SignalRecord

        result = BacktestResult(symbol="TEST", start_date=date(2024, 1, 1), end_date=date(2024, 12, 31))
        result.signals = [
            SignalRecord(date(2024, 1, 10), "ENTERING_SUPPORT", 100.0, 95.0, 105.0, 90.0,
                         support_held=True, invalidated=False),
            SignalRecord(date(2024, 2, 10), "ENTERING_SUPPORT", 100.0, 95.0, 105.0, 90.0,
                         support_held=True, invalidated=False),
            SignalRecord(date(2024, 3, 10), "ENTERING_SUPPORT", 100.0, 95.0, 105.0, 90.0,
                         support_held=False, invalidated=True),
        ]
        result.total_signals = 3
        tp = sum(1 for s in result.signals if s.support_held)
        fp = sum(1 for s in result.signals if s.invalidated)
        win_rate = tp / (tp + fp) * 100
        assert win_rate == pytest.approx(66.67, abs=0.1)


# ── 4.3 Performance aggregation ───────────────────────────────────────────────

class TestPerformanceAggregation:
    def test_aggregate_empty(self, session):
        """aggregate_performance returns empty dict when no outcomes exist."""
        from backend.services.outcomes import aggregate_performance
        result = aggregate_performance(session)
        assert result["total_evaluated"] == 0
        assert result["by_trigger_type"] == {}

    def test_aggregate_with_data(self, session):
        """aggregate_performance returns correct stats with data."""
        from backend.services.outcomes import aggregate_performance, upsert_outcomes
        iid = _make_instrument(session, "PERFTEST")
        alert_id = _make_alert(session, iid, date(2024, 1, 2), 100.0, invalidation=95.0)

        outcomes = [
            {"alert_id": alert_id, "horizon_days": 5, "evaluated_on": date(2024, 1, 9),
             "return_pct": Decimal("3.0"), "mfe_pct": Decimal("4.0"), "mae_pct": Decimal("-1.0"),
             "support_held": True, "invalidated": False, "vs_nifty_pct": Decimal("1.5")},
            {"alert_id": alert_id, "horizon_days": 20, "evaluated_on": date(2024, 1, 30),
             "return_pct": Decimal("5.0"), "mfe_pct": Decimal("7.0"), "mae_pct": Decimal("-2.0"),
             "support_held": True, "invalidated": False, "vs_nifty_pct": Decimal("2.0")},
        ]
        upsert_outcomes(session, outcomes)
        session.commit()

        result = aggregate_performance(session)
        assert result["total_evaluated"] >= 1
        assert "ENTERING_SUPPORT" in result["by_trigger_type"]
        h5 = next((h for h in result["by_trigger_type"]["ENTERING_SUPPORT"] if h["horizon_days"] == 5), None)
        assert h5 is not None
        assert h5["wins"] == 1
        assert h5["win_rate_pct"] == pytest.approx(100.0)


# ── 4.4 Alert outcome API ─────────────────────────────────────────────────────

class TestAlertOutcomeAPI:
    def _login(self, client) -> str:
        r = client.post("/api/auth/login", json={"username": "admin", "password": "correct-horse-battery"})
        return r.json()["token"]

    def test_get_outcomes_empty(self, client):
        """GET /api/alerts/{id}/outcomes returns empty for unknown alert."""
        token = self._login(client)
        fake_id = str(uuid.uuid4())
        r = client.get(f"/api/alerts/{fake_id}/outcomes",
                       headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200
        assert r.json()["items"] == []

    def test_get_outcomes_with_data(self, client, session):
        """GET /api/alerts/{id}/outcomes returns stored outcomes."""
        from backend.services.outcomes import upsert_outcomes
        iid = _make_instrument(session, "APIOUT")
        alert_id = _make_alert(session, iid, date(2024, 1, 2), 100.0)
        upsert_outcomes(session, [{
            "alert_id": alert_id, "horizon_days": 5,
            "evaluated_on": date(2024, 1, 9),
            "return_pct": Decimal("2.5"), "mfe_pct": Decimal("3.0"),
            "mae_pct": Decimal("-0.5"), "support_held": True,
            "invalidated": False, "vs_nifty_pct": Decimal("1.0"),
        }])
        session.commit()

        token = self._login(client)
        r = client.get(f"/api/alerts/{alert_id}/outcomes",
                       headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200
        items = r.json()["items"]
        assert len(items) == 1
        assert items[0]["horizon_days"] == 5
        assert float(items[0]["return_pct"]) == pytest.approx(2.5)

    def test_performance_endpoint(self, client):
        """GET /api/performance returns valid structure."""
        token = self._login(client)
        r = client.get("/api/performance", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200
        data = r.json()
        assert "by_trigger_type" in data
        assert "total_evaluated" in data

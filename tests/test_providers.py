from datetime import date

import httpx
import pytest

from providers.base import ProviderAuthError, ProviderError, RateLimiter, backoff_delay
from providers.kite import KiteProvider


class FakeClock:
    def __init__(self):
        self.t = 0.0
        self.slept = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


def test_rate_limiter_spaces_requests():
    c = FakeClock()
    rl = RateLimiter(2.0, clock=c.now, sleep=c.sleep)  # 2/s, burst 2
    for _ in range(6):
        rl.acquire()
    assert c.t == pytest.approx(2.0, abs=0.01)  # 2 immediate + 4 more at 0.5 s


def test_backoff_exponential_and_capped():
    assert backoff_delay(0, jitter=False) == 1.0
    assert backoff_delay(3, jitter=False) == 8.0
    assert backoff_delay(20, cap=60, jitter=False) == 60.0


def _kite(handler, audit=None, retries=3):
    c = FakeClock()
    p = KiteProvider("key", "secrettoken", rate_per_second=1000, max_retries=retries, audit=audit,
                     transport=httpx.MockTransport(handler), sleep=c.sleep)
    p._tokens[("NSE", "TCS")] = "123"
    return p, c


CANDLES = {"status": "success", "data": {"candles": [
    ["2026-11-20T00:00:00+0530", 100, 105, 99, 104, 12345],
    ["2026-11-23T00:00:00+0530", 104, 106, 103, 105, 22345]]}}


def test_kite_parses_candles_and_checksum_stable():
    p, _ = _kite(lambda r: httpx.Response(200, json=CANDLES))
    a = p.fetch_candles("NSE", "TCS", "1d", date(2026, 11, 1), date(2026, 11, 24))
    b = p.fetch_candles("NSE", "TCS", "1d", date(2026, 11, 1), date(2026, 11, 24))
    assert len(a.candles) == 2 and a.candles[0].close == 104 and a.checksum == b.checksum


def test_kite_retries_5xx_then_succeeds_and_audits():
    calls, audit = [], []

    def h(req):
        calls.append(1)
        return httpx.Response(503) if len(calls) < 3 else httpx.Response(200, json=CANDLES)

    p, c = _kite(h, audit=audit.append)
    r = p.fetch_candles("NSE", "TCS", "1d", date(2026, 11, 1), date(2026, 11, 24))
    assert len(r.candles) == 2 and len(calls) == 3
    assert len(c.slept) == 2  # backed off twice
    assert [a["ok"] for a in audit] == [False, False, True]


def test_kite_auth_error_not_retried_and_token_not_logged():
    calls, audit = [], []

    def h(req):
        calls.append(1)
        return httpx.Response(403, json={"message": "bad token"})

    p, _ = _kite(h, audit=audit.append)
    with pytest.raises(ProviderAuthError) as ei:
        p.fetch_candles("NSE", "TCS", "1d", date(2026, 11, 1), date(2026, 11, 24))
    assert len(calls) == 1 and ei.value.retryable is False
    assert "secrettoken" not in str(ei.value) and "secrettoken" not in str(audit)


def test_kite_gives_up_after_max_retries():
    p, c = _kite(lambda r: httpx.Response(500), retries=2)
    with pytest.raises(ProviderError):
        p.fetch_candles("NSE", "TCS", "1d", date(2026, 11, 1), date(2026, 11, 24))
    assert len(c.slept) == 2


def test_kite_network_timeout_is_retryable():
    def h(req):
        raise httpx.ConnectTimeout("t")

    p, c = _kite(h, retries=1)
    with pytest.raises(ProviderError) as ei:
        p.fetch_candles("NSE", "TCS", "1d", date(2026, 11, 1), date(2026, 11, 24))
    assert ei.value.retryable and len(c.slept) == 1


@pytest.mark.live
def test_live_kite_smoke():
    import os
    if os.environ.get("SIP_ALLOW_LIVE_TESTS") != "1":
        pytest.skip("live tests disabled (set SIP_ALLOW_LIVE_TESTS=1 and real credentials)")

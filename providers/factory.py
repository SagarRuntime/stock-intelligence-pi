from __future__ import annotations

from datetime import date

from common.config import Settings
from common.market_calendar import MarketCalendar
from providers.base import AuditHook, MarketDataProvider


def build_provider(settings: Settings, calendar: MarketCalendar, today: date, audit: AuditHook | None = None) -> MarketDataProvider:
    """Missing/invalid credentials already downgraded ``settings.provider`` to 'demo' (see Settings)."""
    kw = {"rate_per_second": settings.provider_requests_per_second, "timeout": settings.provider_timeout_seconds,
          "max_retries": settings.provider_max_retries, "audit": audit}
    if settings.provider == "kite":
        from providers.kite import KiteProvider

        return KiteProvider(settings.kite_api_key.get_secret_value(), settings.kite_access_token.get_secret_value(), **kw)
    if settings.provider == "csv_eod":
        from providers.csv_eod import CsvEodProvider

        assert settings.csv_eod_dir is not None
        return CsvEodProvider(settings.csv_eod_dir)
    from providers.demo import DemoProvider

    return DemoProvider(calendar, calendar.last_completed_session())

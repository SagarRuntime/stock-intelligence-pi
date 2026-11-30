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
    if settings.provider == "upstox":
        from providers.upstox import UpstoxProvider

        return UpstoxProvider(
            settings.upstox_api_key.get_secret_value(),
            settings.upstox_access_token.get_secret_value(),
            **kw,
        )
    if settings.provider == "angel_one":
        from providers.angel_one import AngelOneProvider

        return AngelOneProvider(
            settings.angel_api_key.get_secret_value(),
            settings.angel_client_id,
            settings.angel_password.get_secret_value(),
            settings.angel_totp_secret.get_secret_value(),
            **kw,
        )
    if settings.provider == "nse_bhavcopy":
        from providers.nse_bhavcopy import NseBhavCopyProvider

        return NseBhavCopyProvider(
            cache_dir=settings.data_root / "cache" / "bhavcopy",
        )
    from providers.demo import DemoProvider

    return DemoProvider(calendar, calendar.last_completed_session())

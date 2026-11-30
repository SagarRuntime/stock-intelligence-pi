from __future__ import annotations

import logging
from datetime import date

from common.config import Settings
from common.market_calendar import MarketCalendar
from providers.base import AuditHook, MarketDataProvider

log = logging.getLogger("sip.factory")


def build_provider(
    settings: Settings,
    calendar: MarketCalendar,
    today: date,
    audit: AuditHook | None = None,
) -> MarketDataProvider:
    """Build the best available provider based on settings.

    When ``use_multi_source`` is True (default) ALL available providers are
    assembled into a MultiSourceProvider that tries them in priority order:
      1. angel_one   (if credentials set)
      2. upstox      (if credentials set)
      3. nse_official (always, free)
      4. bse_official (always, free)
      5. nse_bhavcopy (legacy, always, free)
      6. yfinance    (if installed and enabled)
      7. demo        (last resort / explicit demo mode)

    When ``use_multi_source`` is False the original single-provider logic is
    preserved for backward compatibility.
    """
    kw = {
        "rate_per_second": settings.provider_requests_per_second,
        "timeout": settings.provider_timeout_seconds,
        "max_retries": settings.provider_max_retries,
        "audit": audit,
    }

    # ------------------------------------------------------------------ explicit demo
    if settings.provider == "demo":
        from providers.demo import DemoProvider
        return DemoProvider(calendar, calendar.last_completed_session())

    # ------------------------------------------------------------------ single-provider legacy mode
    if not settings.use_multi_source:
        return _build_single(settings, calendar, kw)

    # ------------------------------------------------------------------ multi-source mode
    providers: list[MarketDataProvider] = []

    # 1. Angel One (highest quality intraday + EOD)
    if settings.provider == "angel_one" and settings.angel_api_key.get_secret_value():
        try:
            from providers.angel_one import AngelOneProvider
            providers.append(AngelOneProvider(
                settings.angel_api_key.get_secret_value(),
                settings.angel_client_id,
                settings.angel_password.get_secret_value(),
                settings.angel_totp_secret.get_secret_value(),
                **kw,
            ))
            log.info("factory: added angel_one provider")
        except Exception as exc:
            log.warning("factory: angel_one unavailable: %s", exc)

    # 2. Upstox
    if settings.provider == "upstox" and settings.upstox_access_token.get_secret_value():
        try:
            from providers.upstox import UpstoxProvider
            providers.append(UpstoxProvider(
                settings.upstox_api_key.get_secret_value(),
                settings.upstox_access_token.get_secret_value(),
                **kw,
            ))
            log.info("factory: added upstox provider")
        except Exception as exc:
            log.warning("factory: upstox unavailable: %s", exc)

    # 3. NSE Official (bhavcopy + delivery + index constituents + corporate actions)
    if settings.nse_official_enabled:
        try:
            from providers.nse_official import NseOfficialProvider
            providers.append(NseOfficialProvider(
                cache_dir=settings.data_root / "cache" / "nse_official",
                audit=audit,
            ))
            log.info("factory: added nse_official provider")
        except Exception as exc:
            log.warning("factory: nse_official unavailable: %s", exc)

    # 4. BSE Official (bhavcopy + corporate actions)
    if settings.bse_official_enabled:
        try:
            from providers.bse_official import BseOfficialProvider
            providers.append(BseOfficialProvider(
                cache_dir=settings.data_root / "cache" / "bse_official",
                audit=audit,
            ))
            log.info("factory: added bse_official provider")
        except Exception as exc:
            log.warning("factory: bse_official unavailable: %s", exc)

    # 5. NSE Bhavcopy (legacy, always available)
    try:
        from providers.nse_bhavcopy import NseBhavCopyProvider
        providers.append(NseBhavCopyProvider(
            cache_dir=settings.data_root / "cache" / "bhavcopy",
        ))
        log.info("factory: added nse_bhavcopy provider")
    except Exception as exc:
        log.warning("factory: nse_bhavcopy unavailable: %s", exc)

    # 6. yfinance (optional fallback)
    if settings.yfinance_enabled:
        try:
            import yfinance  # noqa: F401

            from providers.yfinance_provider import YFinanceProvider
            providers.append(YFinanceProvider())
            log.info("factory: added yfinance provider")
        except ImportError:
            log.debug("factory: yfinance not installed, skipping")
        except Exception as exc:
            log.warning("factory: yfinance unavailable: %s", exc)

    # ------------------------------------------------------------------ fallback to demo
    if not providers:
        log.warning("factory: no real providers available, falling back to demo")
        from providers.demo import DemoProvider
        return DemoProvider(calendar, calendar.last_completed_session())

    if len(providers) == 1:
        log.info("factory: single provider mode: %s", providers[0].name)
        return providers[0]

    from providers.aggregator import MultiSourceProvider
    log.info("factory: multi-source mode with %d providers", len(providers))
    return MultiSourceProvider(providers, calendar, today)


def _build_single(settings: Settings, calendar: MarketCalendar, kw: dict) -> MarketDataProvider:
    """Original single-provider logic (use_multi_source=False)."""
    if settings.provider == "kite":
        from providers.kite import KiteProvider
        return KiteProvider(
            settings.kite_api_key.get_secret_value(),
            settings.kite_access_token.get_secret_value(),
            **kw,
        )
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

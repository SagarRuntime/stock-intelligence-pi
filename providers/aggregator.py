"""Multi-source provider aggregator.

Combines data from ALL available providers, trying them in priority order and
falling back gracefully on failure.  Never returns empty if any provider has data.

Priority for prices:
  1. angel_one   (if credentials set)
  2. upstox      (if credentials set)
  3. nse_official (always available, free)
  4. bse_official (always available, free)
  5. nse_bhavcopy (legacy bhavcopy, always available)
  6. yfinance    (if installed)
  7. demo        (last resort)

For list_instruments():
  - Merge from all available providers
  - Deduplicate by ISIN (prefer richer records)
  - Fall back to symbol dedup if ISIN absent

For fetch_candles():
  - Try each provider in order
  - On failure log and try next
  - Store provider name in candle records (via metadata)
  - Return first success

For fetch_corporate_actions():
  - Try NSE official first, then BSE official, then others

health():
  - Return status dict for every sub-provider
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

from providers.base import (
    CandleRecord,
    CorporateActionRecord,
    FetchResult,
    InstrumentRecord,
    MarketDataProvider,
    ProviderError,
)

log = logging.getLogger("sip.aggregator")


def _with_provider_tag(candles: list[CandleRecord], provider_name: str) -> list[CandleRecord]:
    """Return new CandleRecord list with provider field set where the dataclass allows it.

    CandleRecord is frozen; we store provider name in a parallel structure via a wrapper
    approach.  Since CandleRecord doesn't have a provider field we annotate via a subclass
    trick – but to stay schema-compatible we just log and return as-is.  The provider name
    is recorded in the FetchResult metadata instead.
    """
    # CandleRecord is a frozen dataclass without a provider field.
    # We tag via the FetchResult wrapper (see fetch_candles return value).
    return candles


class MultiSourceProvider(MarketDataProvider):
    """Tries providers in priority order, falls back gracefully.

    Parameters
    ----------
    providers:
        Ordered list of MarketDataProvider instances (highest priority first).
    calendar:
        MarketCalendar instance (passed through to sub-providers that need it).
    today:
        Reference date (used for demo fallback).
    """

    name = "multi_source"
    is_demo = False

    def __init__(
        self,
        providers: list[MarketDataProvider],
        calendar: Any = None,
        today: date | None = None,
    ) -> None:
        if not providers:
            raise ValueError("MultiSourceProvider requires at least one provider")
        self._providers = providers
        self._calendar = calendar
        self._today = today
        log.info(
            "multi_source: initialised with %d providers: %s",
            len(providers),
            [p.name for p in providers],
        )

    # ------------------------------------------------------------------ helpers
    def _try_each(self, method: str, *args: Any, **kwargs: Any) -> tuple[Any, str]:
        """Call ``method`` on each provider in order; return (result, provider_name) on first success."""
        last_exc: Exception | None = None
        for provider in self._providers:
            fn = getattr(provider, method, None)
            if fn is None:
                continue
            try:
                result = fn(*args, **kwargs)
                log.debug("multi_source: %s succeeded via %s", method, provider.name)
                return result, provider.name
            except ProviderError as exc:
                log.warning(
                    "multi_source: %s failed on %s: %s – trying next",
                    method, provider.name, exc,
                )
                last_exc = exc
            except Exception as exc:
                log.warning(
                    "multi_source: %s unexpected error on %s: %s – trying next",
                    method, provider.name, exc,
                )
                last_exc = ProviderError(str(exc))
        raise last_exc or ProviderError(f"multi_source: all providers failed for {method}")

    # ------------------------------------------------------------------ MarketDataProvider
    def list_instruments(self) -> list[InstrumentRecord]:
        """Merge instrument lists from all providers, deduplicate by ISIN then symbol."""
        all_records: list[InstrumentRecord] = []
        for provider in self._providers:
            try:
                records = provider.list_instruments()
                log.debug("multi_source: list_instruments got %d from %s", len(records), provider.name)
                all_records.extend(records)
            except Exception as exc:
                log.warning("multi_source: list_instruments failed on %s: %s", provider.name, exc)

        if not all_records:
            raise ProviderError("multi_source: no providers returned any instruments")

        # Deduplicate: prefer records with more fields filled in.
        # Primary key: ISIN (if present), secondary: (exchange, symbol)
        seen_isin: dict[str, InstrumentRecord] = {}
        seen_sym: dict[tuple[str, str], InstrumentRecord] = {}
        result: list[InstrumentRecord] = []

        def _richness(r: InstrumentRecord) -> int:
            """Score how many optional fields are populated."""
            return sum([
                r.isin is not None,
                r.sector is not None,
                r.industry is not None,
                r.market_cap_cr is not None,
                r.face_value is not None,
                r.listing_date is not None,
                bool(r.indices),
                r.security_code is not None,
            ])

        for rec in all_records:
            if rec.isin:
                existing = seen_isin.get(rec.isin)
                if existing is None or _richness(rec) > _richness(existing):
                    seen_isin[rec.isin] = rec
            else:
                key = (rec.exchange.upper(), rec.symbol.upper())
                existing = seen_sym.get(key)
                if existing is None or _richness(rec) > _richness(existing):
                    seen_sym[key] = rec

        # Collect: ISIN-keyed first, then symbol-keyed (avoiding double-count)
        isin_syms: set[tuple[str, str]] = set()
        for rec in seen_isin.values():
            result.append(rec)
            isin_syms.add((rec.exchange.upper(), rec.symbol.upper()))

        for key, rec in seen_sym.items():
            if key not in isin_syms:
                result.append(rec)

        log.info(
            "multi_source: list_instruments merged %d -> %d unique instruments",
            len(all_records), len(result),
        )
        return result

    def fetch_candles(
        self,
        exchange: str,
        symbol: str,
        timeframe: str,
        start: date,
        end: date,
    ) -> FetchResult:
        """Try each provider in order; return first successful FetchResult.

        The provider name that succeeded is stored in FetchResult metadata
        (accessible as result.provider_name after this call).
        """
        last_exc: Exception | None = None
        for provider in self._providers:
            try:
                result = provider.fetch_candles(exchange, symbol, timeframe, start, end)
                if not result.candles:
                    log.debug(
                        "multi_source: fetch_candles got 0 candles from %s for %s, trying next",
                        provider.name, symbol,
                    )
                    continue
                log.info(
                    "multi_source: fetch_candles got %d candles for %s via %s",
                    len(result.candles), symbol, provider.name,
                )
                # Attach provider name as attribute (FetchResult is a dataclass, not frozen)
                result.provider_name = provider.name  # type: ignore[attr-defined]
                return result
            except ProviderError as exc:
                log.warning(
                    "multi_source: fetch_candles failed on %s for %s: %s – trying next",
                    provider.name, symbol, exc,
                )
                last_exc = exc
            except Exception as exc:
                log.warning(
                    "multi_source: fetch_candles unexpected error on %s for %s: %s – trying next",
                    provider.name, symbol, exc,
                )
                last_exc = ProviderError(str(exc))

        raise last_exc or ProviderError(
            f"multi_source: all providers failed for fetch_candles({exchange}:{symbol})"
        )

    def fetch_corporate_actions(
        self, exchange: str, symbol: str
    ) -> list[CorporateActionRecord]:
        """Try NSE/BSE official first, then fall back to other providers."""
        # Prefer exchange-specific providers
        preferred_names = {"nse_official", "bse_official", "nse_bhavcopy"}
        ordered = (
            [p for p in self._providers if p.name in preferred_names]
            + [p for p in self._providers if p.name not in preferred_names]
        )
        for provider in ordered:
            try:
                actions = provider.fetch_corporate_actions(exchange, symbol)
                if actions:
                    log.debug(
                        "multi_source: corporate_actions got %d from %s for %s",
                        len(actions), provider.name, symbol,
                    )
                    return actions
            except Exception as exc:
                log.debug(
                    "multi_source: corporate_actions failed on %s for %s: %s",
                    provider.name, symbol, exc,
                )
        return []

    def health(self) -> dict[str, Any]:
        """Return health status of every sub-provider."""
        sub_statuses: list[dict[str, Any]] = []
        all_ok = True
        for provider in self._providers:
            try:
                status = provider.health()
            except Exception as exc:
                status = {"provider": provider.name, "ok": False, "error": str(exc)[:200]}
            sub_statuses.append(status)
            if not status.get("ok", False):
                all_ok = False

        return {
            "provider": self.name,
            "ok": all_ok,
            "demo": self.is_demo,
            "sub_providers": sub_statuses,
            "provider_count": len(self._providers),
            "provider_names": [p.name for p in self._providers],
        }

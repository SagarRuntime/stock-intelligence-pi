"""News, RSS feeds, and corporate announcements aggregator.

Sources:
  a) NSE corporate announcements API
  b) BSE corporate announcements API
  c) RSS feeds: Economic Times, Moneycontrol, Business Standard, LiveMint, NSE Circulars
  d) Company-specific news filtering
  e) Order win / expansion keyword detection

Sentiment: keyword-based only (NOT LLM). Clearly labelled as "keyword-based".
Deduplication: by URL hash.
All timestamps stored as UTC.
feedparser is optional; falls back to xml.etree.ElementTree.
NSE/BSE official data is explicitly permitted for download.
RSS feeds are public and intended for consumption.
"""

from __future__ import annotations

import hashlib
import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any
from xml.etree import ElementTree as ET

import httpx

from providers.base import (
    AnnouncementRecord,
    CorporateEventProvider,
    NewsItem,
    NewsProvider,
    ProviderError,
    RateLimiter,
)

log = logging.getLogger("sip.news_feeds")

# ---------------------------------------------------------------------------- keyword sets
_POSITIVE_KEYWORDS = frozenset([
    "order", "contract", "wins", "awarded", "win", "bagged", "secures",
    "expansion", "capacity", "plant", "acquisition", "merger", "jv",
    "joint venture", "capex", "investment", "growth", "profit", "record",
    "dividend", "buyback", "upgrade", "outperform", "buy", "strong",
    "beat", "exceed", "launch", "new product", "partnership",
])
_NEGATIVE_KEYWORDS = frozenset([
    "loss", "decline", "fall", "drop", "miss", "below", "weak", "sell",
    "downgrade", "underperform", "penalty", "fine", "fraud", "scam",
    "default", "debt", "bankruptcy", "insolvency", "probe", "investigation",
    "recall", "shutdown", "layoff", "restructure", "write-off", "impairment",
])
_ORDER_WIN_KEYWORDS = frozenset([
    "order", "contract", "wins", "awarded", "win", "bagged", "secures",
    "supply", "tender", "bid", "l1",
])
_EXPANSION_KEYWORDS = frozenset([
    "expansion", "capacity", "plant", "capex", "greenfield", "brownfield",
    "new facility", "new plant", "investment", "joint venture", "jv",
    "acquisition", "merger", "takeover",
])

_RESULTS_KEYWORDS = frozenset([
    "results", "quarterly", "q1", "q2", "q3", "q4", "annual", "earnings",
    "revenue", "profit", "loss", "ebitda", "pat",
])
_MANAGEMENT_KEYWORDS = frozenset([
    "ceo", "cfo", "md", "director", "board", "appoint", "resign",
    "management", "leadership",
])
_REGULATORY_KEYWORDS = frozenset([
    "sebi", "rbi", "nse", "bse", "regulatory", "compliance", "penalty",
    "fine", "notice", "order", "court", "tribunal",
])

# ---------------------------------------------------------------------------- RSS feed URLs
RSS_FEEDS: dict[str, str] = {
    "et_markets": "https://economictimes.indiatimes.com/markets/rss.cms",
    "moneycontrol": "https://www.moneycontrol.com/rss/results.xml",
    "business_standard": "https://www.business-standard.com/rss/markets-106.rss",
    "livemint": "https://www.livemint.com/rss/markets",
    "nse_circulars": "https://nsearchives.nseindia.com/web/sites/default/files/inline-files/NSE_Circulars.xml",
}

_NSE_ANNOUNCEMENTS_URL = (
    "https://www.nseindia.com/api/corporate-announcements?index=equities"
)
_BSE_ANNOUNCEMENTS_URL = (
    "https://api.bseindia.com/BseIndiaAPI/api/AnnSubCategoryGetData/w"
)

_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; StockIntelligencePi/1.0; "
        "+https://github.com/sip/stock-intelligence-pi)"
    ),
    "Accept": "application/json, text/html, application/xml, */*",
    "Accept-Language": "en-US,en;q=0.5",
}


# ---------------------------------------------------------------------------- helpers
def _news_id(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()[:16]


def _detect_sentiment(text: str) -> str:
    """Keyword-based sentiment detection (NOT LLM). Returns positive/negative/neutral."""
    lower = text.lower()
    pos = sum(1 for kw in _POSITIVE_KEYWORDS if kw in lower)
    neg = sum(1 for kw in _NEGATIVE_KEYWORDS if kw in lower)
    if pos > neg:
        return "positive"
    if neg > pos:
        return "negative"
    return "neutral"


def _detect_category(text: str) -> str:
    """Keyword-based category detection. Returns one of the standard categories."""
    lower = text.lower()
    if any(kw in lower for kw in _ORDER_WIN_KEYWORDS):
        return "order_win"
    if any(kw in lower for kw in _EXPANSION_KEYWORDS):
        return "expansion"
    if any(kw in lower for kw in _RESULTS_KEYWORDS):
        return "results"
    if any(kw in lower for kw in _MANAGEMENT_KEYWORDS):
        return "management"
    if any(kw in lower for kw in _REGULATORY_KEYWORDS):
        return "regulatory"
    return "other"


def _parse_rfc2822_date(date_str: str) -> datetime:
    """Parse RFC 2822 date (RSS pubDate) to UTC datetime."""
    try:
        dt = parsedate_to_datetime(date_str)
        return dt.astimezone(UTC)
    except Exception:
        return datetime.now(UTC)


def _parse_iso_date(date_str: str) -> datetime:
    """Parse ISO 8601 date string to UTC datetime."""
    try:
        dt = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)
    except Exception:
        return datetime.now(UTC)


# ---------------------------------------------------------------------------- RSS parsing
def _parse_rss_xml(xml_bytes: bytes, source: str, symbol: str | None = None) -> list[NewsItem]:
    """Parse RSS/Atom XML using xml.etree (feedparser fallback)."""
    items: list[NewsItem] = []
    now = datetime.now(UTC)

    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        log.warning("news_feeds: XML parse error for %s: %s", source, exc)
        return items

    # Handle both RSS 2.0 and Atom
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    # RSS 2.0
    for item in root.findall(".//item"):
        title_el = item.find("title")
        link_el = item.find("link")
        desc_el = item.find("description")
        pub_el = item.find("pubDate")

        title = (title_el.text or "").strip() if title_el is not None else ""
        link = (link_el.text or "").strip() if link_el is not None else ""
        desc = (desc_el.text or "").strip() if desc_el is not None else ""
        pub_str = (pub_el.text or "").strip() if pub_el is not None else ""

        if not link:
            continue
        if symbol and symbol.lower() not in (title + desc).lower():
            continue

        pub_dt = _parse_rfc2822_date(pub_str) if pub_str else now
        combined = f"{title} {desc}"
        items.append(NewsItem(
            id=_news_id(link),
            symbol=symbol or "",
            headline=title,
            summary=desc[:500],
            url=link,
            source=source,
            published_at=pub_dt,
            sentiment=_detect_sentiment(combined),
            category=_detect_category(combined),
            retrieved_at=now,
        ))

    # Atom feeds
    for entry in root.findall(".//atom:entry", ns):
        title_el = entry.find("atom:title", ns)
        link_el = entry.find("atom:link", ns)
        summary_el = entry.find("atom:summary", ns)
        updated_el = entry.find("atom:updated", ns)

        title = (title_el.text or "").strip() if title_el is not None else ""
        link = link_el.get("href", "") if link_el is not None else ""
        summary = (summary_el.text or "").strip() if summary_el is not None else ""
        updated_str = (updated_el.text or "").strip() if updated_el is not None else ""

        if not link:
            continue
        if symbol and symbol.lower() not in (title + summary).lower():
            continue

        pub_dt = _parse_iso_date(updated_str) if updated_str else now
        combined = f"{title} {summary}"
        items.append(NewsItem(
            id=_news_id(link),
            symbol=symbol or "",
            headline=title,
            summary=summary[:500],
            url=link,
            source=source,
            published_at=pub_dt,
            sentiment=_detect_sentiment(combined),
            category=_detect_category(combined),
            retrieved_at=now,
        ))

    return items


# ---------------------------------------------------------------------------- main provider
class NewsFeedsProvider(NewsProvider, CorporateEventProvider):
    """Aggregates news from RSS feeds and NSE/BSE corporate announcement APIs."""

    name = "news_feeds"

    def __init__(
        self,
        sources: list[str] | None = None,
        rate_per_second: float = 1.0,
        timeout: float = 15.0,
        sleep: Callable[[float], None] = time.sleep,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.sources = sources or list(RSS_FEEDS.keys()) + ["nse_announcements", "bse_announcements"]
        self.limiter = RateLimiter(rate_per_second, sleep=sleep)
        self._sleep = sleep
        self._client = httpx.Client(
            timeout=timeout,
            transport=transport,
            follow_redirects=True,
            headers=_DEFAULT_HEADERS,
        )

    def _get(self, url: str, params: dict[str, Any] | None = None) -> httpx.Response:
        self.limiter.acquire()
        try:
            resp = self._client.get(url, params=params)
            return resp
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise ProviderError(f"news_feeds: network error fetching {url}: {exc}") from exc

    # ------------------------------------------------------------------ RSS
    def _fetch_rss(self, source_key: str, symbol: str | None = None) -> list[NewsItem]:
        url = RSS_FEEDS.get(source_key)
        if not url:
            return []
        try:
            resp = self._get(url)
            if resp.status_code != 200:
                log.warning("news_feeds: RSS %s returned HTTP %s", source_key, resp.status_code)
                return []
            return _parse_rss_xml(resp.content, source_key, symbol)
        except ProviderError as exc:
            log.warning("news_feeds: RSS fetch failed for %s: %s", source_key, exc)
            return []

    # ------------------------------------------------------------------ NSE announcements
    def _fetch_nse_announcements(self, symbol: str | None = None) -> list[AnnouncementRecord]:
        try:
            resp = self._get(_NSE_ANNOUNCEMENTS_URL)
            if resp.status_code != 200:
                log.warning("news_feeds: NSE announcements HTTP %s", resp.status_code)
                return []
            data = resp.json()
            if not isinstance(data, list):
                data = data.get("data", []) if isinstance(data, dict) else []
        except (ProviderError, Exception) as exc:
            log.warning("news_feeds: NSE announcements failed: %s", exc)
            return []

        now = datetime.now(UTC)
        results: list[AnnouncementRecord] = []
        for item in data:
            sym = item.get("symbol", "")
            if symbol and sym.upper() != symbol.upper():
                continue
            subject = item.get("subject", item.get("desc", ""))
            date_str = item.get("date", item.get("bm_timestamp", ""))
            attach = item.get("attchmntFile", item.get("attachment", ""))
            pub_dt = _parse_iso_date(date_str) if date_str else now
            combined = f"{sym} {subject}"
            results.append(AnnouncementRecord(
                symbol=sym,
                exchange="NSE",
                subject=subject,
                attachment_url=attach or "",
                date=pub_dt,
                category=_detect_category(combined),
                retrieved_at=now,
            ))
        return results

    # ------------------------------------------------------------------ BSE announcements
    def _fetch_bse_announcements(self, symbol: str | None = None) -> list[AnnouncementRecord]:
        today = datetime.now(UTC).strftime("%Y%m%d")
        week_ago = (datetime.now(UTC) - timedelta(days=7)).strftime("%Y%m%d")
        params = {
            "strCat": "-1",
            "strPrevDate": week_ago,
            "strScrip": "",
            "strSearch": "P",
            "strToDate": today,
            "strType": "C",
            "subcategory": "-1",
        }
        try:
            resp = self._get(_BSE_ANNOUNCEMENTS_URL, params=params)
            if resp.status_code != 200:
                log.warning("news_feeds: BSE announcements HTTP %s", resp.status_code)
                return []
            data = resp.json()
            items = data.get("Table", data.get("data", []))
            if not isinstance(items, list):
                return []
        except (ProviderError, Exception) as exc:
            log.warning("news_feeds: BSE announcements failed: %s", exc)
            return []

        now = datetime.now(UTC)
        results: list[AnnouncementRecord] = []
        for item in items:
            sym = item.get("SCRIP_CD", item.get("scrip_cd", ""))
            scrip_code = str(sym)
            subject = item.get("HEADLINE", item.get("headline", item.get("SUBJECT", "")))
            date_str = item.get("NEWS_DT", item.get("news_dt", item.get("DT_TM", "")))
            attach = item.get("ATTACHMENTNAME", item.get("attachment", ""))
            if symbol and str(symbol).upper() not in (subject + scrip_code).upper():
                continue
            pub_dt = _parse_iso_date(date_str) if date_str else now
            combined = f"{scrip_code} {subject}"
            results.append(AnnouncementRecord(
                symbol=scrip_code,
                exchange="BSE",
                subject=subject,
                attachment_url=attach or "",
                date=pub_dt,
                category=_detect_category(combined),
                scrip_code=scrip_code,
                retrieved_at=now,
            ))
        return results

    # ------------------------------------------------------------------ public API
    def fetch_news(self, symbol: str, days: int = 7) -> list[NewsItem]:
        """Fetch news for symbol from all configured RSS sources."""
        cutoff = datetime.now(UTC) - timedelta(days=days)
        all_items: list[NewsItem] = []
        seen_urls: set[str] = set()

        rss_sources = [s for s in self.sources if s in RSS_FEEDS]
        for source_key in rss_sources:
            items = self._fetch_rss(source_key, symbol)
            for item in items:
                if item.url not in seen_urls and item.published_at >= cutoff:
                    seen_urls.add(item.url)
                    all_items.append(item)

        return sorted(all_items, key=lambda x: x.published_at, reverse=True)

    def fetch_announcements(self, symbol: str, days: int = 30) -> list[AnnouncementRecord]:
        """Fetch corporate announcements for symbol from NSE and BSE."""
        cutoff = datetime.now(UTC) - timedelta(days=days)
        results: list[AnnouncementRecord] = []

        if "nse_announcements" in self.sources:
            results.extend(self._fetch_nse_announcements(symbol))
        if "bse_announcements" in self.sources:
            results.extend(self._fetch_bse_announcements(symbol))

        filtered = [r for r in results if r.date >= cutoff]
        return sorted(filtered, key=lambda x: x.date, reverse=True)

    def fetch_all_announcements(self, days: int = 1) -> list[AnnouncementRecord]:
        """Fetch all recent announcements (no symbol filter) for worker ingestion."""
        results: list[AnnouncementRecord] = []
        if "nse_announcements" in self.sources:
            results.extend(self._fetch_nse_announcements(None))
        if "bse_announcements" in self.sources:
            results.extend(self._fetch_bse_announcements(None))
        cutoff = datetime.now(UTC) - timedelta(days=days)
        return [r for r in results if r.date >= cutoff]

    def fetch_all_news(self, days: int = 1) -> list[NewsItem]:
        """Fetch all recent news (no symbol filter) for worker ingestion."""
        cutoff = datetime.now(UTC) - timedelta(days=days)
        all_items: list[NewsItem] = []
        seen_urls: set[str] = set()
        rss_sources = [s for s in self.sources if s in RSS_FEEDS]
        for source_key in rss_sources:
            items = self._fetch_rss(source_key, None)
            for item in items:
                if item.url not in seen_urls and item.published_at >= cutoff:
                    seen_urls.add(item.url)
                    all_items.append(item)
        return sorted(all_items, key=lambda x: x.published_at, reverse=True)

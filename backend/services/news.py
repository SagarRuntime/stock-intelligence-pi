"""News and corporate announcement ingestion + query service."""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from providers.base import AnnouncementRecord, NewsItem

log = logging.getLogger("sip.news_service")

# Categories that represent order wins / expansions
_ORDER_EXPANSION_CATEGORIES = frozenset(["order_win", "expansion"])


# ---------------------------------------------------------------------------- helpers
def _resolve_instrument_id(session: Session, symbol: str) -> int | None:
    """Look up instrument_id by symbol (NSE preferred, then BSE)."""
    row = session.execute(
        text(
            "SELECT id FROM instruments WHERE symbol = :s "
            "ORDER BY CASE exchange WHEN 'NSE' THEN 0 ELSE 1 END LIMIT 1"
        ),
        {"s": symbol.upper()},
    ).one_or_none()
    return row[0] if row else None


# ---------------------------------------------------------------------------- ingestion
def ingest_news(
    session: Session,
    instrument_id: int | None,
    items: list[NewsItem],
    is_demo: bool = False,
) -> int:
    """Insert news items, skipping duplicates (idempotent by instrument_id+url).

    Returns count of newly inserted rows.
    """
    stored = 0
    for item in items:
        iid = instrument_id
        if iid is None and item.symbol:
            iid = _resolve_instrument_id(session, item.symbol)
        try:
            session.execute(
                text(
                    """
                    INSERT INTO news_items
                        (instrument_id, symbol, headline, summary, url, source,
                         published_at, sentiment, category, retrieved_at, is_demo)
                    VALUES
                        (:iid, :sym, :headline, :summary, :url, :source,
                         :pub, :sentiment, :category, :retrieved, :demo)
                    ON CONFLICT (instrument_id, url) DO NOTHING
                    """
                ),
                {
                    "iid": iid,
                    "sym": item.symbol or "",
                    "headline": item.headline[:1000],
                    "summary": (item.summary or "")[:2000],
                    "url": item.url,
                    "source": item.source[:80],
                    "pub": item.published_at,
                    "sentiment": item.sentiment,
                    "category": item.category,
                    "retrieved": item.retrieved_at,
                    "demo": is_demo,
                },
            )
            stored += 1
        except IntegrityError:
            session.rollback()
            log.debug("news: duplicate skipped url=%s", item.url[:80])
    return stored


def ingest_announcements(
    session: Session,
    items: list[AnnouncementRecord],
) -> int:
    """Insert corporate announcements. Returns count of newly inserted rows."""
    stored = 0
    for item in items:
        iid = _resolve_instrument_id(session, item.symbol) if item.symbol else None
        try:
            session.execute(
                text(
                    """
                    INSERT INTO corporate_announcements
                        (instrument_id, symbol, exchange, subject, attachment_url,
                         announced_at, category, scrip_code, retrieved_at)
                    VALUES
                        (:iid, :sym, :exch, :subject, :attach,
                         :announced, :category, :scrip, :retrieved)
                    ON CONFLICT DO NOTHING
                    """
                ),
                {
                    "iid": iid,
                    "sym": item.symbol or "",
                    "exch": item.exchange,
                    "subject": item.subject[:1000],
                    "attach": item.attachment_url or "",
                    "announced": item.date,
                    "category": item.category,
                    "scrip": item.scrip_code or "",
                    "retrieved": item.retrieved_at,
                },
            )
            stored += 1
        except IntegrityError:
            session.rollback()
            log.debug("announcements: duplicate skipped symbol=%s", item.symbol)
    return stored


# ---------------------------------------------------------------------------- queries
def get_news(
    session: Session,
    instrument_id: int,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Return latest news for an instrument."""
    rows = session.execute(
        text(
            """
            SELECT id, symbol, headline, summary, url, source,
                   published_at, sentiment, category, retrieved_at, is_demo
            FROM news_items
            WHERE instrument_id = :iid
            ORDER BY published_at DESC
            LIMIT :lim
            """
        ),
        {"iid": instrument_id, "lim": limit},
    ).mappings().all()
    return [dict(r) for r in rows]


def get_announcements(
    session: Session,
    instrument_id: int,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Return latest corporate announcements for an instrument."""
    rows = session.execute(
        text(
            """
            SELECT id, symbol, exchange, subject, attachment_url,
                   announced_at, category, scrip_code, retrieved_at
            FROM corporate_announcements
            WHERE instrument_id = :iid
            ORDER BY announced_at DESC
            LIMIT :lim
            """
        ),
        {"iid": instrument_id, "lim": limit},
    ).mappings().all()
    return [dict(r) for r in rows]


def get_recent_orders_expansions(
    session: Session,
    instrument_id: int,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Return order wins and expansion news for an instrument."""
    rows = session.execute(
        text(
            """
            SELECT id, symbol, headline, summary, url, source,
                   published_at, sentiment, category, retrieved_at
            FROM news_items
            WHERE instrument_id = :iid
              AND category = ANY(:cats)
            ORDER BY published_at DESC
            LIMIT :lim
            """
        ),
        {
            "iid": instrument_id,
            "cats": list(_ORDER_EXPANSION_CATEGORIES),
            "lim": limit,
        },
    ).mappings().all()
    return [dict(r) for r in rows]


def news_summary(session: Session) -> dict[str, Any]:
    """Return counts by category and recent headlines across all instruments."""
    cat_rows = session.execute(
        text(
            """
            SELECT category, COUNT(*) AS cnt
            FROM news_items
            GROUP BY category
            ORDER BY cnt DESC
            """
        )
    ).mappings().all()

    recent_rows = session.execute(
        text(
            """
            SELECT symbol, headline, sentiment, category, published_at, source
            FROM news_items
            ORDER BY published_at DESC
            LIMIT 10
            """
        )
    ).mappings().all()

    return {
        "by_category": {r["category"]: r["cnt"] for r in cat_rows},
        "recent_headlines": [dict(r) for r in recent_rows],
        "total": sum(r["cnt"] for r in cat_rows),
    }


def get_recent_news_all(
    session: Session,
    limit: int = 30,
    watchlist_only: bool = True,
) -> list[dict[str, Any]]:
    """Return recent news across watchlist stocks (priority=1) or all instruments."""
    if watchlist_only:
        rows = session.execute(
            text(
                """
                SELECT n.id, n.symbol, n.headline, n.summary, n.url, n.source,
                       n.published_at, n.sentiment, n.category
                FROM news_items n
                JOIN instruments i ON i.id = n.instrument_id
                WHERE i.priority = 1
                ORDER BY n.published_at DESC
                LIMIT :lim
                """
            ),
            {"lim": limit},
        ).mappings().all()
    else:
        rows = session.execute(
            text(
                """
                SELECT id, symbol, headline, summary, url, source,
                       published_at, sentiment, category
                FROM news_items
                ORDER BY published_at DESC
                LIMIT :lim
                """
            ),
            {"lim": limit},
        ).mappings().all()
    return [dict(r) for r in rows]

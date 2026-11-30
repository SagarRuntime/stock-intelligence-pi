"""Tests for backend/services/news.py - ingestion, deduplication, queries."""

from __future__ import annotations

from datetime import UTC, datetime

UTC = UTC


def _make_news_item(symbol="TCS", url="https://example.com/news/1", category="other",
                    sentiment="neutral", headline="Test headline"):
    from providers.base import NewsItem
    now = datetime.now(UTC)
    return NewsItem(
        id="abc123",
        symbol=symbol,
        headline=headline,
        summary="Test summary",
        url=url,
        source="test_source",
        published_at=now,
        sentiment=sentiment,
        category=category,
        retrieved_at=now,
    )


def _make_announcement(symbol="TCS", exchange="NSE", subject="Board meeting",
                       category="results"):
    from providers.base import AnnouncementRecord
    now = datetime.now(UTC)
    return AnnouncementRecord(
        symbol=symbol,
        exchange=exchange,
        subject=subject,
        attachment_url="https://example.com/attach.pdf",
        date=now,
        category=category,
        retrieved_at=now,
    )


def _insert_instrument(session, symbol="TCS", exchange="NSE", priority=1):
    from sqlalchemy import text
    session.execute(
        text(
            "INSERT INTO instruments (exchange, symbol, series, name, priority, is_demo) "
            "VALUES (:e, :s, 'EQ', :n, :p, false) "
            "ON CONFLICT (exchange, symbol, series) DO NOTHING"
        ),
        {"e": exchange, "s": symbol, "n": symbol, "p": priority},
    )
    session.commit()
    row = session.execute(
        text("SELECT id FROM instruments WHERE exchange=:e AND symbol=:s"),
        {"e": exchange, "s": symbol},
    ).one()
    return row[0]


# ─────────────────────────────────────────────────────────────────────────────
# ingest_news
# ─────────────────────────────────────────────────────────────────────────────

def test_ingest_news_basic(session):
    from backend.services.news import get_news, ingest_news

    iid = _insert_instrument(session)
    item = _make_news_item(symbol="TCS", url="https://example.com/news/1")
    n = ingest_news(session, iid, [item])
    session.commit()
    assert n == 1

    rows = get_news(session, iid, limit=10)
    assert len(rows) == 1
    assert rows[0]["headline"] == "Test headline"
    assert rows[0]["symbol"] == "TCS"


def test_ingest_news_idempotent(session):
    """Same URL for same instrument_id must not be stored twice."""
    from backend.services.news import get_news, ingest_news

    iid = _insert_instrument(session)
    item = _make_news_item(url="https://example.com/news/unique-1")

    ingest_news(session, iid, [item])
    session.commit()
    ingest_news(session, iid, [item])
    session.commit()

    rows = get_news(session, iid, limit=10)
    assert len(rows) == 1
    # Second ingest may return 1 (attempted) but DB has only 1 row
    assert len(rows) == 1


def test_ingest_news_multiple_items(session):
    from backend.services.news import get_news, ingest_news

    iid = _insert_instrument(session)
    items = [
        _make_news_item(url=f"https://example.com/news/{i}", headline=f"Headline {i}")
        for i in range(5)
    ]
    n = ingest_news(session, iid, items)
    session.commit()
    assert n == 5

    rows = get_news(session, iid, limit=10)
    assert len(rows) == 5


def test_ingest_news_is_demo_flag(session):
    from backend.services.news import get_news, ingest_news

    iid = _insert_instrument(session)
    item = _make_news_item(url="https://example.com/demo/1")
    ingest_news(session, iid, [item], is_demo=True)
    session.commit()

    rows = get_news(session, iid)
    assert rows[0]["is_demo"] is True


def test_ingest_news_resolves_symbol(session):
    """ingest_news with instrument_id=None should resolve via symbol."""
    from backend.services.news import get_news, ingest_news

    iid = _insert_instrument(session, symbol="INFY")
    item = _make_news_item(symbol="INFY", url="https://example.com/infy/1")
    ingest_news(session, None, [item])
    session.commit()

    rows = get_news(session, iid)
    assert len(rows) == 1


# ─────────────────────────────────────────────────────────────────────────────
# ingest_announcements
# ─────────────────────────────────────────────────────────────────────────────

def test_ingest_announcements_basic(session):
    from backend.services.news import get_announcements, ingest_announcements

    iid = _insert_instrument(session)
    ann = _make_announcement(symbol="TCS", category="results")
    n = ingest_announcements(session, [ann])
    session.commit()
    assert n == 1

    rows = get_announcements(session, iid)
    assert len(rows) == 1
    assert rows[0]["subject"] == "Board meeting"
    assert rows[0]["category"] == "results"


def test_ingest_announcements_multiple(session):
    from backend.services.news import get_announcements, ingest_announcements

    iid = _insert_instrument(session)
    anns = [
        _make_announcement(subject=f"Announcement {i}", category="other")
        for i in range(3)
    ]
    n = ingest_announcements(session, anns)
    session.commit()
    assert n == 3

    rows = get_announcements(session, iid)
    assert len(rows) == 3


# ─────────────────────────────────────────────────────────────────────────────
# get_recent_orders_expansions
# ─────────────────────────────────────────────────────────────────────────────

def test_get_orders_expansions(session):
    from backend.services.news import get_recent_orders_expansions, ingest_news

    iid = _insert_instrument(session)
    items = [
        _make_news_item(url="https://example.com/order/1", category="order_win",
                        headline="TCS wins big order"),
        _make_news_item(url="https://example.com/expansion/1", category="expansion",
                        headline="TCS new plant"),
        _make_news_item(url="https://example.com/results/1", category="results",
                        headline="TCS quarterly results"),
        _make_news_item(url="https://example.com/other/1", category="other",
                        headline="TCS misc news"),
    ]
    ingest_news(session, iid, items)
    session.commit()

    orders = get_recent_orders_expansions(session, iid)
    categories = {r["category"] for r in orders}
    assert "order_win" in categories
    assert "expansion" in categories
    assert "results" not in categories
    assert "other" not in categories
    assert len(orders) == 2


def test_get_orders_expansions_empty(session):
    from backend.services.news import get_recent_orders_expansions, ingest_news

    iid = _insert_instrument(session)
    items = [
        _make_news_item(url="https://example.com/results/2", category="results"),
    ]
    ingest_news(session, iid, items)
    session.commit()

    orders = get_recent_orders_expansions(session, iid)
    assert orders == []


# ─────────────────────────────────────────────────────────────────────────────
# news_summary
# ─────────────────────────────────────────────────────────────────────────────

def test_news_summary(session):
    from backend.services.news import ingest_news, news_summary

    iid = _insert_instrument(session)
    items = [
        _make_news_item(url="https://example.com/s/1", category="order_win"),
        _make_news_item(url="https://example.com/s/2", category="order_win"),
        _make_news_item(url="https://example.com/s/3", category="results"),
        _make_news_item(url="https://example.com/s/4", category="expansion"),
    ]
    ingest_news(session, iid, items)
    session.commit()

    summary = news_summary(session)
    assert summary["total"] == 4
    assert summary["by_category"]["order_win"] == 2
    assert summary["by_category"]["results"] == 1
    assert summary["by_category"]["expansion"] == 1
    assert len(summary["recent_headlines"]) <= 10


def test_news_summary_empty(session):
    from backend.services.news import news_summary

    summary = news_summary(session)
    assert summary["total"] == 0
    assert summary["by_category"] == {}
    assert summary["recent_headlines"] == []


# ─────────────────────────────────────────────────────────────────────────────
# get_recent_news_all
# ─────────────────────────────────────────────────────────────────────────────

def test_get_recent_news_all_watchlist(session):
    from backend.services.news import get_recent_news_all, ingest_news

    # priority=1 = watchlist
    iid_watch = _insert_instrument(session, symbol="TCS", priority=1)
    # priority=5 = non-watchlist
    iid_other = _insert_instrument(session, symbol="SMALLCAP", priority=5)

    ingest_news(session, iid_watch, [_make_news_item(symbol="TCS", url="https://example.com/w/1")])
    ingest_news(session, iid_other, [_make_news_item(symbol="SMALLCAP", url="https://example.com/o/1")])
    session.commit()

    rows = get_recent_news_all(session, limit=10, watchlist_only=True)
    symbols = {r["symbol"] for r in rows}
    assert "TCS" in symbols
    assert "SMALLCAP" not in symbols


def test_get_recent_news_all_no_filter(session):
    from backend.services.news import get_recent_news_all, ingest_news

    iid1 = _insert_instrument(session, symbol="TCS", priority=1)
    iid2 = _insert_instrument(session, symbol="SMALLCAP", priority=5)

    ingest_news(session, iid1, [_make_news_item(symbol="TCS", url="https://example.com/a/1")])
    ingest_news(session, iid2, [_make_news_item(symbol="SMALLCAP", url="https://example.com/a/2")])
    session.commit()

    rows = get_recent_news_all(session, limit=10, watchlist_only=False)
    symbols = {r["symbol"] for r in rows}
    assert "TCS" in symbols
    assert "SMALLCAP" in symbols

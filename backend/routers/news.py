"""News, announcements, and order-win API routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from backend.deps import get_db, viewer
from backend.services.news import (
    get_announcements,
    get_news,
    get_recent_news_all,
    get_recent_orders_expansions,
    news_summary,
)

router = APIRouter(prefix="/api", tags=["news"])


@router.get("/instruments/{instrument_id}/news")
def instrument_news(
    instrument_id: int,
    limit: int = 20,
    db: Session = Depends(get_db),
    _=Depends(viewer),
) -> dict:
    return {"items": get_news(db, instrument_id, limit=limit)}


@router.get("/instruments/{instrument_id}/announcements")
def instrument_announcements(
    instrument_id: int,
    limit: int = 20,
    db: Session = Depends(get_db),
    _=Depends(viewer),
) -> dict:
    return {"items": get_announcements(db, instrument_id, limit=limit)}


@router.get("/instruments/{instrument_id}/orders")
def instrument_orders(
    instrument_id: int,
    limit: int = 20,
    db: Session = Depends(get_db),
    _=Depends(viewer),
) -> dict:
    return {"items": get_recent_orders_expansions(db, instrument_id, limit=limit)}


@router.get("/news/recent")
def recent_news(
    limit: int = 30,
    watchlist_only: bool = True,
    db: Session = Depends(get_db),
    _=Depends(viewer),
) -> dict:
    return {"items": get_recent_news_all(db, limit=limit, watchlist_only=watchlist_only)}


@router.get("/news/summary")
def news_summary_route(
    db: Session = Depends(get_db),
    _=Depends(viewer),
) -> dict:
    return news_summary(db)

"""Endpoints used by the tower worker. The tower always initiates (polls); the Pi never pushes.
Phase 1: heartbeat only. Phase 3 adds claim/renew/complete endpoints wrapping backend.services.jobs."""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.deps import Principal, get_db, require_role

router = APIRouter(prefix="/api/worker", tags=["worker"])
worker_or_admin = require_role("worker", "admin")


class Heartbeat(BaseModel):
    worker_id: str = Field(pattern=r"^[A-Za-z0-9_.-]{3,80}$")
    kind: str = Field(default="tower", pattern=r"^(tower|pi)$")
    host: str | None = Field(default=None, max_length=120)
    version: str | None = Field(default=None, max_length=40)
    capabilities: dict = Field(default_factory=dict)


@router.post("/heartbeat")
def heartbeat(body: Heartbeat, db: Session = Depends(get_db), _: Principal = Depends(worker_or_admin)) -> dict:
    db.execute(
        text("""INSERT INTO worker_heartbeats (worker_id, kind, host, version, capabilities)
                VALUES (:w,:k,:h,:v,CAST(:c AS jsonb))
                ON CONFLICT (worker_id) DO UPDATE SET last_seen=now(), host=EXCLUDED.host, version=EXCLUDED.version,
                  capabilities=EXCLUDED.capabilities"""),
        {"w": body.worker_id, "k": body.kind, "h": body.host, "v": body.version, "c": json.dumps(body.capabilities)})
    return {"ok": True}

"""FastAPI dependencies: DB session, API-token auth (optional for local personal use), audit."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from datetime import datetime

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import text
from sqlalchemy.orm import Session

from common.config import Settings, get_settings
from common.security import hash_token
from common.timeutil import utcnow
from database.session import make_engine, session_factory

bearer = HTTPBearer(auto_error=False)


def get_db() -> Iterator[Session]:
    s = session_factory(make_engine())()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


class Principal:
    def __init__(self, user_id: int, username: str, role: str) -> None:
        self.user_id, self.username, self.role = user_id, username, role


def _local_access_allowed(settings: Settings) -> bool:
    """Personal/local mode: skip auth when running in non-production env
    or when SIP_LOCAL_ACCESS=true is set. Suitable for a Pi on a private LAN."""
    return (
        settings.local_access
        or settings.env in ("development", "test")
        or os.environ.get("SIP_LOCAL_ACCESS", "").lower() in ("1", "true", "yes")
    )


def _get_or_create_local_principal(db: Session, settings: Settings) -> Principal:
    """Return the admin user for local-access mode. Creates it if missing."""
    row = db.execute(
        text("SELECT id, username, role FROM users WHERE role='admin' AND is_active=true LIMIT 1")
    ).first()
    if row:
        return Principal(row.id, row.username, row.role)
    # No admin yet (first boot before bootstrap) — return a synthetic principal
    return Principal(0, "local", "admin")


def current_user(
    request: Request,
    cred: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Principal:
    # Local/personal mode — no token required
    if _local_access_allowed(settings):
        return _get_or_create_local_principal(db, settings)

    if cred is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "missing bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    digest = hash_token(cred.credentials, settings.api_secret.get_secret_value())
    row = db.execute(
        text(
            "SELECT t.id AS tid, u.id, u.username, u.role FROM api_tokens t "
            "JOIN users u ON u.id=t.user_id "
            "WHERE t.token_hash=:h AND NOT t.revoked AND u.is_active "
            "AND (t.expires_at IS NULL OR t.expires_at > now())"
        ),
        {"h": digest},
    ).first()
    if not row:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    db.execute(text("UPDATE api_tokens SET last_used_at=now() WHERE id=:i"), {"i": row.tid})
    return Principal(row.id, row.username, row.role)


def require_role(*roles: str):
    def dep(p: Principal = Depends(current_user)) -> Principal:
        if p.role not in roles:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "insufficient role")
        return p
    return dep


# In local/personal mode all roles are effectively admin
viewer = require_role("viewer", "admin", "worker")
admin  = require_role("admin")


def audit(
    db: Session,
    actor: str | None,
    action: str,
    target: str | None = None,
    detail: dict | None = None,
    request: Request | None = None,
) -> None:
    db.execute(
        text(
            "INSERT INTO audit_log (actor, action, target, detail, ip) "
            "VALUES (:a,:ac,:t,CAST(:d AS jsonb),:ip)"
        ),
        {
            "a": actor,
            "ac": action,
            "t": target,
            "d": json.dumps(detail or {}, default=str),
            "ip": request.client.host if request and request.client else None,
        },
    )


def now() -> datetime:
    return utcnow()

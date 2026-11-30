from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.deps import Principal, admin, audit, current_user, get_db
from backend.schemas import LoginIn, TokenOut, UserCreate
from common.config import Settings, get_settings
from common.security import hash_password, hash_token, new_token, verify_password
from common.timeutil import utcnow

router = APIRouter(prefix="/api/auth", tags=["auth"])

# One constant hash so login timing does not reveal whether a username exists.
_DUMMY = hash_password("not-a-real-password-0000", rounds=4)


@router.post("/login", response_model=TokenOut)
def login(body: LoginIn, request: Request, db: Session = Depends(get_db), st: Settings = Depends(get_settings)) -> TokenOut:
    u = db.execute(text("SELECT id, username, password_hash, role, is_active, failed_logins, locked_until FROM users WHERE username=:u"),
                   {"u": body.username}).first()
    now = utcnow()
    if u and u.locked_until and u.locked_until > now:
        audit(db, body.username, "login_locked", request=request)
        db.commit()
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "account temporarily locked")
    ok = verify_password(body.password, u.password_hash if u else _DUMMY)
    if not (u and ok and u.is_active):
        if u:
            fails = u.failed_logins + 1
            lock = now + timedelta(minutes=st.login_lockout_minutes) if fails >= st.login_max_failures else None
            db.execute(text("UPDATE users SET failed_logins=:f, locked_until=:l WHERE id=:i"),
                       {"f": 0 if lock else fails, "l": lock, "i": u.id})
        audit(db, body.username, "login_failed", request=request)
        db.commit()
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid credentials")
    db.execute(text("UPDATE users SET failed_logins=0, locked_until=NULL WHERE id=:i"), {"i": u.id})
    token = new_token()
    exp = now + timedelta(minutes=st.session_timeout_minutes)
    db.execute(text("INSERT INTO api_tokens (user_id, name, token_hash, expires_at) VALUES (:u,'session',:h,:e)"),
               {"u": u.id, "h": hash_token(token, st.api_secret.get_secret_value()), "e": exp})
    audit(db, u.username, "login", request=request)
    return TokenOut(token=token, expires_at=exp, role=u.role, username=u.username)


@router.post("/logout", status_code=204)
def logout(request: Request, db: Session = Depends(get_db), p: Principal = Depends(current_user),
           st: Settings = Depends(get_settings)) -> None:
    tok = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    db.execute(text("UPDATE api_tokens SET revoked=true WHERE token_hash=:h"),
               {"h": hash_token(tok, st.api_secret.get_secret_value())})
    audit(db, p.username, "logout", request=request)


@router.get("/me")
def me(p: Principal = Depends(current_user)) -> dict:
    return {"username": p.username, "role": p.role}


@router.post("/users", status_code=201)
def create_user(body: UserCreate, request: Request, db: Session = Depends(get_db), p: Principal = Depends(admin)) -> dict:
    try:
        db.execute(text("INSERT INTO users (username, password_hash, role) VALUES (:u,:h,:r)"),
                   {"u": body.username, "h": hash_password(body.password), "r": body.role})
    except Exception as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "user already exists") from exc
    audit(db, p.username, "user_create", body.username, {"role": body.role}, request)
    return {"username": body.username, "role": body.role}


@router.post("/tokens")
def create_service_token(name: str, request: Request, db: Session = Depends(get_db), p: Principal = Depends(admin),
                         st: Settings = Depends(get_settings)) -> dict:
    """Long-lived token for the tower worker (shown once, only its HMAC is stored)."""
    token = new_token()
    db.execute(text("INSERT INTO api_tokens (user_id, name, token_hash) VALUES (:u,:n,:h)"),
               {"u": p.user_id, "n": name[:80], "h": hash_token(token, st.api_secret.get_secret_value())})
    audit(db, p.username, "token_create", name, request=request)
    return {"token": token, "name": name, "note": "store this now; it cannot be shown again"}

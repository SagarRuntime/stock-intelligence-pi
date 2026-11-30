"""Password hashing and API-token helpers.

* Passwords: bcrypt (salted, adaptive). 72-byte bcrypt limit is handled by pre-hashing with SHA-256
  so long passphrases are not silently truncated.
* API tokens: random 256-bit values. Only an HMAC-SHA256 digest (keyed by SIP_API_SECRET) is stored,
  so a database leak alone does not reveal usable tokens.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

import bcrypt


def _prehash(password: str) -> bytes:
    return base64.b64encode(hashlib.sha256(password.encode("utf-8")).digest())


def hash_password(password: str, rounds: int = 12) -> str:
    if len(password) < 10:
        raise ValueError("password must be at least 10 characters")
    return bcrypt.hashpw(_prehash(password), bcrypt.gensalt(rounds)).decode("ascii")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(_prehash(password), password_hash.encode("ascii"))
    except ValueError:
        return False


def new_token() -> str:
    return "sip_" + secrets.token_urlsafe(32)


def hash_token(token: str, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), token.encode("utf-8"), hashlib.sha256).hexdigest()


def constant_time_equals(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())

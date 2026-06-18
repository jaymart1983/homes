"""Auth primitives: Argon2 password hashing (pwdlib), TOTP (pyotp), JWT sessions.
Enforcement is gated by SCOUT_AUTH_REQUIRED (default off) via a middleware in main.py."""
from __future__ import annotations

import os
import time
from pathlib import Path

import jwt
from pwdlib import PasswordHash

from .. import db

_hasher = PasswordHash.recommended()
_ALG = "HS256"
_SECRET_FILE = Path("/app/secret.key")


def _jwt_secret() -> str:
    env = os.environ.get("SCOUT_SECRET_KEY")
    if env:
        return env
    if _SECRET_FILE.exists():
        return _SECRET_FILE.read_text().strip()
    return "scout-dev-secret-change-me"


def auth_required() -> bool:
    return os.environ.get("SCOUT_AUTH_REQUIRED", "false").lower() in ("1", "true", "yes")


def hash_pw(pw: str) -> str:
    return _hasher.hash(pw)


def verify_pw(pw: str, h: str) -> bool:
    try:
        return _hasher.verify(pw, h)
    except Exception:  # noqa: BLE001
        return False


def make_token(email: str) -> str:
    now = int(time.time())
    return jwt.encode({"sub": email, "iat": now, "exp": now + 86400 * 30}, _jwt_secret(), algorithm=_ALG)


def read_token(token: str | None) -> dict | None:
    if not token:
        return None
    try:
        return jwt.decode(token, _jwt_secret(), algorithms=[_ALG])
    except Exception:  # noqa: BLE001
        return None


def token_from_request(request) -> str | None:
    tok = request.cookies.get("scout_session")
    if tok:
        return tok
    auth = request.headers.get("authorization", "")
    return auth[7:] if auth.lower().startswith("bearer ") else None


async def get_user(email: str):
    if not db.is_up():
        return None
    async with db.pool().acquire() as conn:
        return await conn.fetchrow("SELECT * FROM users WHERE email=$1", (email or "").lower())

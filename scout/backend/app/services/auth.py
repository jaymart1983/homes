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


# ---------- API tokens (machine access: MCP / n8n) ----------
import datetime as _dt  # noqa: E402
import hashlib  # noqa: E402
import secrets as _rng  # noqa: E402


def _hash_token(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


async def mint_api_token(name: str, scopes: list[str], created_by: str | None = None,
                         expires_at=None) -> tuple[int, str]:
    """Create a token; returns (id, plaintext_secret). The secret is shown ONCE."""
    prefix = _rng.token_hex(4)  # 8 hex chars, stored for identification
    secret = f"scout_{prefix}_{_rng.token_urlsafe(30)}"
    async with db.pool().acquire() as conn:
        row = await conn.fetchrow(
            "INSERT INTO api_tokens (name, token_hash, prefix, scopes, created_by, expires_at) "
            "VALUES ($1,$2,$3,$4,$5,$6) RETURNING id",
            name, _hash_token(secret), prefix, list(scopes or []), created_by, expires_at)
    return row["id"], secret


async def verify_api_token(secret: str | None) -> dict | None:
    """Return {name, scopes} if the presented secret is a valid, unexpired API token."""
    if not secret or not secret.startswith("scout_") or not db.is_up():
        return None
    async with db.pool().acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM api_tokens WHERE token_hash=$1", _hash_token(secret))
        if not row:
            return None
        if row["expires_at"] and row["expires_at"] < _dt.datetime.now(_dt.timezone.utc):
            return None
        await conn.execute("UPDATE api_tokens SET last_used_at=now() WHERE id=$1", row["id"])
    return {"token": True, "name": row["name"], "scopes": list(row["scopes"] or [])}


async def list_api_tokens() -> list[dict]:
    async with db.pool().acquire() as conn:
        rows = await conn.fetch(
            "SELECT id, name, prefix, scopes, created_by, created_at, last_used_at, expires_at "
            "FROM api_tokens ORDER BY created_at DESC")
    return [dict(r) for r in rows]


async def revoke_api_token(tid: int) -> None:
    async with db.pool().acquire() as conn:
        await conn.execute("DELETE FROM api_tokens WHERE id=$1", int(tid))


async def get_user(email: str):
    if not db.is_up():
        return None
    async with db.pool().acquire() as conn:
        return await conn.fetchrow("SELECT * FROM users WHERE email=$1", (email or "").lower())


async def is_admin(email: str) -> bool:
    u = await get_user(email)
    return bool(u and u["is_admin"])


async def list_users() -> list[dict]:
    async with db.pool().acquire() as conn:
        rows = await conn.fetch(
            "SELECT email, is_admin, totp_enabled, created_at FROM users ORDER BY created_at")
    return [dict(r) for r in rows]


async def create_user(email: str, password: str, admin: bool = False) -> None:
    email = (email or "").strip().lower()
    if not email or "@" not in email:
        raise ValueError("valid email required")
    if not password or len(password) < 8:
        raise ValueError("password must be at least 8 characters")
    async with db.pool().acquire() as conn:
        exists = await conn.fetchval("SELECT 1 FROM users WHERE email=$1", email)
        if exists:
            raise ValueError("a user with that email already exists")
        await conn.execute(
            "INSERT INTO users (email, pw_hash, is_admin) VALUES ($1,$2,$3)",
            email, hash_pw(password), admin)


async def delete_user(email: str) -> None:
    email = (email or "").strip().lower()
    async with db.pool().acquire() as conn:
        # never remove the last remaining admin
        if await conn.fetchval("SELECT is_admin FROM users WHERE email=$1", email):
            admins = await conn.fetchval("SELECT COUNT(*) FROM users WHERE is_admin")
            if admins <= 1:
                raise ValueError("cannot remove the last admin")
        await conn.execute("DELETE FROM users WHERE email=$1", email)


async def set_password(email: str, password: str) -> None:
    if not password or len(password) < 8:
        raise ValueError("password must be at least 8 characters")
    async with db.pool().acquire() as conn:
        await conn.execute("UPDATE users SET pw_hash=$2 WHERE email=$1",
                           (email or "").strip().lower(), hash_pw(password))

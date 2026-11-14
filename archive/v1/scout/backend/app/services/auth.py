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
    """Holder of the built-in admin role (full access). users.role is the source of truth."""
    u = await get_user(email)
    return bool(u and u["role"] == "admin")


def _check_pw(password: str) -> None:
    if not password or len(password) < 8:
        raise ValueError("password must be at least 8 characters")


async def list_users() -> list[dict]:
    async with db.pool().acquire() as conn:
        rows = await conn.fetch(
            """SELECT u.email, u.role, r.label AS role_label, u.totp_enabled, u.created_at
               FROM users u LEFT JOIN roles r ON r.name = u.role ORDER BY u.created_at""")
    return [{**dict(r), "is_admin": r["role"] == "admin"} for r in rows]


async def create_user(email: str, password: str, admin: bool = False, role: str | None = None) -> None:
    email = (email or "").strip().lower()
    role = role or ("admin" if admin else "member")
    if not email or "@" not in email:
        raise ValueError("valid email required")
    _check_pw(password)
    async with db.pool().acquire() as conn:
        if not await conn.fetchval("SELECT 1 FROM roles WHERE name=$1", role):
            raise ValueError(f"no such role: {role}")
        if await conn.fetchval("SELECT 1 FROM users WHERE email=$1", email):
            raise ValueError("a user with that email already exists")
        await conn.execute(
            "INSERT INTO users (email, pw_hash, role, is_admin) VALUES ($1,$2,$3,$4)",
            email, hash_pw(password), role, role == "admin")


async def delete_user(email: str) -> None:
    email = (email or "").strip().lower()
    async with db.pool().acquire() as conn:
        if await conn.fetchval("SELECT role FROM users WHERE email=$1", email) == "admin":
            if await conn.fetchval("SELECT count(*) FROM users WHERE role='admin'") <= 1:
                raise ValueError("cannot remove the last admin")
        await conn.execute("DELETE FROM users WHERE email=$1", email)


async def set_password(email: str, password: str) -> None:
    _check_pw(password)
    async with db.pool().acquire() as conn:
        await conn.execute("UPDATE users SET pw_hash=$2 WHERE email=$1",
                           (email or "").strip().lower(), hash_pw(password))


async def change_own_password(email: str, current: str, new: str) -> None:
    u = await get_user(email)
    if not u or not verify_pw(current or "", u["pw_hash"]):
        raise ValueError("current password is incorrect")
    _check_pw(new)
    if verify_pw(new, u["pw_hash"]):
        raise ValueError("choose a password different from your current one")
    await set_password(email, new)


async def disable_totp(email: str) -> None:
    async with db.pool().acquire() as conn:
        await conn.execute("UPDATE users SET totp_enabled=false, totp_secret=NULL WHERE email=$1",
                           (email or "").strip().lower())


async def set_role(email: str, role: str) -> None:
    email = (email or "").strip().lower()
    async with db.pool().acquire() as conn:
        async with conn.transaction():
            if not await conn.fetchval("SELECT 1 FROM roles WHERE name=$1", role):
                raise ValueError(f"no such role: {role}")
            current = await conn.fetchval("SELECT role FROM users WHERE email=$1", email)
            if current is None:
                raise ValueError("no such user")
            if (current == "admin" and role != "admin"
                    and await conn.fetchval("SELECT count(*) FROM users WHERE role='admin'") <= 1):
                raise ValueError("can't demote the last admin — make someone else an admin first")
            await conn.execute("UPDATE users SET role=$2, is_admin=($2 = 'admin') WHERE email=$1",
                               email, role)


# ---------- roles ----------
async def get_role(name: str) -> dict | None:
    if not name or not db.is_up():
        return None
    async with db.pool().acquire() as conn:
        r = await conn.fetchrow(
            "SELECT name, label, description, permissions, builtin FROM roles WHERE name=$1", name)
    return {**dict(r), "permissions": list(r["permissions"])} if r else None


async def list_roles() -> list[dict]:
    async with db.pool().acquire() as conn:
        rows = await conn.fetch(
            """SELECT r.name, r.label, r.description, r.permissions, r.builtin,
                      (SELECT count(*) FROM users u WHERE u.role = r.name) AS users
               FROM roles r ORDER BY r.builtin DESC, r.label""")
    return [{**dict(r), "permissions": list(r["permissions"])} for r in rows]


async def create_role(name: str, label: str, description: str, permissions: list[str]) -> None:
    async with db.pool().acquire() as conn:
        if await conn.fetchval("SELECT 1 FROM roles WHERE name=$1", name):
            raise ValueError("a role with that name already exists")
        await conn.execute(
            "INSERT INTO roles (name, label, description, permissions) VALUES ($1,$2,$3,$4)",
            name, label, description, list(permissions))


async def update_role(name: str, label: str, description: str, permissions: list[str]) -> None:
    async with db.pool().acquire() as conn:
        res = await conn.execute(
            """UPDATE roles SET label=$2, description=$3, permissions=$4, updated_at=now()
               WHERE name=$1 AND name <> 'admin'""", name, label, description, list(permissions))
    if res.endswith(" 0"):
        raise ValueError("no such role")


async def delete_role(name: str, reassign: str | None) -> int:
    """Delete a custom role; anyone holding it moves to `reassign`. Returns users moved."""
    async with db.pool().acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow("SELECT builtin FROM roles WHERE name=$1", name)
            if not row:
                raise ValueError("no such role")
            if row["builtin"]:
                raise ValueError("built-in roles can't be deleted")
            holders = await conn.fetchval("SELECT count(*) FROM users WHERE role=$1", name)
            if holders:
                if not reassign or reassign == name:
                    raise ValueError(f"{holders} user(s) have this role — pick a role to move them to")
                if not await conn.fetchval("SELECT 1 FROM roles WHERE name=$1", reassign):
                    raise ValueError(f"no such role: {reassign}")
                await conn.execute(
                    "UPDATE users SET role=$2, is_admin=($2 = 'admin') WHERE role=$1", name, reassign)
            await conn.execute("DELETE FROM roles WHERE name=$1", name)
    return holders

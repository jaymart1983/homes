"""Encrypted API-key store. Values are Fernet-encrypted with a key kept OUTSIDE the
DB (env SCOUT_SECRET_KEY, else /app/secret.key) so a DB dump never leaks plaintext
keys. The UI is write-only — values are read only by backend services that call out."""
from __future__ import annotations

import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from .. import db

_KEY_FILE = Path("/app/secret.key")
_fernet: Fernet | None = None


def _key() -> bytes:
    env = os.environ.get("SCOUT_SECRET_KEY")
    if env:
        return env.encode()
    if _KEY_FILE.exists():
        return _KEY_FILE.read_bytes().strip()
    k = Fernet.generate_key()
    try:
        _KEY_FILE.write_bytes(k)
        os.chmod(_KEY_FILE, 0o600)
    except Exception:  # noqa: BLE001
        pass
    return k


def _f() -> Fernet:
    global _fernet
    if _fernet is None:
        _fernet = Fernet(_key())
    return _fernet


async def set_secret(name: str, value: str) -> None:
    token = _f().encrypt(value.encode()).decode()
    async with db.pool().acquire() as conn:
        await conn.execute(
            """INSERT INTO secrets (name, value) VALUES ($1,$2)
               ON CONFLICT (name) DO UPDATE SET value=EXCLUDED.value, updated_at=now()""",
            name, token)


async def get_secret(name: str) -> str | None:
    """Decrypted value, or None. Used by backend services (never exposed to the UI)."""
    if not db.is_up():
        return None
    async with db.pool().acquire() as conn:
        row = await conn.fetchrow("SELECT value FROM secrets WHERE name=$1", name)
    if not row:
        return None
    try:
        return _f().decrypt(row["value"].encode()).decode()
    except (InvalidToken, Exception):  # noqa: BLE001
        return None


async def delete_secret(name: str) -> None:
    async with db.pool().acquire() as conn:
        await conn.execute("DELETE FROM secrets WHERE name=$1", name)


async def list_names() -> list[str]:
    if not db.is_up():
        return []
    async with db.pool().acquire() as conn:
        rows = await conn.fetch("SELECT name FROM secrets ORDER BY name")
    return [r["name"] for r in rows]

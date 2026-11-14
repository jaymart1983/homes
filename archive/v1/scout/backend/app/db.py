"""
Thin asyncpg wrapper. The pool is created on startup; if the DB is unreachable
the app still boots (health endpoint reports degraded) so you can inspect it
without a running Postgres. Real data endpoints raise 503 until the DB is up.
"""
from __future__ import annotations

import asyncpg

from .config import settings

_pool: asyncpg.Pool | None = None


async def connect() -> None:
    global _pool
    try:
        _pool = await asyncpg.create_pool(dsn=settings.pg_dsn, min_size=1, max_size=8)
    except Exception as exc:  # noqa: BLE001 - boot in degraded mode
        _pool = None
        print(f"[db] could not connect (degraded mode): {exc}")


async def disconnect() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


def is_up() -> bool:
    return _pool is not None


def pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("database unavailable")
    return _pool

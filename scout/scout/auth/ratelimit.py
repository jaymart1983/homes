"""Rate limit for login steps (proposal-data-first.md section 12.1).

Design value: 5 failed attempts in 15 minutes. The sixth attempt is refused before the check.
The limit counts by login name (or user) and by visitor address. Either count can block.

The check and the write of an attempt must be in one transaction. is_blocked takes a transaction-level
advisory lock for each key before it counts. A parallel request with the same key waits until the first
transaction ends. Thus each check sees all earlier failures. Do not use is_blocked on an autocommit
connection, because the lock then ends immediately.
"""

from __future__ import annotations

from datetime import timedelta

from psycopg import AsyncConnection

WINDOW = timedelta(minutes=15)
MAX_FAILURES = 5
RETRY_AFTER_SECONDS = int(WINDOW.total_seconds())


async def _lock_keys(
    conn: AsyncConnection,
    kind: str,
    *,
    user_id: int | None,
    name_hash: bytes | None,
    client_ip: str | None,
) -> None:
    """Take one advisory lock for each rate-limit key. The locks stay until the transaction ends."""
    if conn.autocommit:
        raise RuntimeError("The rate limit needs a transaction. The connection uses autocommit.")
    keys = set()
    if user_id is not None:
        keys.add(f"{kind}:user:{user_id}")
    if name_hash is not None:
        keys.add(f"{kind}:name:{name_hash.hex()}")
    if client_ip is not None:
        keys.add(f"{kind}:ip:{client_ip}")
    # Lock in sorted order, so that two requests cannot wait for each other.
    for key in sorted(keys):
        await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (key,))


async def is_blocked(
    conn: AsyncConnection,
    kind: str,
    *,
    user_id: int | None = None,
    name_hash: bytes | None = None,
    client_ip: str | None = None,
    max_failures: int = MAX_FAILURES,
) -> bool:
    """Lock the keys, then return True when the failures in the window reach the limit for a key.

    max_failures is the limit for each key. The default is the design value 5.
    """
    await _lock_keys(conn, kind, user_id=user_id, name_hash=name_hash, client_ip=client_ip)
    cur = await conn.execute(
        """
        SELECT count(*) FILTER (WHERE %(user_id)s::int IS NOT NULL AND user_id = %(user_id)s::int),
               count(*) FILTER (WHERE %(name_hash)s::bytea IS NOT NULL AND name_hash = %(name_hash)s::bytea),
               count(*) FILTER (WHERE %(client_ip)s::inet IS NOT NULL AND client_ip = %(client_ip)s::inet)
          FROM auth.login_attempt
         WHERE kind = %(kind)s AND NOT success AND at > now() - %(window)s
        """,
        {"user_id": user_id, "name_hash": name_hash, "client_ip": client_ip, "kind": kind, "window": WINDOW},
    )
    row = await cur.fetchone()
    return row is not None and max(row) >= max_failures


async def record_attempt(
    conn: AsyncConnection,
    kind: str,
    success: bool,
    *,
    user_id: int | None = None,
    name_hash: bytes | None = None,
    client_ip: str | None = None,
) -> None:
    """Write one row to auth.login_attempt."""
    await conn.execute(
        """
        INSERT INTO auth.login_attempt (kind, user_id, name_hash, client_ip, success)
        VALUES (%s, %s, %s, %s::inet, %s)
        """,
        (kind, user_id, name_hash, client_ip, success),
    )

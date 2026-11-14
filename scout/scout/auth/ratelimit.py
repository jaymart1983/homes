"""Rate limit for login steps (proposal-data-first.md section 12.1).

Design value: 5 failed attempts in 15 minutes. The sixth attempt is refused before the check.
The limit counts by login name (or user) and by visitor address. Either count can block.
"""

from __future__ import annotations

from datetime import timedelta

from psycopg import AsyncConnection

WINDOW = timedelta(minutes=15)
MAX_FAILURES = 5
RETRY_AFTER_SECONDS = int(WINDOW.total_seconds())


async def is_blocked(
    conn: AsyncConnection,
    kind: str,
    *,
    user_id: int | None = None,
    name_hash: bytes | None = None,
    client_ip: str | None = None,
) -> bool:
    """Return True when the failures in the window reach the limit for the user, the name or the address."""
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
    return row is not None and max(row) >= MAX_FAILURES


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

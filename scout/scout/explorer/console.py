"""SQL console with the role scout_readonly (proposal-data-first.md section 9.4, judge must_fix).

Rules:
1. The role scout_readonly reads only the tables in scout/db/readonly-tables.txt. It has no right on auth.
2. Each query is one statement. A server-side cursor (DECLARE ... CURSOR FOR) accepts only one
   SELECT or VALUES statement.
3. The query runs in a read-only transaction with SET LOCAL limits and always ends with ROLLBACK.
4. The row limit applies on the server: the app fetches at most limit + 1 rows from the cursor.
"""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection, sql

STATEMENT_TIMEOUT = "5s"
DEFAULT_LIMIT = 200
MAX_LIMIT = 1000
MAX_SQL_LENGTH = 10_000


async def run_query(conn: AsyncConnection, text: str, limit: int = DEFAULT_LIMIT) -> dict[str, Any]:
    """Run one read-only query and return the columns, the rows and a truncation flag."""
    limit = max(1, min(limit, MAX_LIMIT))
    query = text.strip().rstrip(";").strip()
    async with conn.transaction(force_rollback=True):
        await conn.execute("SET TRANSACTION READ ONLY")
        await conn.execute(sql.SQL("SET LOCAL statement_timeout = {}").format(sql.Literal(STATEMENT_TIMEOUT)))
        await conn.execute("SET LOCAL idle_in_transaction_session_timeout = '10s'")
        async with conn.cursor(name="scout_console") as cur:
            # The text comes from the user. The role, the read-only transaction and the cursor limit it.
            await cur.execute(sql.SQL(query))  # type: ignore[arg-type]
            rows = await cur.fetchmany(limit + 1)
            columns = [d.name for d in cur.description or []]
    truncated = len(rows) > limit
    return {
        "columns": columns,
        "rows": [list(r) for r in rows[:limit]],
        "truncated": truncated,
        "limit": limit,
    }

"""SQL console with the role scout_readonly (proposal-data-first.md section 9.4, judge must_fix).

Rules:
1. The role scout_readonly reads only the tables in scout/db/readonly-tables.txt. It has no right on auth.
2. Each query is one statement. A server-side cursor (DECLARE ... CURSOR FOR) accepts only one
   SELECT or VALUES statement.
3. The query runs in a read-only transaction with SET LOCAL limits and always ends with ROLLBACK.
4. The row limit applies on the server: the app fetches at most limit + 1 rows from the cursor.
5. The result has a size limit. The app fetches small batches and stops when the total is larger than
   max_bytes. A cell that is longer than MAX_CELL_CHARS is cut.
6. A session advisory lock stays after a ROLLBACK. The app releases all session advisory locks after
   each query, so that a pooled connection cannot keep a lock.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import psycopg
from psycopg import AsyncConnection, sql

log = logging.getLogger(__name__)

STATEMENT_TIMEOUT = "5s"
DEFAULT_LIMIT = 200
MAX_LIMIT = 1000
MAX_SQL_LENGTH = 10_000
# Size limits of one result. The size is an estimate: characters of text, bytes of binary data.
MAX_RESULT_BYTES = 5_000_000
MAX_CELL_CHARS = 20_000
# The first fetch gets one row. Each subsequent fetch doubles, up to this number of rows.
MAX_FETCH_BATCH = 50
_SCALAR_SIZE = 16


def value_size(value: Any) -> int:
    """Return an estimate of the size of one value. Text counts characters. Binary data counts bytes."""
    if value is None:
        return 4
    if isinstance(value, str | bytes | bytearray | memoryview):
        return len(value)
    if isinstance(value, dict):
        return 2 + sum(value_size(k) + value_size(v) for k, v in value.items())
    if isinstance(value, list | tuple):
        return 2 + sum(value_size(v) for v in value)
    return _SCALAR_SIZE


def cut_cell(value: Any, max_chars: int = MAX_CELL_CHARS) -> Any:
    """Return the value, or a cut text when the value is larger than max_chars."""
    if isinstance(value, str):
        if len(value) <= max_chars:
            return value
        return f"{value[:max_chars]}… [cut: the value has {len(value)} characters]"
    if isinstance(value, bytes | bytearray | memoryview):
        if len(value) <= max_chars:
            return value
        return f"[cut: binary value of {len(value)} bytes]"
    if isinstance(value, dict | list | tuple):
        size = value_size(value)
        if size <= max_chars:
            return value
        text = json.dumps(value, default=str, ensure_ascii=False)
        return f"{text[:max_chars]}… [cut: the value has about {size} characters]"
    return value


async def release_session_locks(conn: AsyncConnection) -> None:
    """Release each session advisory lock of the connection. Close the connection on a failure."""
    try:
        await conn.execute("SELECT pg_advisory_unlock_all()")
    except psycopg.Error:
        # A closed connection holds no lock. The pool discards a closed connection.
        log.warning("The app could not release the advisory locks of a console connection. It closes it.")
        await conn.close()


async def run_query(
    conn: AsyncConnection,
    text: str,
    limit: int = DEFAULT_LIMIT,
    *,
    max_bytes: int = MAX_RESULT_BYTES,
    max_cell_chars: int = MAX_CELL_CHARS,
) -> dict[str, Any]:
    """Run one read-only query and return the columns, the rows and a truncation flag."""
    limit = max(1, min(limit, MAX_LIMIT))
    query = text.strip().rstrip(";").strip()
    rows: list[list[Any]] = []
    columns: list[str] = []
    truncated = False
    total = 0
    try:
        async with conn.transaction(force_rollback=True):
            await conn.execute("SET TRANSACTION READ ONLY")
            await conn.execute(
                sql.SQL("SET LOCAL statement_timeout = {}").format(sql.Literal(STATEMENT_TIMEOUT))
            )
            await conn.execute("SET LOCAL idle_in_transaction_session_timeout = '10s'")
            async with conn.cursor(name="scout_console") as cur:
                # The text comes from the user. The role, the read-only transaction and the cursor limit it.
                await cur.execute(sql.SQL(query))  # type: ignore[arg-type]
                columns = [d.name for d in cur.description or []]
                batch_size = 1
                done = False
                while not done:
                    # Fetch one row more than the limit to learn if more rows exist.
                    batch = await cur.fetchmany(min(batch_size, limit + 1 - len(rows)))
                    if not batch:
                        break
                    for row in batch:
                        if len(rows) >= limit:
                            truncated = True
                            done = True
                            break
                        total += sum(value_size(v) for v in row)
                        cells = [cut_cell(v, max_cell_chars) for v in row]
                        if total > max_bytes:
                            # Keep the first row if its cut form fits. Then the caller gets some data.
                            if not rows and sum(value_size(v) for v in cells) <= max_bytes:
                                rows.append(cells)
                            truncated = True
                            done = True
                            break
                        rows.append(cells)
                    del batch
                    batch_size = min(batch_size * 2, MAX_FETCH_BATCH)
    finally:
        await release_session_locks(conn)
    return {
        "columns": columns,
        "rows": rows,
        "truncated": truncated,
        "limit": limit,
    }

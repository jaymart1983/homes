"""Write of one optional column of core.place (work package OPT-LAYERS).

The Google place ID connector and the Utah DABS import change one column of a place that another
source created. Rules:
1. Only the columns in COLUMNS can change.
2. A locked column never changes (locked_fields). A person or the review list locks a column.
3. A change sets field_source of the column to the source of the run, and updated_at and updated_by.
   It does not change last_seen_at or last_run_id. Those values belong to the source of the place.
4. Each change writes one ops.audit_log row with the old value and the new value.
5. The same value changes no row and writes no audit row.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

if TYPE_CHECKING:
    from scout.ingest.context import RunContext

COLUMNS = frozenset({"google_place_id", "alcohol_licence"})

# The f-string inserts only a column name from COLUMNS. Each value goes in as a query parameter.
_UPDATE = """
WITH old AS (
  SELECT id, {col} AS old_value FROM core.place
   WHERE id = %(id)s AND NOT %(col)s = ANY (locked_fields) AND {col} IS DISTINCT FROM %(value)s
     FOR UPDATE
)
UPDATE core.place p
   SET {col} = %(value)s,
       field_source = p.field_source || jsonb_build_object(%(col)s::text, %(source)s::int),
       updated_at = now(),
       updated_by = %(actor)s
  FROM old
 WHERE p.id = old.id
RETURNING old.old_value
"""

_AUDIT = """
INSERT INTO ops.audit_log (actor, channel, route, table_name, row_id, action, field, old_value, new_value)
VALUES (%s, 'connector', %s, 'core.place', %s, 'update', %s, %s, %s)
"""


async def set_place_field(
    conn: AsyncConnection, ctx: RunContext, place_id: int, column: str, value: str | None
) -> bool:
    """Set one optional column of a place. Return True when the row changed."""
    if column not in COLUMNS:
        raise ValueError(f"The column {column!r} is not an optional place column.")
    actor = f"connector:{ctx.connector_key}"
    cur = await conn.execute(
        _UPDATE.format(col=column),  # type: ignore[arg-type]
        {"id": place_id, "col": column, "value": value, "source": ctx.source_id, "actor": actor},
    )
    row = await cur.fetchone()
    if row is None:
        return False
    await conn.execute(
        _AUDIT,
        (
            actor,
            ctx.connector_key,
            str(place_id),
            column,
            None if row[0] is None else Jsonb(row[0]),
            None if value is None else Jsonb(value),
        ),
    )
    return True

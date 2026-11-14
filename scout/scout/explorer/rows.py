"""Explorer rows: one page of a table with keyset paging (proposal-data-first.md section 9.4).

- Each table and column name comes from the catalog. The query quotes each name.
- Each value from the user is a bound parameter with a cast to the column type.
- Paging uses a keyset cursor: the sort value and the primary key of the last row.
  A table with no primary key uses ctid.
- Each query runs in a read-only transaction with a statement time limit.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection, sql
from psycopg.rows import dict_row

from scout.explorer.catalog import Column, Table

DEFAULT_LIMIT = 100
MAX_LIMIT = 500
STATEMENT_TIMEOUT = "10s"

FILTER_OPS = {"eq": "=", "ne": "<>", "lt": "<", "le": "<=", "gt": ">", "ge": ">="}
OTHER_OPS = frozenset({"like", "null", "notnull"})


class ExplorerInputError(ValueError):
    """The request has a bad sort, filter or cursor value."""


@dataclass
class Filter:
    column: str
    op: str
    value: str | None


def parse_filter(text: str) -> Filter:
    """Parse a filter in the form column:op:value. The ops null and notnull take no value."""
    parts = text.split(":", 2)
    if len(parts) < 2:
        raise ExplorerInputError("A filter must have the form column:op:value.")
    column, op = parts[0], parts[1]
    value = parts[2] if len(parts) == 3 else None
    if op not in FILTER_OPS and op not in OTHER_OPS:
        raise ExplorerInputError(f"The filter op {op!r} is not known.")
    if op not in ("null", "notnull") and value is None:
        raise ExplorerInputError(f"The filter op {op!r} needs a value.")
    return Filter(column, op, value)


def encode_cursor(values: list[str | None]) -> str:
    return base64.urlsafe_b64encode(json.dumps(values).encode()).decode().rstrip("=")


def decode_cursor(text: str) -> list[str | None]:
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
        values = json.loads(raw)
    except ValueError:
        raise ExplorerInputError("The cursor is not valid.") from None
    if not isinstance(values, list) or not all(v is None or isinstance(v, str) for v in values):
        raise ExplorerInputError("The cursor is not valid.")
    return values


def _value_expr(col: Column) -> sql.Composable:
    """Return the select expression that gives a JSON-safe value for the column."""
    ident = sql.Identifier(col.name)
    kind = col.kind
    if kind == "geometry":
        if col.is_array:
            return sql.SQL("{}::text").format(ident)
        return sql.SQL("ST_AsGeoJSON({}::geometry, 6)::json").format(ident)
    if kind == "bytes":
        return sql.SQL(
            "CASE WHEN {0} IS NULL THEN NULL ELSE '[' || octet_length({0}) || ' bytes]' END"
        ).format(ident)
    if kind == "array":
        return sql.SQL("to_jsonb({})").format(ident)
    if kind in ("json", "boolean", "number", "text"):
        return ident
    return sql.SQL("{}::text").format(ident)


def _typed(col_type: str) -> sql.Composable:
    # The type text comes from format_type() in the system catalog, not from the request.
    return sql.SQL(col_type)  # type: ignore[arg-type]


def _key_columns(table: Table) -> list[tuple[sql.Composable, str]]:
    """Return the key expressions and their types. Use ctid when the table has no primary key."""
    if table.primary_key:
        return [(sql.Identifier(c), table.column(c).type) for c in table.primary_key]  # type: ignore[union-attr]
    return [(sql.SQL("ctid"), "tid")]


async def fetch_rows(
    conn: AsyncConnection,
    table: Table,
    *,
    sort: str | None = None,
    descending: bool = False,
    filters: list[Filter] | None = None,
    q: str | None = None,
    cursor: str | None = None,
    limit: int = DEFAULT_LIMIT,
) -> dict[str, Any]:
    """Return one page of rows and the cursor of the next page."""
    limit = max(1, min(limit, MAX_LIMIT))
    if table.kind == "view" and not table.primary_key:
        raise ExplorerInputError("A view has no stable key. Explorer rows support tables only.")
    sort_col = table.column(sort) if sort else None
    if sort and (sort_col is None or not sort_col.sortable):
        raise ExplorerInputError(f"The column {sort!r} does not exist or cannot be sorted.")
    if sort_col is not None and sort_col.name in table.primary_key and len(table.primary_key) == 1:
        sort_col = None  # The key order is the same order.

    keys = _key_columns(table)
    direction = sql.SQL("DESC" if descending else "ASC")
    cmp = sql.SQL("<" if descending else ">")

    where: list[sql.Composable] = []
    params: list[Any] = []

    for f in filters or []:
        col = table.column(f.column)
        if col is None:
            raise ExplorerInputError(f"The filter column {f.column!r} does not exist.")
        ident = sql.Identifier(col.name)
        if f.op == "null":
            where.append(sql.SQL("{} IS NULL").format(ident))
        elif f.op == "notnull":
            where.append(sql.SQL("{} IS NOT NULL").format(ident))
        elif f.op == "like":
            where.append(sql.SQL("{}::text ILIKE %s").format(ident))
            params.append(_like_pattern(f.value or ""))
        else:
            if not col.sortable:
                raise ExplorerInputError(
                    f"The column {col.name!r} supports only the ops like, null and notnull."
                )
            where.append(sql.SQL("{} {} %s::{}").format(ident, sql.SQL(FILTER_OPS[f.op]), _typed(col.type)))
            params.append(f.value)

    if q:
        text_cols = [c for c in table.columns if c.kind == "text"]
        if text_cols:
            where.append(
                sql.SQL("({})").format(
                    sql.SQL(" OR ").join(
                        sql.SQL("{} ILIKE %s").format(sql.Identifier(c.name)) for c in text_cols
                    )
                )
            )
            params.extend([_like_pattern(q)] * len(text_cols))
        else:
            where.append(sql.SQL("false"))

    if cursor:
        values = decode_cursor(cursor)
        expected = len(keys) + (1 if sort_col else 0)
        if len(values) != expected:
            raise ExplorerInputError("The cursor does not match the sort order.")
        key_exprs = sql.SQL(", ").join(k for k, _ in keys)
        key_vals = sql.SQL(", ").join(sql.SQL("%s::{}").format(_typed(t)) for _, t in keys)
        if sort_col is None:
            where.append(sql.SQL("({}) {} ({})").format(key_exprs, cmp, key_vals))
            params.extend(values)
        else:
            s_ident = sql.Identifier(sort_col.name)
            if values[0] is None:
                # The last row had a null sort value. Nulls come last, so only null rows remain.
                where.append(
                    sql.SQL("({} IS NULL AND ({}) {} ({}))").format(s_ident, key_exprs, cmp, key_vals)
                )
                params.extend(values[1:])
            else:
                where.append(
                    sql.SQL("({0} IS NULL OR ({0}, {1}) {2} (%s::{3}, {4}))").format(
                        s_ident, key_exprs, cmp, _typed(sort_col.type), key_vals
                    )
                )
                params.extend(values)

    order: list[sql.Composable] = []
    cursor_exprs: list[sql.Composable] = []
    if sort_col is not None:
        order.append(sql.SQL("{} {} NULLS LAST").format(sql.Identifier(sort_col.name), direction))
        cursor_exprs.append(sql.SQL("{}::text").format(sql.Identifier(sort_col.name)))
    for k, _ in keys:
        order.append(sql.SQL("{} {}").format(k, direction))
        cursor_exprs.append(sql.SQL("{}::text").format(k))

    select_list = sql.SQL(", ").join(
        [sql.SQL("{} AS {}").format(_value_expr(c), sql.Identifier(c.name)) for c in table.columns]
        + [sql.SQL("{} AS {}").format(e, sql.Identifier(f"__k{i}")) for i, e in enumerate(cursor_exprs)]
    )
    query = sql.SQL("SELECT {} FROM {}.{} {} ORDER BY {} LIMIT %s").format(
        select_list,
        sql.Identifier(table.schema),
        sql.Identifier(table.name),
        sql.SQL("WHERE ") + sql.SQL(" AND ").join(where) if where else sql.SQL(""),
        sql.SQL(", ").join(order),
    )
    params.append(limit + 1)

    async with conn.transaction(force_rollback=True):
        await conn.execute("SET TRANSACTION READ ONLY")
        await conn.execute(sql.SQL("SET LOCAL statement_timeout = {}").format(sql.Literal(STATEMENT_TIMEOUT)))
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(query, params)
            rows = await cur.fetchall()

    has_more = len(rows) > limit
    rows = rows[:limit]
    next_cursor = None
    if has_more and rows:
        last = rows[-1]
        next_cursor = encode_cursor([last[f"__k{i}"] for i in range(len(cursor_exprs))])
    for row in rows:
        for i in range(len(cursor_exprs)):
            row.pop(f"__k{i}", None)
    return {"rows": rows, "next_cursor": next_cursor, "limit": limit}


def _like_pattern(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"

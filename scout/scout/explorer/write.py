"""Explorer write path (proposal-data-first.md section 9.4, write path steps 1 to 8).

1. Edit is possible on each core table. The role scout_explorer enforces this: it has no write grant on
   raw, jobs, ops (other than change sets and audit rows) or auth.
2. Each table and column name comes from the catalog. Each value is a bound parameter.
3. A controlled value (a CHECK ... IN list) is a selection list. edit_info() returns the list.
4. The save step verifies that the row did not change after the person opened it. The client sends the
   values that it showed. A different value gives EditConflict.
5. Each change is one change set (origin explorer) with one audit row for each changed column.
   The change adds the column to locked_fields. A connector does not replace a locked column.
6. "Hide" replaces "delete". A hidden row stays hidden after the next pull.
7. Undo is in scout.core.changesets.undo().

The MCP tools use the same change set functions (proposal-data-first.md section 3.7).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from fastapi.encoders import jsonable_encoder
from psycopg import AsyncConnection, sql
from psycopg.rows import dict_row

from scout.api.output_filter import defang
from scout.core import changesets
from scout.explorer.catalog import Table
from scout.explorer.rows import _value_expr

EDIT_SCHEMAS = frozenset({"core"})
# Rows of these tables belong to one person. A person can change only his or her own rows.
# changesets.owner_columns() adds each other core column with a foreign key to auth.app_user(id).
OWNER_COLUMNS = changesets.OWNER_COLUMNS
# Columns that the explorer never edits, in addition to the provenance columns of changesets.
# Each person column is also protected (column_refusal, argument owners).
EXTRA_PROTECTED = {
    "core.note": frozenset({"author_user_id", "entity_type", "entity_id"}),
    "core.scouting_note": frozenset({"author_user_id"}),
    "core.saved_search": frozenset({"user_id"}),
}
_NOT_EDITABLE_KINDS = frozenset({"geometry", "bytes"})
MAX_VALUES = 50


class EditRefused(Exception):
    """The edit is not permitted. The message is safe to show to a person."""


class EditConflict(Exception):
    """The row changed after the person opened it."""

    def __init__(self, fields: list[str]) -> None:
        super().__init__(
            "The row changed after you opened it: " + ", ".join(fields) + ". Load the row again."
        )
        self.fields = fields


def qname(table: Table) -> str:
    return f"{table.schema}.{table.name}"


def table_refusal(table: Table) -> str | None:
    """Return the reason why the table cannot be edited, or None."""
    if table.schema not in EDIT_SCHEMAS:
        return "Only tables in the schema core can be edited. The other schemas are read-only."
    if table.kind != "table":
        return "A view cannot be edited."
    if qname(table) in changesets.REFUSED_TABLES:
        return "Submissions change only through the submission processing."
    if not table.primary_key:
        return "The table has no primary key."
    return None


def column_refusal(table: Table, name: str, owners: frozenset[str] = frozenset()) -> str | None:
    """Return the reason why a column cannot be edited, or None.

    owners holds the person columns of the table (changesets.owner_columns()).
    """
    col = table.column(name)
    if col is None:
        return "The column does not exist."
    if name in table.primary_key:
        return "Key column."
    if col.generated:
        return "Generated column."
    if name in changesets.PROTECTED_COLUMNS:
        return "Provenance column. It changes only through the write path."
    if name in owners or name == OWNER_COLUMNS.get(qname(table)):
        return "This column names the person who owns the row. It cannot change."
    if name in EXTRA_PROTECTED.get(qname(table), frozenset()):
        return "This column identifies the record. It cannot change."
    if col.kind in _NOT_EDITABLE_KINDS:
        return "This column type cannot be edited in the explorer."
    return None


_CHECK_SQL = """
SELECT a.attname AS col, pg_get_constraintdef(con.oid) AS def
  FROM pg_constraint con
  JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = con.conkey[1]
 WHERE con.contype = 'c' AND con.conrelid = %s::regclass AND cardinality(con.conkey) = 1
"""
_PRIV_SQL = """
SELECT a.attname AS col, has_column_privilege(a.attrelid, a.attnum, 'UPDATE') AS can_update
  FROM pg_attribute a
 WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped
"""
_ANY_ARRAY = re.compile(r"= ANY \(\(?ARRAY\[(.*)\]\)?(?:::[a-z ]+\[\])?\)")
_ITEM = re.compile(r"'((?:[^']|'')*)'::")


def parse_choices(definition: str) -> list[str] | None:
    """Return the allowed values of a CHECK (column IN (...)) constraint, or None for another check."""
    m = _ANY_ARRAY.search(definition)
    if not m:
        return None
    # A check with more conditions than the list (for example "AND", "OR") is not a plain list.
    head = definition[: m.start()]
    if " AND " in definition or " OR " in definition or head.count("(") > 4:
        return None
    items = [s.replace("''", "'") for s in _ITEM.findall(m.group(1))]
    return items or None


async def edit_info(conn: AsyncConnection, table: Table) -> dict[str, Any]:
    """Return what the person can edit: the table, each column, the selection lists and hide."""
    reason = table_refusal(table)
    names = [c.name for c in table.columns]
    out: dict[str, Any] = {
        "editable": reason is None,
        "reason": reason,
        "can_hide": False,
        "owner_column": OWNER_COLUMNS.get(qname(table)),
        "columns": {},
    }
    if reason is not None:
        out["columns"] = {n: {"editable": False, "reason": reason, "choices": None} for n in names}
        return out
    owners = await changesets.owner_columns(conn, qname(table))
    if out["owner_column"] is None and owners:
        out["owner_column"] = sorted(owners)[0]
    regclass = sql.Identifier(table.schema, table.name).as_string(conn)
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(_CHECK_SQL, (regclass,))
        checks = await cur.fetchall()
        await cur.execute(_PRIV_SQL, (regclass,))
        privs = {r["col"]: r["can_update"] for r in await cur.fetchall()}
    choices: dict[str, list[str]] = {}
    for r in checks:
        parsed = parse_choices(r["def"])
        if parsed:
            choices[r["col"]] = parsed
    for n in names:
        why = column_refusal(table, n, owners)
        if why is None and not privs.get(n, False):
            why = "The explorer role has no write grant on this column."
        out["columns"][n] = {"editable": why is None, "reason": why, "choices": choices.get(n)}
    hide_cols = [c for c in ("hidden_at", "deleted_at") if table.column(c)]
    out["can_hide"] = bool(hide_cols) and all(privs.get(c, False) for c in hide_cols[:1])
    out["hide_column"] = hide_cols[0] if hide_cols else None
    return out


def _check_key(table: Table, key: Mapping[str, Any]) -> dict[str, Any]:
    if set(key) != set(table.primary_key):
        raise EditRefused("The key must name each primary key column and no other column.")
    return dict(key)


async def _check_owner(
    conn: AsyncConnection, table: Table, key: Mapping[str, Any], user_id: int, owners: frozenset[str]
) -> None:
    """Refuse the change when a person column of the row names the other person. Lock the row."""
    if not owners:
        return
    meta = await changesets.load_table_meta(conn, qname(table))
    where, params = changesets.key_where(meta, key)
    cols = sorted(owners)
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            sql.SQL("SELECT {} FROM {} WHERE {} FOR UPDATE").format(
                sql.SQL(", ").join(sql.Identifier(c) for c in cols),
                sql.Identifier(table.schema, table.name),
                where,
            ),
            params,
        )
        row = await cur.fetchone()
    if row is None:
        raise changesets.RowNotFound("The row does not exist.")
    if changesets.other_owner(row, owners, user_id):
        raise EditRefused("This row belongs to the other person. You can change only your own marks.")


async def _check_expected(
    conn: AsyncConnection, table: Table, key: Mapping[str, Any], expected: Mapping[str, Any]
) -> None:
    """Compare the shown values with the current values. Lock the row.

    The explorer routes send each value in the defang form (E-9). The client sends that form back as
    the shown value. Thus the check compares the defang form of both sides. A client that sends the
    stored form also matches, because defang gives the same text for both forms.
    """
    cols = [table.column(n) for n in expected]
    if any(c is None for c in cols):
        raise EditRefused("An expected value names a column that does not exist.")
    meta = await changesets.load_table_meta(conn, qname(table))
    where, params = changesets.key_where(meta, key)
    q = sql.SQL("SELECT {} FROM {} WHERE {} FOR UPDATE").format(
        sql.SQL(", ").join(
            sql.SQL("{} AS {}").format(_value_expr(c), sql.Identifier(c.name))  # type: ignore[union-attr]
            for c in cols
        ),
        sql.Identifier(table.schema, table.name),
        where,
    )
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(q, params)
        row = await cur.fetchone()
    if row is None:
        raise changesets.RowNotFound("The row does not exist.")
    now = jsonable_encoder(row)
    shown = jsonable_encoder(dict(expected))
    stale = sorted(n for n in expected if not _same(defang(now.get(n)), defang(shown.get(n))))
    if stale:
        raise EditConflict(stale)


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return float(a) == float(b)
    return a == b


async def edit_row(
    conn: AsyncConnection,
    table: Table,
    key: Mapping[str, Any],
    values: Mapping[str, Any],
    user_id: int,
    expected: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Change columns of one row as one change set. Return the change set id and the changed columns."""
    reason = table_refusal(table)
    if reason:
        raise EditRefused(reason)
    if not values:
        raise EditRefused("The edit has no value.")
    if len(values) > MAX_VALUES:
        raise EditRefused("The edit has too many values.")
    owners = await changesets.owner_columns(conn, qname(table))
    for n in values:
        why = column_refusal(table, n, owners)
        if why:
            raise EditRefused(f"The column {n!r} cannot be edited. {why}")
    key = _check_key(table, key)
    actor = changesets.user_actor(user_id)
    cs = changesets.create(conn, actor, "explorer", route="explorer.edit")
    async with conn.transaction():
        await _check_owner(conn, table, key, user_id, owners)
        if expected:
            await _check_expected(conn, table, key, expected)
        changed = await cs.update(qname(table), key, values, lock=True)
    return {
        "change_set_id": cs.id,
        "changed": sorted(changed),
    }


async def set_hidden(
    conn: AsyncConnection, table: Table, key: Mapping[str, Any], user_id: int, hide: bool
) -> dict[str, Any]:
    """Hide or show one row as one change set. Return the change set id (None when nothing changed)."""
    reason = table_refusal(table)
    if reason:
        raise EditRefused(reason)
    key = _check_key(table, key)
    owners = await changesets.owner_columns(conn, qname(table))
    actor = changesets.user_actor(user_id)
    cs = changesets.create(conn, actor, "explorer", route="explorer.hide" if hide else "explorer.unhide")
    async with conn.transaction():
        await _check_owner(conn, table, key, user_id, owners)
        done = await (cs.hide(qname(table), key) if hide else cs.unhide(qname(table), key))
    return {"change_set_id": cs.id, "changed": done}

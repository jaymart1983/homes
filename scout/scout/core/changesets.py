"""Change sets: create, apply and undo (PLAN.md sections 4.3 and 4.4, proposal-data-first.md 3.7 and 9.4).

A change set groups the changes of one action. One undo reverses the full change set.

Rules:
1. A change set writes only to the schema core. The tables core.submission and core.submission_item
   are refused, because the submission code owns them.
2. Each changed column writes one ops.audit_log row with the old value and the new value.
3. A change adds the changed columns to locked_fields (when lock is true) and sets field_source to the
   source of the actor. These two meta changes also get audit rows, so that an undo can reverse them.
4. A change set has no row in ops.change_set until its first write. An action that changes nothing
   leaves no empty change set.
5. "Hide" replaces "delete". An undo of an inserted row hides the row.
6. An undo restores each old value from the audit rows, in reverse order. The undo stops with
   UndoConflict when a later change replaced a value of the change set. The transaction then rolls back.

Each function uses the connection of the caller. The caller owns the transaction. The functions that
need one transaction (apply, undo) open a transaction or a savepoint.

Values are JSON values. PostgreSQL converts them to the column type with jsonb_populate_record.
The audit log stores the values as to_jsonb output.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection, sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

ORIGINS = frozenset({"ui", "explorer", "mcp", "parser", "agent", "migration"})
WRITABLE_SCHEMAS = frozenset({"core"})
REFUSED_TABLES = frozenset({"core.submission", "core.submission_item"})

# Actor text of PLAN.md section 4.3.
AI_CLIENTS = ("claude", "gemini", "mcp_other", "scout_chat", "scout_parser", "claude-task")
ACTOR_RE = re.compile(
    r"^(user:[1-9][0-9]{0,9}"
    r"|ai:[1-9][0-9]{0,9}:(?:claude|gemini|mcp_other|scout_chat|scout_parser|claude-task)"
    r"|connector:[a-z0-9][a-z0-9_-]{0,63}"
    r"|migration:[a-z0-9][a-z0-9_-]{0,63})$"
)
_TABLE_RE = re.compile(r"^([a-z_][a-z0-9_]{0,62})\.([a-z_][a-z0-9_]{0,62})$")

# The source of the actor, for field_source and for the source_id of an inserted row (core.source slugs).
_AI_SOURCE = {
    "claude": "ai-claude",
    "gemini": "ai-gemini",
    "mcp_other": "ai-mcp-other",
    "scout_chat": "ai-scout",
    "scout_parser": "ai-scout",
    "claude-task": "ai-agent",
}

# Meta columns. A change sets them. An undo reverses them as a delta, not as a value.
LOCK_COLUMN = "locked_fields"
SOURCE_COLUMN = "field_source"
META_COLUMNS = frozenset({LOCK_COLUMN, SOURCE_COLUMN})
# Bookkeeping columns. A change sets them with no audit row.
_BOOK_COLUMNS = frozenset({"updated_at", "updated_by"})
# Tables with no hidden_at column that hide a row with a status value: table -> (column, value, actor column).
# An undo of an inserted row sets this value (SUB-01: a note that the submission parser wrote).
STATUS_HIDE: dict[str, tuple[str, str, str]] = {"core.scouting_note": ("status", "archived", "archived_by")}
# Columns that the caller cannot set with update(). Provenance columns change only through this module.
PROTECTED_COLUMNS = frozenset(
    {
        "source_id",
        "first_seen_at",
        "last_seen_at",
        "last_run_id",
        "created_at",
        "updated_at",
        "created_by",
        "updated_by",
        "field_source",
        "locked_fields",
        "hidden_at",
        "hidden_by",
        "deleted_at",
    }
)
_NO_VALUE_TYPES = frozenset({"geometry", "geography", "bytea"})

MAX_COLUMNS_PER_CHANGE = 100


class ChangeSetError(Exception):
    """Base class of the change set errors. The message is safe to show to a person."""


class ChangeRefused(ChangeSetError):
    """The change is not permitted: a wrong table, column, actor or value."""


class RowNotFound(ChangeSetError):
    """The target row does not exist."""


class ValueConflict(ChangeSetError):
    """The current value is not the expected value. Another change came first."""

    def __init__(self, message: str, fields: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.fields = list(fields)


class ChangeSetNotFound(ChangeSetError):
    """The change set does not exist."""


class AlreadyUndone(ChangeSetError):
    """The change set was undone before."""


class UndoConflict(ChangeSetError):
    """A later change replaced a value of the change set. The undo stops and changes nothing."""

    def __init__(self, conflicts: Sequence[dict[str, Any]]) -> None:
        super().__init__("A later change replaced a value of this change set. Undo the later change first.")
        self.conflicts = list(conflicts)


class NotOwner(ChangeSetError):
    """The change set changes a row that belongs to the other person."""


# Person rows ------------------------------------------------------------------------------------

# Rows of these tables belong to one person. A person can change only his or her own rows.
# owner_columns() also finds each other core column with a foreign key to auth.app_user(id).
OWNER_COLUMNS: dict[str, str] = {
    "core.note": "author_user_id",
    "core.scouting_note": "author_user_id",
    "core.saved_search": "user_id",
}

# The lookup joins by name. A cast to regclass needs USAGE on the schema auth, and scout_explorer has none.
_OWNER_FK_SQL = """
SELECT a.attname
  FROM pg_constraint con
  JOIN pg_class c ON c.oid = con.conrelid
  JOIN pg_namespace n ON n.oid = c.relnamespace
  JOIN pg_class rc ON rc.oid = con.confrelid
  JOIN pg_namespace rn ON rn.oid = rc.relnamespace
  JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = con.conkey[1]
 WHERE con.contype = 'f' AND cardinality(con.conkey) = 1
   AND n.nspname = %s AND c.relname = %s
   AND rn.nspname = 'auth' AND rc.relname = 'app_user'
"""


async def owner_columns(conn: AsyncConnection, qname: str) -> frozenset[str]:
    """Return the person columns of a table: OWNER_COLUMNS and each foreign key column to auth.app_user."""
    schema, name = split_table(qname)
    cur = await conn.execute(_OWNER_FK_SQL, (schema, name))
    found = {str(r[0]) for r in await cur.fetchall()}
    static = OWNER_COLUMNS.get(qname)
    if static:
        found.add(static)
    return frozenset(found)


def other_owner(row: Mapping[str, Any], columns: frozenset[str], user_id: int) -> bool:
    """Return True when a person column of the row names a person other than user_id.

    A null person column means that the row is shared. Each person can change a shared row.
    """
    return any(row.get(c) is not None and row.get(c) != user_id for c in columns)


# Table metadata ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class ColumnMeta:
    name: str
    type: str
    base_type: str
    generated: bool
    identity: bool


@dataclass
class TableMeta:
    schema: str
    name: str
    columns: dict[str, ColumnMeta] = field(default_factory=dict)
    primary_key: list[str] = field(default_factory=list)

    @property
    def qname(self) -> str:
        return f"{self.schema}.{self.name}"

    @property
    def ident(self) -> sql.Composable:
        return sql.Identifier(self.schema, self.name)

    def has(self, column: str) -> bool:
        return column in self.columns

    @property
    def hide_columns(self) -> list[str]:
        """Return the columns that hide a row: hidden_at and hidden_by, or deleted_at."""
        if self.has("hidden_at"):
            return ["hidden_at", "hidden_by"] if self.has("hidden_by") else ["hidden_at"]
        if self.has("deleted_at"):
            return ["deleted_at"]
        return []


_META_SQL = """
SELECT a.attname AS name, format_type(a.atttypid, a.atttypmod) AS type,
       coalesce(et.typname, t.typname) AS base_type,
       a.attgenerated <> '' AS generated, a.attidentity <> '' AS identity,
       (SELECT array_position(i.indkey::int2[], a.attnum)
          FROM pg_index i WHERE i.indrelid = c.oid AND i.indisprimary) AS pk_pos
  FROM pg_class c
  JOIN pg_namespace n ON n.oid = c.relnamespace
  JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
  JOIN pg_type t ON t.oid = a.atttypid
  LEFT JOIN pg_type et ON et.oid = t.typelem AND t.typcategory = 'A'
 WHERE n.nspname = %s AND c.relname = %s AND c.relkind IN ('r', 'p')
 ORDER BY a.attnum
"""


def split_table(qname: str) -> tuple[str, str]:
    """Split "schema.table". Raise ChangeRefused for a bad name or a table outside the schema core."""
    m = _TABLE_RE.match(qname or "")
    if not m:
        raise ChangeRefused("The table name must have the form schema.table.")
    if m.group(1) not in WRITABLE_SCHEMAS:
        raise ChangeRefused(f"A change set can change only the schema core, not {m.group(1)!r}.")
    if qname in REFUSED_TABLES:
        raise ChangeRefused(f"A change set cannot change {qname}.")
    return m.group(1), m.group(2)


async def load_table_meta(conn: AsyncConnection, qname: str) -> TableMeta:
    """Read the columns and the primary key of one table in the schema core."""
    schema, name = split_table(qname)
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(_META_SQL, (schema, name))
        rows = await cur.fetchall()
    if not rows:
        raise ChangeRefused(f"The table {qname} does not exist.")
    meta = TableMeta(schema, name)
    pk: list[tuple[int, str]] = []
    for r in rows:
        meta.columns[r["name"]] = ColumnMeta(
            r["name"], r["type"], r["base_type"], r["generated"], r["identity"]
        )
        if r["pk_pos"] is not None:
            pk.append((r["pk_pos"], r["name"]))
    meta.primary_key = [n for _, n in sorted(pk)]
    if not meta.primary_key:
        raise ChangeRefused(f"The table {qname} has no primary key. A change set needs a key.")
    return meta


# Keys -------------------------------------------------------------------------------------------


def key_where(
    meta: TableMeta, key: Mapping[str, Any], alias: str | None = None
) -> tuple[sql.Composable, list]:
    """Return a WHERE condition and its parameters for the primary key of the table."""
    if set(key) != set(meta.primary_key):
        raise ChangeRefused(
            f"The key must have exactly the primary key columns of {meta.qname}: "
            f"{', '.join(meta.primary_key)}."
        )
    parts: list[sql.Composable] = []
    params: list[Any] = []
    for col in meta.primary_key:
        value = key[col]
        if value is None or isinstance(value, (dict, list, bool)):
            raise ChangeRefused(f"The key value of {col!r} is not valid.")
        ident = sql.Identifier(alias, col) if alias else sql.Identifier(col)
        # The type text comes from format_type() in the system catalog, not from the request.
        parts.append(sql.SQL("{} = %s::{}").format(ident, sql.SQL(meta.columns[col].type)))  # type: ignore[arg-type]
        params.append(str(value))
    return sql.SQL(" AND ").join(parts), params


def row_id_text(meta: TableMeta, row: Mapping[str, Any]) -> str:
    """Return the audit row_id: the key value as text, or a JSON object for a key of more columns."""
    if len(meta.primary_key) == 1:
        return _as_text(row[meta.primary_key[0]])
    return json.dumps({c: _as_text(row[c]) for c in meta.primary_key}, sort_keys=True, separators=(",", ":"))


def key_from_row_id(meta: TableMeta, row_id: str) -> dict[str, Any]:
    """Return the key of an audit row_id."""
    if len(meta.primary_key) == 1:
        return {meta.primary_key[0]: row_id}
    try:
        value = json.loads(row_id)
    except ValueError:
        raise ChangeRefused("The audit row id is not valid.") from None
    if not isinstance(value, dict):
        raise ChangeRefused("The audit row id is not valid.")
    return value


def _as_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value)


# Actor ------------------------------------------------------------------------------------------


def check_actor(actor: str) -> str:
    """Return the actor text. Raise ChangeRefused when it does not have a form of PLAN.md section 4.3."""
    if not isinstance(actor, str) or not ACTOR_RE.match(actor):
        raise ChangeRefused("The actor text is not valid.")
    return actor


def user_actor(user_id: int) -> str:
    """Return the actor text of a person."""
    if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id <= 0:
        raise ChangeRefused("The user id is not valid.")
    return f"user:{user_id}"


def is_ai_actor(actor: str | None) -> bool:
    """Return True for an AI actor (ai:<user id>:<client>). The UI shows the "AI added" mark for it."""
    return bool(actor) and str(actor).startswith("ai:")


def source_slug(actor: str) -> str | None:
    """Return the core.source slug of the actor, or None for a connector or a migration."""
    if actor.startswith("user:"):
        return "user"
    if actor.startswith("ai:"):
        return _AI_SOURCE.get(actor.rsplit(":", 1)[-1])
    return None


# Change set -------------------------------------------------------------------------------------


@dataclass
class ChangeSet:
    """One change set. Create it with create(). The row in ops.change_set starts at the first write."""

    conn: AsyncConnection
    actor: str
    origin: str
    route: str | None = None
    submission_id: int | None = None
    mcp_call_id: int | None = None
    id: int | None = None
    audit_rows: int = 0
    _meta: dict[str, TableMeta] = field(default_factory=dict)
    _source_id: int | None = None

    @property
    def channel(self) -> str:
        # Each origin is also an audit channel.
        return self.origin

    async def meta(self, qname: str) -> TableMeta:
        if qname not in self._meta:
            self._meta[qname] = await load_table_meta(self.conn, qname)
        return self._meta[qname]

    async def ensure(self) -> int:
        """Write the ops.change_set row when it does not exist. Return its id."""
        if self.id is None:
            cur = await self.conn.execute(
                "INSERT INTO ops.change_set (actor, origin, submission_id) VALUES (%s, %s, %s) RETURNING id",
                (self.actor, self.origin, self.submission_id),
            )
            row = await cur.fetchone()
            assert row is not None
            self.id = int(row[0])
        return self.id

    async def source_id(self) -> int | None:
        """Return the core.source id of the actor."""
        if self._source_id is None:
            slug = source_slug(self.actor)
            if slug is None:
                return None
            cur = await self.conn.execute("SELECT id FROM core.source WHERE slug = %s", (slug,))
            row = await cur.fetchone()
            if row is None:
                raise ChangeRefused(f"The source {slug!r} does not exist in core.source.")
            self._source_id = int(row[0])
        return self._source_id

    async def _audit(self, rows: Iterable[tuple[str, str, str, str | None, Any, Any]]) -> None:
        """Write audit rows: (table, row_id, action, field, old_value, new_value)."""
        cs_id = await self.ensure()
        data = [
            (
                self.actor,
                self.channel,
                self.route,
                t,
                rid,
                action,
                fld,
                None if old is None else Jsonb(old),
                None if new is None else Jsonb(new),
                cs_id,
                self.mcp_call_id,
            )
            for (t, rid, action, fld, old, new) in rows
        ]
        if not data:
            return
        async with self.conn.cursor() as cur:
            await cur.executemany(
                "INSERT INTO ops.audit_log (actor, channel, route, table_name, row_id, action, field,"
                " old_value, new_value, change_set_id, mcp_call_id)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                data,
            )
        self.audit_rows += len(data)

    async def _lock_row(self, meta: TableMeta, key: Mapping[str, Any]) -> dict[str, Any]:
        where, params = key_where(meta, key, "t")
        q = sql.SQL("SELECT to_jsonb(t) AS row FROM {} AS t WHERE {} FOR UPDATE").format(meta.ident, where)
        cur = await self.conn.execute(q, params)
        found = await cur.fetchone()
        if found is None:
            raise RowNotFound(f"The row does not exist in {meta.qname}.")
        return found[0]

    async def _normalize(self, meta: TableMeta, values: Mapping[str, Any]) -> dict[str, Any]:
        """Return the values in the to_jsonb form of PostgreSQL. A bad value raises a database error."""
        q = sql.SQL("SELECT to_jsonb(r) FROM jsonb_populate_record(NULL::{}, %s) AS r").format(meta.ident)
        cur = await self.conn.execute(q, (Jsonb(dict(values)),))
        row = await cur.fetchone()
        assert row is not None
        return {k: row[0].get(k) for k in values}

    def _check_columns(self, meta: TableMeta, columns: Iterable[str], *, insert: bool = False) -> None:
        cols = list(columns)
        if len(cols) > MAX_COLUMNS_PER_CHANGE:
            raise ChangeRefused("The change has too many columns.")
        for col in cols:
            c = meta.columns.get(col)
            if c is None:
                raise ChangeRefused(f"The column {col!r} does not exist in {meta.qname}.")
            if c.generated or c.identity:
                raise ChangeRefused(f"The column {col!r} is generated. Nobody can set it.")
            if not insert and col in meta.primary_key:
                raise ChangeRefused(f"The key column {col!r} cannot change.")
            if not insert and col in PROTECTED_COLUMNS:
                raise ChangeRefused(f"The column {col!r} is a provenance column. A change cannot set it.")
            if not insert and c.base_type in _NO_VALUE_TYPES:
                raise ChangeRefused(
                    f"The column {col!r} has the type {c.base_type}. A change cannot set it here."
                )

    async def update(
        self,
        table: str,
        key: Mapping[str, Any],
        values: Mapping[str, Any],
        *,
        lock: bool = True,
        expected: Mapping[str, Any] | None = None,
    ) -> dict[str, tuple[Any, Any]]:
        """Change columns of one row. Return {column: (old, new)} for each changed column.

        expected holds the to_jsonb values that the caller read.
        A different current value raises ValueConflict.
        A value that is equal to the current value is not a change.
        """
        meta = await self.meta(table)
        self._check_columns(meta, values)
        if not values:
            return {}
        current = await self._lock_row(meta, key)
        if expected:
            self._check_columns(meta, expected)
            wanted = await self._normalize(meta, expected)
            stale = [c for c, v in wanted.items() if current.get(c) != v]
            if stale:
                raise ValueConflict(
                    "The row changed after it was read: " + ", ".join(sorted(stale)) + ".", stale
                )
        new = await self._normalize(meta, values)
        changed = {c: (current.get(c), v) for c, v in new.items() if current.get(c) != v}
        if not changed:
            return {}

        sets: list[sql.Composable] = [
            sql.SQL("{} = r.{}").format(sql.Identifier(c), sql.Identifier(c)) for c in changed
        ]
        params: list[Any] = []
        meta_rows: list[tuple[str, Any, Any]] = []
        if lock and meta.has(LOCK_COLUMN):
            old_locks = list(current.get(LOCK_COLUMN) or [])
            new_locks = sorted(set(old_locks) | set(changed))
            if new_locks != sorted(old_locks):
                sets.append(sql.SQL("{} = %s::text[]").format(sql.Identifier(LOCK_COLUMN)))
                params.append(new_locks)
                meta_rows.append((LOCK_COLUMN, old_locks, new_locks))
        src = await self.source_id() if meta.has(SOURCE_COLUMN) else None
        if src is not None:
            old_src = dict(current.get(SOURCE_COLUMN) or {})
            new_src = dict(old_src)
            for c in changed:
                new_src[c] = src
            if new_src != old_src:
                sets.append(sql.SQL("{} = %s").format(sql.Identifier(SOURCE_COLUMN)))
                params.append(Jsonb(new_src))
                meta_rows.append((SOURCE_COLUMN, old_src, new_src))
        sets.extend(self._book_sets(meta))
        params.extend(self._book_params(meta))

        where, wparams = key_where(meta, key, "t")
        q = sql.SQL("UPDATE {} AS t SET {} FROM jsonb_populate_record(NULL::{}, %s) AS r WHERE {}").format(
            meta.ident, sql.SQL(", ").join(sets), meta.ident, where
        )
        await self.conn.execute(q, [*params, Jsonb({c: values[c] for c in changed}), *wparams])

        rid = row_id_text(meta, current)
        rows = [(meta.qname, rid, "update", c, old, new) for c, (old, new) in changed.items()]
        rows += [(meta.qname, rid, "update", c, old, new) for c, old, new in meta_rows]
        await self._audit(rows)
        return changed

    def _book_sets(self, meta: TableMeta) -> list[sql.Composable]:
        out: list[sql.Composable] = []
        if meta.has("updated_at"):
            out.append(sql.SQL("updated_at = now()"))
        if meta.has("updated_by"):
            out.append(sql.SQL("updated_by = %s"))
        return out

    def _book_params(self, meta: TableMeta) -> list[Any]:
        return [self.actor] if meta.has("updated_by") else []

    async def insert(self, table: str, values: Mapping[str, Any]) -> dict[str, Any]:
        """Insert one row. Return the key of the new row.

        The function sets source_id (when not given), created_by and updated_by from the actor.
        A geometry value is EWKT text, for example "SRID=4326;POINT(-111.9 40.7)".
        """
        meta = await self.meta(table)
        vals = dict(values)
        for col in ("created_by", "updated_by", "hidden_at", "hidden_by", "deleted_at", LOCK_COLUMN):
            if col in vals:
                raise ChangeRefused(f"The column {col!r} cannot be set on an insert.")
        self._check_columns(meta, vals, insert=True)
        if meta.has("source_id") and "source_id" not in vals:
            src = await self.source_id()
            if src is None:
                raise ChangeRefused("The actor has no source. Give source_id.")
            vals["source_id"] = src
        for col in ("created_by", "updated_by"):
            if meta.has(col):
                vals[col] = self.actor
        if meta.has(SOURCE_COLUMN) and SOURCE_COLUMN not in vals and "source_id" in vals:
            vals[SOURCE_COLUMN] = {c: vals["source_id"] for c in values if c not in PROTECTED_COLUMNS}
        cols = list(vals)
        q = sql.SQL(
            "INSERT INTO {} AS t ({}) SELECT {} FROM jsonb_populate_record(NULL::{}, %s) AS r"
            " RETURNING to_jsonb(t)"
        ).format(
            meta.ident,
            sql.SQL(", ").join(sql.Identifier(c) for c in cols),
            sql.SQL(", ").join(sql.Identifier("r", c) for c in cols),
            meta.ident,
        )
        cur = await self.conn.execute(q, (Jsonb(vals),))
        row = await cur.fetchone()
        assert row is not None
        new_row = row[0]
        await self._audit([(meta.qname, row_id_text(meta, new_row), "insert", None, None, new_row)])
        return {c: new_row[c] for c in meta.primary_key}

    async def hide(self, table: str, key: Mapping[str, Any]) -> bool:
        """Hide one row. Return False when the row was hidden before."""
        return await self._set_hidden(table, key, True)

    async def unhide(self, table: str, key: Mapping[str, Any]) -> bool:
        """Show a hidden row again. Return False when the row was not hidden."""
        return await self._set_hidden(table, key, False)

    async def _set_hidden(self, table: str, key: Mapping[str, Any], hide: bool) -> bool:
        meta = await self.meta(table)
        cols = meta.hide_columns
        if not cols:
            raise ChangeRefused(f"The table {meta.qname} has no hidden_at column. Its rows cannot be hidden.")
        current = await self._lock_row(meta, key)
        is_hidden = current.get(cols[0]) is not None
        if is_hidden == hide:
            return False
        old = {c: current.get(c) for c in cols}
        sets: list[sql.Composable] = []
        params: list[Any] = []
        for c in cols:
            if c == "hidden_by":
                sets.append(sql.SQL("hidden_by = %s"))
                params.append(self.actor if hide else None)
            else:
                sets.append(
                    sql.SQL("{} = {}").format(sql.Identifier(c), sql.SQL("now()" if hide else "NULL"))
                )
        where, wparams = key_where(meta, key, "t")
        q = sql.SQL("UPDATE {} AS t SET {} WHERE {} RETURNING to_jsonb(t)").format(
            meta.ident, sql.SQL(", ").join(sets), where
        )
        cur = await self.conn.execute(q, [*params, *wparams])
        row = await cur.fetchone()
        assert row is not None
        new = {c: row[0].get(c) for c in cols}
        await self._audit(
            [(meta.qname, row_id_text(meta, current), "hide" if hide else "unhide", None, old, new)]
        )
        return True


def create(
    conn: AsyncConnection,
    actor: str,
    origin: str,
    *,
    route: str | None = None,
    submission_id: int | None = None,
    mcp_call_id: int | None = None,
) -> ChangeSet:
    """Return a new change set. The ops.change_set row starts at the first write."""
    check_actor(actor)
    if origin not in ORIGINS:
        raise ChangeRefused(f"The origin {origin!r} is not known.")
    if route is not None and len(route) > 200:
        raise ChangeRefused("The route text is too long.")
    return ChangeSet(conn, actor, origin, route=route, submission_id=submission_id, mcp_call_id=mcp_call_id)


# Apply a list of changes as one change set ------------------------------------------------------


@dataclass(frozen=True)
class Update:
    table: str
    key: Mapping[str, Any]
    values: Mapping[str, Any]
    lock: bool = True
    expected: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class Insert:
    table: str
    values: Mapping[str, Any]


@dataclass(frozen=True)
class Hide:
    table: str
    key: Mapping[str, Any]


@dataclass(frozen=True)
class Unhide:
    table: str
    key: Mapping[str, Any]


Change = Update | Insert | Hide | Unhide


async def apply(
    conn: AsyncConnection,
    actor: str,
    origin: str,
    changes: Sequence[Change],
    *,
    route: str | None = None,
    submission_id: int | None = None,
    mcp_call_id: int | None = None,
) -> ChangeSet:
    """Apply each change in one transaction as one change set. Return the change set.

    An error in one change rolls back all changes. The change set id is None when nothing changed.
    """
    cs = create(conn, actor, origin, route=route, submission_id=submission_id, mcp_call_id=mcp_call_id)
    async with conn.transaction():
        for ch in changes:
            if isinstance(ch, Update):
                await cs.update(ch.table, ch.key, ch.values, lock=ch.lock, expected=ch.expected)
            elif isinstance(ch, Insert):
                await cs.insert(ch.table, ch.values)
            elif isinstance(ch, Hide):
                await cs.hide(ch.table, ch.key)
            elif isinstance(ch, Unhide):
                await cs.unhide(ch.table, ch.key)
            else:  # pragma: no cover - the type union is closed.
                raise ChangeRefused("The change type is not known.")
    return cs


# Undo -------------------------------------------------------------------------------------------


@dataclass
class UndoResult:
    change_set_id: int
    restored: int
    undone_at: datetime


async def undo(
    conn: AsyncConnection,
    change_set_id: int,
    actor: str,
    *,
    channel: str = "ui",
    route: str = "changeset.undo",
    user_id: int | None = None,
) -> UndoResult:
    """Undo one change set in one transaction.

    The function restores each old value from the audit rows in reverse order, hides each inserted row
    and reverses each hide and unhide. Each restore writes an audit row with the action undo.
    Each table row gets one UPDATE statement with all its restored values.
    When user_id is set, a row that belongs to the other person stops the undo with NotOwner.
    The check uses the person columns of owner_columns() and the locked current row.
    """
    check_actor(actor)
    async with conn.transaction():
        cur = await conn.execute(
            "SELECT id, undone_at FROM ops.change_set WHERE id = %s FOR UPDATE", (change_set_id,)
        )
        cs_row = await cur.fetchone()
        if cs_row is None:
            raise ChangeSetNotFound(f"The change set {change_set_id} does not exist.")
        if cs_row[1] is not None:
            raise AlreadyUndone(f"The change set {change_set_id} was undone before.")
        async with conn.cursor(row_factory=dict_row) as c:
            await c.execute(
                "SELECT id, table_name, row_id, action, field, old_value, new_value FROM ops.audit_log"
                " WHERE change_set_id = %s AND action IN ('insert', 'update', 'hide', 'unhide')"
                " ORDER BY id DESC",
                (change_set_id,),
            )
            audit = await c.fetchall()

        metas: dict[str, TableMeta] = {}
        owners: dict[str, frozenset[str]] = {}
        conflicts: list[dict[str, Any]] = []
        # Planned writes: (meta, key, row_id, {column: value}, undo audit rows).
        plans: list[
            tuple[TableMeta, dict[str, Any], str, dict[str, Any], list[tuple[str | None, Any, Any]]]
        ] = []
        # The current state of each row, with the planned writes applied in order.
        state: dict[tuple[str, str], dict[str, Any]] = {}

        for a in audit:
            qname = a["table_name"]
            if qname not in metas:
                metas[qname] = await load_table_meta(conn, qname)
            meta = metas[qname]
            key = key_from_row_id(meta, a["row_id"])
            skey = (qname, a["row_id"])
            if skey not in state:
                where, params = key_where(meta, key, "t")
                rcur = await conn.execute(
                    sql.SQL("SELECT to_jsonb(t) FROM {} AS t WHERE {} FOR UPDATE").format(meta.ident, where),
                    params,
                )
                found = await rcur.fetchone()
                if found is None:
                    conflicts.append(
                        {"table": qname, "row_id": a["row_id"], "field": None, "reason": "row_gone"}
                    )
                    continue
                if user_id is not None:
                    if qname not in owners:
                        owners[qname] = await owner_columns(conn, qname)
                    if other_owner(found[0], owners[qname], user_id):
                        raise NotOwner("This change set changes the other person's marks.")
                state[skey] = found[0]
            cur_row = state[skey]
            writes: dict[str, Any] = {}
            notes: list[tuple[str | None, Any, Any]] = []
            action, fld = a["action"], a["field"]

            if action == "update" and fld == LOCK_COLUMN:
                old, new = set(a["old_value"] or []), set(a["new_value"] or [])
                now_locks = list(cur_row.get(LOCK_COLUMN) or [])
                restored = sorted((set(now_locks) - (new - old)) | (old - new))
                if restored != sorted(now_locks):
                    writes[LOCK_COLUMN] = restored
                    notes.append((LOCK_COLUMN, now_locks, restored))
            elif action == "update" and fld == SOURCE_COLUMN:
                old, new = dict(a["old_value"] or {}), dict(a["new_value"] or {})
                now_src = dict(cur_row.get(SOURCE_COLUMN) or {})
                restored_src = dict(now_src)
                for k in set(old) | set(new):
                    if old.get(k) != new.get(k) and now_src.get(k) == new.get(k):
                        if k in old:
                            restored_src[k] = old[k]
                        else:
                            restored_src.pop(k, None)
                if restored_src != now_src:
                    writes[SOURCE_COLUMN] = restored_src
                    notes.append((SOURCE_COLUMN, now_src, restored_src))
            elif action == "update":
                if fld not in meta.columns:
                    conflicts.append(
                        {"table": qname, "row_id": a["row_id"], "field": fld, "reason": "column_gone"}
                    )
                    continue
                if cur_row.get(fld) != a["new_value"]:
                    conflicts.append(
                        {"table": qname, "row_id": a["row_id"], "field": fld, "reason": "changed_later"}
                    )
                    continue
                writes[fld] = a["old_value"]
                notes.append((fld, cur_row.get(fld), a["old_value"]))
            elif action == "insert":
                cols = meta.hide_columns
                status_hide = STATUS_HIDE.get(qname)
                if not cols and status_hide is not None:
                    # SUB-01: this table hides a row with a status value. The undo archives the row.
                    col, value, by_col = status_hide
                    if cur_row.get(col) != value:
                        new_vals = {col: value, by_col: actor}
                        writes.update(new_vals)
                        notes.append((None, {col: cur_row.get(col)}, {col: value}))
                    if writes:
                        cur_row.update(writes)
                        plans.append((meta, key, a["row_id"], writes, notes))
                    continue
                if not cols:
                    conflicts.append(
                        {"table": qname, "row_id": a["row_id"], "field": None, "reason": "cannot_hide"}
                    )
                    continue
                if cur_row.get(cols[0]) is None:
                    hidden = await _now_json(conn)
                    new_vals = {c: (actor if c == "hidden_by" else hidden) for c in cols}
                    writes.update(new_vals)
                    notes.append((None, {c: cur_row.get(c) for c in cols}, new_vals))
            else:  # hide or unhide
                old, new = dict(a["old_value"] or {}), dict(a["new_value"] or {})
                now_vals = {c: cur_row.get(c) for c in new}
                if now_vals != new:
                    conflicts.append(
                        {"table": qname, "row_id": a["row_id"], "field": None, "reason": "changed_later"}
                    )
                    continue
                writes.update(old)
                notes.append((None, now_vals, old))

            if writes:
                cur_row.update(writes)
                plans.append((meta, key, a["row_id"], writes, notes))

        if conflicts:
            raise UndoConflict(conflicts)

        # Merge the planned writes of one row into one UPDATE statement. A table check can link
        # two columns, for example status_user and status_user_by of core.place. One UPDATE for each
        # audit row breaks such a check between the statements. The plans are in undo order, so a
        # later plan has the older value of a column and replaces the value of an earlier plan.
        merged: dict[tuple[str, str], int] = {}
        row_plans: list[
            tuple[TableMeta, dict[str, Any], str, dict[str, Any], list[tuple[str | None, Any, Any]]]
        ] = []
        for meta, key, rid, writes, notes in plans:
            at = merged.get((meta.qname, rid))
            if at is None:
                merged[(meta.qname, rid)] = len(row_plans)
                row_plans.append((meta, key, rid, dict(writes), list(notes)))
            else:
                row_plans[at][3].update(writes)
                row_plans[at][4].extend(notes)

        for meta, key, _rid, writes, _notes in row_plans:
            sets = [sql.SQL("{} = r.{}").format(sql.Identifier(c), sql.Identifier(c)) for c in writes]
            params: list[Any] = []
            if meta.has("updated_at"):
                sets.append(sql.SQL("updated_at = now()"))
            if meta.has("updated_by"):
                sets.append(sql.SQL("updated_by = %s"))
                params.append(actor)
            where, wparams = key_where(meta, key, "t")
            await conn.execute(
                sql.SQL(
                    "UPDATE {} AS t SET {} FROM jsonb_populate_record(NULL::{}, %s) AS r WHERE {}"
                ).format(meta.ident, sql.SQL(", ").join(sets), meta.ident, where),
                [*params, Jsonb(writes), *wparams],
            )
        restored_count = 0
        log_rows: list[tuple] = []
        for meta, _key, rid, _writes, notes in plans:
            restored_count += sum(1 for f, _, _ in notes if f not in META_COLUMNS)
            for f, old, new in notes:
                log_rows.append(
                    (
                        actor,
                        channel,
                        route,
                        meta.qname,
                        rid,
                        "undo",
                        f,
                        None if old is None else Jsonb(old),
                        None if new is None else Jsonb(new),
                        change_set_id,
                    )
                )
        if log_rows:
            async with conn.cursor() as c:
                await c.executemany(
                    "INSERT INTO ops.audit_log (actor, channel, route, table_name, row_id, action, field,"
                    " old_value, new_value, change_set_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    log_rows,
                )
        cur = await conn.execute(
            "UPDATE ops.change_set SET undone_at = now(), undone_by = %s WHERE id = %s RETURNING undone_at",
            (actor, change_set_id),
        )
        done = await cur.fetchone()
        assert done is not None
    return UndoResult(change_set_id, restored_count, done[0])


async def _now_json(conn: AsyncConnection) -> Any:
    cur = await conn.execute("SELECT to_jsonb(now())")
    row = await cur.fetchone()
    assert row is not None
    return row[0]


# Read -------------------------------------------------------------------------------------------

_LIST_SQL = """
SELECT cs.id, cs.actor, cs.origin, cs.submission_id, cs.created_at, cs.undone_at, cs.undone_by,
       count(a.id) FILTER (WHERE a.action <> 'undo'
                           AND (a.field IS NULL OR a.field NOT IN ('locked_fields', 'field_source')))
         AS change_count,
       coalesce(array_agg(DISTINCT a.table_name) FILTER (WHERE a.id IS NOT NULL), '{}') AS tables
  FROM ops.change_set cs
  LEFT JOIN ops.audit_log a ON a.change_set_id = cs.id
 WHERE (%(before)s::bigint IS NULL OR cs.id < %(before)s::bigint)
   AND (%(actor)s::text IS NULL OR cs.actor = %(actor)s::text)
 GROUP BY cs.id
 ORDER BY cs.id DESC
 LIMIT %(limit)s
"""

_CHANGES_SQL = """
SELECT id, at, actor, channel, route, table_name, row_id, action, field, old_value, new_value
  FROM ops.audit_log
 WHERE change_set_id = %s
 ORDER BY id
 LIMIT %s
"""


async def list_recent(
    conn: AsyncConnection, *, limit: int = 50, before: int | None = None, actor: str | None = None
) -> list[dict[str, Any]]:
    """Return the newest change sets with the count of changed values and the changed tables."""
    limit = max(1, min(int(limit), 200))
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(_LIST_SQL, {"before": before, "actor": actor, "limit": limit})
        rows = await cur.fetchall()
    for r in rows:
        r["tables"] = sorted(r["tables"] or [])
        r["ai"] = is_ai_actor(r["actor"])
    return rows


async def get_changes(conn: AsyncConnection, change_set_id: int, *, limit: int = 500) -> list[dict[str, Any]]:
    """Return the audit rows of one change set, the undo rows included."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(_CHANGES_SQL, (change_set_id, max(1, min(limit, 2000))))
        return await cur.fetchall()


async def get_change_set(conn: AsyncConnection, change_set_id: int) -> dict[str, Any] | None:
    """Return one change set row, or None."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "SELECT id, actor, origin, submission_id, created_at, undone_at, undone_by"
            " FROM ops.change_set WHERE id = %s",
            (change_set_id,),
        )
        row = await cur.fetchone()
    if row is not None:
        row["ai"] = is_ai_actor(row["actor"])
    return row


async def row_history(
    conn: AsyncConnection, table: str, row_id: str, *, limit: int = 100
) -> list[dict[str, Any]]:
    """Return the audit rows of one row, newest first."""
    if not _TABLE_RE.match(table or ""):
        raise ChangeRefused("The table name must have the form schema.table.")
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "SELECT id, at, actor, channel, route, action, field, old_value, new_value, change_set_id"
            " FROM ops.audit_log WHERE table_name = %s AND row_id = %s ORDER BY id DESC LIMIT %s",
            (table, row_id, max(1, min(limit, 500))),
        )
        return await cur.fetchall()

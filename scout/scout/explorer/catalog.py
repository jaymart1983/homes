"""Explorer catalog from the Postgres system catalog (proposal-data-first.md section 9.4).

The explorer reads with the role scout_explorer. The catalog shows only the schemas core, raw, jobs,
ops and ref. The schema auth is never visible. A table or a column that the role cannot read is not
in the catalog. ops.table_meta can hide more columns.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from psycopg import AsyncConnection
from psycopg.rows import dict_row

VISIBLE_SCHEMAS = ("core", "raw", "jobs", "ops", "ref")
HIDDEN_SCHEMAS = frozenset({"auth", "public", "legacy", "information_schema", "pg_catalog", "pg_toast"})

# Type names that cannot be sorted or compared with a typed filter.
_UNSORTABLE = frozenset({"json", "jsonb", "geometry", "geography", "bytea", "xml", "tsvector", "box2d"})


@dataclass
class Column:
    name: str
    type: str
    base_type: str
    category: str
    not_null: bool
    comment: str | None
    generated: bool
    is_array: bool

    @property
    def kind(self) -> str:
        """Return a simple kind for the UI and for the query builder."""
        if self.is_array:
            return "array"
        if self.base_type in ("geometry", "geography"):
            return "geometry"
        if self.base_type in ("json", "jsonb"):
            return "json"
        if self.base_type == "bytea":
            return "bytes"
        if self.base_type == "bool":
            return "boolean"
        return {"N": "number", "S": "text", "D": "time", "I": "network"}.get(self.category, "other")

    @property
    def sortable(self) -> bool:
        return not self.is_array and self.base_type not in _UNSORTABLE

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "type": self.type,
            "kind": self.kind,
            "not_null": self.not_null,
            "comment": self.comment,
            "generated": self.generated,
            "sortable": self.sortable,
        }


@dataclass
class ForeignKey:
    columns: list[str]
    ref_schema: str
    ref_table: str
    ref_columns: list[str]

    def as_dict(self) -> dict:
        return {
            "columns": self.columns,
            "ref_schema": self.ref_schema,
            "ref_table": self.ref_table,
            "ref_columns": self.ref_columns,
        }


@dataclass
class Table:
    schema: str
    name: str
    kind: str
    comment: str | None
    estimated_rows: int
    columns: list[Column] = field(default_factory=list)
    primary_key: list[str] = field(default_factory=list)
    foreign_keys: list[ForeignKey] = field(default_factory=list)
    label: str | None = None

    def column(self, name: str) -> Column | None:
        return next((c for c in self.columns if c.name == name), None)

    def as_dict(self, with_columns: bool = True) -> dict:
        out = {
            "schema": self.schema,
            "name": self.name,
            "kind": self.kind,
            "label": self.label,
            "comment": self.comment,
            "estimated_rows": self.estimated_rows,
            "primary_key": self.primary_key,
            "has_geometry": any(c.kind == "geometry" for c in self.columns),
        }
        if with_columns:
            out["columns"] = [c.as_dict() for c in self.columns]
            out["foreign_keys"] = [fk.as_dict() for fk in self.foreign_keys]
        return out


_TABLES_SQL = """
SELECT c.oid, n.nspname AS schema, c.relname AS name,
       CASE c.relkind WHEN 'v' THEN 'view' WHEN 'm' THEN 'view' ELSE 'table' END AS kind,
       obj_description(c.oid, 'pg_class') AS comment,
       greatest(c.reltuples, 0)::bigint AS estimated_rows
  FROM pg_class c
  JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = ANY(%(schemas)s)
   AND c.relkind IN ('r', 'p', 'v', 'm')
   AND NOT c.relispartition
   AND has_schema_privilege(n.oid, 'USAGE')
   AND has_any_column_privilege(c.oid, 'SELECT')
   AND (%(schema)s::text IS NULL OR n.nspname = %(schema)s::text)
   AND (%(table)s::text IS NULL OR c.relname = %(table)s::text)
 ORDER BY n.nspname, c.relname
"""

_COLUMNS_SQL = """
SELECT a.attrelid AS oid, a.attname AS name, format_type(a.atttypid, a.atttypmod) AS type,
       coalesce(et.typname, t.typname) AS base_type,
       coalesce(et.typcategory, t.typcategory) AS category,
       t.typcategory = 'A' AS is_array,
       a.attnotnull AS not_null, col_description(a.attrelid, a.attnum) AS comment,
       a.attgenerated <> '' AS generated
  FROM pg_attribute a
  JOIN pg_type t ON t.oid = a.atttypid
  LEFT JOIN pg_type et ON et.oid = t.typelem AND t.typcategory = 'A'
 WHERE a.attrelid = ANY(%(oids)s) AND a.attnum > 0 AND NOT a.attisdropped
   AND has_column_privilege(a.attrelid, a.attnum, 'SELECT')
 ORDER BY a.attrelid, a.attnum
"""

_PK_SQL = """
SELECT i.indrelid AS oid, array_agg(a.attname ORDER BY k.ord) AS cols
  FROM pg_index i
  CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord)
  JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum
 WHERE i.indisprimary AND i.indrelid = ANY(%(oids)s)
 GROUP BY i.indrelid
"""

_FK_SQL = """
SELECT con.conrelid AS oid,
       array_agg(a.attname ORDER BY k.ord) AS cols,
       rn.nspname AS ref_schema, rc.relname AS ref_table,
       array_agg(ra.attname ORDER BY k.ord) AS ref_cols
  FROM pg_constraint con
  CROSS JOIN LATERAL unnest(con.conkey, con.confkey) WITH ORDINALITY AS k(attnum, refnum, ord)
  JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum
  JOIN pg_class rc ON rc.oid = con.confrelid
  JOIN pg_namespace rn ON rn.oid = rc.relnamespace
  JOIN pg_attribute ra ON ra.attrelid = con.confrelid AND ra.attnum = k.refnum
 WHERE con.contype = 'f' AND con.conrelid = ANY(%(oids)s)
 GROUP BY con.oid, con.conrelid, rn.nspname, rc.relname
"""

_META_SQL = """
SELECT schema_name, table_name, label, hidden_columns FROM ops.table_meta
"""


async def load_catalog(
    conn: AsyncConnection, schema: str | None = None, table: str | None = None
) -> list[Table]:
    """Read the visible tables, with columns, keys and comments. The schema auth is never in the result."""
    if schema is not None and (schema in HIDDEN_SCHEMAS or schema not in VISIBLE_SCHEMAS):
        return []
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(_TABLES_SQL, {"schemas": list(VISIBLE_SCHEMAS), "schema": schema, "table": table})
        trows = await cur.fetchall()
        if not trows:
            return []
        oids = [r["oid"] for r in trows]
        tables = {
            r["oid"]: Table(r["schema"], r["name"], r["kind"], r["comment"], r["estimated_rows"])
            for r in trows
        }
        meta: dict[tuple[str, str], dict] = {}
        await cur.execute("SELECT has_table_privilege('ops.table_meta', 'SELECT') AS ok")
        ok = await cur.fetchone()
        if ok and ok["ok"]:
            await cur.execute(_META_SQL)
            meta = {(m["schema_name"], m["table_name"]): m for m in await cur.fetchall()}
        await cur.execute(_COLUMNS_SQL, {"oids": oids})
        for r in await cur.fetchall():
            t = tables[r["oid"]]
            hidden = set((meta.get((t.schema, t.name)) or {}).get("hidden_columns") or [])
            if r["name"] in hidden:
                continue
            t.columns.append(
                Column(
                    r["name"],
                    r["type"],
                    r["base_type"],
                    r["category"],
                    r["not_null"],
                    r["comment"],
                    r["generated"],
                    r["is_array"],
                )
            )
        await cur.execute(_PK_SQL, {"oids": oids})
        for r in await cur.fetchall():
            t = tables[r["oid"]]
            # Use the key only when the role can read each key column.
            if all(t.column(c) for c in r["cols"]):
                t.primary_key = list(r["cols"])
        await cur.execute(_FK_SQL, {"oids": oids})
        for r in await cur.fetchall():
            if r["ref_schema"] in HIDDEN_SCHEMAS:
                # Do not show a link into a hidden schema, for example a user id that points to auth.
                continue
            tables[r["oid"]].foreign_keys.append(
                ForeignKey(list(r["cols"]), r["ref_schema"], r["ref_table"], list(r["ref_cols"]))
            )
    for t in tables.values():
        m = meta.get((t.schema, t.name))
        if m:
            t.label = m["label"]
    return [t for t in tables.values() if t.columns]

"""Fast test databases.

Each database test module makes a new empty database and applies all migrations (about 4 seconds).
This module applies the migrations one time into a template database. For each later database, it drops
the new empty database and makes it again as a copy of the template (about 0.2 seconds).

A copy does not get the database-level settings (ALTER ROLE ... IN DATABASE, GRANT ... ON DATABASE).
So the module applies again each migration file that sets them. These files can run two times.

Set SCOUT_TEST_SLOW_MIGRATIONS=1 to apply all migrations into each database, as before.
If the fast path cannot run (for example, the database is not empty), the module uses the slow path.
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
from collections.abc import Callable
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

# A migration file with one of these texts sets a database-level value. A copy needs it again.
DATABASE_LEVEL = re.compile(r"IN\s+DATABASE|ON\s+DATABASE", re.I)


def _files(migrations: Path) -> list[Path]:
    return sorted(migrations.glob("*.sql"))


def _template_name(migrations: Path) -> str:
    digest = hashlib.sha256()
    for path in _files(migrations):
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return "scout_tpl_" + digest.hexdigest()[:16]


def _slow(dsn: str, migrations: Path, up_part: Callable[[str], str], only_db_level: bool = False) -> None:
    for path in _files(migrations):
        text = path.read_text(encoding="utf-8")
        if only_db_level and not DATABASE_LEVEL.search(text):
            continue
        with psycopg.connect(dsn) as conn:
            conn.execute(up_part(text))  # type: ignore[arg-type]


def _is_empty_and_free(admin: psycopg.Connection, dsn: str, name: str) -> bool:
    users = admin.execute(
        "SELECT count(*) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()", (name,)
    ).fetchone()
    if users is None or users[0] != 0:
        return False
    with psycopg.connect(dsn) as conn:
        row = conn.execute(
            "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname NOT LIKE 'pg_toast%'"
        ).fetchone()
    return row is not None and row[0] == 0


def apply_migrations(dsn: str, migrations: Path, up_part: Callable[[str], str]) -> None:
    """Give the empty database of dsn all migrations. Use a copy of the template database when possible."""
    if os.environ.get("SCOUT_TEST_SLOW_MIGRATIONS") == "1":
        _slow(dsn, migrations, up_part)
        return
    params = conninfo_to_dict(dsn)
    name = params["dbname"]
    admin_dsn = make_conninfo(**{**params, "dbname": "postgres"})
    template = _template_name(migrations)
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        if admin.execute("SELECT 1 FROM pg_database WHERE datname = %s", (template,)).fetchone() is None:
            build = f"{template}_b{secrets.token_hex(3)}"
            admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(build)))
            _slow(make_conninfo(**{**params, "dbname": build}), migrations, up_part)
            try:
                rename = sql.SQL("ALTER DATABASE {} RENAME TO {}")
                admin.execute(rename.format(sql.Identifier(build), sql.Identifier(template)))
            except psycopg.errors.DuplicateDatabase:
                # Another test process made the template first. Use that one.
                admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(build)))
        if not _is_empty_and_free(admin, dsn, name):
            _slow(dsn, migrations, up_part)
            return
        admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))
        try:
            copy = sql.SQL("CREATE DATABASE {} TEMPLATE {}")
            admin.execute(copy.format(sql.Identifier(name), sql.Identifier(template)))
        except psycopg.Error:
            admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
            _slow(dsn, migrations, up_part)
            return
    _slow(dsn, migrations, up_part, only_db_level=True)

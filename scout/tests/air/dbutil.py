"""Shared helpers of the AiR database tests: a test database, test rows and a fake Claude client.

The database tests run only when SCOUT_TEST_PG_URL is set (tests/app/conftest.py). No test sends a request
to the Claude API. The fake client returns scripted messages and records each request.
"""

from __future__ import annotations

import os
import secrets
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

PASSWORD = "correct horse battery staple"
PHOTO = "https://ssl.cdn-redfin.com/photo/48/islphoto/{n:03d}/genIslnoResize.9{n:06d}_{seq}_1.jpg"

# Listings near Lehi:
#   1: in the price band, 25 photos (two batches of photos).
#   2: in the price band, 3 photos.
#   3: outside the price band (fails the detail filter), 2 photos.
SEED = """
INSERT INTO core.source (slug, name, kind) VALUES ('air-test', 'AiR test rows', 'import');
INSERT INTO core.listing (id, address_line, city, state, postal_code, county, address_key, geom, status,
                          list_price, in_band, beds, baths, sqft, property_type, source_id, created_by,
                          updated_by)
OVERRIDING SYSTEM VALUE
SELECT v.id, v.id || ' View Ln', 'Lehi', 'UT', '84043', 'Utah', v.id || ' view ln 84043',
       ST_SetSRID(ST_MakePoint(-111.85 + v.id * 0.001, 40.39), 4326)::geography, 'active',
       v.price, v.in_band, 4, 2.5, 2800, 'single_family', s.id, 'test', 'test'
  FROM (VALUES (1, 500000, true), (2, 650000, true), (3, 1300000, false)) AS v(id, price, in_band),
       core.source s
 WHERE s.slug = 'air-test';
INSERT INTO core.listing_photo (listing_id, seq, url_medium, source_id, created_by, updated_by)
SELECT v.id, g, format('https://ssl.cdn-redfin.com/photo/48/islphoto/%s/genIslnoResize.9%s_%s_1.jpg',
                      lpad(v.id::text, 3, '0'), lpad(v.id::text, 6, '0'), g),
       s.id, 'test', 'test'
  FROM (VALUES (1, 25), (2, 3), (3, 2)) AS v(id, n), core.source s, generate_series(0, v.n - 1) g
 WHERE s.slug = 'air-test';
"""

# Each AiR test starts with no AiR rows and no spend.
CLEAN = """
DELETE FROM ops.air_event;
DELETE FROM ops.ai_reservation;
DELETE FROM ops.ai_usage;
DELETE FROM ops.mcp_call WHERE client_kind = 'air';
DELETE FROM core.air_message;
DELETE FROM core.air_run_item;
DELETE FROM core.air_run;
DELETE FROM core.air_thread;
DELETE FROM jobs.procrastinate_jobs WHERE task_name LIKE 'scout:air.%';
DELETE FROM ops.setting WHERE key = 'listings.detail_filter';
UPDATE ops.setting SET value = '100'::jsonb WHERE key = 'ai.monthly_cap_usd';
UPDATE ops.setting SET value = '1'::jsonb WHERE key = 'ai.billing_cycle_day';
"""


def require_url() -> str:
    url = os.environ.get("SCOUT_TEST_PG_URL")
    if not url:
        if os.environ.get("SCOUT_TEST_REQUIRE_DB") == "1":
            pytest.fail("SCOUT_TEST_REQUIRE_DB is 1, but SCOUT_TEST_PG_URL is not set.")
        pytest.skip("SCOUT_TEST_PG_URL is not set. The database tests do not run.")
    return url


@contextmanager
def air_database(
    prefix: str,
    apply_migrations: Callable[[str], None],
    password: str,
    roles: tuple[str, ...] = ("scout_app", "scout_explorer", "scout_readonly", "scout_worker"),
) -> Iterator[dict[str, Any]]:
    """Make a new database with all migrations and the AiR test rows. Yield its DSNs and user ids.

    Roles are global to the server. Give the password that the other tests of the suite use for them.
    """
    from scout.auth.passwords import hash_password

    url = require_url()
    name = f"{prefix}_" + secrets.token_hex(4)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
    params = conninfo_to_dict(url)
    params["dbname"] = name
    dsn = make_conninfo(**params)
    try:
        apply_migrations(dsn)
        with psycopg.connect(dsn, autocommit=True) as conn:
            for role in roles:
                conn.execute(
                    sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                        sql.Identifier(role), sql.Literal(password)
                    )
                )
            conn.execute(
                "INSERT INTO auth.app_user (username, display_name, role, pw_hash) VALUES"
                " ('jason', 'Jason', 'admin', %(pw)s), ('anna', 'Anna', 'member', %(pw)s),"
                " ('robot', 'Robot', 'agent', %(pw)s)",
                {"pw": hash_password(PASSWORD)},
            )
            conn.execute(SEED)  # type: ignore[arg-type]
            users = dict(conn.execute("SELECT username, id FROM auth.app_user").fetchall())
            has_file = conn.execute("SELECT to_regclass('core.file') IS NOT NULL").fetchone()
        role = {k: v for k, v in params.items() if k not in ("user", "password")}
        yield {
            "dsn": dsn,
            "app": make_conninfo(**dict(role, user="scout_app", password=password)),
            "worker": make_conninfo(**dict(role, user="scout_worker", password=password)),
            "readonly": make_conninfo(**dict(role, user="scout_readonly", password=password)),
            "host": params.get("host", "127.0.0.1"),
            "port": params.get("port", "5432"),
            "name": name,
            "users": users,
            "has_file": bool(has_file and has_file[0]),
        }
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def clean(dsn: str) -> None:
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(CLEAN)  # type: ignore[arg-type]


def add_spend(dsn: str, usd: str, *, feature: str = "air_chat", at: Any = None) -> None:
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO ops.ai_usage (feature, model, input_tokens, cache_write_tokens, cache_read_tokens,"
            " output_tokens, cost_usd, created_at) VALUES (%s, 'claude-sonnet-5-5', 0, 0, 0, 0, %s, "
            "coalesce(%s, now()))",
            (feature, usd, at),
        )


def make_thread(
    dsn: str, owner: int, *, text: str = "Hi", scope: dict[str, Any] | None = None
) -> tuple[int, int]:
    """Write a main thread with one user message and an empty reply. Return (thread id, reply id)."""
    from psycopg.types.json import Jsonb

    with psycopg.connect(dsn, autocommit=True) as conn:
        thread = conn.execute(
            "INSERT INTO core.air_thread (kind, owner_user_id) VALUES ('main', %s)"
            " ON CONFLICT (owner_user_id) WHERE kind = 'main' DO UPDATE SET updated_at = now() RETURNING id",
            (owner,),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO core.air_message (thread_id, role, author_user_id, author_name, body, scope)"
            " VALUES (%s, 'user', %s, 'Jason', %s, %s)",
            (thread, owner, text, Jsonb(scope or {"mode": "view", "visible_listing_ids": [1, 2, 3]})),
        )
        reply = conn.execute(
            "INSERT INTO core.air_message (thread_id, role, body, state) VALUES (%s, 'air', '', 'streaming')"
            " RETURNING id",
            (thread,),
        ).fetchone()[0]
    return int(thread), int(reply)


def make_file_thread(
    dsn: str, owner: int, *, text: str = "Hi", scope: dict[str, Any] | None = None, title: str = "Lehi"
) -> tuple[int, int, int]:
    """Write a File and its AiF thread with one user message and an empty reply.

    Return (thread id, reply id, File id).
    """
    from psycopg.types.json import Jsonb

    with psycopg.connect(dsn, autocommit=True) as conn:
        file_id = conn.execute(
            "INSERT INTO core.file (title, kind, body_md, created_by, updated_by)"
            " VALUES (%s, 'research', 'Notes.', 'air', 'air') RETURNING id",
            (title,),
        ).fetchone()[0]
        thread = conn.execute(
            "INSERT INTO core.air_thread (kind, file_id) VALUES ('file', %s) RETURNING id", (file_id,)
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO core.air_message (thread_id, role, author_user_id, author_name, body, scope)"
            " VALUES (%s, 'user', %s, 'Jason', %s, %s)",
            (thread, owner, text, Jsonb(scope or {"mode": "view", "visible_listing_ids": [1, 2, 3]})),
        )
        reply = conn.execute(
            "INSERT INTO core.air_message (thread_id, role, body, state) VALUES (%s, 'air', '', 'streaming')"
            " RETURNING id",
            (thread,),
        ).fetchone()[0]
    return int(thread), int(reply), int(file_id)


# ---------------------------------------------------------------- fake Claude client


def usage(input_tokens: int = 1000, output_tokens: int = 100, *, web: int = 0) -> SimpleNamespace:
    return SimpleNamespace(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_input_tokens=0,
        cache_creation_input_tokens=0,
        cache_creation=None,
        iterations=None,
        server_tool_use=SimpleNamespace(web_search_requests=web) if web else None,
    )


def text(value: str) -> SimpleNamespace:
    return SimpleNamespace(type="text", text=value)


def tool_use(name: str, args: dict[str, Any], call_id: str = "t1") -> SimpleNamespace:
    return SimpleNamespace(type="tool_use", id=call_id, name=name, input=args)


def message(
    stop: str, content: list[Any], *, model: str = "claude-sonnet-5-5", category: str | None = None, **kw: Any
) -> SimpleNamespace:
    return SimpleNamespace(
        model=model,
        stop_reason=stop,
        stop_details=SimpleNamespace(category=category) if stop == "refusal" else None,
        content=content,
        usage=usage(**kw),
    )


class _Stream:
    def __init__(self, msg: Any) -> None:
        self._msg = msg

    async def __aenter__(self) -> _Stream:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None

    def __aiter__(self) -> AsyncIterator[Any]:
        async def gen() -> AsyncIterator[Any]:
            for block in self._msg.content:
                if getattr(block, "type", None) == "text":
                    yield SimpleNamespace(type="text", text=block.text)

        return gen()

    async def get_final_message(self) -> Any:
        return self._msg


class FakeClient:
    """A scripted client. Each script item is a message, an exception, or a function of the request."""

    def __init__(self, script: list[Any]) -> None:
        self.script = list(script)
        self.requests: list[dict[str, Any]] = []
        self.counts: list[dict[str, Any]] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream, count_tokens=self._count))

    def _stream(self, **request: Any) -> _Stream:
        self.requests.append(request)
        if not self.script:
            raise AssertionError("The fake client got more requests than the script has.")
        item = self.script.pop(0)
        if callable(item):
            item = item(request)
        if isinstance(item, BaseException):
            raise item
        return _Stream(item)

    async def _count(self, **request: Any) -> Any:
        self.counts.append(request)
        return SimpleNamespace(input_tokens=2500)


def factory(client: FakeClient) -> Callable[[Any], Any]:
    @asynccontextmanager
    async def make(pool: Any) -> AsyncIterator[FakeClient]:
        yield client

    return make


FAKE_FILE_IDS = range(100, 110)


def seed_fake_files(dsn: str) -> None:
    """Write the core.file rows that FakeFiles gives out (ids 100 to 109).

    core.air_run.file_id has a foreign key to core.file. The fake File ids must exist for it.
    """
    with psycopg.connect(dsn, autocommit=True) as conn:
        if not conn.execute("SELECT to_regclass('core.file') IS NOT NULL").fetchone()[0]:
            return
        for file_id in FAKE_FILE_IDS:
            conn.execute(
                "INSERT INTO core.file (id, title, kind, created_by, updated_by) OVERRIDING SYSTEM VALUE"
                " VALUES (%s, 'Fake', 'research', 'air', 'air') ON CONFLICT (id) DO NOTHING",
                (file_id,),
            )


class FakeFiles:
    """In-memory stand-in for scout.core.files (stream S4, AIR-PLAN 3.4).

    The File ids start at 100. Call seed_fake_files so that the database has these ids.
    """

    def __init__(self) -> None:
        self.files: dict[int, dict[str, Any]] = {}

    async def create_file(
        self, conn: Any, *, title: str, kind: str, body_md: str, actor: str, **kw: Any
    ) -> int:
        file_id = 100 + len(self.files)
        self.files[file_id] = {
            "id": file_id,
            "title": title,
            "kind": kind,
            "body_md": body_md,
            "actor": actor,
            **kw,
        }
        return file_id

    async def update_file(self, conn: Any, file_id: int, *, actor: str, **kw: Any) -> int:
        self.files[file_id].update({k: v for k, v in kw.items() if v})
        return 2

    async def get_file(self, conn: Any, file_id: int) -> dict[str, Any] | None:
        return self.files.get(file_id)

    async def list_files(self, conn: Any, *, q: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        return list(self.files.values())[:limit]


class FakeNotify:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send(self, conn: Any, **kw: Any) -> None:
        self.sent.append(kw)

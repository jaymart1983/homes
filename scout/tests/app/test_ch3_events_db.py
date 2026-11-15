"""CH-3 tests of the event stream, the presence rows and the read mark events against a real database.

Set SCOUT_TEST_PG_URL (see tests/app/conftest.py). scout/ops/ci/app-db-tests.sh runs this module.
The module makes its own database with the CH-0 fixture rows (tests/plan/conftest.py).

Acceptance checks (subsystem-shared-chat.md 11 row CH-3):
- An unauthenticated SSE request gives 401.
- Events of section 6 arrive for each type.
- Last-Event-ID replay returns the missed messages.
- A comment line arrives every 30 seconds (the test sets a short interval and checks the design value).
- The response has Content-Type: text/event-stream.
- A payload over 8,000 bytes is never sent.
Also: a forged NOTIFY puts nothing in a stream, the grants, the presence rows, a revoked session ends
the stream, a slow client loses its stream, and the trigger rules.

The stream never ends by itself. The test client thus calls the ASGI app directly and sends
http.disconnect at the end. All parts of one test run in one event loop (asyncio.run).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import secrets
import time
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from scout.api import events as api_events
from scout.api.app import create_app
from scout.api.config import Settings, load_settings
from scout.auth import totp
from scout.auth.passwords import hash_password
from scout.auth.sessions import CSRF_COOKIE, CSRF_HEADER
from scout.core.chat import events as ev
from scout.core.chat import presence
from tests.app.conftest import ORIGIN, PASSWORD, ROLE_PASSWORD, apply_migrations, make_env
from tests.plan.conftest import NOTES_SQL, SEED_SQL, _fixture_ids

WAIT_S = 10.0


@pytest.fixture(scope="module")
def ch3_db() -> Iterator[dict[str, Any]]:
    url = os.environ.get("SCOUT_TEST_PG_URL")
    if not url:
        if os.environ.get("SCOUT_TEST_REQUIRE_DB") == "1":
            pytest.fail("SCOUT_TEST_REQUIRE_DB is 1, but SCOUT_TEST_PG_URL is not set.")
        pytest.skip("SCOUT_TEST_PG_URL is not set. The database tests do not run.")
    name = "ch3_" + secrets.token_hex(4)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
    params = conninfo_to_dict(url)
    params["dbname"] = name
    dsn = make_conninfo(**params)
    try:
        apply_migrations(dsn)
        with psycopg.connect(dsn, autocommit=True) as conn:
            for role in ("scout_app", "scout_explorer", "scout_readonly"):
                conn.execute(
                    sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                        sql.Identifier(role), sql.Literal(ROLE_PASSWORD)
                    )
                )
            with conn.transaction():
                conn.execute(SEED_SQL)  # type: ignore[arg-type]
                conn.execute(NOTES_SQL)  # type: ignore[arg-type]
                conn.execute(
                    "UPDATE auth.app_user SET pw_hash = %s WHERE username IN ('jason', 'anna', 'agent')",
                    (hash_password(PASSWORD),),
                )
            ids = _fixture_ids(conn)
        yield {
            "dsn": dsn,
            "host": params.get("host", "127.0.0.1"),
            "port": params.get("port", "5432"),
            "name": name,
            "ids": ids,
        }
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture(scope="module")
def ch3_settings(ch3_db: dict) -> Settings:
    return load_settings(
        make_env(
            SCOUT_DB_HOST=ch3_db["host"], SCOUT_DB_PORT=str(ch3_db["port"]), SCOUT_DB_NAME=ch3_db["name"]
        )
    )


@pytest.fixture
def su(ch3_db: dict) -> Iterator[psycopg.Connection]:
    with psycopg.connect(ch3_db["dsn"], autocommit=True) as conn:
        yield conn


# Test clients -----------------------------------------------------------------------------------------


class Person:
    """A signed-in person. REST calls go through httpx. cookie is the Cookie header for a stream."""

    def __init__(self, client: httpx.AsyncClient, user_id: int) -> None:
        self.c = client
        self.id = user_id

    @property
    def cookie(self) -> str:
        return "; ".join(f"{k}={v}" for k, v in self.c.cookies.items())

    def _csrf(self) -> dict[str, str]:
        return {CSRF_HEADER: self.c.cookies.get(CSRF_COOKIE) or ""}

    async def post(self, path: str, body: Any = None) -> httpx.Response:
        return await self.c.post(path, json=body, headers=self._csrf())

    async def patch(self, path: str, body: Any = None) -> httpx.Response:
        return await self.c.patch(path, json=body, headers=self._csrf())

    async def thread(self, title: str) -> int:
        r = await self.post("/api/threads", {"title": title})
        assert r.status_code == 201, r.text
        return int(r.json()["thread"]["thread_id"])

    async def say(self, thread_id: int, body: str) -> int:
        r = await self.post(f"/api/threads/{thread_id}/messages", {"body": body})
        assert r.status_code == 201, r.text
        return int(r.json()["message"]["message_id"])


async def _login(app: Any, username: str, user_id: int) -> Person:
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers={"Origin": ORIGIN})
    r = await c.post(
        "/api/auth/login", json={"username": username, "password": PASSWORD, "device_label": "t"}
    )
    assert r.status_code == 200, r.text
    head = {CSRF_HEADER: c.cookies.get(CSRF_COOKIE) or ""}
    r = await c.post("/api/auth/totp/enroll/start", json={"password": PASSWORD}, headers=head)
    assert r.status_code == 200, r.text
    start = r.json()
    secret = base64.b32decode(start["secret"] + "=" * (-len(start["secret"]) % 8))
    code = totp.code_at(secret, int(time.time() // totp.STEP_SECONDS))
    r = await c.post(
        "/api/auth/totp/enroll/confirm",
        json={"enroll_token": start["enroll_token"], "code": code},
        headers=head,
    )
    assert r.status_code == 200, r.text
    return Person(c, user_id)


class Stream:
    """One SSE request against the ASGI app. frames holds each parsed frame and each comment."""

    def __init__(
        self, app: Any, cookie: str | None, query: str = "", last_event_id: str | None = None
    ) -> None:
        headers = [(b"host", b"testserver"), (b"accept", b"text/event-stream")]
        if cookie:
            headers.append((b"cookie", cookie.encode()))
        if last_event_id is not None:
            headers.append((b"last-event-id", last_event_id.encode()))
        self.scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
            "scheme": "https", "path": "/api/events", "raw_path": b"/api/events", "root_path": "",
            "query_string": query.encode(), "headers": headers,
            "client": ("127.0.0.1", 50000), "server": ("testserver", 443),
        }  # fmt: skip
        self.app = app
        self.status: int | None = None
        self.headers: dict[str, str] = {}
        self.frames: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.raw = b""
        self.max_chunk = 0
        self._buffer = b""
        self._started = asyncio.Event()
        self._gone = asyncio.Event()
        self._sent_request = False
        self.ended = asyncio.Event()
        self.task: asyncio.Task[None] | None = None

    async def _receive(self) -> dict[str, Any]:
        if not self._sent_request:
            self._sent_request = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await self._gone.wait()
        return {"type": "http.disconnect"}

    async def _send(self, message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            self.status = message["status"]
            self.headers = {k.decode().lower(): v.decode() for k, v in message["headers"]}
            self._started.set()
            return
        body = message.get("body", b"")
        self.raw += body
        self._buffer += body
        while b"\n\n" in self._buffer:
            block, self._buffer = self._buffer.split(b"\n\n", 1)
            self.frames.put_nowait(_parse(block.decode()))
        if not message.get("more_body", False):
            self.ended.set()

    async def __aenter__(self) -> Stream:
        self.task = asyncio.create_task(self.app(self.scope, self._receive, self._send))
        await asyncio.wait_for(self._started.wait(), WAIT_S)
        return self

    async def __aexit__(self, *exc: object) -> None:
        self._gone.set()
        assert self.task is not None
        with contextlib.suppress(asyncio.CancelledError, TimeoutError):
            await asyncio.wait_for(self.task, WAIT_S)

    async def next(self, name: str | None = None, timeout: float = WAIT_S) -> dict[str, Any]:
        """Return the next frame. With a name: skip frames until one has that event name."""
        end = time.monotonic() + timeout
        while True:
            frame = await asyncio.wait_for(self.frames.get(), max(0.01, end - time.monotonic()))
            if name is None or frame.get("event") == name:
                return frame

    async def quiet(self, seconds: float = 0.4) -> list[dict[str, Any]]:
        """Return the frames that arrive in the next seconds."""
        await asyncio.sleep(seconds)
        out = []
        while not self.frames.empty():
            out.append(self.frames.get_nowait())
        return out


def _parse(block: str) -> dict[str, Any]:
    frame: dict[str, Any] = {}
    for line in block.split("\n"):
        if line.startswith(":"):
            frame["comment"] = line[1:].strip()
        elif line.startswith("event: "):
            frame["event"] = line[7:]
        elif line.startswith("id: "):
            frame["id"] = int(line[4:])
        elif line.startswith("data: "):
            assert "data" not in frame, "A frame has one data line."
            frame["data"] = json.loads(line[6:])
        elif line.startswith("retry: "):
            frame["retry"] = int(line[7:])
    return frame


class Harness:
    def __init__(self, app: Any, jason: Person, anna: Person, dsn: str) -> None:
        self.app = app
        self.jason = jason
        self.anna = anna
        self.dsn = dsn

    def stream(self, who: Person | None, query: str = "", last_event_id: str | None = None) -> Stream:
        return Stream(self.app, who.cookie if who else None, query, last_event_id)

    async def sql(self, query: str, params: Any = None) -> list[tuple]:
        """Run one statement as the database superuser (the worker side of a test)."""
        async with await psycopg.AsyncConnection.connect(self.dsn, autocommit=True) as conn:
            cur = await conn.execute(query, params)  # type: ignore[arg-type]
            return await cur.fetchall() if cur.description else []

    async def ai_message(self, thread_id: int, body: str = "", state: str = "streaming") -> int:
        rows = await self.sql(
            "INSERT INTO core.chat_message (thread_id, author_kind, body, state, model)"
            " VALUES (%s, 'ai', %s, %s, 'test-model') RETURNING id",
            (thread_id, body, state),
        )
        return int(rows[0][0])


@contextlib.asynccontextmanager
async def harness(settings: Settings, db: dict) -> AsyncIterator[Harness]:
    # Each test signs in again. Remove the TOTP enroll and the attempt rows of the test before.
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute("UPDATE auth.app_user SET totp_secret_enc = NULL, totp_enrolled_at = NULL")
        conn.execute("DELETE FROM auth.login_attempt")
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        jason = await _login(app, "jason", db["ids"]["jason"])
        anna = await _login(app, "anna", db["ids"]["anna"])
        try:
            yield Harness(app, jason, anna, db["dsn"])
        finally:
            await jason.c.aclose()
            await anna.c.aclose()


def run(settings: Settings, db: dict, scenario: Any) -> None:
    async def main() -> None:
        async with harness(settings, db) as h:
            await scenario(h)

    asyncio.run(main())


# Tests ------------------------------------------------------------------------------------------------


def test_stream_needs_a_person_session(ch3_settings: Settings, ch3_db: dict) -> None:
    async def scenario(h: Harness) -> None:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=h.app), base_url=ORIGIN) as anon:
            r = await anon.get("/api/events")
            assert r.status_code == 401
            assert "text/event-stream" not in r.headers.get("content-type", "")
            # A session before the TOTP step is not a full session.
            r = await anon.post(
                "/api/auth/login",
                json={"username": "jason", "password": PASSWORD, "device_label": "t"},
                headers={"Origin": ORIGIN},
            )
            assert r.status_code == 200
            assert (await anon.get("/api/events")).status_code == 401
            # The agent user cannot sign in. It thus has no session for the stream.
            r = await anon.post(
                "/api/auth/login",
                json={"username": "agent", "password": PASSWORD, "device_label": "t"},
                headers={"Origin": ORIGIN},
            )
            assert r.status_code in (401, 403)
        async with h.stream(None) as s:
            assert s.status == 401
        r = await h.jason.c.get("/api/events", params={"thread": 999999})
        assert r.status_code == 404
        r = await h.jason.c.get("/api/events", params={"thread": 0})
        assert r.status_code == 422
        rows = await h.sql("SELECT count(*) FROM ops.chat_presence")
        assert rows[0][0] == 0

    run(ch3_settings, ch3_db, scenario)


def test_each_event_type_arrives(ch3_settings: Settings, ch3_db: dict) -> None:
    async def scenario(h: Harness) -> None:
        thread = await h.jason.thread("CH-3 live")
        other = await h.jason.thread("CH-3 other")
        payloads: list[str] = []

        async def listen(ready: asyncio.Event) -> None:
            async with await psycopg.AsyncConnection.connect(h.dsn, autocommit=True) as conn:
                await conn.execute("LISTEN scout_chat")
                ready.set()
                async for n in conn.notifies():
                    payloads.append(n.payload)

        ready = asyncio.Event()
        listener = asyncio.create_task(listen(ready))
        await ready.wait()
        async with h.stream(h.jason, f"thread={thread}") as s, h.stream(h.anna) as a:
            assert s.status == 200
            assert s.headers["content-type"].split(";")[0] == "text/event-stream"
            assert "no-store" in s.headers["cache-control"]
            assert (await s.next())["retry"] == 3000
            first = await s.next("ready")
            assert first["id"] >= 1 and first["data"]["heartbeat_s"] == 30
            assert first["data"]["thread_id"] == thread
            await a.next("ready")

            # chat.message: a person message. The author can edit it. The other person cannot.
            mid = await h.anna.say(thread, "Hello from Anna")
            got = await s.next("chat.message")
            assert got["id"] > first["id"]
            assert got["data"]["thread_id"] == thread
            assert got["data"]["message"]["message_id"] == mid
            assert got["data"]["message"]["body"] == "Hello from Anna"
            assert got["data"]["message"]["can_edit"] is False
            own = await a.next("chat.message")
            assert own["data"]["message"]["can_edit"] is True and own["id"] == got["id"]

            # chat.message for the start of an AI reply, then chat.delta in order.
            ai = await h.ai_message(thread)
            got = await s.next("chat.message")
            assert got["data"]["message"]["state"] == "streaming"
            assert got["data"]["message"]["author_kind"] == "ai"
            await a.next("chat.message")
            long_piece = "é" * 3000 + "\n\ndata: forged\n\n"
            async with await psycopg.AsyncConnection.connect(h.dsn, autocommit=True) as worker:
                await worker.execute("SET ROLE scout_worker")
                seq = await ev.write_delta(worker, thread, ai, 0, "Mill")
                seq = await ev.write_delta(worker, thread, ai, seq, "creek ")
                seq = await ev.write_delta(worker, thread, ai, seq, long_piece)
            assert seq == 4
            deltas = [await s.next("chat.delta") for _ in range(4)]
            assert [d["data"]["seq"] for d in deltas] == [0, 1, 2, 3]
            assert all("id" not in d for d in deltas)
            assert all(d["data"]["message_id"] == ai for d in deltas)
            assert "".join(d["data"]["text"] for d in deltas) == "Millcreek " + long_piece
            # A saved partial text while the reply streams gives no event.
            await h.sql("UPDATE core.chat_message SET body = 'Millcreek ' WHERE id = %s", (ai,))
            # A delta of another thread does not go to this client. A client with no open thread gets none.
            ai_other = await h.ai_message(other)
            assert (await s.next("chat.message"))["data"]["thread_id"] == other
            async with await psycopg.AsyncConnection.connect(h.dsn, autocommit=True) as worker:
                await ev.write_delta(worker, other, ai_other, 0, "not for this client")

            # chat.done with the full text of a 16,000-character reply.
            full = "Millcreek " + "x" * 15990
            await h.sql("UPDATE core.chat_message SET body = %s, state = 'done' WHERE id = %s", (full, ai))
            got = await s.next()
            assert got["event"] == "chat.done", got
            assert got["data"]["message"]["body"] == full and got["data"]["message"]["state"] == "done"
            seen = [f.get("event") for f in await a.quiet(0.3)]
            assert "chat.delta" not in seen and "chat.done" in seen

            # chat.read: "Seen by Anna".
            r = await h.anna.post(f"/api/threads/{thread}/read", {"last_read_id": ai})
            assert r.status_code == 200, r.text
            got = await s.next("chat.read")
            assert got["data"] == {
                "thread_id": thread, "user_id": h.anna.id, "person": "Anna", "last_read_id": ai,
                "updated_at": got["data"]["updated_at"],
            }  # fmt: skip
            # The same mark again writes nothing and sends nothing.
            await h.anna.post(f"/api/threads/{thread}/read", {"last_read_id": ai})

            # chat.job: the job card of a watching thread.
            job = (await h.sql(
                "INSERT INTO jobs.agent_job (kind, listing_id, origin, requested_by)"
                " VALUES ('favorite_research', %s, 'chat', %s) RETURNING id",
                (ch3_db["ids"]["listing_plain"], f"user:{h.jason.id}"),
            ))[0][0]  # fmt: skip
            card = (await h.sql(
                "INSERT INTO core.chat_message (thread_id, author_kind, kind, body, job_id)"
                " VALUES (%s, 'system', 'job_status', 'Queued', %s) RETURNING id",
                (thread, job),
            ))[0][0]  # fmt: skip
            assert (await s.next("chat.message"))["data"]["message"]["kind"] == "job_status"
            await h.sql(
                "INSERT INTO jobs.agent_job_watch (job_id, thread_id, message_id, created_by)"
                " VALUES (%s, %s, %s, %s)",
                (job, thread, card, h.jason.id),
            )
            await h.sql(
                "UPDATE jobs.agent_job SET state = 'failed', error = %s, finished_at = now() WHERE id = %s",
                ("plan limit " + "y" * 400, job),
            )
            got = await s.next("chat.job")
            assert got["data"]["message_id"] == card and got["data"]["message"]["message_id"] == card
            assert got["data"]["job"]["state"] == "failed" and got["data"]["job"]["job_id"] == job
            assert len(got["data"]["job"]["error"]) == 200
            assert "session_url" not in got["data"]["job"]
            await h.sql("UPDATE core.chat_message SET body = 'Failed' WHERE id = %s", (card,))
            got = await s.next("chat.job")
            assert got["data"]["message"]["body"] == "Failed"

            # plan.note: a pin writes one note.
            r = await h.anna.post("/api/plan/pins", {"message_id": ai})
            assert r.status_code in (200, 201), r.text
            got = await s.next("plan.note")
            assert got["data"]["op"] == "insert" and got["data"]["status"] == "active"
            assert got["data"]["thread_id"] == thread and got["data"]["author_user_id"] == h.anna.id
            assert "body" not in got["data"] and "title" not in got["data"]

            # An edit and a hide give chat.message with the current view.
            r = await h.anna.patch(f"/api/threads/{thread}/messages/{mid}", {"body": "Hello again"})
            assert r.status_code == 200, r.text
            got = await s.next("chat.message")
            assert got["data"]["message"]["body"] == "Hello again" and got["data"]["message"]["edited_at"]
            r = await h.anna.post(f"/api/threads/{thread}/messages/{mid}/hide")
            assert r.status_code == 200, r.text
            got = await s.next("chat.message")
            assert got["data"]["message"]["hidden"] is True and got["data"]["message"]["body"] == ""

            rest = await s.quiet(0.3)
            assert [f for f in rest if f.get("event") in ("chat.delta", "chat.read")] == []
            # The stream sent the 16,000-character text. No NOTIFY payload held it.
            assert len(s.raw) > 16000
        listener.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await listener
        # A payload over 8,000 bytes is never sent. Each payload holds one id only.
        assert len(payloads) >= 12
        assert max(len(p.encode()) for p in payloads) < 100
        assert all(ev.parse_payload(p) is not None for p in payloads)
        stored = await h.sql("SELECT max(octet_length(body)) FROM ops.chat_delta")
        assert stored[0][0] <= ev.DELTA_MAX_BYTES

    run(ch3_settings, ch3_db, scenario)


def test_a_portal_image_url_split_across_two_deltas_is_removed(ch3_settings: Settings, ch3_db: dict) -> None:
    """A portal image URL that starts in one delta row and ends in the next never reaches the client (E-8)."""
    from scout.api.output_filter import REPLACEMENT, portal_image_urls

    async def scenario(h: Harness) -> None:
        thread = await h.jason.thread("CH-3 split URL")
        async with h.stream(h.jason, f"thread={thread}") as s:
            await s.next("ready")
            ai = await h.ai_message(thread)
            await s.next("chat.message")
            async with await psycopg.AsyncConnection.connect(h.dsn, autocommit=True) as worker:
                await worker.execute("SET ROLE scout_worker")
                seq = await ev.write_delta(worker, thread, ai, 0, "The photo is at https://ssl.cdn-re")
                seq = await ev.write_delta(worker, thread, ai, seq, "dfin.com/photo/92/bigphoto/1/2_0.jpg ")
                seq = await ev.write_delta(worker, thread, ai, seq, "and the page is plain text.")
            deltas = [await s.next("chat.delta") for _ in range(3)]
            assert [d["data"]["seq"] for d in deltas] == [0, 1, 2]
            shown = "".join(d["data"]["text"] for d in deltas)
            assert portal_image_urls(shown) == [], shown
            assert "dfin.com" not in shown
            want = "The photo is at https://ssl.cdn-re" + REPLACEMENT + " and the page is plain text."
            assert shown == want

    run(ch3_settings, ch3_db, scenario)


def test_last_event_id_replay(ch3_settings: Settings, ch3_db: dict) -> None:
    async def scenario(h: Harness) -> None:
        thread = await h.jason.thread("CH-3 replay")
        before = await h.jason.say(thread, "before the stream")
        async with h.stream(h.jason, f"thread={thread}") as s:
            last = (await s.next("ready"))["id"]
        # The phone is offline. Anna posts two messages and edits one. An AI reply streams and ends.
        m1 = await h.anna.say(thread, "missed one")
        m2 = await h.anna.say(thread, "missed two")
        r = await h.anna.patch(f"/api/threads/{thread}/messages/{m1}", {"body": "missed one, edited"})
        assert r.status_code == 200
        ai = await h.ai_message(thread)
        async with await psycopg.AsyncConnection.connect(h.dsn, autocommit=True) as worker:
            await ev.write_delta(worker, thread, ai, 0, "partial")
        await h.sql("UPDATE core.chat_message SET body = 'full reply', state = 'done' WHERE id = %s", (ai,))
        r = await h.anna.post(f"/api/threads/{thread}/read", {"last_read_id": m2})
        assert r.status_code == 200

        async with h.stream(h.jason, f"thread={thread}", last_event_id=str(last)) as s:
            ready = await s.next("ready")
            assert "id" not in ready and ready["data"]["replayed"] >= 4
            frames = await s.quiet(0.5)
        events = [f for f in frames if "event" in f]
        assert all(f["event"] != "chat.delta" for f in events)
        ids = [f["id"] for f in events]
        assert ids == sorted(ids) and len(set(ids)) == len(ids)
        mine = [f for f in events if f["data"].get("thread_id") == thread and "message" in f["data"]]
        by_message = {f["data"]["message"]["message_id"]: f for f in mine}
        # One event for each missed message, with the current text. The overlap can repeat the older one.
        assert len(mine) == len(by_message)
        assert {m1, m2, ai} <= set(by_message)
        # The event of Last-Event-ID itself is not sent again.
        assert before not in by_message and last not in ids
        assert by_message[m1]["data"]["message"]["body"] == "missed one, edited"
        assert by_message[m2]["data"]["message"]["body"] == "missed two"
        assert by_message[ai]["event"] == "chat.done"
        assert by_message[ai]["data"]["message"]["body"] == "full reply"
        reads = [f for f in events if f["event"] == "chat.read" and f["data"]["thread_id"] == thread]
        assert len(reads) == 1 and reads[0]["data"]["last_read_id"] == m2
        newest = ids[-1]

        # Nothing was missed: the replay of the newest id repeats only the overlap. No new id.
        async with h.stream(h.jason, last_event_id=str(newest)) as s:
            await s.next("ready")
            assert all(f["id"] < newest for f in await s.quiet(0.3) if "id" in f)
        # The query form works for a client that cannot set the header.
        async with h.stream(h.jason, f"last_event_id={last}") as s:
            assert (await s.next("ready"))["data"]["replayed"] >= 4
        # An id that the log does not hold gives chat.resync.
        async with h.stream(h.jason, last_event_id="99999999") as s:
            got = await s.next("chat.resync")
            assert got["data"] == {"reason": "unknown_event_id"} and got["id"] == newest
        # A value that is not a number counts as no Last-Event-ID.
        async with h.stream(h.jason, last_event_id="1; DROP TABLE x") as s:
            ready = await s.next("ready")
            assert ready["id"] == newest and ready["data"]["replayed"] == 0
        # More missed events than the limit give chat.resync.
        old_limit = ev.REPLAY_LIMIT
        ev.REPLAY_LIMIT = 2
        try:
            async with h.stream(h.jason, last_event_id=str(last)) as s:
                assert (await s.next("chat.resync"))["data"] == {"reason": "too_many_events"}
        finally:
            ev.REPLAY_LIMIT = old_limit
        # An event with a lower id that commits later is in the replay (overlap rule).
        # The slow writer uses another thread. A post waits for the row lock of its own thread.
        slow_thread = await h.jason.thread("CH-3 slow writer")
        async with await psycopg.AsyncConnection.connect(h.dsn) as slow:
            await slow.execute(
                "INSERT INTO core.chat_message (thread_id, author_kind, body) VALUES (%s, 'system', 'slow')",
                (slow_thread,),
            )
            fast = await h.anna.say(thread, "fast")
            async with h.stream(h.jason) as s:
                seen = (await s.next("ready"))["id"]
            await slow.commit()
        async with h.stream(h.jason, last_event_id=str(seen)) as s:
            await s.next("ready")
            bodies = [
                f["data"]["message"]["body"] for f in await s.quiet(0.4) if f.get("event") == "chat.message"
            ]
        assert "slow" in bodies and fast

    run(ch3_settings, ch3_db, scenario)


def test_heartbeat_presence_and_session_end(
    ch3_settings: Settings, ch3_db: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert ev.HEARTBEAT_S == 30
    monkeypatch.setattr(ev, "HEARTBEAT_S", 0.25)

    async def scenario(h: Harness) -> None:
        thread = await h.jason.thread("CH-3 presence")
        async with await psycopg.AsyncConnection.connect(h.dsn, autocommit=True) as worker:
            await worker.execute("SET ROLE scout_worker")
            assert await presence.present_users(worker, thread) == set()
            async with h.stream(h.jason, f"thread={thread}") as s, h.stream(h.anna) as a:
                await s.next("ready")
                await a.next("ready")
                t0 = time.monotonic()
                pings = [await s.next(timeout=3) for _ in range(3)]
                assert all(p == {"comment": "ping"} for p in pings)
                assert 0.4 < time.monotonic() - t0 < 2.5
                # Anna has a stream, but she does not show this thread.
                assert await presence.present_users(worker, thread) == {h.jason.id}
                assert await presence.is_present(worker, h.jason.id, thread)
                assert not await presence.is_present(worker, h.anna.id, thread)
                rows = await h.sql(
                    "SELECT user_id, thread_id, last_seen_at > opened_at FROM ops.chat_presence"
                )
                assert sorted(rows) == sorted([(h.jason.id, thread, True), (h.anna.id, None, True)])
                # An old heartbeat does not count.
                assert not await presence.is_present(worker, h.jason.id, thread, ttl_s=0)

                # A revoked session ends the stream at the next heartbeat.
                await h.sql(
                    "UPDATE auth.session SET revoked_at = now() WHERE user_id = %s AND revoked_at IS NULL",
                    (h.anna.id,),
                )
                await asyncio.wait_for(a.ended.wait(), 3)
                assert not s.ended.is_set()
            # The end of a stream deletes its presence row.
            for _ in range(50):
                rows = await h.sql("SELECT count(*) FROM ops.chat_presence")
                if rows[0][0] == 0:
                    break
                await asyncio.sleep(0.1)
            assert rows[0][0] == 0
            assert await presence.present_users(worker, thread) == set()

    run(ch3_settings, ch3_db, scenario)


def test_forged_notify_puts_nothing_in_a_stream(ch3_settings: Settings, ch3_db: dict) -> None:
    async def scenario(h: Harness) -> None:
        thread = await h.jason.thread("CH-3 forged")
        async with h.stream(h.jason, f"thread={thread}") as s:
            await s.next("ready")
            async with await psycopg.AsyncConnection.connect(h.dsn, autocommit=True) as conn:
                await conn.execute("SET ROLE scout_readonly")
                # query_data runs read-only transactions. A NOTIFY is possible there.
                async with conn.transaction():
                    await conn.execute("SET TRANSACTION READ ONLY")
                    for payload in (
                        json.dumps(
                            {"event": "chat.delta", "thread_id": thread, "message_id": 1, "text": "evil"}
                        ),
                        json.dumps({"event": "chat.message", "data": {"message": {"body": "evil"}}}),
                        '{"d": 987654321}',
                        '{"e": 987654321}',
                        "x" * 7000,
                    ):
                        await conn.execute("SELECT pg_notify('scout_chat', %s)", (payload,))
                for stmt in (
                    "INSERT INTO ops.chat_delta (thread_id, message_id, seq, body) VALUES (1, 1, 0, 'evil')",
                    "SELECT 1 FROM ops.chat_delta",
                    "SELECT 1 FROM ops.chat_event",
                    "SELECT 1 FROM ops.chat_presence",
                ):
                    with pytest.raises(psycopg.errors.InsufficientPrivilege):
                        await conn.execute(stmt)  # type: ignore[arg-type]
            mid = await h.jason.say(thread, "real")
            frames = [f for f in await s.quiet(0.6) if "event" in f]
            assert [f["event"] for f in frames] == ["chat.message"]
            assert frames[0]["data"]["message"]["message_id"] == mid
            assert b"evil" not in s.raw

    run(ch3_settings, ch3_db, scenario)


def test_slow_client_and_stream_limit(ch3_settings: Settings, ch3_db: dict) -> None:
    async def scenario(h: Harness) -> None:
        async with h.stream(h.jason) as s:
            await s.next("ready")
            hub = h.app.state.event_hub
            sub = hub.subscribe(h.anna.id, None)
            for i in range(api_events.QUEUE_MAX + 5):
                hub.publish(ev.Event(name="chat.read", data={"n": i}, id=None))
            assert sub.conn_id not in hub._subs
            assert sub.queue.qsize() == 1 and sub.queue.get_nowait() is api_events.CLOSE
            # A person keeps MAX_STREAMS_PER_USER streams. The oldest stream ends.
            subs = [hub.subscribe(h.anna.id, None) for _ in range(api_events.MAX_STREAMS_PER_USER + 1)]
            assert subs[0].conn_id not in hub._subs and subs[0].queue.get_nowait() is api_events.CLOSE
            assert all(x.conn_id in hub._subs for x in subs[1:])
            for x in subs[1:]:
                hub.release(x)
            # The other person's stream lost no event and stays open.
            assert not s.ended.is_set()
        # The lifespan end stops the listener.
        task = hub._task
        await api_events.shutdown(h.app)
        assert task.done() and h.app.state.event_hub is None

    run(ch3_settings, ch3_db, scenario)


def test_listener_reconnect_ends_the_streams(ch3_settings: Settings, ch3_db: dict) -> None:
    async def scenario(h: Harness) -> None:
        thread = await h.jason.thread("CH-3 reconnect")
        async with h.stream(h.jason) as s:
            last = (await s.next("ready"))["id"]
            await h.sql(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
                " WHERE application_name = 'scout-events'"
            )
            await asyncio.wait_for(s.ended.wait(), 5)
        mid = await h.anna.say(thread, "while the listener was down")
        # The client connects again. The listener is back. The replay gives the missed message.
        async with h.stream(h.jason, last_event_id=str(last)) as s:
            assert s.status == 200
            await s.next("ready")
            got = [f for f in await s.quiet(0.5) if f.get("event") == "chat.message"]
            assert mid in [f["data"]["message"]["message_id"] for f in got]
            live = await h.anna.say(thread, "live again")
            assert (await s.next("chat.message"))["data"]["message"]["message_id"] == live

    run(ch3_settings, ch3_db, scenario)


def test_trigger_rules_and_grants(su: psycopg.Connection, ch3_db: dict) -> None:
    ids = ch3_db["ids"]

    def count() -> int:
        return su.execute("SELECT count(*) FROM ops.chat_event").fetchone()[0]  # type: ignore[index]

    thread = su.execute(
        "INSERT INTO core.chat_thread (title, created_by) VALUES ('CH-3 rules', %s) RETURNING id",
        (ids["jason"],),
    ).fetchone()[0]  # type: ignore[index]
    n = count()
    mid = su.execute(
        "INSERT INTO core.chat_message (thread_id, author_kind, body, state) VALUES (%s, 'ai', '', 'pending')"
        " RETURNING id",
        (thread,),
    ).fetchone()[0]  # type: ignore[index]
    assert count() == n + 1
    su.execute("UPDATE core.chat_message SET state = 'streaming' WHERE id = %s", (mid,))
    assert count() == n + 2
    su.execute("UPDATE core.chat_message SET body = 'partial' WHERE id = %s", (mid,))
    su.execute("UPDATE core.chat_message SET body = 'partial' WHERE id = %s", (mid,))
    assert count() == n + 2
    su.execute("UPDATE core.chat_message SET state = 'stopped' WHERE id = %s", (mid,))
    su.execute("UPDATE core.chat_message SET state = 'stopped' WHERE id = %s", (mid,))
    rows = su.execute(
        "SELECT event, op, thread_id, message_id FROM ops.chat_event WHERE message_id = %s ORDER BY id",
        (mid,),
    ).fetchall()
    assert rows == [
        ("chat.message", "insert", thread, mid),
        ("chat.message", "update", thread, mid),
        ("chat.done", "update", thread, mid),
    ]
    # A rollback leaves no event row.
    with pytest.raises(psycopg.errors.CheckViolation), su.transaction():
        su.execute(
            "INSERT INTO core.chat_message (thread_id, author_kind, body) VALUES (%s, 'system', 'a')",
            (thread,),
        )
        su.execute(
            "INSERT INTO ops.chat_delta (thread_id, message_id, seq, body) VALUES (%s, %s, 0, '')",
            (thread, mid),
        )
    assert count() == n + 3
    # A delta must name a message of its thread. A piece has 6,000 bytes or fewer.
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        su.execute(
            "INSERT INTO ops.chat_delta (thread_id, message_id, seq, body) VALUES (%s, %s, 0, 'a')",
            (thread + 999, mid),
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        su.execute(
            "INSERT INTO ops.chat_delta (thread_id, message_id, seq, body) VALUES (%s, %s, 0, %s)",
            (thread, mid, "é" * 3001),
        )

    def refused(role: str, stmt: str) -> None:
        with pytest.raises(psycopg.errors.InsufficientPrivilege), su.transaction():
            su.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role)))
            su.execute(stmt)  # type: ignore[arg-type]

    insert_event = "INSERT INTO ops.chat_event (event, op, note_id) VALUES ('plan.note', 'insert', 1)"
    for role in ("scout_app", "scout_worker", "scout_explorer", "scout_readonly"):
        refused(role, insert_event)
        refused(role, "UPDATE ops.chat_event SET op = 'update'")
        refused(role, "SELECT ops.chat_event_emit('plan.note', 'insert', NULL, NULL, NULL, 1, NULL)")
    refused(
        "scout_app",
        f"INSERT INTO ops.chat_delta (thread_id, message_id, seq, body) VALUES ({thread}, {mid}, 9, 'a')",
    )
    refused("scout_worker", "DELETE FROM ops.chat_event")
    refused("scout_worker", "INSERT INTO ops.chat_presence (conn_id, user_id) VALUES (gen_random_uuid(), 1)")
    refused("scout_explorer", "DELETE FROM ops.chat_presence")
    # The app role writes a message. The trigger writes the event row for it.
    with su.transaction():
        su.execute("SET LOCAL ROLE scout_app")
        su.execute(
            "INSERT INTO core.chat_message (thread_id, author_kind, author_user_id, body)"
            " VALUES (%s, 'person', %s, 'hi')",
            (thread, ids["jason"]),
        )
        assert su.execute("SELECT count(*) FROM ops.chat_event").fetchone()[0] == n + 4  # type: ignore[index]
        # The app deletes old rows (housekeeping).
        su.execute("DELETE FROM ops.chat_event WHERE created_at < now() - interval '7 days'")
        su.execute("DELETE FROM ops.chat_delta WHERE created_at < now() - interval '1 hour'")

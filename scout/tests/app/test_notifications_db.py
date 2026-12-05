"""Notifications API and scout.notify.send against a real database (AIR-PLAN S4, contract 3.4).

Checks:
- GET /api/notifications lists the rows of the person, newest first, with the unread count.
- An admin also sees the rows with no user id. A member does not.
- POST /api/notifications/read marks the given rows or all rows read. Another person's row stays unread.
- notify.send: the dedupe key stops a second copy on each channel. The switches of ops.user_contact stop a
  channel. A link that is not an app path becomes "/". A bad kind is refused.
"""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg_pool import AsyncConnectionPool

from scout import notify
from scout.api.app import create_app
from scout.api.config import Settings
from scout.auth.deps import check_change, require_any_session, require_user
from scout.auth.sessions import SessionInfo
from tests.app.conftest import ORIGIN

TAG = secrets.token_hex(3)


class Who:
    def __init__(self) -> None:
        self.user_id = 0
        self.role = "admin"

    def session(self) -> SessionInfo:
        return SessionInfo(
            id=1,
            user_id=self.user_id,
            username="x",
            display_name="X",
            role=self.role,
            mfa_passed=True,
            totp_enrolled=True,
            csrf_token_hash=None,
        )


@pytest.fixture(scope="module")
def people(database: dict) -> dict[str, int]:
    ids = {}
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        for name, role, username in (
            ("admin", "admin", f"nadmin{TAG}"),
            ("member", "member", f"nmember{TAG}@example.org"),
        ):
            row = conn.execute(
                "INSERT INTO auth.app_user (username, display_name, role) VALUES (%s, %s, %s) RETURNING id",
                (username, name.title(), role),
            ).fetchone()
            assert row is not None
            ids[name] = int(row[0])
        conn.execute(
            "INSERT INTO ops.push_subscription (user_id, platform, endpoint) VALUES (%s, 'ios', %s)",
            (ids["member"], f"token-n-{TAG}"),
        )
    return ids


@pytest.fixture(scope="module")
def who() -> Who:
    return Who()


@pytest.fixture(scope="module")
def client(db_settings: Settings, who: Who, people: dict[str, int]) -> Iterator[TestClient]:
    app = create_app(db_settings)
    app.dependency_overrides[require_any_session] = who.session
    app.dependency_overrides[require_user] = who.session
    app.dependency_overrides[check_change] = lambda: None
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        yield c


def send(dsn: str, **kwargs: object) -> None:
    async def run() -> None:
        pool = AsyncConnectionPool(dsn, min_size=1, max_size=1, open=False)
        await pool.open(wait=True)
        try:
            async with pool.connection() as conn:
                await notify.send(conn, **kwargs)  # type: ignore[arg-type]
        finally:
            await pool.close()

    asyncio.run(run())


def count(db: psycopg.Connection, sql: str, *args: object) -> int:
    row = db.execute(sql, args).fetchone()  # type: ignore[arg-type]
    assert row is not None
    return int(row[0])


def test_send_writes_each_channel_once(database: dict, people: dict[str, int]) -> None:
    member = people["member"]
    for _ in range(2):
        send(
            database["dsn"],
            user_id=member,
            kind="file.comment",
            title="Hello  there",
            body="Body text",
            link="/?file=5",
            dedupe_key=f"t1:{TAG}",
        )
    with psycopg.connect(database["dsn"], autocommit=True) as db:
        assert (
            count(db, "SELECT count(*) FROM ops.notification WHERE refs->>'dedupe_key' = %s", f"t1:{TAG}")
            == 1
        )
        assert (
            count(db, "SELECT count(*) FROM ops.outbox WHERE dedupe_key LIKE %s", f"notify:t1:{TAG}:s:%") == 1
        )
        assert (
            count(
                db, "SELECT count(*) FROM ops.outbox WHERE dedupe_key = %s", f"notify:t1:{TAG}:mail:{member}"
            )
            == 1
        )
        title = db.execute(
            "SELECT title FROM ops.notification WHERE refs->>'dedupe_key' = %s", (f"t1:{TAG}",)
        )
        assert title.fetchone() == ("Hello there",)


def test_switches_and_bad_values(database: dict, people: dict[str, int]) -> None:
    member = people["member"]
    with psycopg.connect(database["dsn"], autocommit=True) as db:
        db.execute(
            "UPDATE ops.user_contact SET notify_email = false, notify_push = false WHERE user_id = %s",
            (member,),
        )
        try:
            send(
                database["dsn"],
                user_id=member,
                kind="file.comment",
                title="T",
                body="B",
                link="https://evil.example.org/x",
                dedupe_key=f"t2:{TAG}",
            )
            assert (
                count(db, "SELECT count(*) FROM ops.outbox WHERE dedupe_key LIKE %s", f"notify:t2:{TAG}%")
                == 0
            )
            link = db.execute(
                "SELECT link FROM ops.notification WHERE refs->>'dedupe_key' = %s", (f"t2:{TAG}",)
            )
            assert link.fetchone() == ("/",)
        finally:
            db.execute(
                "UPDATE ops.user_contact SET notify_email = true, notify_push = true WHERE user_id = %s",
                (member,),
            )
    with pytest.raises(notify.NotifyError):
        send(database["dsn"], user_id=member, kind="Bad Kind", title="T", body="B", link="/", dedupe_key="k")
    with pytest.raises(notify.NotifyError):
        send(
            database["dsn"],
            user_id=member,
            kind="a.b",
            title="T",
            body="B",
            link="/",
            dedupe_key="k",
            channels=("sms",),
        )


def test_list_and_read(client: TestClient, who: Who, people: dict[str, int], database: dict) -> None:
    member, admin = people["member"], people["admin"]
    for i in range(3):
        send(
            database["dsn"],
            user_id=member,
            kind="file.comment",
            title=f"N{i}",
            body="",
            link="/",
            dedupe_key=f"t3:{TAG}:{i}",
            channels=("inbox",),
        )
    with psycopg.connect(database["dsn"], autocommit=True) as db:
        db.execute(
            "INSERT INTO ops.notification (user_id, kind, title) VALUES (NULL, 'provider.disabled', %s)",
            (f"System {TAG}",),
        )
    send(
        database["dsn"],
        user_id=admin,
        kind="file.comment",
        title="For admin",
        body="",
        link="/",
        dedupe_key=f"t3:{TAG}:a",
        channels=("inbox",),
    )

    who.user_id, who.role = member, "member"
    r = client.get("/api/notifications")
    assert r.status_code == 200
    body = r.json()
    titles = [i["title"] for i in body["items"]]
    assert titles[:3] == ["N2", "N1", "N0"] and f"System {TAG}" not in titles and "For admin" not in titles
    start = body["unread_count"]
    assert start >= 3
    first = body["items"][0]
    assert set(first) >= {"id", "kind", "title", "body", "link", "created_at", "read_at"}
    r = client.post("/api/notifications/read", json={"ids": [first["id"]]})
    assert r.json()["unread_count"] == start - 1
    unread = client.get("/api/notifications", params={"unread": 1}).json()["items"]
    assert first["id"] not in [i["id"] for i in unread]
    assert client.post("/api/notifications/read", json={}).status_code == 400
    assert client.post("/api/notifications/read", json={"all": True}).json()["unread_count"] == 0

    who.user_id, who.role = admin, "admin"
    admin_body = client.get("/api/notifications").json()
    admin_titles = [i["title"] for i in admin_body["items"]]
    assert "For admin" in admin_titles and f"System {TAG}" in admin_titles and "N0" not in admin_titles
    assert admin_body["unread_count"] >= 2

"""Files API tests against a real database (AIR-PLAN S4, contract 3.4). See conftest.py.

Checks:
- Create, read, list, change and soft delete a File. A stale version gives 409 with the current text.
- The note of each person: one row for each person, upsert.
- Review: flag for the other person, one open review, notify the reviewer, mark done, notify the requester.
- A comment notifies the other person on each channel: inbox, push (one row for each phone) and email.
- Unread: a change of the other person makes the File unread. Opening it makes it read.
- scout.core.files for stream S3: the actor air, append_md, update with no version.
- Users: only admin and member.
No test sends a request. The outbox rows wait for the worker.
"""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg_pool import AsyncConnectionPool

from scout.api.app import create_app
from scout.api.config import Settings
from scout.auth.deps import check_change, require_any_session, require_user
from scout.auth.sessions import SessionInfo
from scout.core import files
from tests.app.conftest import ORIGIN

TAG = secrets.token_hex(3)


class Who:
    """The user of the next request. The tests switch it."""

    def __init__(self) -> None:
        self.user_id = 0
        self.name = ""

    def session(self) -> SessionInfo:
        return SessionInfo(
            id=1,
            user_id=self.user_id,
            username=self.name,
            display_name=self.name.title(),
            role="member",
            mfa_passed=True,
            totp_enrolled=True,
            csrf_token_hash=None,
        )


@pytest.fixture(scope="module")
def people(database: dict) -> dict[str, int]:
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        ids = {}
        for name, role, username in (
            ("anna", "admin", f"anna{TAG}"),
            ("ben", "member", f"ben{TAG}@example.org"),
            ("bot", "agent", f"bot{TAG}"),
        ):
            row = conn.execute(
                "INSERT INTO auth.app_user (username, display_name, role) VALUES (%s, %s, %s) RETURNING id",
                (username, name.title(), role),
            ).fetchone()
            assert row is not None
            ids[name] = int(row[0])
        # Ben has two phones. Anna has none.
        for label in ("iphone", "android"):
            conn.execute(
                """
                INSERT INTO ops.push_subscription (user_id, platform, endpoint, device_label)
                VALUES (%s, %s, %s, %s)
                """,
                (ids["ben"], "ios" if label == "iphone" else "android", f"token-{TAG}-{label}", label),
            )
        # Anna and Ben share accounts for collaboration in this suite.
        conn.execute(
            """
            INSERT INTO core.account_share (owner_user_id, shared_with_user_id, permission)
            VALUES (%s, %s, 'edit'), (%s, %s, 'edit')
            ON CONFLICT DO NOTHING
            """,
            (ids["anna"], ids["ben"], ids["ben"], ids["anna"]),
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


@pytest.fixture(autouse=True)
def as_anna(who: Who, people: dict[str, int]) -> Iterator[None]:
    who.user_id, who.name = people["anna"], "anna"
    yield
    who.user_id, who.name = people["anna"], "anna"


def be(who: Who, people: dict[str, int], name: str) -> None:
    who.user_id, who.name = people[name], name


@pytest.fixture
def db(database: dict) -> Iterator[psycopg.Connection]:
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        yield conn


def new_file(client: TestClient, title: str = "Boise house", **extra: object) -> dict:
    r = client.post("/api/files", json={"title": f"{title} {TAG}", "kind": "house", **extra})
    assert r.status_code == 201, r.text
    return r.json()["file"]


# Files ------------------------------------------------------------------------------------------------------


def test_create_read_list_and_soft_delete(client: TestClient, db: psycopg.Connection) -> None:
    f = new_file(client, "Create", listing_id=1, body_md="# Notes\nThe **yard** is big.")
    assert f["version"] == 1 and f["created_by"].startswith("user:") and f["updated_by_name"] == "Anna"
    r = client.get(f"/api/files/{f['id']}")
    assert r.status_code == 200
    body = r.json()
    assert body["file"]["body_md"].startswith("# Notes") and body["notes"] == [] and body["review"] is None
    assert body["comments"] == []
    listed = client.get("/api/files", params={"q": f"Create {TAG}"}).json()["files"]
    assert [x["id"] for x in listed] == [f["id"]]
    assert listed[0]["excerpt"] == "Notes The yard is big." and listed[0]["unread"] is False
    assert listed[0]["listing_ids"] == [1]
    assert "body_md" not in listed[0]
    assert [x["id"] for x in client.get("/api/files", params={"listing_id": 1}).json()["files"]].count(
        f["id"]
    ) == 1
    assert client.delete(f"/api/files/{f['id']}").status_code == 204
    assert client.get(f"/api/files/{f['id']}").status_code == 404
    assert client.get("/api/files", params={"q": f"Create {TAG}"}).json()["files"] == []
    assert db.execute(
        "SELECT deleted_at IS NOT NULL FROM core.file WHERE id = %s", (f["id"],)
    ).fetchone() == (True,)


def test_refs_and_the_live_view(client: TestClient) -> None:
    f = new_file(client, "Live", body_md="Look at [[listing:1]]. Gone: [[listing:999999999]].")
    body = client.get(f"/api/files/{f['id']}").json()
    assert [(r["type"], r["id"]) for r in body["refs"]] == [("listing", 1)] and body["refs"][0]["label"]
    assert body["run"] is None
    live = client.get(f"/api/files/{f['id']}/live", params={"since": 0}).json()
    assert live["version"] == 1 and live["body_md"].startswith("Look at") and live["run"] is None
    same = client.get(f"/api/files/{f['id']}/live", params={"since": 1}).json()
    assert same["body_md"] is None and same["refs"] is None


def test_link_filters_find_the_file_of_a_record(client: TestClient) -> None:
    place = new_file(client, "Camp", kind="note", place_id=7001)
    area = new_file(client, "Hood", kind="neighborhood", area_id=7002)
    saved = new_file(client, "Saved", kind="neighborhood", saved_area_id=7003)
    assert (place["place_id"], area["area_id"], saved["saved_area_id"]) == (7001, 7002, 7003)
    cases = (("place_id", 7001, place), ("area_id", 7002, area), ("saved_area_id", 7003, saved))
    for key, value, want in cases:
        found = client.get("/api/files", params={key: value}).json()["files"]
        assert [x["id"] for x in found] == [want["id"]], key


def test_create_refuses_bad_values(client: TestClient) -> None:
    assert client.post("/api/files", json={"title": "", "kind": "house"}).status_code == 422
    assert client.post("/api/files", json={"title": "x" * 121, "kind": "house"}).status_code == 422
    assert client.post("/api/files", json={"title": "Ok", "kind": "plan"}).status_code == 422
    assert client.post("/api/files", json={"title": "   ", "kind": "note"}).status_code == 400


def test_patch_versions_and_conflict(client: TestClient, who: Who, people: dict[str, int]) -> None:
    f = new_file(client, "Version")
    r = client.patch(f"/api/files/{f['id']}", json={"version": 1, "title": "  Short   title  "})
    assert r.status_code == 200, r.text
    assert r.json()["version"] == 2 and r.json()["updated_at"]
    be(who, people, "ben")
    r = client.patch(f"/api/files/{f['id']}", json={"version": 2, "body_md": "Ben was here."})
    assert r.json()["version"] == 3
    be(who, people, "anna")
    # Anna still has version 2. The server keeps the text of Ben and returns it.
    r = client.patch(f"/api/files/{f['id']}", json={"version": 2, "body_md": "Anna text"})
    assert r.status_code == 409
    conflict = r.json()
    assert conflict["version"] == 3 and conflict["body_md"] == "Ben was here."
    assert conflict["updated_by_name"] == "Ben" and conflict["title"] == "Short title"
    r = client.patch(f"/api/files/{f['id']}", json={"version": 3, "status": "archived"})
    assert r.json()["version"] == 4
    active = client.get("/api/files", params={"q": "Short title"}).json()["files"]
    assert f["id"] not in [x["id"] for x in active]
    archived = client.get("/api/files", params={"status": "archived"}).json()["files"]
    assert f["id"] in [x["id"] for x in archived]
    assert client.patch("/api/files/999999999", json={"version": 1, "title": "x"}).status_code == 404


def test_patch_visited_sets_and_clears_visited_at(client: TestClient) -> None:
    f = new_file(client, "Visited")
    assert f["visited_at"] is None
    # A visited-only change needs no version. It does not change the version.
    r = client.patch(f"/api/files/{f['id']}", json={"visited": True})
    assert r.status_code == 200, r.text
    first = r.json()["visited_at"]
    assert first and r.json()["version"] == 1
    # A second true keeps the first time.
    r = client.patch(f"/api/files/{f['id']}", json={"visited": True, "version": 1})
    assert r.json()["visited_at"] == first and r.json()["version"] == 1
    assert client.get(f"/api/files/{f['id']}").json()["file"]["visited_at"] == first
    listed = client.get("/api/files", params={"q": f"Visited {TAG}"}).json()["files"]
    assert [x["visited_at"] for x in listed] == [first]
    # visited with a text change: both apply, and the version check stays.
    r = client.patch(f"/api/files/{f['id']}", json={"version": 1, "title": f"Seen {TAG}", "visited": False})
    assert r.status_code == 200 and r.json()["visited_at"] is None and r.json()["version"] == 2
    r = client.patch(f"/api/files/{f['id']}", json={"version": 1, "title": "Old", "visited": True})
    assert r.status_code == 409
    assert client.get(f"/api/files/{f['id']}").json()["file"]["visited_at"] is None
    # Bad values.
    assert client.patch(f"/api/files/{f['id']}", json={"visited": "yes"}).status_code == 422
    assert client.patch(f"/api/files/{f['id']}", json={"title": "No version"}).status_code == 422
    assert client.patch(f"/api/files/{f['id']}", json={}).status_code == 422
    assert client.patch("/api/files/999999999", json={"visited": True}).status_code == 404


def test_notes_are_one_for_each_person(client: TestClient, who: Who, people: dict[str, int]) -> None:
    f = new_file(client, "Notes")
    assert client.put(f"/api/files/{f['id']}/notes/mine", json={"body": "First"}).status_code == 200
    r = client.put(f"/api/files/{f['id']}/notes/mine", json={"body": "Second"})
    assert r.status_code == 200 and r.json()["updated_at"]
    be(who, people, "ben")
    client.put(f"/api/files/{f['id']}/notes/mine", json={"body": "Ben note"})
    notes = client.get(f"/api/files/{f['id']}").json()["notes"]
    assert {(n["author_user_id"], n["body"]) for n in notes} == {
        (people["anna"], "Second"),
        (people["ben"], "Ben note"),
    }
    assert client.put("/api/files/999999999/notes/mine", json={"body": "x"}).status_code == 404


def _notifications(db: psycopg.Connection, user_id: int, file_id: int) -> list[tuple]:
    return db.execute(
        "SELECT kind, title, link FROM ops.notification WHERE user_id = %s AND link = %s ORDER BY id",
        (user_id, f"/?file={file_id}"),
    ).fetchall()


def _outbox(db: psycopg.Connection, user_id: int, channel: str, kind: str) -> list[dict]:
    rows = db.execute(
        "SELECT payload FROM ops.outbox WHERE user_id = %s AND channel = %s ORDER BY id", (user_id, channel)
    ).fetchall()
    return [r[0] for r in rows if r[0].get("tag", r[0].get("kind")) == kind]


def test_review_lifecycle_notifies_each_side(
    client: TestClient, who: Who, people: dict[str, int], db: psycopg.Connection
) -> None:
    f = new_file(client, "Review")
    link = f"/?file={f['id']}"
    assert (
        client.post(f"/api/files/{f['id']}/review", json={"reviewer_user_id": people["anna"]}).status_code
        == 400
    )
    assert (
        client.post(f"/api/files/{f['id']}/review", json={"reviewer_user_id": people["bot"]}).status_code
        == 400
    )
    r = client.post(
        f"/api/files/{f['id']}/review", json={"reviewer_user_id": people["ben"], "note": "Look at it"}
    )
    assert r.status_code == 201, r.text
    review = r.json()["review"]
    assert review["state"] == "open" and review["requested_by"] == people["anna"]
    again = client.post(f"/api/files/{f['id']}/review", json={"reviewer_user_id": people["ben"]})
    assert again.status_code == 409
    assert _notifications(db, people["ben"], f["id"]) == [
        ("file.review_requested", f"Review: Review {TAG}", link)
    ]
    # Ben has two phones and an email address: two push rows and one mail row.
    pushes = _outbox(db, people["ben"], "push", "file.review_requested")
    assert len(pushes) == 2 and all(p["url"] == link for p in pushes)
    mails = _outbox(db, people["ben"], "mail", "file.review_requested")
    assert len(mails) == 1 and mails[0]["source"] == "notify" and mails[0]["link"] == link
    assert "@" not in str(mails[0]), "The outbox row must not hold the address."
    listed = client.get("/api/files", params={"q": f"Review {TAG}"}).json()["files"][0]
    assert listed["review"] == {
        "id": review["id"],
        "state": "open",
        "reviewer_user_id": people["ben"],
        "requested_by": people["anna"],
    }
    be(who, people, "ben")
    r = client.post(f"/api/files/{f['id']}/review/done")
    assert r.status_code == 200 and r.json()["review"]["state"] == "done"
    assert _notifications(db, people["anna"], f["id"]) == [
        ("file.review_done", f"Reviewed: Review {TAG}", link)
    ]
    # Anna has no email address and no phone: only the inbox row.
    assert _outbox(db, people["anna"], "mail", "file.review_done") == []
    assert client.post(f"/api/files/{f['id']}/review/done").status_code == 409


def test_a_comment_notifies_the_other_person(
    client: TestClient, who: Who, people: dict[str, int], db: psycopg.Connection
) -> None:
    f = new_file(client, "Comment")
    r = client.post(f"/api/files/{f['id']}/comments", json={"body": "  What about the roof?  "})
    assert r.status_code == 201, r.text
    comment = r.json()["comment"]
    assert comment["body"] == "What about the roof?" and comment["review_id"] is None
    assert _notifications(db, people["ben"], f["id"]) == [
        ("file.comment", f"Anna on Comment {TAG}", f"/?file={f['id']}")
    ]
    assert _notifications(db, people["anna"], f["id"]) == []
    assert len(_outbox(db, people["ben"], "mail", "file.comment")) >= 1
    assert client.post(f"/api/files/{f['id']}/comments", json={"body": ""}).status_code == 422
    comments = client.get(f"/api/files/{f['id']}").json()["comments"]
    assert [c["body"] for c in comments] == ["What about the roof?"]


def test_unread_follows_the_other_person(client: TestClient, who: Who, people: dict[str, int]) -> None:
    f = new_file(client, "Unread")

    def unread() -> bool:
        rows = client.get("/api/files", params={"q": f"Unread {TAG}"}).json()["files"]
        return rows[0]["unread"]

    assert unread() is False
    be(who, people, "ben")
    assert unread() is True  # Ben never opened it.
    client.get(f"/api/files/{f['id']}")
    assert unread() is False
    be(who, people, "anna")
    client.patch(f"/api/files/{f['id']}", json={"version": 1, "body_md": "New text"})
    assert unread() is False  # Anna made the change.
    be(who, people, "ben")
    assert unread() is True
    client.get(f"/api/files/{f['id']}")
    assert unread() is False


def test_opening_a_file_reads_its_notifications(
    client: TestClient, who: Who, people: dict[str, int], db: psycopg.Connection
) -> None:
    f = new_file(client, "Read")
    client.post(f"/api/files/{f['id']}/comments", json={"body": "Hello"})
    be(who, people, "ben")
    unread_sql = "SELECT count(*) FROM ops.notification WHERE user_id = %s AND link = %s AND read_at IS NULL"
    assert db.execute(unread_sql, (people["ben"], f"/?file={f['id']}")).fetchone() == (1,)
    client.get(f"/api/files/{f['id']}")
    assert db.execute(unread_sql, (people["ben"], f"/?file={f['id']}")).fetchone() == (0,)


def test_users_lists_admin_and_member_only(client: TestClient, people: dict[str, int]) -> None:
    users = client.get("/api/users").json()["users"]
    ids = {u["id"] for u in users}
    assert people["anna"] in ids and people["ben"] in ids and people["bot"] not in ids
    assert set(users[0]) == {"id", "display_name"}


# scout.core.files for stream S3 ---------------------------------------------------------------------------


def test_core_functions_for_air(database: dict, people: dict[str, int]) -> None:
    async def run() -> None:
        pool = AsyncConnectionPool(
            database["dsn"], kwargs={"autocommit": True}, min_size=1, max_size=2, open=False
        )
        await pool.open(wait=True)
        try:
            async with pool.connection() as conn:
                file_id = await files.create_file(
                    conn,
                    title=f"AiR research {TAG}",
                    kind="research",
                    body_md="",
                    actor="air",
                    source_run_id=7,
                )
                row = await files.get_file(conn, file_id)
                assert row is not None and row["created_by"] == "air" and row["created_by_user_id"] is None
                assert await files.update_file(conn, file_id, actor="air", append_md="Line one") == 2
                assert await files.update_file(conn, file_id, actor="air", append_md="Line two") == 3
                row = await files.get_file(conn, file_id)
                assert row is not None and row["body_md"] == "Line one\n\nLine two"
                assert await files.update_file(conn, file_id, actor="air") == 3
                listed = await files.list_files(conn, q=f"AiR research {TAG}")
                assert [r["id"] for r in listed] == [file_id] and listed[0]["unread"] is False
                with pytest.raises(files.FileError):
                    await files.create_file(conn, title="x", kind="house", body_md="", actor="robot")
                with pytest.raises(files.FileNotFound):
                    await files.update_file(conn, 999_999_999, actor="air", title="x")
                with pytest.raises(files.FileError):
                    await files.update_file(conn, file_id, actor="air", body_md="x" * (files.MAX_BODY + 1))
        finally:
            await pool.close()

    asyncio.run(run())


def test_note_blocks_belong_to_their_author(client: TestClient, who: Who, people: dict[str, int]) -> None:
    """Round 4: the Notes are one shared pad of blocks. A person changes only his or her own blocks."""
    f = new_file(client, "Blocks")
    base = f"/api/files/{f['id']}/notes/blocks"
    r = client.post(base, json={"body": "Anna first"})
    assert r.status_code == 201, r.text
    mine = r.json()["block"]
    assert mine["author_user_id"] == people["anna"] and mine["actor"] == "user" and mine["seq"] == 0
    assert client.put(f"{base}/{mine['id']}", json={"body": "Anna edited"}).status_code == 200
    be(who, people, "ben")
    ben = client.post(base, json={"body": "Ben adds"}).json()["block"]
    assert ben["seq"] == 1
    # Ben cannot change the block of Anna.
    assert client.put(f"{base}/{mine['id']}", json={"body": "Ben was here"}).status_code == 403
    blocks = client.get(f"/api/files/{f['id']}").json()["note_blocks"]
    assert [(b["author_user_id"], b["body"]) for b in blocks] == [
        (people["anna"], "Anna edited"),
        (people["ben"], "Ben adds"),
    ]
    # An empty text deletes the own block.
    r = client.put(f"{base}/{ben['id']}", json={"body": "  "})
    assert r.status_code == 200 and r.json()["block"] is None
    assert len(client.get(f"/api/files/{f['id']}").json()["note_blocks"]) == 1
    assert client.put(f"{base}/999999", json={"body": "x"}).status_code == 404
    assert client.post("/api/files/999999999/notes/blocks", json={"body": "x"}).status_code == 404


def test_executive_summary_and_the_stale_mark(database: dict, people: dict[str, int]) -> None:
    """Owner, 2026-11-18: an AiR or AiF change marks the summary stale. A summary keeps the version."""

    async def run() -> None:
        pool = AsyncConnectionPool(
            database["dsn"], kwargs={"autocommit": True}, min_size=1, max_size=2, open=False
        )
        await pool.open(wait=True)
        try:
            async with pool.connection() as conn:
                file_id = await files.create_file(
                    conn, title=f"Summary {TAG}", kind="research", body_md="", actor="air"
                )
                await files.update_file(conn, file_id, actor="air", append_md="Found [[listing:1]].")
                row = await files.get_file(conn, file_id)
                assert row is not None and row["summary_md"] == ""
                stale = await conn.execute("SELECT summary_stale FROM core.file WHERE id = %s", (file_id,))
                assert (await stale.fetchone()) == (True,)
                # The quiet time keeps a File that changed now out of the tick.
                assert file_id not in await files.stale_summaries(conn, limit=50, quiet_s=3600)
                assert file_id in await files.stale_summaries(conn, limit=500, quiet_s=0)
                await files.set_summary(conn, file_id, "  Two listings so far.  ")
                row = await files.get_file(conn, file_id)
                assert row is not None and row["summary_md"] == "Two listings so far." and row["version"] == 2
                assert file_id not in await files.stale_summaries(conn, limit=500, quiet_s=0)
                # A person changes the text: the summary stays as it is.
                await files.update_file(conn, file_id, actor=f"user:{people['anna']}", append_md="Mine.")
                assert file_id not in await files.stale_summaries(conn, limit=500, quiet_s=0)
                # AiF sends a summary with its change: the summary is new and not stale.
                await files.update_file(conn, file_id, actor="air", append_md="More.", summary_md="New.")
                row = await files.get_file(conn, file_id)
                assert row is not None and row["summary_md"] == "New." and row["version"] == 4
                listed = await files.list_files(conn, q=f"Summary {TAG}")
                assert listed[0]["summary_md"] == "New."
                with pytest.raises(files.FileError):
                    await files.set_summary(conn, file_id, "x" * (files.MAX_SUMMARY + 1))
        finally:
            await pool.close()

    asyncio.run(run())


def test_finished_research_marks_the_tile_until_the_reader_opens_the_file(
    client: TestClient, who: Who, people: dict[str, int], db: psycopg.Connection
) -> None:
    """Owner, 2026-11-18: research_new is true for each reader until that reader opens the File."""
    f = new_file(client, "Researched")
    thread = db.execute(
        "INSERT INTO core.air_thread (kind, file_id) VALUES ('file', %s) RETURNING id", (f["id"],)
    ).fetchone()
    assert thread is not None

    def listed() -> dict:
        return client.get("/api/files", params={"q": f"Researched {TAG}"}).json()["files"][0]

    assert listed()["research_new"] is False
    db.execute(
        "INSERT INTO core.air_run (thread_id, kind, task, state, file_id, finished_at)"
        " VALUES (%s, 'listing_eval', 'x', 'done', %s, now() + interval '1 second')",
        (thread[0], f["id"]),
    )
    assert listed()["research_new"] is True
    be(who, people, "ben")
    assert listed()["research_new"] is True
    be(who, people, "anna")
    db.execute(
        "UPDATE core.air_run SET finished_at = now() - interval '1 minute' WHERE file_id = %s", (f["id"],)
    )
    assert client.get(f"/api/files/{f['id']}").status_code == 200
    assert listed()["research_new"] is False
    be(who, people, "ben")
    assert listed()["research_new"] is True


def test_prefs_follow_the_person(client: TestClient, who: Who, people: dict[str, int]) -> None:
    """Owner, 2026-11-18: the Saved Area of the map goes with the person to each device."""
    assert client.get("/api/prefs").json() == {"prefs": {}}
    assert client.put("/api/prefs/map.saved_area", json={"value": 12}).status_code == 200
    assert client.get("/api/prefs").json() == {"prefs": {"map.saved_area": 12}}
    assert client.put("/api/prefs/map.saved_area", json={"value": None}).status_code == 200
    assert client.get("/api/prefs").json() == {"prefs": {"map.saved_area": None}}
    assert client.put("/api/prefs/map.saved_area", json={"value": "x"}).status_code == 422
    assert client.put("/api/prefs/other.key", json={"value": 1}).status_code == 404
    be(who, people, "ben")
    assert client.get("/api/prefs").json() == {"prefs": {}}

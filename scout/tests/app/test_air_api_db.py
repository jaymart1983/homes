"""The AiR API against a real database (AIR-PLAN 3.5).

Checks: lazy thread create; idempotent send by client_id; the turn job is queued; a main thread is private
to its owner; a File thread is shared; 402 at the cap with the cap text; poll, clear, spend and run cancel.
Set SCOUT_TEST_PG_URL (tests/app/conftest.py). No test sends a request to the Claude API.
"""

from __future__ import annotations

import base64
import time
import uuid
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from scout.api.app import create_app
from scout.api.config import Settings, load_settings
from scout.auth import totp
from scout.auth.sessions import CSRF_COOKIE, CSRF_HEADER
from tests.air import dbutil
from tests.app.conftest import ORIGIN, ROLE_PASSWORD, apply_migrations, make_env

SCOPE = {
    "mode": "view",
    "bounds": [-111.9, 40.3, -111.8, 40.45],
    "zoom": 12,
    "saved_area_id": None,
    "saved_area_name": None,
    "visible_listing_ids": [1, 2],
    "visible_listing_total": 2,
    "layers": ["listings"],
    "filters": {},
    "selected": None,
}


@pytest.fixture(scope="module")
def adb() -> Iterator[dict[str, Any]]:
    with dbutil.air_database("aira", apply_migrations, ROLE_PASSWORD) as data:
        yield data


@pytest.fixture(scope="module")
def asettings(adb: dict[str, Any]) -> Settings:
    return load_settings(
        make_env(
            SCOUT_DB_HOST=adb["host"],
            SCOUT_DB_PORT=str(adb["port"]),
            SCOUT_DB_NAME=adb["name"],
            SCOUT_DB_APP_PASSWORD=ROLE_PASSWORD,
            SCOUT_DB_EXPLORER_PASSWORD=ROLE_PASSWORD,
            SCOUT_DB_READONLY_PASSWORD=ROLE_PASSWORD,
        )
    )


def _csrf(c: TestClient) -> dict[str, str]:
    return {CSRF_HEADER: c.cookies.get(CSRF_COOKIE) or ""}


def _login(c: TestClient, username: str) -> None:
    r = c.post(
        "/api/auth/login", json={"username": username, "password": dbutil.PASSWORD, "device_label": "test"}
    )
    assert r.status_code == 200, r.text
    r = c.post("/api/auth/totp/enroll/start", json={"password": dbutil.PASSWORD}, headers=_csrf(c))
    assert r.status_code == 200, r.text
    start = r.json()
    secret = base64.b32decode(start["secret"] + "=" * (-len(start["secret"]) % 8))
    code = totp.code_at(secret, int(time.time() // totp.STEP_SECONDS))
    r = c.post(
        "/api/auth/totp/enroll/confirm",
        json={"enroll_token": start["enroll_token"], "code": code},
        headers=_csrf(c),
    )
    assert r.status_code == 200, r.text


def _client(settings: Settings, username: str) -> Iterator[TestClient]:
    with TestClient(create_app(settings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        _login(c, username)
        yield c


@pytest.fixture(scope="module")
def jason(asettings: Settings, adb: dict[str, Any]) -> Iterator[TestClient]:
    yield from _client(asettings, "jason")


@pytest.fixture(scope="module")
def anna(asettings: Settings, adb: dict[str, Any]) -> Iterator[TestClient]:
    yield from _client(asettings, "anna")


@pytest.fixture(autouse=True)
def _clean(adb: dict[str, Any]) -> None:
    dbutil.clean(adb["dsn"])


def _send(c: TestClient, thread_id: int, text: str = "Find homes here", client_id: str | None = None) -> Any:
    body = {"text": text, "scope": SCOPE, "client_id": client_id or str(uuid.uuid4())}
    return c.post(f"/api/air/threads/{thread_id}/messages", json=body, headers=_csrf(c))


def test_thread_is_made_on_the_first_read(jason: TestClient) -> None:
    r = jason.get("/api/air/thread")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["thread"]["kind"] == "main" and data["messages"] == [] and data["runs"] == []
    assert data["spend"]["cap_usd"] == 100 and data["spend"]["paused"] is False
    assert jason.get("/api/air/thread").json()["thread"]["id"] == data["thread"]["id"]


def test_send_queues_a_turn_and_is_idempotent(jason: TestClient, adb: dict[str, Any]) -> None:
    thread_id = jason.get("/api/air/thread").json()["thread"]["id"]
    cid = str(uuid.uuid4())
    first = _send(jason, thread_id, client_id=cid)
    assert first.status_code == 202, first.text
    msg = first.json()["message"]
    assert msg["role"] == "user" and msg["body"] == "Find homes here" and msg["author_user_id"]
    again = _send(jason, thread_id, client_id=cid)
    assert again.status_code == 202
    assert again.json() == first.json()
    with psycopg.connect(adb["dsn"]) as conn:
        count = conn.execute(
            "SELECT count(*) FROM core.air_message WHERE thread_id = %s", (thread_id,)
        ).fetchone()
        jobs = conn.execute(
            "SELECT task_name, queue_name, lock, args FROM jobs.procrastinate_jobs WHERE task_name = "
            "'scout:air.turn'"
        ).fetchall()
        stored = conn.execute("SELECT scope FROM core.air_message WHERE id = %s", (msg["id"],)).fetchone()[0]
    assert count[0] == 2  # The user message and the empty reply.
    assert len(jobs) == 1
    task, queue, lock, args = jobs[0]
    assert (queue, lock) == ("interactive", f"air-thread:{thread_id}")
    assert args == {"thread_id": thread_id, "reply_id": first.json()["reply_id"]}
    assert stored["bounds"] == SCOPE["bounds"] and stored["visible_listing_ids"] == [1, 2]
    assert "filters" not in stored
    after = jason.get(f"/api/air/threads/{thread_id}/messages", params={"after": msg["id"]}).json()[
        "messages"
    ]
    assert [m["state"] for m in after] == ["streaming"]


def test_main_thread_is_private(jason: TestClient, anna: TestClient) -> None:
    jason_thread = jason.get("/api/air/thread").json()["thread"]["id"]
    anna_thread = anna.get("/api/air/thread").json()["thread"]["id"]
    assert jason_thread != anna_thread
    assert anna.get(f"/api/air/threads/{jason_thread}/messages").status_code == 404
    assert _send(anna, jason_thread).status_code == 404
    assert anna.post(f"/api/air/threads/{jason_thread}/clear", headers=_csrf(anna)).status_code == 404


def test_file_thread_is_shared(jason: TestClient, anna: TestClient, adb: dict[str, Any]) -> None:
    if not adb["has_file"]:
        assert jason.get("/api/air/thread", params={"file_id": 5}).status_code == 404
        pytest.skip("core.file of stream S4 is not in this branch.")
    with psycopg.connect(adb["dsn"], autocommit=True) as conn:
        file_id = conn.execute(
            "INSERT INTO core.file (title, kind, created_by, updated_by)"
            " VALUES ('Lehi views', 'research', 'air', 'air') RETURNING id"
        ).fetchone()[0]
    a = jason.get("/api/air/thread", params={"file_id": file_id}).json()["thread"]
    b = anna.get("/api/air/thread", params={"file_id": file_id}).json()["thread"]
    assert a == b and a["kind"] == "file" and a["file_id"] == file_id
    assert _send(anna, a["id"]).status_code == 202


def test_402_at_the_cap(jason: TestClient, adb: dict[str, Any]) -> None:
    thread_id = jason.get("/api/air/thread").json()["thread"]["id"]
    dbutil.add_spend(adb["dsn"], "100")
    r = _send(jason, thread_id)
    assert r.status_code == 402, r.text
    body = r.json()
    assert body["error"] == "cap_reached" and body["spend"]["paused"] is True
    with psycopg.connect(adb["dsn"]) as conn:
        state, text = conn.execute(
            "SELECT state, body FROM core.air_message WHERE id = %s", (body["reply_id"],)
        ).fetchone()
        jobs = conn.execute("SELECT count(*) FROM jobs.procrastinate_jobs WHERE task_name = 'scout:air.turn'")
        assert jobs.fetchone()[0] == 0
    assert state == "cap_reached"
    assert text.startswith("AiR reached the monthly limit of $100. It works again on ")
    assert jason.get("/api/air/spend").json()["paused"] is True


def test_clear_moves_the_context(jason: TestClient, adb: dict[str, Any]) -> None:
    thread_id = jason.get("/api/air/thread").json()["thread"]["id"]
    _send(jason, thread_id)
    assert jason.post(f"/api/air/threads/{thread_id}/clear", headers=_csrf(jason)).status_code == 204
    with psycopg.connect(adb["dsn"]) as conn:
        point, last = conn.execute(
            "SELECT t.context_from_message_id, (SELECT max(id) FROM core.air_message WHERE thread_id = t.id)"
            " FROM core.air_thread t WHERE t.id = %s",
            (thread_id,),
        ).fetchone()
    assert point == last
    assert len(jason.get(f"/api/air/threads/{thread_id}/messages").json()["messages"]) == 2


def test_stop_marks_the_reply_stopped(jason: TestClient, anna: TestClient) -> None:
    thread_id = jason.get("/api/air/thread").json()["thread"]["id"]
    reply_id = _send(jason, thread_id).json()["reply_id"]
    assert anna.post(f"/api/air/threads/{thread_id}/stop", headers=_csrf(anna)).status_code == 404
    r = jason.post(f"/api/air/threads/{thread_id}/stop", headers=_csrf(jason))
    assert r.status_code == 200, r.text
    assert [(m["id"], m["state"]) for m in r.json()["messages"]] == [(reply_id, "stopped")]
    again = jason.post(f"/api/air/threads/{thread_id}/stop", headers=_csrf(jason))
    assert again.json()["messages"] == []


def test_revert_hides_the_last_exchange(jason: TestClient, adb: dict[str, Any]) -> None:
    thread_id = jason.get("/api/air/thread").json()["thread"]["id"]
    _send(jason, thread_id, text="First question")
    second = _send(jason, thread_id, text="Second question").json()
    r = jason.post(f"/api/air/threads/{thread_id}/revert", headers=_csrf(jason))
    assert r.status_code == 200, r.text
    assert r.json() == {"hidden": [second["message"]["id"], second["reply_id"]], "text": "Second question"}
    shown = jason.get(f"/api/air/threads/{thread_id}/messages").json()["messages"]
    assert [m["body"] for m in shown if m["role"] == "user"] == ["First question"]
    with psycopg.connect(adb["dsn"]) as conn:
        state = conn.execute(
            "SELECT state FROM core.air_message WHERE id = %s", (second["reply_id"],)
        ).fetchone()[0]
    assert state == "stopped"
    jason.post(f"/api/air/threads/{thread_id}/revert", headers=_csrf(jason))
    empty = jason.post(f"/api/air/threads/{thread_id}/revert", headers=_csrf(jason))
    assert empty.json() == {"hidden": [], "text": None}
    assert jason.get(f"/api/air/threads/{thread_id}/messages").json()["messages"] == []


def test_run_read_and_cancel(jason: TestClient, anna: TestClient, adb: dict[str, Any]) -> None:
    thread_id = jason.get("/api/air/thread").json()["thread"]["id"]
    with psycopg.connect(adb["dsn"], autocommit=True) as conn:
        run_id = conn.execute(
            "INSERT INTO core.air_run (thread_id, kind, task, progress_total) VALUES (%s, 'photo_review', "
            "'x', 3)"
            " RETURNING id",
            (thread_id,),
        ).fetchone()[0]
    run = jason.get(f"/api/air/runs/{run_id}").json()["run"]
    assert run["state"] == "queued" and run["progress"] == {"done": 0, "total": 3}
    assert anna.get(f"/api/air/runs/{run_id}").status_code == 404
    r = jason.post(f"/api/air/runs/{run_id}/cancel", headers=_csrf(jason))
    assert r.status_code == 200 and r.json()["run"]["state"] == "cancelled"


def test_change_needs_csrf_and_a_person(jason: TestClient, asettings: Settings) -> None:
    thread_id = jason.get("/api/air/thread").json()["thread"]["id"]
    r = jason.post(
        f"/api/air/threads/{thread_id}/messages", json={"text": "x", "client_id": str(uuid.uuid4())}
    )
    assert r.status_code == 403
    with TestClient(create_app(asettings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        assert c.get("/api/air/spend").status_code == 401


def test_bad_text_is_refused(jason: TestClient) -> None:
    thread_id = jason.get("/api/air/thread").json()["thread"]["id"]
    assert _send(jason, thread_id, text="").status_code == 422
    assert _send(jason, thread_id, text="x" * 4001).status_code == 422

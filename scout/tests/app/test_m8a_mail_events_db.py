"""M8a app route tests against a real database (set SCOUT_TEST_PG_URL, see conftest.py).

Covered: each route needs a session, the change route needs the CSRF token, and the setting
"Hide sender and subject" belongs to the caller only.
"""

from __future__ import annotations

from collections.abc import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient

from scout.api.config import Settings
from scout.mail.listener import hide_setting_key
from tests.app.conftest import make_user
from tests.app.test_app_db import _csrf, _enroll, _new_client


@pytest.fixture(scope="module")
def member(db_settings: Settings, database: dict) -> Iterator[tuple[TestClient, int]]:
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        username = make_user(conn, "member")
        user_id = conn.execute("SELECT id FROM auth.app_user WHERE username = %s", (username,)).fetchone()[0]  # type: ignore[index]
    with _new_client(db_settings) as c:
        _enroll(c, username)
        yield c, user_id


def test_each_route_needs_a_session(db_settings: Settings) -> None:
    with _new_client(db_settings) as c:
        assert c.get("/api/mail/events").status_code == 401
        assert c.get("/api/mail/push-settings").status_code == 401
        assert c.put("/api/mail/push-settings", json={"hide_content": True}).status_code == 401


def test_hide_setting_round_trip(member: tuple[TestClient, int], superuser: psycopg.Connection) -> None:
    c, user_id = member
    assert c.get("/api/mail/push-settings").json() == {"hide_content": False}
    # A change with no CSRF token is refused.
    assert c.put("/api/mail/push-settings", json={"hide_content": True}).status_code == 403
    r = c.put("/api/mail/push-settings", json={"hide_content": True}, headers=_csrf(c))
    assert r.status_code == 200 and r.json() == {"hide_content": True}
    assert c.get("/api/mail/push-settings").json() == {"hide_content": True}
    row = superuser.execute(
        "SELECT value, updated_by FROM ops.setting WHERE key = %s", (hide_setting_key(user_id),)
    ).fetchone()
    assert row == (True, f"user:{user_id}")
    r = c.put("/api/mail/push-settings", json={"hide_content": False}, headers=_csrf(c))
    assert r.json() == {"hide_content": False}
    assert (
        c.put(
            "/api/mail/push-settings", json={"hide_content": "x", "user_id": 1}, headers=_csrf(c)
        ).status_code
        == 422
    )

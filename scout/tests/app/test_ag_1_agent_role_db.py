"""AG-1 check "the role agent exists, and auth checks the role" (subsystem-ai-agents.md section 12).

The agent user signs in only on the agent MCP path (work package AG-4a). The app session API must refuse
it, also when a valid full session row exists for it. These tests need a database (see conftest.py).
"""

from __future__ import annotations

import secrets
from collections.abc import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient

from scout.api.app import create_app
from scout.api.config import Settings
from scout.auth.sessions import SESSION_COOKIE, token_hash
from tests.app.conftest import ORIGIN, make_user


@pytest.fixture
def client(db_settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(db_settings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        yield c


def _full_session(conn: psycopg.Connection, settings: Settings, username: str) -> str:
    """Insert a full session (TOTP step passed) for the user. Return the session token."""
    token = secrets.token_urlsafe(32)
    conn.execute(
        """
        INSERT INTO auth.session (user_id, token_hash, mfa_passed_at, expires_at)
        SELECT id, %s, now(), now() + interval '1 day' FROM auth.app_user WHERE username = %s
        """,
        (token_hash(settings.session_key, token), username),
    )
    return token


def test_agent_role_is_a_valid_user_role(superuser: psycopg.Connection) -> None:
    name = make_user(superuser, "agent")
    row = superuser.execute("SELECT role FROM auth.app_user WHERE username = %s", (name,)).fetchone()
    assert row == ("agent",)


def test_agent_session_is_refused_by_the_app(
    client: TestClient, db_settings: Settings, superuser: psycopg.Connection
) -> None:
    member = make_user(superuser, "member")
    agent = make_user(superuser, "agent")
    member_token = _full_session(superuser, db_settings, member)
    agent_token = _full_session(superuser, db_settings, agent)

    client.cookies.set(SESSION_COOKIE, member_token)
    assert client.get("/api/auth/me").status_code == 200, "The control case (member) must pass."

    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE, agent_token)
    assert client.get("/api/auth/me").status_code == 401, "The app must refuse a session of the agent role."

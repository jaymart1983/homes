"""Email login names (AIR-PLAN S4, migration 1241). Run with a database (see conftest.py).

Checks:
- A login name can be an email address. The login accepts it in any case.
- The trigger copies an address to ops.user_contact. A name that is not an address gives a row with no email.
- A change of the login name changes the contact address.
- The old CHECK still refuses characters outside the set and names longer than 254 characters.
The addresses are on the reserved test domain example.org.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient

from scout.api.app import create_app
from scout.api.config import Settings
from scout.auth.passwords import hash_password
from tests.app.conftest import ORIGIN, PASSWORD


@pytest.fixture
def client(db_settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(db_settings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        yield c


def _add_user(conn: psycopg.Connection, username: str) -> int:
    row = conn.execute(
        "INSERT INTO auth.app_user (username, display_name, role, pw_hash)"
        " VALUES (%s, 'Mail User', 'member', %s)"
        " RETURNING id",
        (username, hash_password(PASSWORD)),
    ).fetchone()
    assert row is not None
    return int(row[0])


def _contact(conn: psycopg.Connection, user_id: int) -> tuple | None:
    return conn.execute(
        "SELECT email, notify_email, notify_push FROM ops.user_contact WHERE user_id = %s", (user_id,)
    ).fetchone()


def test_an_email_login_name_logs_in(client: TestClient, superuser: psycopg.Connection) -> None:
    address = f"pat.{secrets.token_hex(3)}+scout@example.org"
    user_id = _add_user(superuser, address)
    r = client.post("/api/auth/login", json={"username": address.upper(), "password": PASSWORD})
    assert r.status_code == 200, r.text
    assert r.json()["next"] == "enroll"
    assert _contact(superuser, user_id) == (address, True, True)


def test_a_long_email_login_name_fits(client: TestClient, superuser: psycopg.Connection) -> None:
    address = f"{secrets.token_hex(3)}{'a' * 50}@{'b' * 60}.example.org"
    assert 64 < len(address) <= 254
    _add_user(superuser, address)
    r = client.post("/api/auth/login", json={"username": address, "password": PASSWORD})
    assert r.status_code == 200, r.text


def test_the_contact_follows_the_login_name(superuser: psycopg.Connection) -> None:
    name = f"plain{secrets.token_hex(3)}"
    user_id = _add_user(superuser, name)
    assert _contact(superuser, user_id) == (None, True, True)
    address = f"{name}@example.org"
    superuser.execute("UPDATE auth.app_user SET username = %s WHERE id = %s", (address, user_id))
    assert _contact(superuser, user_id) == (address, True, True)
    superuser.execute("UPDATE ops.user_contact SET notify_email = false WHERE user_id = %s", (user_id,))
    superuser.execute("UPDATE auth.app_user SET username = %s WHERE id = %s", (name, user_id))
    assert _contact(superuser, user_id) == (None, False, True)


@pytest.mark.parametrize("bad", ["Upper@example.org", "a b@example.org", "x" * 255, "semi;colon"])
def test_the_check_refuses_bad_names(superuser: psycopg.Connection, bad: str) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        _add_user(superuser, bad)

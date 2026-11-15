"""OAUTH-UI tests of the Claude API key in Settings, section "AI Service" (set SCOUT_TEST_PG_URL).

Rules:
- GET /api/ai/service gives the state of the key: set or not set, the last 4 characters and the time.
- PUT /api/ai/service/claude-key stores the key encrypted in auth.secret. DELETE removes it.
- Each route is for the admin only and needs the CSRF token. No answer holds the full key.
- The worker reads the encrypted value through ops.ai_service_key_enc() only. It has no right on auth.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient

from scout.api.app import create_app
from scout.api.config import Settings
from scout.auth import ai_key
from scout.auth.crypto import DecryptError, SecretBox
from tests.app.conftest import ORIGIN
from tests.app.test_mcp00_oauth_db import enroll
from tests.app.test_mcp01_oauth_db import _csrf, login

# A test value with the form of a key. It is not a real key.
TEST_KEY = "sk-ant-test-" + "a1b2c3d4" * 4 + "wxyz"
URL = "/api/ai/service"
KEY_URL = "/api/ai/service/claude-key"


@pytest.fixture
def admin(db_settings: Settings, superuser: psycopg.Connection) -> Iterator[TestClient]:
    username, secret = enroll(superuser, db_settings, role="admin")
    with TestClient(create_app(db_settings), base_url=ORIGIN) as c:
        login(c, username, secret)
        yield c


def _count(superuser: psycopg.Connection) -> int:
    row = superuser.execute(
        "SELECT count(*) FROM auth.secret WHERE key = %s", (ai_key.SECRET_NAME,)
    ).fetchone()
    assert row is not None
    return row[0]


@pytest.fixture(autouse=True)
def _no_key(superuser: psycopg.Connection) -> None:
    superuser.execute("DELETE FROM auth.secret WHERE key = %s", (ai_key.SECRET_NAME,))


def test_set_read_and_remove_the_key(admin: TestClient, superuser, db_settings) -> None:
    r = admin.get(URL)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert r.json()["claude_key"] == {"set": False, "last4": None, "updated_at": None}

    r = admin.put(KEY_URL, json={"key": f"  {TEST_KEY}\n"}, headers=_csrf(admin))
    assert r.status_code == 200, r.text
    state = r.json()["claude_key"]
    assert state["set"] is True and state["last4"] == "wxyz" and state["updated_at"] is not None
    assert TEST_KEY not in r.text

    # The key is encrypted with the AI key store key. The plain key is not in the row.
    enc, by = superuser.execute(
        "SELECT value_enc, updated_by FROM auth.secret WHERE key = %s", (ai_key.SECRET_NAME,)
    ).fetchone()
    assert TEST_KEY.encode() not in bytes(enc) and by.startswith("user:")
    box = SecretBox(db_settings.ai_key_store_key)
    assert box.decrypt(bytes(enc), ai_key.CONTEXT) == TEST_KEY.encode()
    # The secret store key cannot decrypt it. The worker does not hold that key (S5).
    with pytest.raises(DecryptError):
        SecretBox(db_settings.secret_store_key).decrypt(bytes(enc), ai_key.CONTEXT)

    r = admin.get(URL)
    assert r.json()["claude_key"]["last4"] == "wxyz" and TEST_KEY not in r.text

    # Replace keeps one row.
    new_key = TEST_KEY[:-4] + "9876"
    assert (
        admin.put(KEY_URL, json={"key": new_key}, headers=_csrf(admin)).json()["claude_key"]["last4"]
        == "9876"
    )
    assert superuser.execute(
        "SELECT count(*) FROM auth.secret WHERE key = %s", (ai_key.SECRET_NAME,)
    ).fetchone() == (1,)

    r = admin.delete(KEY_URL, headers=_csrf(admin))
    assert r.status_code == 200
    assert r.json()["claude_key"] == {"set": False, "last4": None, "updated_at": None}
    assert admin.delete(KEY_URL, headers=_csrf(admin)).status_code == 404


@pytest.mark.parametrize(
    "body",
    [{}, {"key": ""}, {"key": "short"}, {"key": TEST_KEY + " x"}, {"key": TEST_KEY + "é"}, {"key": 5}],
)
def test_bad_key_is_refused_and_not_echoed(admin: TestClient, superuser, body: dict) -> None:
    r = admin.put(KEY_URL, json=body, headers=_csrf(admin))
    assert r.status_code == 422, r.text
    value = body.get("key")
    if isinstance(value, str) and value:
        assert value not in r.text
    assert superuser.execute(
        "SELECT count(*) FROM auth.secret WHERE key = %s", (ai_key.SECRET_NAME,)
    ).fetchone() == (0,)


def test_long_key_is_refused_and_not_echoed(admin: TestClient) -> None:
    value = "k" * 5000
    r = admin.put(KEY_URL, json={"key": value}, headers=_csrf(admin))
    assert r.status_code in (413, 422) and value not in r.text


def test_routes_are_for_the_admin_with_csrf(admin: TestClient, superuser, db_settings) -> None:
    # No CSRF token.
    assert admin.put(KEY_URL, json={"key": TEST_KEY}, headers={"Origin": ORIGIN}).status_code == 403
    assert admin.delete(KEY_URL, headers={"Origin": ORIGIN}).status_code == 403
    # No session.
    with TestClient(create_app(db_settings), base_url=ORIGIN) as anon:
        assert anon.get(URL).status_code == 401
    # A member.
    username, secret = enroll(superuser, db_settings, role="member")
    with TestClient(create_app(db_settings), base_url=ORIGIN) as member:
        login(member, username, secret)
        assert member.get(URL).status_code == 403
        assert member.put(KEY_URL, json={"key": TEST_KEY}, headers=_csrf(member)).status_code == 403
        assert member.delete(KEY_URL, headers=_csrf(member)).status_code == 403
    assert superuser.execute(
        "SELECT count(*) FROM auth.secret WHERE key = %s", (ai_key.SECRET_NAME,)
    ).fetchone() == (0,)


def test_worker_reads_the_key_through_the_function_only(admin: TestClient, superuser, db_settings) -> None:
    assert admin.put(KEY_URL, json={"key": TEST_KEY}, headers=_csrf(admin)).status_code == 200
    box = SecretBox(db_settings.ai_key_store_key)
    with superuser.transaction():
        superuser.execute("SET LOCAL ROLE scout_worker")
        (enc,) = superuser.execute("SELECT ops.ai_service_key_enc()").fetchone()
        assert box.decrypt(bytes(enc), ai_key.CONTEXT) == TEST_KEY.encode()
    with pytest.raises(psycopg.errors.InsufficientPrivilege), superuser.transaction():
        superuser.execute("SET LOCAL ROLE scout_worker")
        superuser.execute("SELECT value_enc FROM auth.secret")
    for role in ("scout_explorer", "scout_readonly"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), superuser.transaction():
            superuser.execute(f"SET LOCAL ROLE {role}")
            superuser.execute("SELECT ops.ai_service_key_enc()")


def test_worker_key_helper(admin: TestClient, database: dict, db_settings) -> None:
    box = SecretBox(db_settings.ai_key_store_key)

    async def read(key_box: SecretBox) -> str | None:
        async with await psycopg.AsyncConnection.connect(database["dsn"], autocommit=True) as conn:
            await conn.execute("SET ROLE scout_worker")
            return await ai_key.worker_claude_key(conn, key_box)

    assert asyncio.run(read(box)) is None
    assert admin.put(KEY_URL, json={"key": TEST_KEY}, headers=_csrf(admin)).status_code == 200
    assert asyncio.run(read(box)) == TEST_KEY
    # A wrong key gives None. The caller then uses the file secret.
    assert asyncio.run(read(SecretBox(b"\x01" * 32))) is None
    # The secret store key is a wrong key for this row.
    assert asyncio.run(read(SecretBox(db_settings.secret_store_key))) is None


def test_no_ai_key_store_key(superuser: psycopg.Connection, db_settings: Settings) -> None:
    """Without SCOUT_AI_KEY_STORE_KEY the app reads the state but stores no key."""
    settings = dataclasses.replace(db_settings, ai_key_store_key=None)
    username, secret = enroll(superuser, settings, role="admin")
    with TestClient(create_app(settings), base_url=ORIGIN) as c:
        login(c, username, secret)
        assert c.get(URL).json()["claude_key"] == {"set": False, "last4": None, "updated_at": None}
        r = c.put(KEY_URL, json={"key": TEST_KEY}, headers=_csrf(c))
        assert r.status_code == 503 and "SCOUT_AI_KEY_STORE_KEY" in r.text and TEST_KEY not in r.text
        assert _count(superuser) == 0
        # A row from an older app shows as set with no characters. The admin can remove it.
        superuser.execute(
            "INSERT INTO auth.secret (key, value_enc, updated_by) VALUES (%s, %s, 'test')",
            (ai_key.SECRET_NAME, SecretBox(db_settings.secret_store_key).encrypt(b"old", ai_key.CONTEXT)),
        )
        state = c.get(URL).json()["claude_key"]
        assert state["set"] is True and state["last4"] is None
        assert c.delete(KEY_URL, headers=_csrf(c)).status_code == 200
        assert _count(superuser) == 0


def test_old_row_from_the_secret_store_key(admin: TestClient, superuser, db_settings) -> None:
    """A row encrypted with SCOUT_SECRET_STORE_KEY (before 2026-11-16) shows as set with no characters."""
    old = SecretBox(db_settings.secret_store_key).encrypt(TEST_KEY.encode(), ai_key.CONTEXT)
    superuser.execute(
        "INSERT INTO auth.secret (key, value_enc, updated_by) VALUES (%s, %s, 'test')",
        (ai_key.SECRET_NAME, old),
    )
    state = admin.get(URL).json()["claude_key"]
    assert state["set"] is True and state["last4"] is None
    # A new key replaces the old row.
    r = admin.put(KEY_URL, json={"key": TEST_KEY}, headers=_csrf(admin))
    assert r.json()["claude_key"]["last4"] == "wxyz" and _count(superuser) == 1

"""Review tests against a real database (set SCOUT_TEST_PG_URL, see conftest.py).

A password change or a TOTP change must end the OAuth access of the user, not only the web sessions:
- POST /api/auth/password
- POST /api/auth/totp/enroll/confirm
- python -m scout.auth.cli set-password
- python -m scout.auth.cli reset-totp
Each one revokes the OAuth tokens of the user and removes the unused authorization codes of the user.
The tokens of a different user stay.
"""

from __future__ import annotations

import getpass
import time
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from scout.api.app import create_app
from scout.api.config import Settings
from scout.auth import cli, totp
from tests.app.conftest import ORIGIN, PASSWORD
from tests.app.test_app_db import _code
from tests.app.test_mcp00_oauth_db import (
    CLAUDE_ID,
    CLAUDE_REDIRECT,
    auth_params,
    call_overview,
    claude_tokens,
    enroll,
    get_code,
    mcp_call,
    new_verifier,
    token_request,
)
from tests.app.test_mcp01_oauth_db import _csrf, _refresh, login

NEW_PASSWORD = "a new long password for the review"
_ADDRESSES = (f"203.0.113.{n}" for n in range(200, 250))


@pytest.fixture(scope="module")
def client(db_settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(db_settings), base_url=ORIGIN) as c:
        yield c


@pytest.fixture
def session_client(db_settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(db_settings), base_url=ORIGIN) as c:
        yield c


def _pending_code(c: TestClient, username: str, secret: bytes) -> dict[str, str]:
    """Approve a client and return the token request data of the code. Do not use the code."""
    verifier = new_verifier()
    q = get_code(c, auth_params(CLAUDE_ID, CLAUDE_REDIRECT, verifier), username, secret)
    return {
        "grant_type": "authorization_code",
        "code": q["code"],
        "client_id": CLAUDE_ID,
        "redirect_uri": CLAUDE_REDIRECT,
        "code_verifier": verifier,
    }


def _assert_oauth_ended(settings: Settings, c: TestClient, tokens: dict, pending: dict[str, str]) -> None:
    assert mcp_call(c, tokens["access_token"], "tools/list").status_code == 401
    # The refused token requests come from a different address. Thus they do not use the failure
    # limit of the shared test client (the rate limit tests of MCP-01 use the same database).
    with TestClient(create_app(settings), base_url=ORIGIN, client=(next(_ADDRESSES), 50000)) as far:
        r = _refresh(far, tokens["refresh_token"])
        assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
        r = token_request(far, pending)
        assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


def _counts(superuser, username: str) -> tuple[int, int]:
    """Return the number of active tokens and the number of unused codes of the user."""
    row = superuser.execute(
        """
        SELECT (SELECT count(*) FROM auth.oauth_token t WHERE t.user_id = u.id AND t.revoked_at IS NULL),
               (SELECT count(*) FROM auth.oauth_code c WHERE c.user_id = u.id AND c.used_at IS NULL)
          FROM auth.app_user u WHERE u.username = %s
        """,
        (username,),
    ).fetchone()
    return row[0], row[1]


def test_password_change_revokes_oauth_tokens_and_codes(
    session_client: TestClient, client: TestClient, superuser, db_settings
) -> None:
    username, secret = enroll(superuser, db_settings)
    other_user, other_secret = enroll(superuser, db_settings)
    tokens = claude_tokens(client, username, secret)
    other = claude_tokens(client, other_user, other_secret)
    pending = _pending_code(client, username, secret)
    call_overview(client, tokens["access_token"])

    c = session_client
    login(c, username, secret)
    # A wrong current password changes nothing.
    r = c.post(
        "/api/auth/password",
        json={"current_password": "not the password", "new_password": NEW_PASSWORD},
        headers=_csrf(c),
    )
    assert r.status_code == 401
    assert _counts(superuser, username) == (2, 1)
    r = c.post(
        "/api/auth/password",
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        headers=_csrf(c),
    )
    assert r.status_code == 200, r.text
    assert _counts(superuser, username) == (0, 0)
    _assert_oauth_ended(db_settings, client, tokens, pending)
    # The current session stays. The tokens of the other user stay.
    assert c.get("/api/auth/me").status_code == 200
    call_overview(client, other["access_token"])


def test_totp_delete_and_enroll_revoke_oauth_tokens_and_codes(
    session_client: TestClient, client: TestClient, superuser, db_settings
) -> None:
    username, secret = enroll(superuser, db_settings)
    tokens = claude_tokens(client, username, secret)
    pending = _pending_code(client, username, secret)

    c = session_client
    login(c, username, secret)
    # OAUTH-UI: a new authenticator app needs a delete of the old one first. The delete ends the grants.
    code = totp.code_at(secret, int(time.time() // totp.STEP_SECONDS))
    r = c.post("/api/auth/totp/delete", json={"password": PASSWORD, "code": code}, headers=_csrf(c))
    assert r.status_code == 200, r.text
    assert _counts(superuser, username) == (0, 0)
    r = c.post("/api/auth/totp/enroll/start", json={"password": PASSWORD}, headers=_csrf(c))
    assert r.status_code == 200, r.text
    start = r.json()
    r = c.post(
        "/api/auth/totp/enroll/confirm",
        json={"enroll_token": start["enroll_token"], "code": _code(start["secret"])},
        headers=_csrf(c),
    )
    assert r.status_code == 200, r.text
    assert _counts(superuser, username) == (0, 0)
    _assert_oauth_ended(db_settings, client, tokens, pending)


@pytest.mark.parametrize("command", ["set-password", "reset-totp"])
def test_cli_revokes_oauth_tokens_and_codes(
    command: str, client: TestClient, superuser, db_settings, monkeypatch, capsys
) -> None:
    username, secret = enroll(superuser, db_settings)
    other_user, other_secret = enroll(superuser, db_settings)
    tokens = claude_tokens(client, username, secret)
    other = claude_tokens(client, other_user, other_secret)
    pending = _pending_code(client, username, secret)

    monkeypatch.setattr(cli, "load_settings", lambda: db_settings)
    monkeypatch.setattr(getpass, "getpass", lambda prompt="": NEW_PASSWORD)
    assert cli.main([command, username]) == 0
    out = capsys.readouterr().out
    assert "session" in out and "AI connection" in out
    assert NEW_PASSWORD not in out

    assert _counts(superuser, username) == (0, 0)
    _assert_oauth_ended(db_settings, client, tokens, pending)
    call_overview(client, other["access_token"])

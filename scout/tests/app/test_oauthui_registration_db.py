"""OAUTH-UI tests against a real database: "Client registration" with a pending client.

- The toggle in Admin > Settings turns /register on for 15 minutes or less and off again (admin only).
- A registration makes a pending client. The answer is a normal RFC 7591 answer.
- A pending client cannot get a code from a member and cannot get a token.
- Only one pending client at a time. A second registration gets an error.
- The admin approves or denies in Admin > Settings, on the consent page, or with a command.
- Approve makes the client active. Deny deletes it. Each of them turns the registration off.
"""

from __future__ import annotations

from collections.abc import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient

from scout.api.app import create_app
from scout.api.config import Settings
from scout.auth import oauth_admin
from scout.auth import oauth_config as cfg
from tests.app.conftest import ORIGIN, PASSWORD
from tests.app.test_mcp00_oauth_db import (
    approve,
    auth_params,
    code_now,
    enroll,
    get_code,
    mcp_call,
    new_verifier,
    token_request,
)
from tests.app.test_mcp01_oauth_db import _csrf, login

APP_URI = "https://newapp.example.test/oauth/callback"
URL = "/api/ai/registration"


@pytest.fixture(scope="module")
def client(db_settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(db_settings), base_url=ORIGIN) as c:
        yield c


@pytest.fixture
def admin(db_settings: Settings, superuser: psycopg.Connection) -> Iterator[TestClient]:
    """A client with a full admin session. The test starts with no window and no pending client."""
    superuser.execute("UPDATE auth.oauth_register_window SET closed_at = now() WHERE closed_at IS NULL")
    superuser.execute("DELETE FROM auth.oauth_client WHERE pending_at IS NOT NULL")
    superuser.execute("DELETE FROM auth.login_attempt WHERE kind = 'register'")
    username, secret = enroll(superuser, db_settings, role="admin")
    with TestClient(create_app(db_settings), base_url=ORIGIN) as c:
        login(c, username, secret)
        c.admin_name = username  # type: ignore[attr-defined]
        c.admin_secret = secret  # type: ignore[attr-defined]
        yield c


def _register(c: TestClient, name: str = "New app", uri: str = APP_URI):
    return c.post(
        "/register",
        json={
            "redirect_uris": [uri],
            "client_name": name,
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"],
        },
    )


def _on(c: TestClient) -> dict:
    r = c.post(URL, json={"on": True}, headers=_csrf(c))
    assert r.status_code == 200, r.text
    return r.json()


def _token(c: TestClient, client_id: str, code: str, verifier: str):
    return token_request(
        c,
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": APP_URI,
            "code_verifier": verifier,
            "client_id": client_id,
        },
    )


def test_toggle_is_for_the_admin_only_and_needs_csrf(admin: TestClient, superuser, db_settings) -> None:
    member, secret = enroll(superuser, db_settings, role="member")
    with TestClient(create_app(db_settings), base_url=ORIGIN) as c:
        login(c, member, secret)
        assert c.get(URL).status_code == 403
        assert c.post(URL, json={"on": True}, headers=_csrf(c)).status_code == 403
        assert c.post(URL + "/1/approve", headers=_csrf(c)).status_code == 403
        assert c.post(URL + "/1/deny", headers=_csrf(c)).status_code == 403
    assert admin.post(URL, json={"on": True}, headers={"Origin": ORIGIN}).status_code == 403
    assert admin.post(URL + "/1/approve", headers={"Origin": ORIGIN}).status_code == 403
    assert admin.post(URL + "/1/deny", headers={"Origin": ORIGIN}).status_code == 403
    assert admin.get(URL).json()["on"] is False


def test_toggle_turns_register_on_for_15_minutes_and_off(
    admin: TestClient, client: TestClient, superuser
) -> None:
    # Off by default.
    state = admin.get(URL)
    assert state.status_code == 200 and state.headers["cache-control"] == "no-store"
    assert state.json() == {"on": False, "open_until": None, "minutes": 15, "pending": []}
    assert _register(client).status_code == 403

    state = _on(admin)
    assert state["on"] is True and state["pending"] == []
    # The safety timeout: the window ends by itself after 15 minutes, and it accepts one client.
    row = superuser.execute(
        "SELECT open_until - opened_at = interval '15 minutes', max_clients, opened_by ~ '^user:[0-9]+$'"
        " FROM auth.oauth_register_window WHERE closed_at IS NULL"
    ).fetchall()
    assert row == [(True, 1, True)]
    assert "registration_endpoint" in client.get("/.well-known/oauth-authorization-server").json()

    r = admin.post(URL, json={"on": False}, headers=_csrf(admin))
    assert r.status_code == 200 and r.json()["on"] is False
    assert _register(client).status_code == 403
    assert admin.post(URL, json={}, headers=_csrf(admin)).status_code == 422

    # After the timeout, the registration is off with no admin step.
    _on(admin)
    superuser.execute(
        "UPDATE auth.oauth_register_window SET opened_at = now() - interval '15 minutes',"
        " open_until = now() - interval '1 second' WHERE closed_at IS NULL"
    )
    assert admin.get(URL).json()["on"] is False
    assert _register(client).status_code == 403


def test_registration_makes_a_pending_client_that_cannot_authenticate(
    admin: TestClient, client: TestClient, superuser, db_settings
) -> None:
    _on(admin)
    r = _register(client, "Inspector")
    assert r.status_code == 201, r.text
    body = r.json()
    # A normal RFC 7591 answer.
    assert body["client_id"].startswith("scout-dcr-") and body["redirect_uris"] == [APP_URI]
    assert body["token_endpoint_auth_method"] == "none" and body["client_name"] == "Inspector"
    assert "pending" not in r.text

    state = admin.get(URL).json()
    # The one permitted registration closed the window.
    assert state["on"] is False
    assert len(state["pending"]) == 1
    row = state["pending"][0]
    assert row["client_id"] == body["client_id"] and row["client_name"] == "Inspector"
    assert row["redirect_uris"] == [APP_URI] and row["registered_at"]
    assert "registered_ip" in row
    # The pending client is not in the client list.
    assert body["client_id"] not in admin.get("/api/ai/clients").text
    # The admins get one notification. The worker sends it as a push.
    note = superuser.execute(
        "SELECT user_id, severity, link, refs->>'oauth_client_id' FROM ops.notification"
        " WHERE kind = 'oauth.registration' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert note == (None, "warning", "/admin/settings", str(row["id"]))

    # Only one pending client at a time: a second registration gets an error, also with an open window.
    _on(admin)
    r = _register(client, "Second")
    assert r.status_code == 403 and "waits for the approval" in r.json()["error_description"]
    assert len(admin.get(URL).json()["pending"]) == 1

    # A member cannot approve the pending client on the consent page. The client stays pending.
    member, member_secret = enroll(superuser, db_settings, role="member")
    verifier = new_verifier()
    params = auth_params(body["client_id"], APP_URI, verifier)
    page = client.get("/authorize", params=params)
    assert page.status_code == 200
    assert (
        "Inspector" in page.text and APP_URI in page.text and "Only a Scout admin can approve it" in page.text
    )
    r = approve(client, params, member, PASSWORD, code_now(member_secret))
    assert r.status_code == 403 and "waits for the approval of the Scout admin" in r.text
    assert "code=" not in r.text
    assert len(admin.get(URL).json()["pending"]) == 1
    # A token request of the pending client is refused.
    r = token_request(
        client, {"grant_type": "refresh_token", "refresh_token": "sgrt_x", "client_id": body["client_id"]}
    )
    assert r.status_code == 401 and r.json()["error"] == "invalid_client"

    # Deny deletes the pending client and turns the registration off.
    r = admin.post(f"{URL}/{row['id']}/deny", headers=_csrf(admin))
    assert r.status_code == 200 and r.json() == {
        "on": False,
        "open_until": None,
        "minutes": 15,
        "pending": [],
    }
    assert superuser.execute(
        "SELECT count(*) FROM auth.oauth_client WHERE client_id = %s", (body["client_id"],)
    ).fetchone() == (0,)
    assert _register(client).status_code == 403
    assert client.get("/authorize", params=params).status_code == 400
    assert admin.post(f"{URL}/{row['id']}/deny", headers=_csrf(admin)).status_code == 404
    assert admin.post(f"{URL}/{row['id']}/approve", headers=_csrf(admin)).status_code == 404


def test_admin_approves_in_settings_and_the_client_works(
    admin: TestClient, client: TestClient, superuser, db_settings
) -> None:
    _on(admin)
    body = _register(client, "Approved app").json()
    row = admin.get(URL).json()["pending"][0]
    # The admin opens the registration again by mistake. The approval turns it off at once.
    _on(admin)
    r = admin.post(f"{URL}/{row['id']}/approve", headers=_csrf(admin))
    assert r.status_code == 200 and r.json()["on"] is False and r.json()["pending"] == []
    assert _register(client, "Late").status_code == 403
    assert admin.post(f"{URL}/{row['id']}/approve", headers=_csrf(admin)).status_code == 404

    listed = next(
        x for x in admin.get("/api/ai/clients").json()["clients"] if x["client_id"] == body["client_id"]
    )
    assert listed["registration"] == "dcr" and listed["client_name"] == "Approved app"
    # A member connects the active client now.
    member, member_secret = enroll(superuser, db_settings, role="member")
    verifier = new_verifier()
    q = get_code(client, auth_params(body["client_id"], APP_URI, verifier), member, member_secret)
    r = _token(client, body["client_id"], q["code"], verifier)
    assert r.status_code == 200, r.text
    assert mcp_call(client, r.json()["access_token"], "tools/list").status_code == 200


def test_admin_approval_on_the_consent_page_also_approves_the_client(
    admin: TestClient, client: TestClient, superuser
) -> None:
    _on(admin)
    body = _register(client, "Consent app").json()
    _on(admin)
    verifier = new_verifier()
    params = auth_params(body["client_id"], APP_URI, verifier)
    # A wrong TOTP code approves nothing.
    r = approve(client, params, admin.admin_name, PASSWORD, "000000")  # type: ignore[attr-defined]
    assert r.status_code == 401
    assert len(admin.get(URL).json()["pending"]) == 1
    # The admin signs in on the consent page (password and TOTP). This approves the client too.
    q = get_code(client, params, admin.admin_name, admin.admin_secret)  # type: ignore[attr-defined]
    state = admin.get(URL).json()
    assert state == {"on": False, "open_until": None, "minutes": 15, "pending": []}
    assert superuser.execute(
        "SELECT pending_at IS NULL FROM auth.oauth_client WHERE client_id = %s", (body["client_id"],)
    ).fetchone() == (True,)
    r = _token(client, body["client_id"], q["code"], verifier)
    assert r.status_code == 200, r.text
    assert mcp_call(client, r.json()["access_token"], "tools/list").status_code == 200
    # The page of an active client has no "new app" note.
    page = client.get("/authorize", params=auth_params(body["client_id"], APP_URI, new_verifier()))
    assert page.status_code == 200 and "Only a Scout admin can approve it" not in page.text


def test_register_is_limited_by_address(admin: TestClient, db_settings: Settings) -> None:
    with TestClient(create_app(db_settings), base_url=ORIGIN, client=("203.0.113.77", 50000)) as c:
        for _ in range(5):
            assert _register(c).status_code == 403
        _on(admin)
        assert _register(c).status_code == 429
    assert admin.get(URL).json()["pending"] == []


def test_cli_approve_and_deny(admin: TestClient, client: TestClient, superuser) -> None:
    with pytest.raises(SystemExit, match="No client waits"):
        oauth_admin.approve_pending(superuser)
    with pytest.raises(SystemExit, match="No client waits"):
        oauth_admin.deny_pending(superuser)
    # The default window of the command is 15 minutes.
    oauth_admin.open_register(superuser, cfg.REGISTER_DEFAULT_MINUTES, 1)
    assert cfg.REGISTER_DEFAULT_MINUTES == 15 and admin.get(URL).json()["on"] is True
    body = _register(client, "CLI app").json()
    rows = {row[0]: row[7] for row in oauth_admin.list_clients(superuser)}
    assert rows[body["client_id"]] == "pending"
    oauth_admin.open_register(superuser, 5, 1)
    assert oauth_admin.deny_pending(superuser) == body["client_id"]
    assert body["client_id"] not in [row[0] for row in oauth_admin.list_clients(superuser)]
    assert admin.get(URL).json() == {"on": False, "open_until": None, "minutes": 15, "pending": []}

    oauth_admin.open_register(superuser, 5, 1)
    body = _register(client, "CLI app 2").json()
    oauth_admin.open_register(superuser, 5, 1)
    assert oauth_admin.approve_pending(superuser) == body["client_id"]
    assert admin.get(URL).json()["on"] is False
    rows = {row[0]: row[7] for row in oauth_admin.list_clients(superuser)}
    assert rows[body["client_id"]] is None
    assert oauth_admin.close_register(superuser) == 0

"""MCP-01 tests against a real database (set SCOUT_TEST_PG_URL, see conftest.py).

The tests cover the full OAuth server of PLAN.md section 7.1 and the acceptance checks of MCP-01:
- Each approval needs the password and a new TOTP code (no TOTP replay).
- A used code that comes back revokes the tokens of its grant.
- Settings "AI connections": the list and the revoke (tokens removed).
- Admin: the manual Gemini client from Settings (secret encrypted, token request with the secret passes).
- /register: closed by default, open only inside an admin window. client_kind from the redirect URI,
  never from client_name. Rate limits on /authorize, /token and /register.
"""

from __future__ import annotations

import time
from collections.abc import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient

from scout.api.app import create_app
from scout.api.config import Settings
from scout.auth import oauth_admin, totp
from scout.auth import oauth_config as cfg
from scout.auth.crypto import SecretBox
from scout.auth.oauth_store import secret_context
from scout.auth.sessions import CSRF_COOKIE, CSRF_HEADER
from tests.app.conftest import ORIGIN, PASSWORD, make_user
from tests.app.test_mcp00_oauth_db import (
    CLAUDE_ID,
    CLAUDE_REDIRECT,
    GOOGLE_URI,
    RESOURCE,
    approve,
    auth_params,
    call_overview,
    claude_tokens,
    code_now,
    enroll,
    get_code,
    mcp_call,
    new_verifier,
    query_of,
    return_url,
    token_request,
)


@pytest.fixture(scope="module")
def client(db_settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(db_settings), base_url=ORIGIN) as c:
        yield c


def _client_at(settings: Settings, ip: str) -> TestClient:
    """Return a client whose requests come from this address."""
    return TestClient(create_app(settings), base_url=ORIGIN, client=(ip, 50000))


def _csrf(c: TestClient) -> dict[str, str]:
    return {CSRF_HEADER: c.cookies.get(CSRF_COOKIE) or "", "Origin": ORIGIN}


def login(c: TestClient, username: str, secret: bytes) -> None:
    """Start a full Scout session in the client (password, then TOTP)."""
    r = c.post(
        "/api/auth/login",
        json={"username": username, "password": PASSWORD, "device_label": "test"},
        headers={"Origin": ORIGIN},
    )
    assert r.status_code == 200, r.text
    code = totp.code_at(secret, int(time.time() // totp.STEP_SECONDS))
    r = c.post("/api/auth/totp", json={"code": code}, headers=_csrf(c))
    assert r.status_code == 200, r.text


@pytest.fixture
def session_client(db_settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(db_settings), base_url=ORIGIN) as c:
        yield c


def _user_id(superuser: psycopg.Connection, username: str) -> int:
    row = superuser.execute("SELECT id FROM auth.app_user WHERE username = %s", (username,)).fetchone()
    assert row is not None
    return row[0]


def _claude_row_id(superuser: psycopg.Connection) -> int:
    row = superuser.execute("SELECT id FROM auth.oauth_client WHERE client_id = %s", (CLAUDE_ID,)).fetchone()
    assert row is not None
    return row[0]


def _refresh(c: TestClient, refresh: str, client_id: str = CLAUDE_ID):
    return token_request(c, {"grant_type": "refresh_token", "refresh_token": refresh, "client_id": client_id})


# Consent: password and a new TOTP code for each approval -------------------------------------------


def test_totp_code_works_for_one_approval_only(client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings)
    code = code_now(secret)
    params = auth_params(CLAUDE_ID, CLAUDE_REDIRECT, new_verifier())
    r = approve(client, params, username, PASSWORD, code)
    assert r.status_code == 200
    assert query_of(return_url(r))["code"].startswith(cfg.CODE_PREFIX)
    # The same code again: refused, also with the right password and a live session of the person.
    params = auth_params(CLAUDE_ID, CLAUDE_REDIRECT, new_verifier())
    r = approve(client, params, username, PASSWORD, code)
    assert r.status_code == 401
    assert "http-equiv" not in r.text
    assert "new TOTP code" in r.text
    # An earlier code is refused too. The next code works.
    step = superuser.execute(
        "SELECT authorize_totp_step FROM auth.app_user WHERE username = %s", (username,)
    ).fetchone()[0]
    r = approve(client, params, username, PASSWORD, totp.code_at(secret, step - 1))
    assert r.status_code == 401
    r = approve(client, params, username, PASSWORD, code_now(secret))
    assert r.status_code == 200


def test_consent_page_shows_full_redirect_uri_and_sends_iss(
    client: TestClient, superuser, db_settings
) -> None:
    username, secret = enroll(superuser, db_settings)
    client_id, _ = oauth_admin.add_generic(superuser, SecretBox(db_settings.secret_store_key), "page")
    long_uri = GOOGLE_URI + "-" + "x" * 120
    params = auth_params(client_id, long_uri, new_verifier(), resource=None)
    page = client.get("/authorize", params=params)
    assert page.status_code == 200
    assert long_uri in page.text
    q = get_code(client, params, username, secret)
    assert q["iss"] == ORIGIN and q["state"] == params["state"]


# Codes: a used code revokes its grant ---------------------------------------------------------------


def test_used_code_revokes_tokens_of_its_grant(client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings)
    other = claude_tokens(client, username, secret)
    verifier = new_verifier()
    q = get_code(client, auth_params(CLAUDE_ID, CLAUDE_REDIRECT, verifier), username, secret)
    data = {
        "grant_type": "authorization_code",
        "code": q["code"],
        "client_id": CLAUDE_ID,
        "redirect_uri": CLAUDE_REDIRECT,
        "code_verifier": verifier,
    }
    r = token_request(client, data)
    assert r.status_code == 200
    first = r.json()
    # A refresh gives tokens of the same grant.
    r = _refresh(client, first["refresh_token"])
    assert r.status_code == 200
    second = r.json()
    assert call_overview(client, second["access_token"])["listings"]["total"] == 249
    # The used code comes back: each token of that grant stops.
    r = token_request(client, data)
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    assert mcp_call(client, first["access_token"], "tools/list").status_code == 401
    assert mcp_call(client, second["access_token"], "tools/list").status_code == 401
    assert _refresh(client, second["refresh_token"]).json()["error"] == "invalid_grant"
    # The other grant of the same person and the same client still works.
    assert call_overview(client, other["access_token"])["listings"]["total"] == 249


def test_used_code_with_other_client_revokes_nothing(client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings)
    verifier = new_verifier()
    q = get_code(client, auth_params(CLAUDE_ID, CLAUDE_REDIRECT, verifier), username, secret)
    data = {
        "grant_type": "authorization_code",
        "code": q["code"],
        "client_id": CLAUDE_ID,
        "code_verifier": verifier,
    }
    tok = token_request(client, data).json()
    inspector, _ = oauth_admin.add_client(
        superuser, SecretBox(db_settings.secret_store_key), "x", "http://localhost:6274/cb", public=True
    )
    r = token_request(client, dict(data, client_id=inspector))
    assert r.json()["error"] == "invalid_grant"
    assert call_overview(client, tok["access_token"])["listings"]["total"] == 249


def test_codes_and_tokens_are_hashes_and_carry_the_grant(client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings)
    tok = claude_tokens(client, username, secret)
    rows = superuser.execute(
        """
        SELECT t.kind, length(t.token_hash), length(t.grant_code_hash),
               EXISTS (SELECT 1 FROM auth.oauth_code c WHERE c.code_hash = t.grant_code_hash)
          FROM auth.oauth_token t JOIN auth.app_user u ON u.id = t.user_id
         WHERE u.username = %s ORDER BY t.id
        """,
        (username,),
    ).fetchall()
    assert rows == [("access", 32, 32, True), ("refresh", 32, 32, True)]
    for value in (tok["access_token"], tok["refresh_token"]):
        dump = superuser.execute(
            "SELECT count(*) FROM auth.oauth_token WHERE position(%s::bytea IN token_hash) > 0",
            (value.encode(),),
        ).fetchone()
        assert dump == (0,)


# Settings: AI connections and revoke ----------------------------------------------------------------


def test_settings_lists_connections_and_revoke_removes_tokens(
    session_client: TestClient, client: TestClient, superuser, db_settings
) -> None:
    username, secret = enroll(superuser, db_settings)
    other_user, other_secret = enroll(superuser, db_settings)
    read_only = claude_tokens(client, username, secret, write=False)
    full = claude_tokens(client, username, secret, write=True, mail=True)
    other = claude_tokens(client, other_user, other_secret)
    call_overview(client, full["access_token"])

    c = session_client
    login(c, username, secret)
    r = c.get("/api/ai/connections")
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    rows = r.json()["connections"]
    assert len(rows) == 1
    row = rows[0]
    assert row["client_kind"] == "claude" and row["kind_label"] == "Claude"
    assert row["redirect_uris"] == [CLAUDE_REDIRECT]
    assert row["scopes"] == ["scout:read", "scout:write", "mail:read"]
    assert row["access_tokens"] == 2 and row["refresh_tokens"] == 2
    assert row["last_used_at"] is not None
    text = r.text
    for value in (read_only["access_token"], full["access_token"], full["refresh_token"]):
        assert value not in text

    # Revoke needs the CSRF token.
    url = f"/api/ai/connections/{row['id']}/revoke"
    assert c.post(url, headers={"Origin": ORIGIN}).status_code == 403
    r = c.post(url, headers=_csrf(c))
    assert r.status_code == 200, r.text
    assert r.json()["removed_tokens"] == 4
    uid = _user_id(superuser, username)
    left = superuser.execute(
        "SELECT count(*) FROM auth.oauth_token WHERE user_id = %s AND client_id = %s", (uid, row["id"])
    ).fetchone()
    assert left == (0,)
    for tok in (read_only, full):
        assert mcp_call(client, tok["access_token"], "tools/list").status_code == 401
        assert _refresh(client, tok["refresh_token"]).json()["error"] == "invalid_grant"
    assert c.get("/api/ai/connections").json()["connections"] == []
    assert c.post(url, headers=_csrf(c)).status_code == 404
    # The other person keeps the connection.
    assert call_overview(client, other["access_token"])["listings"]["total"] == 249


def test_member_cannot_use_admin_routes(session_client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings, role="member")
    login(session_client, username, secret)
    assert session_client.get("/api/ai/clients").status_code == 403
    r = session_client.post("/api/ai/clients", json={"name": "x"}, headers=_csrf(session_client))
    assert r.status_code == 403
    r = session_client.post("/api/ai/clients/1/revoke", headers=_csrf(session_client))
    assert r.status_code == 403
    r = session_client.post("/api/ai/register-window", json={}, headers=_csrf(session_client))
    assert r.status_code == 403


def test_admin_makes_gemini_client_and_token_request_with_secret_passes(
    session_client: TestClient, client: TestClient, superuser, db_settings
) -> None:
    admin, admin_secret = enroll(superuser, db_settings, role="admin")
    wife, wife_secret = enroll(superuser, db_settings, role="member")
    c = session_client
    login(c, admin, admin_secret)
    r = c.post("/api/ai/clients", json={"name": "Wife"}, headers=_csrf(c))
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    made = r.json()
    client_id, client_secret = made["client_id"], made["client_secret"]
    assert client_secret.startswith(cfg.CLIENT_SECRET_PREFIX)

    # The secret is encrypted with the secret store key. The plain secret is not in the table.
    (enc,) = superuser.execute(
        "SELECT client_secret_enc FROM auth.oauth_client WHERE client_id = %s", (client_id,)
    ).fetchone()
    assert client_secret.encode() not in bytes(enc)
    box = SecretBox(db_settings.secret_store_key)
    assert box.decrypt(bytes(enc), secret_context(client_id)) == client_secret.encode()

    # The admin list shows the client with no secret.
    listing = c.get("/api/ai/clients")
    assert listing.status_code == 200
    assert client_secret not in listing.text
    row = next(x for x in listing.json()["clients"] if x["client_id"] == client_id)
    assert row["client_kind"] == "mcp_other" and row["registration"] == "manual" and row["confidential"]
    assert row["redirect_uris"] == [] and "bind_until" not in row and row["last_used_at"] is None

    # The wife connects Gemini. The token request with the secret passes.
    verifier = new_verifier()
    q = get_code(client, auth_params(client_id, GOOGLE_URI, verifier, resource=None), wife, wife_secret)
    data = {
        "grant_type": "authorization_code",
        "code": q["code"],
        "redirect_uri": GOOGLE_URI,
        "code_verifier": verifier,
    }
    assert token_request(client, dict(data, client_id=client_id)).status_code == 401
    r = token_request(client, data, auth=(client_id, client_secret))
    assert r.status_code == 200, r.text
    tok = r.json()
    assert call_overview(client, tok["access_token"])["listings"]["total"] == 249
    # Google: no refresh rotation.
    r = token_request(
        client,
        {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]},
        auth=(client_id, client_secret),
    )
    assert r.status_code == 200 and "refresh_token" not in r.json()

    # The first Google URI set the kind gemini and no refresh rotation.
    row = next(x for x in c.get("/api/ai/clients").json()["clients"] if x["client_id"] == client_id)
    assert row["client_kind"] == "gemini" and row["rotate_refresh"] is False
    assert row["redirect_uris"] == [GOOGLE_URI] and row["last_used_at"] is not None

    # "Revoke access" removes each token of the client. The client stays active.
    url = f"/api/ai/clients/{made['id']}"
    assert c.post(url + "/revoke", headers={"Origin": ORIGIN}).status_code == 403
    r = c.post(url + "/revoke", headers=_csrf(c))
    assert r.status_code == 200 and r.json()["removed_tokens"] >= 2
    assert mcp_call(client, tok["access_token"], "tools/list").status_code == 401
    row = next(x for x in c.get("/api/ai/clients").json()["clients"] if x["client_id"] == client_id)
    assert row["users"] == [] and row["disabled_at"] is None
    assert c.post(url + "/disable", headers=_csrf(c)).status_code == 200
    assert (
        client.get("/authorize", params=auth_params(client_id, GOOGLE_URI, new_verifier())).status_code == 400
    )
    assert c.post(url + "/disable", headers=_csrf(c)).status_code == 404
    assert c.post(url + "/enable", headers=_csrf(c)).status_code == 200
    # The rebind route is gone. An unknown client gives 404 on revoke.
    claude_row = _claude_row_id(superuser)
    assert c.post(f"/api/ai/clients/{claude_row}/rebind", json={}, headers=_csrf(c)).status_code in (404, 405)
    assert c.post("/api/ai/clients/99999999/revoke", headers=_csrf(c)).status_code == 404


# /register: closed, and open only inside an admin window --------------------------------------------


def _register(c: TestClient, body: dict):
    return c.post("/register", json=body)


def test_register_window_and_client_kind(
    session_client: TestClient, superuser, db_settings, client: TestClient
) -> None:
    superuser.execute("UPDATE auth.oauth_register_window SET closed_at = now() WHERE closed_at IS NULL")
    meta = client.get("/.well-known/oauth-authorization-server").json()
    assert "registration_endpoint" not in meta
    r = _register(client, {"redirect_uris": ["https://other.example/cb"], "client_name": "Claude"})
    assert r.status_code == 403 and r.json()["error"] == "access_denied"

    admin, admin_secret = enroll(superuser, db_settings, role="admin")
    c = session_client
    login(c, admin, admin_secret)
    r = c.post("/api/ai/register-window", json={"minutes": 16}, headers=_csrf(c))
    assert r.status_code == 422
    r = c.post("/api/ai/register-window", json={"minutes": 10, "max_clients": 2}, headers=_csrf(c))
    assert r.status_code == 200, r.text
    assert c.get("/api/ai/clients").json()["register_window"]["max_clients"] == 2
    meta = client.get("/.well-known/oauth-authorization-server")
    assert meta.json()["registration_endpoint"] == ORIGIN + "/register"
    assert meta.headers["cache-control"] == "max-age=30"

    # A bad body is refused and uses no slot.
    r = _register(client, {"redirect_uris": ["http://evil.example/cb"]})
    assert r.status_code == 400 and r.json()["error"] == "invalid_redirect_uri"
    r = client.post("/register", content="redirect_uris=x", headers={"Content-Type": "text/plain"})
    assert r.status_code == 400

    # client_name "Claude" with another redirect URI gives mcp_other, never claude.
    r = _register(
        client,
        {
            "redirect_uris": ["https://other.example/cb"],
            "client_name": "Claude",
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"],
        },
    )
    assert r.status_code == 201, r.text
    assert r.headers["access-control-allow-origin"] == "*"
    body = r.json()
    assert "client_secret" not in body and body["token_endpoint_auth_method"] == "none"
    row = superuser.execute(
        "SELECT client_kind, client_name, redirect_uris, rotate_refresh, register_window_id IS NOT NULL"
        " FROM auth.oauth_client WHERE client_id = %s",
        (body["client_id"],),
    ).fetchone()
    assert row == ("mcp_other", "Claude", ["https://other.example/cb"], True, True)

    # The new client is pending (OAUTH-UI). A second registration waits until the admin approves it.
    r = _register(client, {"redirect_uris": [GOOGLE_URI], "client_name": "Anything"})
    assert r.status_code == 403 and "waits for the approval" in r.json()["error_description"]
    (pending_id,) = superuser.execute(
        "SELECT id FROM auth.oauth_client WHERE client_id = %s AND pending_at IS NOT NULL",
        (body["client_id"],),
    ).fetchone()
    assert c.post(f"/api/ai/registration/{pending_id}/approve", headers=_csrf(c)).status_code == 200
    # The approval closed the window. The admin opens it again for the next app.
    assert _register(client, {"redirect_uris": [GOOGLE_URI]}).status_code == 403
    r = c.post("/api/ai/register-window", json={"minutes": 15, "max_clients": 1}, headers=_csrf(c))
    assert r.status_code == 200, r.text

    # A Google redirect URI gives gemini with no rotation. The default method has a secret.
    r = _register(client, {"redirect_uris": [GOOGLE_URI], "client_name": "Anything"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["token_endpoint_auth_method"] == "client_secret_basic"
    assert body["client_secret"].startswith(cfg.CLIENT_SECRET_PREFIX)
    row = superuser.execute(
        "SELECT client_kind, rotate_refresh, client_secret_enc FROM auth.oauth_client WHERE client_id = %s",
        (body["client_id"],),
    ).fetchone()
    assert row[0] == "gemini" and row[1] is False
    assert body["client_secret"].encode() not in bytes(row[2])

    # The window accepted its client. It is closed now.
    r = _register(client, {"redirect_uris": ["https://third.example/cb"]})
    assert r.status_code == 403
    (pending_id,) = superuser.execute(
        "SELECT id FROM auth.oauth_client WHERE client_id = %s AND pending_at IS NOT NULL",
        (body["client_id"],),
    ).fetchone()
    assert c.post(f"/api/ai/registration/{pending_id}/approve", headers=_csrf(c)).status_code == 200
    assert "registration_endpoint" not in client.get("/.well-known/oauth-authorization-server").json()
    assert c.get("/api/ai/clients").json()["register_window"] is None

    # A registered client works with its redirect URI.
    username, secret = enroll(superuser, db_settings)
    verifier = new_verifier()
    q = get_code(client, auth_params(body["client_id"], GOOGLE_URI, verifier), username, secret)
    r = token_request(
        client,
        {"grant_type": "authorization_code", "code": q["code"], "code_verifier": verifier},
        auth=(body["client_id"], body["client_secret"]),
    )
    assert r.status_code == 200, r.text
    # A confidential client also accepts another Google URI. An unknown URI of another host is refused.
    other = auth_params(body["client_id"], GOOGLE_URI + "x", new_verifier())
    assert client.get("/authorize", params=other).status_code == 200
    other = auth_params(body["client_id"], "https://third.example/cb", new_verifier())
    assert client.get("/authorize", params=other).status_code == 400

    # The admin closes a window. The command line can open one.
    assert c.post("/api/ai/register-window", json={}, headers=_csrf(c)).status_code == 200
    r = c.post("/api/ai/register-window/close", headers=_csrf(c))
    assert r.json()["closed"] == 1
    assert _register(client, {"redirect_uris": ["https://four.example/cb"]}).status_code == 403
    oauth_admin.open_register(superuser, 2, 1)
    assert "registration_endpoint" in client.get("/.well-known/oauth-authorization-server").json()
    with pytest.raises(SystemExit):
        oauth_admin.open_register(superuser, 16, 1)
    assert oauth_admin.close_register(superuser) == 1


def test_public_client_with_google_uri_is_refused(client: TestClient, superuser, db_settings) -> None:
    """A Google redirect URI gives no refresh rotation. Scout refuses such a client with no secret."""
    superuser.execute("UPDATE auth.oauth_register_window SET closed_at = now() WHERE closed_at IS NULL")
    oauth_admin.open_register(superuser, 5, 1)
    count = "SELECT count(*) FROM auth.oauth_client WHERE %s = ANY(redirect_uris)"
    before = superuser.execute(count, (GOOGLE_URI,)).fetchone()
    r = _register(
        client,
        {
            "redirect_uris": [GOOGLE_URI],
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"],
        },
    )
    assert r.status_code == 400 and r.json()["error"] == "invalid_client_metadata"
    assert superuser.execute(count, (GOOGLE_URI,)).fetchone() == before
    # The refused request uses no slot. The window stays open.
    assert "registration_endpoint" in client.get("/.well-known/oauth-authorization-server").json()
    assert oauth_admin.close_register(superuser) == 1

    box = SecretBox(db_settings.secret_store_key)
    with pytest.raises(SystemExit):
        oauth_admin.add_client(superuser, box, "g", GOOGLE_URI, public=True)
    assert superuser.execute(count, (GOOGLE_URI,)).fetchone() == before
    # With a secret, the same client is accepted and has no rotation.
    client_id, secret = oauth_admin.add_client(superuser, box, "g", GOOGLE_URI, public=False)
    assert secret is not None
    row = superuser.execute(
        "SELECT token_auth_method, rotate_refresh FROM auth.oauth_client WHERE client_id = %s", (client_id,)
    ).fetchone()
    assert row == ("client_secret_post", False)


def test_register_window_expires(client: TestClient, superuser) -> None:
    superuser.execute("UPDATE auth.oauth_register_window SET closed_at = now() WHERE closed_at IS NULL")
    superuser.execute(
        "INSERT INTO auth.oauth_register_window (opened_by, opened_at, open_until)"
        " VALUES ('cli', now() - interval '10 minutes', now() - interval '1 second')"
    )
    assert _register(client, {"redirect_uris": ["https://late.example/cb"]}).status_code == 403
    with pytest.raises(psycopg.errors.CheckViolation):
        superuser.execute(
            "INSERT INTO auth.oauth_register_window (opened_by, open_until)"
            " VALUES ('cli', now() + interval '16 minutes')"
        )


# Rate limits ----------------------------------------------------------------------------------------


def test_register_rate_limit(db_settings: Settings, superuser) -> None:
    superuser.execute("UPDATE auth.oauth_register_window SET closed_at = now() WHERE closed_at IS NULL")
    with _client_at(db_settings, "203.0.113.21") as c:
        for _ in range(5):
            assert _register(c, {"redirect_uris": ["https://x.example/cb"]}).status_code == 403
        # Attempt 6 is refused before the window check, also with an open window.
        oauth_admin.open_register(superuser, 5, 1)
        assert _register(c, {"redirect_uris": ["https://x.example/cb"]}).status_code == 429
    with _client_at(db_settings, "203.0.113.22") as c:
        assert _register(c, {"redirect_uris": ["https://y.example/cb"]}).status_code == 201
    oauth_admin.close_register(superuser)
    # Remove the pending client so that the next test can register.
    oauth_admin.deny_pending(superuser)


def test_token_rate_limit_by_client_and_address(db_settings: Settings, client: TestClient, superuser) -> None:
    bad = {"grant_type": "refresh_token", "refresh_token": cfg.REFRESH_PREFIX + "nope"}
    with _client_at(db_settings, "203.0.113.31") as c:
        for _ in range(cfg.TOKEN_MAX_FAILURES_CLIENT_IP):
            r = token_request(c, dict(bad, client_id=CLAUDE_ID))
            assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
        r = token_request(c, dict(bad, client_id=CLAUDE_ID))
        assert r.status_code == 429
        # Another client from the same address still gets an answer.
        inspector, _ = oauth_admin.add_client(
            superuser, SecretBox(db_settings.secret_store_key), "rl", "http://localhost:6275/cb", public=True
        )
        assert token_request(c, dict(bad, client_id=inspector)).status_code == 400
    # The same client from another address still gets an answer.
    with _client_at(db_settings, "203.0.113.32") as c:
        assert token_request(c, dict(bad, client_id=CLAUDE_ID)).status_code == 400


def test_token_rate_limit_by_address(db_settings: Settings, superuser) -> None:
    ip = "203.0.113.41"
    superuser.execute(
        "INSERT INTO auth.login_attempt (kind, client_ip, success)"
        " SELECT 'token', %s::inet, false FROM generate_series(1, %s)",
        (ip, cfg.TOKEN_MAX_FAILURES_IP),
    )
    with _client_at(db_settings, ip) as c:
        r = token_request(c, {"grant_type": "refresh_token", "refresh_token": "x", "client_id": "new-client"})
        assert r.status_code == 429


def test_authorize_rate_limit_by_address(db_settings: Settings, superuser) -> None:
    with _client_at(db_settings, "203.0.113.51") as c:
        params = auth_params(CLAUDE_ID, CLAUDE_REDIRECT, new_verifier())
        for _ in range(5):
            name = make_user(superuser)
            assert approve(c, params, name, "wrong password", "123456").status_code == 401
        username, secret = enroll(superuser, db_settings)
        assert approve(c, params, username, PASSWORD, code_now(secret)).status_code == 429


# Read-only grant ------------------------------------------------------------------------------------


def test_read_only_grant_has_only_read_scope(client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings)
    tok = claude_tokens(client, username, secret, write=False)
    assert tok["scope"] == "scout:read"
    r = _refresh(client, tok["refresh_token"], CLAUDE_ID)
    assert r.json()["scope"] == "scout:read"
    # A refresh cannot add a scope.
    new = r.json()
    r = token_request(
        client,
        {
            "grant_type": "refresh_token",
            "refresh_token": new["refresh_token"],
            "client_id": CLAUDE_ID,
            "scope": "scout:read scout:write",
        },
    )
    assert r.status_code == 400 and r.json()["error"] == "invalid_scope"
    assert RESOURCE.endswith("/mcp")

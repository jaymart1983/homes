"""MCP-00 tests against a real database (set SCOUT_TEST_PG_URL, see conftest.py).

The tests run the OAuth flows of Claude (CIMD, public client) and Gemini (manual client with a secret)
with raw HTTP requests, then call the MCP tool get_overview with the access token.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import re
import secrets
import time
from collections.abc import Iterator
from urllib.parse import parse_qs, urlsplit

import psycopg
import pytest
from fastapi.testclient import TestClient

from scout.api.app import create_app
from scout.api.config import Settings
from scout.auth import oauth_admin, totp
from scout.auth import oauth_config as cfg
from scout.auth.crypto import SecretBox
from scout.auth.oauth_store import access_hash
from scout.auth.routes import totp_context
from tests.app.conftest import ORIGIN, PASSWORD, make_user

CLAUDE_ID = cfg.CLAUDE_CIMD.client_id
CLAUDE_REDIRECT = cfg.CLAUDE_CIMD.redirect_uris[0]
GOOGLE_URI = "https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-1111-testserver"
RESOURCE = f"{ORIGIN}/mcp"
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


# Helpers --------------------------------------------------------------------------------------------


def challenge_of(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def new_verifier() -> str:
    return secrets.token_urlsafe(48)


@pytest.fixture(scope="module")
def client(db_settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(db_settings), base_url=ORIGIN) as c:
        yield c


def enroll(superuser: psycopg.Connection, settings: Settings, role: str = "member") -> tuple[str, bytes]:
    """Make a user with a password and an enrolled TOTP secret. Return the user name and the secret."""
    username = make_user(superuser, role=role)
    (user_id,) = superuser.execute("SELECT id FROM auth.app_user WHERE username = %s", (username,)).fetchone()
    secret = totp.new_secret()
    enc = SecretBox(settings.secret_store_key).encrypt(secret, totp_context(user_id))
    superuser.execute(
        "UPDATE auth.app_user SET totp_secret_enc = %s, totp_enrolled_at = now() WHERE id = %s",
        (enc, user_id),
    )
    return username, secret


_LAST_STEP: dict[bytes, int] = {}


def code_now(secret: bytes) -> str:
    """Return a TOTP code that no earlier call returned for this secret.

    Since MCP-01, an approval refuses a TOTP step that an earlier approval used. The helper takes the
    next step inside the accepted window (one step ahead), or waits for the next step.
    """
    while True:
        now_step = int(time.time() // totp.STEP_SECONDS)
        step = max(now_step, _LAST_STEP.get(secret, now_step - 1) + 1)
        if step <= now_step + totp.WINDOW:
            break
        time.sleep(1)
    _LAST_STEP[secret] = step
    return totp.code_at(secret, step)


def forget_step(superuser, username: str, secret: bytes) -> None:
    """Clear the used TOTP step of a user, so that the next approval needs no wait for a new 30-second step.

    Use it only in a test that does many approvals and does not test the replay rule.
    """
    superuser.execute("UPDATE auth.app_user SET authorize_totp_step = NULL WHERE username = %s", (username,))
    _LAST_STEP.pop(secret, None)


def auth_params(client_id: str, redirect_uri: str, verifier: str, **extra: str) -> dict[str, str]:
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "code_challenge": challenge_of(verifier),
        "code_challenge_method": "S256",
        "state": "st-" + secrets.token_hex(4),
        "scope": "scout:read scout:write",
        "resource": RESOURCE,
    }
    params.update(extra)
    return {k: v for k, v in params.items() if v is not None}


def return_url(r) -> str:
    """Return the URL of the meta refresh on a return page."""
    match = re.search(r'http-equiv="refresh" content="0;url=([^"]+)"', r.text)
    assert match, r.text[:500]
    return html.unescape(match.group(1))


def query_of(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


def approve(
    c: TestClient,
    params: dict[str, str],
    username: str,
    password: str,
    code: str,
    *,
    write: bool = True,
    mail: bool = False,
    decision: str = "approve",
):
    form = dict(params)
    form.update({"username": username, "password": password, "totp": code, "decision": decision})
    if write:
        form["grant_write"] = "1"
    if mail:
        form["grant_mail"] = "1"
    return c.post("/authorize", data=form, headers={"Origin": ORIGIN})


def get_code(c: TestClient, params: dict[str, str], username: str, secret: bytes, **kw) -> dict[str, str]:
    r = c.get("/authorize", params=params)
    assert r.status_code == 200, r.text[:500]
    r = approve(c, params, username, PASSWORD, code_now(secret), **kw)
    assert r.status_code == 200, r.text[:500]
    url = return_url(r)
    assert url.startswith(params["redirect_uri"] + "?")
    return query_of(url)


def token_request(c: TestClient, data: dict[str, str], auth: tuple[str, str] | None = None):
    headers = {}
    if auth is not None:
        raw = f"{auth[0]}:{auth[1]}".encode()
        headers["Authorization"] = "Basic " + base64.b64encode(raw).decode()
    return c.post("/token", data=data, headers=headers)


def claude_tokens(c: TestClient, username: str, secret: bytes, **kw) -> dict:
    verifier = new_verifier()
    params = auth_params(CLAUDE_ID, CLAUDE_REDIRECT, verifier)
    q = get_code(c, params, username, secret, **kw)
    r = token_request(
        c,
        {
            "grant_type": "authorization_code",
            "code": q["code"],
            "redirect_uri": CLAUDE_REDIRECT,
            "client_id": CLAUDE_ID,
            "code_verifier": verifier,
            "resource": RESOURCE,
        },
    )
    assert r.status_code == 200, r.text
    return r.json()


def mcp_call(c: TestClient, token: str, method: str, params: dict | None = None, rid: int = 1):
    body = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}
    headers = dict(MCP_HEADERS)
    headers["Authorization"] = f"Bearer {token}"
    if method != "initialize":
        headers["MCP-Protocol-Version"] = "2025-11-25"
    return c.post("/mcp", content=json.dumps(body), headers=headers, follow_redirects=False)


def initialize(c: TestClient, token: str):
    return mcp_call(
        c,
        token,
        "initialize",
        {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "scout-test", "version": "1"},
        },
    )


def call_overview(c: TestClient, token: str) -> dict:
    r = mcp_call(c, token, "tools/call", {"name": "get_overview", "arguments": {}}, rid=3)
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    assert result.get("isError") is not True, result
    return json.loads(result["content"][0]["text"])


# Claude (CIMD) --------------------------------------------------------------------------------------


def test_claude_cimd_flow_and_get_overview(client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings)
    verifier = new_verifier()
    params = auth_params(CLAUDE_ID, CLAUDE_REDIRECT, verifier)
    r = client.get("/authorize", params=params)
    assert r.status_code == 200
    # The consent page shows the client name and the full redirect URI. It asks for password and TOTP.
    assert "Claude" in r.text
    assert CLAUDE_REDIRECT in r.text
    assert 'name="password"' in r.text and 'name="totp"' in r.text
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    # A client popup keeps its link to the opener window (COOP unsafe-none on the OAuth pages).
    assert r.headers["cross-origin-opener-policy"] == "unsafe-none"
    r = approve(client, params, username, PASSWORD, code_now(secret))
    assert r.status_code == 200
    assert r.headers["cross-origin-opener-policy"] == "unsafe-none"
    q = query_of(return_url(r))
    assert q["state"] == params["state"]
    assert q["iss"] == ORIGIN
    assert q["code"].startswith(cfg.CODE_PREFIX)

    r = token_request(
        client,
        {
            "grant_type": "authorization_code",
            "code": q["code"],
            "redirect_uri": CLAUDE_REDIRECT,
            "client_id": CLAUDE_ID,
            "code_verifier": verifier,
            "resource": RESOURCE,
        },
    )
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    tok = r.json()
    assert tok["token_type"] == "Bearer"
    assert tok["expires_in"] == 3600
    assert tok["scope"] == "scout:read scout:write"
    assert tok["access_token"].startswith(cfg.ACCESS_PREFIX)
    assert tok["refresh_token"].startswith(cfg.REFRESH_PREFIX)

    r = initialize(client, tok["access_token"])
    assert r.status_code == 200, r.text
    init = r.json()["result"]
    assert init["serverInfo"]["name"] == "scout"
    assert "get_overview" in init["instructions"] and "send_to_scout" not in init["instructions"]

    r = mcp_call(client, tok["access_token"], "tools/list", rid=2)
    assert r.status_code == 200, r.text
    tools = r.json()["result"]["tools"]
    assert "get_overview" in [t["name"] for t in tools]
    for tool in tools:
        if tool["name"] != "send_to_scout":
            assert tool["annotations"]["readOnlyHint"] is True, tool["name"]
            assert tool["annotations"]["openWorldHint"] is False, tool["name"]

    overview = call_overview(client, tok["access_token"])
    # conftest seeds 250 listings, one of them hidden.
    assert overview["listings"]["total"] == 249
    assert overview["scout_url"] == ORIGIN + "/"
    assert overview["connected_user"] == username.upper()

    row = superuser.execute(
        """
        SELECT m.client_kind, m.tool, m.status, u.username FROM ops.mcp_call m
          JOIN auth.app_user u ON u.id = m.user_id ORDER BY m.id DESC LIMIT 1
        """
    ).fetchone()
    assert row == ("claude", "get_overview", "ok", username)
    kind = superuser.execute("SELECT client_kind FROM auth.oauth_client WHERE client_id = %s", (CLAUDE_ID,))
    assert kind.fetchone() == ("claude",)


def test_tokens_and_codes_are_stored_as_hashes(client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings)
    tok = claude_tokens(client, username, secret)
    for value in (tok["access_token"], tok["refresh_token"]):
        hit = superuser.execute(
            "SELECT count(*) FROM auth.oauth_token WHERE position(%s::bytea in token_hash) > 0 "
            " OR token_hash = %s::bytea",
            (value.encode(), value.encode()),
        ).fetchone()
        assert hit == (0,)
    row = superuser.execute(
        "SELECT count(*) FROM auth.oauth_token WHERE token_hash = %s",
        (access_hash(db_settings.session_key, tok["access_token"]),),
    ).fetchone()
    assert row == (1,)
    dump = superuser.execute(
        "SELECT string_agg(encode(code_hash, 'escape'), '') FROM auth.oauth_code"
    ).fetchone()
    assert dump[0] is None or cfg.CODE_PREFIX not in dump[0]


def test_approval_needs_password_and_totp(client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings)
    params = auth_params(CLAUDE_ID, CLAUDE_REDIRECT, new_verifier())
    # A live Scout session does not replace the password and the TOTP code.
    r = approve(client, params, username, PASSWORD, "")
    assert r.status_code == 401
    assert "http-equiv" not in r.text
    r = approve(client, params, username, "wrong password", code_now(secret))
    assert r.status_code == 401
    r = approve(client, params, username, PASSWORD, "000000" if code_now(secret) != "000000" else "111111")
    assert r.status_code == 401
    count = superuser.execute(
        "SELECT count(*) FROM auth.oauth_code c JOIN auth.app_user u ON u.id = c.user_id"
        " WHERE u.username = %s",
        (username,),
    ).fetchone()
    assert count == (0,)


def test_deny_redirects_with_access_denied(client: TestClient, superuser, db_settings) -> None:
    params = auth_params(CLAUDE_ID, CLAUDE_REDIRECT, new_verifier())
    r = approve(client, params, "", "", "", decision="deny")
    assert r.status_code == 200
    q = query_of(return_url(r))
    assert q["error"] == "access_denied"
    assert q["iss"] == ORIGIN
    assert q["state"] == params["state"]


def test_bad_client_or_redirect_gives_page_no_redirect(client: TestClient) -> None:
    verifier = new_verifier()
    for params in (
        auth_params("https://evil.example/client.json", CLAUDE_REDIRECT, verifier),
        auth_params("no-such-client", CLAUDE_REDIRECT, verifier),
        auth_params(CLAUDE_ID, "https://evil.example/callback", verifier),
        auth_params(CLAUDE_ID, CLAUDE_REDIRECT + "/x", verifier),
    ):
        r = client.get("/authorize", params=params)
        assert r.status_code == 400, params
        assert "http-equiv" not in r.text


def test_request_errors_redirect_with_error(client: TestClient) -> None:
    verifier = new_verifier()
    cases = [
        (auth_params(CLAUDE_ID, CLAUDE_REDIRECT, verifier, code_challenge_method="plain"), "invalid_request"),
        (auth_params(CLAUDE_ID, CLAUDE_REDIRECT, verifier, code_challenge=None), "invalid_request"),
        (
            auth_params(CLAUDE_ID, CLAUDE_REDIRECT, verifier, response_type="token"),
            "unsupported_response_type",
        ),
        (auth_params(CLAUDE_ID, CLAUDE_REDIRECT, verifier, scope="scout:admin"), "invalid_scope"),
        (
            auth_params(CLAUDE_ID, CLAUDE_REDIRECT, verifier, resource="https://evil.example/mcp"),
            "invalid_target",
        ),
    ]
    for params, error in cases:
        r = client.get("/authorize", params=params)
        assert r.status_code == 200, params
        q = query_of(return_url(r))
        assert q["error"] == error, (params, q)
        assert q["iss"] == ORIGIN


def test_code_single_use_and_pkce(client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings)
    verifier = new_verifier()
    params = auth_params(CLAUDE_ID, CLAUDE_REDIRECT, verifier)
    q = get_code(client, params, username, secret)
    data = {
        "grant_type": "authorization_code",
        "code": q["code"],
        "client_id": CLAUDE_ID,
        "redirect_uri": CLAUDE_REDIRECT,
        "code_verifier": new_verifier(),
    }
    r = token_request(client, data)
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    # The failed attempt used the code. The right verifier does not help now.
    data["code_verifier"] = verifier
    r = token_request(client, data)
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"

    verifier = new_verifier()
    params = auth_params(CLAUDE_ID, CLAUDE_REDIRECT, verifier)
    q = get_code(client, params, username, secret)
    data = {
        "grant_type": "authorization_code",
        "code": q["code"],
        "client_id": CLAUDE_ID,
        "redirect_uri": CLAUDE_REDIRECT,
        "code_verifier": verifier,
    }
    assert token_request(client, data).status_code == 200
    r = token_request(client, data)
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


def test_expired_code(client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings)
    verifier = new_verifier()
    q = get_code(client, auth_params(CLAUDE_ID, CLAUDE_REDIRECT, verifier), username, secret)
    superuser.execute(
        "UPDATE auth.oauth_code SET expires_at = now() - interval '1 second' WHERE used_at IS NULL"
    )
    r = token_request(
        client,
        {
            "grant_type": "authorization_code",
            "code": q["code"],
            "client_id": CLAUDE_ID,
            "code_verifier": verifier,
        },
    )
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


def test_read_only_grant_and_no_mail_option(client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings)
    tok = claude_tokens(client, username, secret, write=False)
    assert tok["scope"] == "scout:read"
    # A read-only token can still read.
    assert call_overview(client, tok["access_token"])["listings"]["total"] == 249
    # The mail is gone (AIR-PLAN S1). A form value grant_mail adds no scope.
    tok = claude_tokens(client, username, secret, write=True, mail=True)
    assert tok["scope"] == "scout:read scout:write"
    # A client that still asks for mail:read gets the consent page with no mail option.
    params = auth_params(CLAUDE_ID, CLAUDE_REDIRECT, new_verifier(), scope="scout:read mail:read")
    page = client.get("/authorize", params=params).text
    assert "grant_mail" not in page


def test_claude_refresh_rotation_and_reuse(client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings)
    tok = claude_tokens(client, username, secret)
    r = token_request(
        client, {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": CLAUDE_ID}
    )
    assert r.status_code == 200, r.text
    new = r.json()
    assert new["refresh_token"] != tok["refresh_token"]
    assert call_overview(client, new["access_token"])["listings"]["total"] == 249
    # The old refresh token comes back: Scout ends the full grant.
    r = token_request(
        client, {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": CLAUDE_ID}
    )
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    assert mcp_call(client, new["access_token"], "tools/list").status_code == 401
    r = token_request(
        client, {"grant_type": "refresh_token", "refresh_token": new["refresh_token"], "client_id": CLAUDE_ID}
    )
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


def test_expired_refresh_token(client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings)
    tok = claude_tokens(client, username, secret)
    superuser.execute(
        """
        UPDATE auth.oauth_token SET expires_at = now() - interval '1 second'
         WHERE kind = 'refresh' AND user_id = (SELECT id FROM auth.app_user WHERE username = %s)
        """,
        (username,),
    )
    r = token_request(
        client, {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": CLAUDE_ID}
    )
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


def test_public_client_with_secret_is_refused(client: TestClient) -> None:
    r = token_request(
        client,
        {
            "grant_type": "refresh_token",
            "refresh_token": cfg.REFRESH_PREFIX + "x",
            "client_id": CLAUDE_ID,
            "client_secret": "x",
        },
    )
    assert r.status_code == 401 and r.json()["error"] == "invalid_client"


# Gemini (manual client) -----------------------------------------------------------------------------


def make_gemini(superuser, settings: Settings) -> tuple[str, str]:
    """Make a generic confidential client. The first redirect URI sets its kind."""
    box = SecretBox(settings.secret_store_key)
    return oauth_admin.add_generic(superuser, box, "test")


def client_row(superuser, client_id: str) -> tuple:
    return superuser.execute(
        "SELECT redirect_uris, redirect_bind_prefix, redirect_bind_until, client_kind, rotate_refresh"
        " FROM auth.oauth_client WHERE client_id = %s",
        (client_id,),
    ).fetchone()


def test_gemini_manual_client_flow(client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings)
    client_id, client_secret = make_gemini(superuser, db_settings)
    # The secret is stored encrypted. The plain secret is not in the row.
    (enc,) = superuser.execute(
        "SELECT client_secret_enc FROM auth.oauth_client WHERE client_id = %s", (client_id,)
    ).fetchone()
    assert client_secret.encode() not in bytes(enc)

    verifier = new_verifier()
    # Google does not send the resource parameter in each case. Scout uses the /mcp URL then.
    params = auth_params(client_id, GOOGLE_URI, verifier, resource=None)
    assert client_row(superuser, client_id) == ([], None, None, "mcp_other", True)
    r = client.get("/authorize", params=params)
    assert r.status_code == 200
    # The page shows the full URI, the host as plain text and the note for a new URI.
    assert GOOGLE_URI in r.text and "New redirect URI" in r.text
    assert "oauth-redirect.googleusercontent.com</strong>" in r.text
    # The page view changes nothing.
    assert client_row(superuser, client_id)[0] == []
    r = approve(client, params, username, PASSWORD, code_now(secret))
    q = query_of(return_url(r))
    # The approval records the URI. The URI sets the kind and the refresh rule of the generic client.
    assert client_row(superuser, client_id) == ([GOOGLE_URI], None, None, "gemini", False)

    data = {
        "grant_type": "authorization_code",
        "code": q["code"],
        "redirect_uri": GOOGLE_URI,
        "client_id": client_id,
        "code_verifier": verifier,
    }
    # No secret and a wrong secret fail. The failures do not use the code.
    r = token_request(client, data)
    assert r.status_code == 401 and r.json()["error"] == "invalid_client"
    r = token_request(client, dict(data, client_secret="sgcs_wrong"))
    assert r.status_code == 401 and r.json()["error"] == "invalid_client"
    r = token_request(client, dict(data, client_secret=client_secret))
    assert r.status_code == 200, r.text
    tok = r.json()
    assert call_overview(client, tok["access_token"])["listings"]["total"] == 249
    row = superuser.execute("SELECT client_kind FROM ops.mcp_call ORDER BY id DESC LIMIT 1").fetchone()
    assert row == ("gemini",)

    # Google: no refresh rotation. The response keeps the old refresh token (no new one).
    refresh = {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]}
    for _ in range(2):
        r = token_request(client, refresh, auth=(client_id, client_secret))
        assert r.status_code == 200, r.text
        assert "refresh_token" not in r.json()
    r = token_request(client, refresh, auth=(client_id, "sgcs_wrong"))
    assert r.status_code == 401
    assert r.headers["www-authenticate"].startswith("Basic")

    # A second Google URI also works. The approval adds it. The kind stays.
    other_uri = GOOGLE_URI.replace("1111", "2222")
    get_code(client, auth_params(client_id, other_uri, new_verifier()), username, secret)
    assert client_row(superuser, client_id) == ([GOOGLE_URI, other_uri], None, None, "gemini", False)


def test_new_redirect_uri_rules(client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings)
    client_id, _ = make_gemini(superuser, db_settings)
    # An unknown URI that is not a Google URI is refused.
    for uri in ("https://evil.example/r/x", "https://oauth-redirect.googleusercontent.com/x/abc"):
        r = client.get("/authorize", params=auth_params(client_id, uri, new_verifier()))
        assert r.status_code == 400 and "not registered" in r.text
    # A failed approval records nothing.
    params = auth_params(client_id, GOOGLE_URI, new_verifier())
    assert approve(client, params, username, "wrong password", "000000").status_code == 401
    assert client_row(superuser, client_id)[0] == []
    forget_step(superuser, username, secret)
    # The Claude callback works for a confidential client. It sets the kind claude and keeps the rotation.
    get_code(client, auth_params(client_id, CLAUDE_REDIRECT, new_verifier()), username, secret)
    assert client_row(superuser, client_id) == ([CLAUDE_REDIRECT], None, None, "claude", True)
    # The client keeps 5 URIs or fewer. The oldest URI goes out.
    uris = [GOOGLE_URI.replace("1111", f"{n}{n}{n}{n}") for n in range(2, 7)]
    for uri in uris:
        forget_step(superuser, username, secret)
        get_code(client, auth_params(client_id, uri, new_verifier()), username, secret)
    row = client_row(superuser, client_id)
    assert row[0] == uris and len(row[0]) == cfg.MAX_REDIRECT_URIS
    # The kind of a client with a kind stays.
    assert row[3:] == ("claude", True)


def test_gemini_uri_with_a_closed_bind_window_is_accepted(client: TestClient, superuser, db_settings) -> None:
    # The client of the 2026-11-15 report: no redirect URI, and a bind window that closed.
    username, secret = enroll(superuser, db_settings)
    client_id, client_secret = make_gemini(superuser, db_settings)
    superuser.execute(
        "UPDATE auth.oauth_client SET client_kind = 'gemini', rotate_refresh = false,"
        " redirect_bind_prefix = %s, redirect_bind_until = now() - interval '1 day' WHERE client_id = %s",
        (cfg.GOOGLE_REDIRECT_PREFIX, client_id),
    )
    seen = "https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-39cda54858c24808b6240fda"
    verifier = new_verifier()
    q = get_code(client, auth_params(client_id, seen, verifier, resource=None), username, secret)
    assert client_row(superuser, client_id)[0] == [seen]
    data = {
        "grant_type": "authorization_code",
        "code": q["code"],
        "redirect_uri": seen,
        "code_verifier": verifier,
    }
    r = token_request(client, data, auth=(client_id, client_secret))
    assert r.status_code == 200, r.text


def test_public_client_needs_an_exact_redirect_uri(client: TestClient, superuser, db_settings) -> None:
    box = SecretBox(db_settings.secret_store_key)
    local = "http://localhost:6274/oauth/callback"
    client_id, _ = oauth_admin.add_client(superuser, box, "Public", local, public=True)
    for uri in (GOOGLE_URI, CLAUDE_REDIRECT):
        assert client.get("/authorize", params=auth_params(client_id, uri, new_verifier())).status_code == 400
    assert client.get("/authorize", params=auth_params(client_id, local, new_verifier())).status_code == 200
    # Claude (CIMD, public) accepts only its pinned callback.
    assert (
        client.get("/authorize", params=auth_params(CLAUDE_ID, GOOGLE_URI, new_verifier())).status_code == 400
    )


def test_disabled_client_tokens_stop(client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings)
    box = SecretBox(db_settings.secret_store_key)
    client_id, _ = oauth_admin.add_client(
        superuser, box, "Local inspector", "http://localhost:6274/oauth/callback", public=True
    )
    verifier = new_verifier()
    params = auth_params(client_id, "http://localhost:6274/oauth/callback", verifier)
    q = get_code(client, params, username, secret)
    r = token_request(
        client,
        {
            "grant_type": "authorization_code",
            "code": q["code"],
            "client_id": client_id,
            "code_verifier": verifier,
        },
    )
    assert r.status_code == 200
    tok = r.json()
    assert call_overview(client, tok["access_token"])["listings"]["total"] == 249
    assert oauth_admin.disable(superuser, client_id)
    assert mcp_call(client, tok["access_token"], "tools/list").status_code == 401


# Endpoint rules -------------------------------------------------------------------------------------


def _insert_token(superuser, settings: Settings, username: str, resource: str, scopes: list[str]) -> str:
    token = cfg.ACCESS_PREFIX + secrets.token_urlsafe(32)
    superuser.execute(
        """
        INSERT INTO auth.oauth_token (kind, token_hash, client_id, user_id, scopes, resource, expires_at)
        SELECT 'access', %s, c.id, u.id, %s, %s, now() + interval '1 hour'
          FROM auth.oauth_client c, auth.app_user u WHERE c.client_id = %s AND u.username = %s
        """,
        (access_hash(settings.session_key, token), scopes, resource, CLAUDE_ID, username),
    )
    return token


def test_agent_token_gets_403(client: TestClient, superuser, db_settings) -> None:
    client.get("/authorize", params=auth_params(CLAUDE_ID, CLAUDE_REDIRECT, new_verifier()))
    username = make_user(superuser, role="agent")
    token = _insert_token(superuser, db_settings, username, RESOURCE, ["scout:read"])
    assert mcp_call(client, token, "tools/list").status_code == 403


def test_agent_cannot_approve(client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings, role="agent")
    params = auth_params(CLAUDE_ID, CLAUDE_REDIRECT, new_verifier())
    r = approve(client, params, username, PASSWORD, code_now(secret))
    assert r.status_code == 401


def test_token_for_other_resource_is_refused(client: TestClient, superuser, db_settings) -> None:
    client.get("/authorize", params=auth_params(CLAUDE_ID, CLAUDE_REDIRECT, new_verifier()))
    username = make_user(superuser)
    token = _insert_token(superuser, db_settings, username, ORIGIN + "/mcp/agent", ["scout:read"])
    assert mcp_call(client, token, "tools/list").status_code == 401
    token = _insert_token(superuser, db_settings, username, RESOURCE, ["scout:read"])
    assert initialize(client, token).status_code == 200


def test_wrong_host_is_refused(client: TestClient, superuser, db_settings) -> None:
    client.get("/authorize", params=auth_params(CLAUDE_ID, CLAUDE_REDIRECT, new_verifier()))
    username = make_user(superuser)
    token = _insert_token(superuser, db_settings, username, RESOURCE, ["scout:read"])
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    headers = dict(MCP_HEADERS, Authorization=f"Bearer {token}", Host="evil.example")
    r = client.post("/mcp", content=body, headers=headers)
    assert r.status_code == 421


def test_register_is_closed(client: TestClient) -> None:
    r = client.post("/register", json={"redirect_uris": ["https://evil.example/cb"], "client_name": "Claude"})
    assert r.status_code == 403
    assert r.json()["error"] == "access_denied"
    assert client.get("/register").status_code == 403


def test_authorize_rate_limit(client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings)
    params = auth_params(CLAUDE_ID, CLAUDE_REDIRECT, new_verifier())
    for _ in range(5):
        assert approve(client, params, username, "wrong password", "123456").status_code == 401
    # Attempt 6 is refused, also with the right password and code.
    r = approve(client, params, username, PASSWORD, code_now(secret))
    assert r.status_code == 429


def test_token_form_rules(client: TestClient) -> None:
    r = client.post("/token", json={"grant_type": "authorization_code"})
    assert r.status_code == 400 and r.json()["error"] == "invalid_request"
    r = client.post(
        "/token",
        content="grant_type=password&grant_type=password",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert r.status_code == 400 and r.json()["error"] == "invalid_request"
    r = token_request(client, {"grant_type": "password", "client_id": CLAUDE_ID})
    assert r.status_code == 400 and r.json()["error"] == "unsupported_grant_type"

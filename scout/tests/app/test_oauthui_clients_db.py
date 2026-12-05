"""OAUTH-UI tests against a real database (set SCOUT_TEST_PG_URL, see conftest.py).

The admin section "OAuth clients" of Settings "AI connections":
- POST /api/ai/clients makes a generic client (name only), a custom client or a public client.
- POST /api/ai/clients/{id}/secret gives a new secret. The old secret, the tokens and the open codes stop.
- DELETE /api/ai/clients/{id} deletes the client. The audit rows in ops.mcp_call stay.
- PATCH /api/ai/clients/{id} changes the display name.
- Each route is for the admin only and needs the CSRF token. Scout shows a secret one time only.
- The commands reset-secret and delete of scout.auth.oauth_admin do the same steps.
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
from scout.auth.crypto import SecretBox
from scout.auth.oauth_store import secret_context
from tests.app.conftest import ORIGIN
from tests.app.test_mcp00_oauth_db import (
    CLAUDE_ID,
    GOOGLE_URI,
    auth_params,
    call_overview,
    claude_tokens,
    enroll,
    forget_step,
    get_code,
    mcp_call,
    new_verifier,
    token_request,
)
from tests.app.test_mcp01_oauth_db import _csrf, login

CUSTOM_URI = "https://tool.example.test/oauth/callback"


@pytest.fixture(scope="module")
def client(db_settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(db_settings), base_url=ORIGIN) as c:
        yield c


@pytest.fixture
def admin(db_settings: Settings, superuser: psycopg.Connection) -> Iterator[TestClient]:
    """A client with a full admin session."""
    username, secret = enroll(superuser, db_settings, role="admin")
    with TestClient(create_app(db_settings), base_url=ORIGIN) as c:
        login(c, username, secret)
        yield c


def _make(c: TestClient, **body) -> dict:
    r = c.post("/api/ai/clients", json=body, headers=_csrf(c))
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    return r.json()


def _listed(c: TestClient, client_id: str) -> dict | None:
    r = c.get("/api/ai/clients")
    assert r.status_code == 200
    return next((x for x in r.json()["clients"] if x["client_id"] == client_id), None)


def _tokens(c: TestClient, client_id: str, secret: str | None, username: str, totp_secret: bytes) -> dict:
    """Run the code flow of a custom client. Return the token answer."""
    verifier = new_verifier()
    q = get_code(c, auth_params(client_id, CUSTOM_URI, verifier), username, totp_secret)
    data = {
        "grant_type": "authorization_code",
        "code": q["code"],
        "redirect_uri": CUSTOM_URI,
        "code_verifier": verifier,
    }
    if secret is None:
        r = token_request(c, dict(data, client_id=client_id))
    else:
        r = token_request(c, data, auth=(client_id, secret))
    assert r.status_code == 200, r.text
    return r.json()


def _refresh(c: TestClient, client_id: str, secret: str, refresh: str):
    return token_request(
        c, {"grant_type": "refresh_token", "refresh_token": refresh}, auth=(client_id, secret)
    )


# Admin only and CSRF --------------------------------------------------------------------------------


def test_member_cannot_use_the_client_routes(db_settings: Settings, superuser) -> None:
    username, secret = enroll(superuser, db_settings, role="member")
    with TestClient(create_app(db_settings), base_url=ORIGIN) as c:
        login(c, username, secret)
        body = {"name": "x", "kind": "custom", "redirect_uri": CUSTOM_URI}
        assert c.post("/api/ai/clients", json=body, headers=_csrf(c)).status_code == 403
        assert c.post("/api/ai/clients/1/secret", headers=_csrf(c)).status_code == 403
        assert c.delete("/api/ai/clients/1", headers=_csrf(c)).status_code == 403
        assert c.patch("/api/ai/clients/1", json={"name": "y"}, headers=_csrf(c)).status_code == 403


def test_client_routes_need_a_session_and_the_csrf_token(admin: TestClient, client: TestClient) -> None:
    made = _make(admin, name="csrf", kind="custom", redirect_uri=CUSTOM_URI)
    url = f"/api/ai/clients/{made['id']}"
    body = {"name": "x", "kind": "custom", "redirect_uri": CUSTOM_URI}
    # No session.
    assert client.post("/api/ai/clients", json=body, headers={"Origin": ORIGIN}).status_code == 401
    assert client.post(url + "/secret", headers={"Origin": ORIGIN}).status_code == 401
    assert client.delete(url, headers={"Origin": ORIGIN}).status_code == 401
    assert client.patch(url, json={"name": "y"}, headers={"Origin": ORIGIN}).status_code == 401
    # An admin session with no CSRF token, and with a wrong token.
    for headers in ({"Origin": ORIGIN}, {"Origin": ORIGIN, "X-CSRF-Token": "wrong"}):
        assert admin.post("/api/ai/clients", json=body, headers=headers).status_code == 403
        assert admin.post(url + "/secret", headers=headers).status_code == 403
        assert admin.delete(url, headers=headers).status_code == 403
        assert admin.patch(url, json={"name": "y"}, headers=headers).status_code == 403
    # Nothing changed.
    row = _listed(admin, made["client_id"])
    assert row is not None and row["client_name"] == "csrf"


# Create ---------------------------------------------------------------------------------------------


def test_create_custom_client_shows_the_secret_one_time(
    admin: TestClient, client: TestClient, superuser, db_settings
) -> None:
    made = _make(admin, name="Laptop tool", kind="custom", redirect_uri=CUSTOM_URI)
    client_id, secret = made["client_id"], made["client_secret"]
    assert client_id.startswith("scout-mcp-other-")
    assert secret.startswith(cfg.CLIENT_SECRET_PREFIX)

    # The secret is encrypted. The list shows the client with no secret.
    (enc,) = superuser.execute(
        "SELECT client_secret_enc FROM auth.oauth_client WHERE client_id = %s", (client_id,)
    ).fetchone()
    assert secret.encode() not in bytes(enc)
    assert SecretBox(db_settings.secret_store_key).decrypt(bytes(enc), secret_context(client_id)) == (
        secret.encode()
    )
    listing = admin.get("/api/ai/clients")
    assert secret not in listing.text
    row = _listed(admin, client_id)
    assert row is not None
    assert row["client_name"] == "Laptop tool" and row["client_kind"] == "mcp_other"
    assert row["registration"] == "manual" and row["confidential"] and row["rotate_refresh"]
    assert row["redirect_uris"] == [CUSTOM_URI]

    # The client works with the secret and not with no secret.
    username, totp_secret = enroll(superuser, db_settings)
    tok = _tokens(client, client_id, secret, username, totp_secret)
    assert mcp_call(client, tok["access_token"], "tools/list").status_code == 200
    r = token_request(
        client, {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": client_id}
    )
    assert r.status_code == 401


def test_create_generic_client_with_a_name_only(admin: TestClient, superuser) -> None:
    made = _make(admin, name="Wife")
    assert made["client_id"].startswith("scout-client-")
    assert made["client_secret"].startswith(cfg.CLIENT_SECRET_PREFIX)
    assert "bind_until" not in made
    row = _listed(admin, made["client_id"])
    assert row is not None
    assert row["client_kind"] == "mcp_other" and row["client_name"] == "Wife" and row["confidential"]
    assert row["redirect_uris"] == [] and row["rotate_refresh"] is True
    # No bind window: the bind columns stay null.
    bind = superuser.execute(
        "SELECT redirect_bind_prefix, redirect_bind_until FROM auth.oauth_client WHERE id = %s", (made["id"],)
    ).fetchone()
    assert bind == (None, None)
    made = _make(admin, name="Generic", kind="generic")
    row = _listed(admin, made["client_id"])
    assert row is not None and row["client_kind"] == "mcp_other" and row["redirect_uris"] == []
    # A redirect URI with no kind gives a custom client.
    made = _make(admin, name="Generic tool", redirect_uri=CUSTOM_URI)
    row = _listed(admin, made["client_id"])
    assert row is not None and row["client_kind"] == "mcp_other" and row["confidential"]
    assert row["redirect_uris"] == [CUSTOM_URI] and made["client_secret"].startswith(cfg.CLIENT_SECRET_PREFIX)
    # The old Gemini route is gone.
    r = admin.post("/api/ai/clients/gemini", json={"label": "Old route"}, headers=_csrf(admin))
    assert r.status_code in (404, 405, 422)


def test_create_public_client_has_no_secret(
    admin: TestClient, client: TestClient, superuser, db_settings
) -> None:
    made = _make(admin, name="Inspector", kind="public", redirect_uri=CUSTOM_URI)
    assert made["client_secret"] is None
    row = _listed(admin, made["client_id"])
    assert row is not None and row["confidential"] is False
    username, totp_secret = enroll(superuser, db_settings)
    tok = _tokens(client, made["client_id"], None, username, totp_secret)
    assert mcp_call(client, tok["access_token"], "tools/list").status_code == 200
    # A public client has no secret to reset. Its tokens stay.
    r = admin.post(f"/api/ai/clients/{made['id']}/secret", headers=_csrf(admin))
    assert r.status_code == 409 and "public" in r.json()["detail"]
    assert mcp_call(client, tok["access_token"], "tools/list").status_code == 200


@pytest.mark.parametrize(
    "body",
    [
        {"name": "x", "kind": "custom"},
        {"name": "x", "redirect_uri": "http://tool.example.test/cb"},
        {"kind": "generic"},
        {"name": "x", "kind": "public", "redirect_uri": "  "},
        {"name": "x", "kind": "custom", "redirect_uri": "http://tool.example.test/cb"},
        {"name": "x", "kind": "custom", "redirect_uri": "https://tool.example.test/cb#frag"},
        {"name": "x", "kind": "public", "redirect_uri": GOOGLE_URI},
        {"name": "x", "kind": "generic", "redirect_uri": GOOGLE_URI},
        {"name": "x", "kind": "gemini"},
        {"name": "", "kind": "custom", "redirect_uri": CUSTOM_URI},
        {"name": "x", "kind": "other", "redirect_uri": CUSTOM_URI},
    ],
)
def test_create_refuses_values_that_are_not_valid(admin: TestClient, superuser, body: dict) -> None:
    count = "SELECT count(*) FROM auth.oauth_client"
    before = superuser.execute(count).fetchone()
    r = admin.post("/api/ai/clients", json=body, headers=_csrf(admin))
    assert r.status_code == 422, r.text
    assert "client_secret" not in r.text
    assert superuser.execute(count).fetchone() == before


# Reset secret ---------------------------------------------------------------------------------------


def test_reset_secret_stops_the_old_secret_the_tokens_and_the_open_codes(
    admin: TestClient, client: TestClient, superuser, db_settings
) -> None:
    made = _make(admin, name="Reset me", kind="custom", redirect_uri=CUSTOM_URI)
    client_id, old = made["client_id"], made["client_secret"]
    username, totp_secret = enroll(superuser, db_settings)
    tok = _tokens(client, client_id, old, username, totp_secret)
    # An open code from before the reset. This test does not test the replay rule.
    # So the approvals do not wait for a new TOTP step.
    forget_step(superuser, username, totp_secret)
    verifier = new_verifier()
    open_code = get_code(client, auth_params(client_id, CUSTOM_URI, verifier), username, totp_secret)["code"]

    r = admin.post(f"/api/ai/clients/{made['id']}/secret", headers=_csrf(admin))
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    done = r.json()
    new = done["client_secret"]
    assert done["client_id"] == client_id and done["revoked_tokens"] == 2
    assert new.startswith(cfg.CLIENT_SECRET_PREFIX) and new != old

    # The new secret is stored encrypted. The list shows no secret.
    (enc,) = superuser.execute(
        "SELECT client_secret_enc FROM auth.oauth_client WHERE client_id = %s", (client_id,)
    ).fetchone()
    assert (
        SecretBox(db_settings.secret_store_key).decrypt(bytes(enc), secret_context(client_id)) == new.encode()
    )
    listing = admin.get("/api/ai/clients").text
    assert new not in listing and old not in listing

    # The old secret fails. The old tokens are revoked. The open code is gone.
    assert _refresh(client, client_id, old, tok["refresh_token"]).status_code == 401
    assert mcp_call(client, tok["access_token"], "tools/list").status_code == 401
    r = _refresh(client, client_id, new, tok["refresh_token"])
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    r = token_request(
        client,
        {
            "grant_type": "authorization_code",
            "code": open_code,
            "redirect_uri": CUSTOM_URI,
            "code_verifier": verifier,
        },
        auth=(client_id, new),
    )
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"

    # The client connects again with the new secret.
    forget_step(superuser, username, totp_secret)
    tok = _tokens(client, client_id, new, username, totp_secret)
    assert mcp_call(client, tok["access_token"], "tools/list").status_code == 200
    # A second reset gives one more secret.
    r = admin.post(f"/api/ai/clients/{made['id']}/secret", headers=_csrf(admin))
    assert r.status_code == 200 and r.json()["client_secret"] not in (old, new)


def test_claude_has_no_secret_to_reset_and_a_delete_gives_a_new_row(
    admin: TestClient, client: TestClient, superuser, db_settings
) -> None:
    username, totp_secret = enroll(superuser, db_settings)
    tok = claude_tokens(client, username, totp_secret)
    call_overview(client, tok["access_token"])
    (claude_row,) = superuser.execute(
        "SELECT id FROM auth.oauth_client WHERE client_id = %s", (CLAUDE_ID,)
    ).fetchone()
    r = admin.post(f"/api/ai/clients/{claude_row}/secret", headers=_csrf(admin))
    assert r.status_code == 409 and "published identity" in r.json()["detail"]
    assert mcp_call(client, tok["access_token"], "tools/list").status_code == 200
    assert admin.post("/api/ai/clients/99999999/secret", headers=_csrf(admin)).status_code == 404
    assert admin.delete("/api/ai/clients/99999999", headers=_csrf(admin)).status_code == 404
    assert (
        admin.patch("/api/ai/clients/99999999", json={"name": "x"}, headers=_csrf(admin)).status_code == 404
    )

    # A delete of Claude removes its tokens. The old row stays hidden for the audit rows.
    r = admin.delete(f"/api/ai/clients/{claude_row}", headers=_csrf(admin))
    assert r.status_code == 200, r.text
    assert _listed(admin, CLAUDE_ID) is None
    assert mcp_call(client, tok["access_token"], "tools/list").status_code == 401
    old = superuser.execute(
        "SELECT client_id, deleted_at IS NOT NULL,"
        " (SELECT count(*) FROM ops.mcp_call m WHERE m.oauth_client_id = c.id)"
        " FROM auth.oauth_client c WHERE id = %s",
        (claude_row,),
    ).fetchone()
    assert old[0] == f"deleted:{claude_row}:{CLAUDE_ID}" and old[1] is True and old[2] >= 1
    # The next Claude connection makes a new row. The person approves again.
    tok = claude_tokens(client, username, totp_secret)
    assert mcp_call(client, tok["access_token"], "tools/list").status_code == 200
    row = _listed(admin, CLAUDE_ID)
    assert row is not None and row["id"] != claude_row and row["registration"] == "cimd"


# Rename ---------------------------------------------------------------------------------------------


def test_rename_changes_only_the_display_name(
    admin: TestClient, client: TestClient, superuser, db_settings
) -> None:
    made = _make(admin, name="Old name", redirect_uri=CUSTOM_URI)
    url = f"/api/ai/clients/{made['id']}"
    username, totp_secret = enroll(superuser, db_settings)
    tok = _tokens(client, made["client_id"], made["client_secret"], username, totp_secret)

    r = admin.patch(url, json={"name": "  New\u0000 name  "}, headers=_csrf(admin))
    assert r.status_code == 200, r.text
    assert r.json() == {"status": "renamed", "client_name": "New name"}
    row = _listed(admin, made["client_id"])
    assert row is not None and row["client_name"] == "New name" and row["client_kind"] == "mcp_other"
    # The secret and the tokens stay.
    assert mcp_call(client, tok["access_token"], "tools/list").status_code == 200
    assert _refresh(client, made["client_id"], made["client_secret"], tok["refresh_token"]).status_code == 200

    for bad in ({"name": ""}, {"name": "\u0000"}, {"name": "x" * 61}, {}):
        assert admin.patch(url, json=bad, headers=_csrf(admin)).status_code == 422
    row = _listed(admin, made["client_id"])
    assert row is not None and row["client_name"] == "New name"

    # A deleted client cannot get a new name.
    assert admin.delete(url, headers=_csrf(admin)).status_code == 200
    assert admin.patch(url, json={"name": "Back"}, headers=_csrf(admin)).status_code == 404


def test_rename_of_claude_stays_after_the_next_request(
    admin: TestClient, client: TestClient, superuser, db_settings
) -> None:
    username, totp_secret = enroll(superuser, db_settings)
    claude_tokens(client, username, totp_secret)
    row = _listed(admin, CLAUDE_ID)
    assert row is not None
    r = admin.patch(f"/api/ai/clients/{row['id']}", json={"name": "Claude (home)"}, headers=_csrf(admin))
    assert r.status_code == 200
    # A new Claude request reads the pinned values again. The name stays. The kind stays.
    tok = claude_tokens(client, username, totp_secret)
    assert mcp_call(client, tok["access_token"], "tools/list").status_code == 200
    row = _listed(admin, CLAUDE_ID)
    assert row is not None and row["client_name"] == "Claude (home)" and row["client_kind"] == "claude"
    r = admin.patch(f"/api/ai/clients/{row['id']}", json={"name": "Claude"}, headers=_csrf(admin))
    assert r.status_code == 200


# Delete ---------------------------------------------------------------------------------------------


def test_delete_removes_the_client_and_keeps_the_audit_rows(
    admin: TestClient, client: TestClient, superuser, db_settings
) -> None:
    made = _make(admin, name="Delete me", kind="custom", redirect_uri=CUSTOM_URI)
    client_id, secret, row_id = made["client_id"], made["client_secret"], made["id"]
    username, totp_secret = enroll(superuser, db_settings)
    tok = _tokens(client, client_id, secret, username, totp_secret)
    # A tool call writes an audit row that points to the client.
    call_overview(client, tok["access_token"])
    audit = "SELECT count(*) FROM ops.mcp_call WHERE oauth_client_id = %s"
    (calls,) = superuser.execute(audit, (row_id,)).fetchone()
    assert calls >= 1
    verifier = new_verifier()
    open_code = get_code(client, auth_params(client_id, CUSTOM_URI, verifier), username, totp_secret)["code"]

    r = admin.delete(f"/api/ai/clients/{row_id}", headers=_csrf(admin))
    assert r.status_code == 200, r.text
    assert r.json() == {"status": "deleted", "removed_tokens": 2}

    # The client is in no list. Its tokens and codes are gone. Its secret is erased.
    assert _listed(admin, client_id) is None
    assert superuser.execute(
        "SELECT (SELECT count(*) FROM auth.oauth_token WHERE client_id = %(id)s),"
        " (SELECT count(*) FROM auth.oauth_code WHERE client_id = %(id)s)",
        {"id": row_id},
    ).fetchone() == (0, 0)
    row = superuser.execute(
        "SELECT deleted_at IS NOT NULL, disabled_at IS NOT NULL, client_secret_enc FROM auth.oauth_client"
        " WHERE id = %s",
        (row_id,),
    ).fetchone()
    assert row == (True, True, None)
    # The audit rows stay.
    assert superuser.execute(audit, (row_id,)).fetchone() == (calls,)

    # The deleted client cannot authenticate and cannot get a token.
    assert mcp_call(client, tok["access_token"], "tools/list").status_code == 401
    assert _refresh(client, client_id, secret, tok["refresh_token"]).status_code == 401
    r = token_request(
        client,
        {
            "grant_type": "authorization_code",
            "code": open_code,
            "redirect_uri": CUSTOM_URI,
            "code_verifier": verifier,
        },
        auth=(client_id, secret),
    )
    assert r.status_code == 401
    r = client.get("/authorize", params=auth_params(client_id, CUSTOM_URI, new_verifier()))
    assert r.status_code == 400

    # No route can change or restore the deleted client.
    url = f"/api/ai/clients/{row_id}"
    assert admin.delete(url, headers=_csrf(admin)).status_code == 404
    assert admin.post(url + "/secret", headers=_csrf(admin)).status_code == 404
    assert admin.post(url + "/enable", headers=_csrf(admin)).status_code == 404
    assert admin.post(url + "/disable", headers=_csrf(admin)).status_code == 404
    with pytest.raises(psycopg.errors.CheckViolation):
        superuser.execute("UPDATE auth.oauth_client SET disabled_at = NULL WHERE id = %s", (row_id,))


def test_delete_generic_client_with_no_redirect_uri(admin: TestClient, client: TestClient) -> None:
    made = _make(admin, name="Gone")
    r = client.get("/authorize", params=auth_params(made["client_id"], GOOGLE_URI, new_verifier()))
    assert r.status_code == 200
    assert admin.delete(f"/api/ai/clients/{made['id']}", headers=_csrf(admin)).status_code == 200
    assert _listed(admin, made["client_id"]) is None
    r = client.get("/authorize", params=auth_params(made["client_id"], GOOGLE_URI, new_verifier()))
    assert r.status_code == 400
    assert admin.post(f"/api/ai/clients/{made['id']}/revoke", headers=_csrf(admin)).status_code == 404


# Commands -------------------------------------------------------------------------------------------


def test_cli_reset_secret(client: TestClient, superuser, db_settings) -> None:
    box = SecretBox(db_settings.secret_store_key)
    client_id, old = oauth_admin.add_client(superuser, box, "cli", CUSTOM_URI, public=False)
    assert old is not None
    username, totp_secret = enroll(superuser, db_settings)
    tok = _tokens(client, client_id, old, username, totp_secret)

    new = oauth_admin.reset_secret(superuser, box, client_id)
    assert new.startswith(cfg.CLIENT_SECRET_PREFIX) and new != old
    assert mcp_call(client, tok["access_token"], "tools/list").status_code == 401
    assert _refresh(client, client_id, old, tok["refresh_token"]).status_code == 401
    forget_step(superuser, username, totp_secret)
    tok = _tokens(client, client_id, new, username, totp_secret)
    assert mcp_call(client, tok["access_token"], "tools/list").status_code == 200

    public_id, none = oauth_admin.add_client(superuser, box, "cli public", CUSTOM_URI, public=True)
    assert none is None
    with pytest.raises(SystemExit, match="public"):
        oauth_admin.reset_secret(superuser, box, public_id)
    with pytest.raises(SystemExit, match="No client"):
        oauth_admin.reset_secret(superuser, box, "scout-no-such-client")
    forget_step(superuser, username, totp_secret)
    claude_tokens(client, username, totp_secret)
    with pytest.raises(SystemExit, match="published identity"):
        oauth_admin.reset_secret(superuser, box, CLAUDE_ID)


def test_cli_delete(client: TestClient, superuser, db_settings) -> None:
    box = SecretBox(db_settings.secret_store_key)
    client_id, secret = oauth_admin.add_client(superuser, box, "cli delete", CUSTOM_URI, public=False)
    assert secret is not None
    username, totp_secret = enroll(superuser, db_settings)
    tok = _tokens(client, client_id, secret, username, totp_secret)
    call_overview(client, tok["access_token"])

    assert oauth_admin.delete_client(superuser, client_id) == 2
    assert client_id not in [row[0] for row in oauth_admin.list_clients(superuser)]
    assert mcp_call(client, tok["access_token"], "tools/list").status_code == 401
    assert _refresh(client, client_id, secret, tok["refresh_token"]).status_code == 401
    (calls,) = superuser.execute(
        "SELECT count(*) FROM ops.mcp_call m JOIN auth.oauth_client c ON c.id = m.oauth_client_id"
        " WHERE c.client_id = %s",
        (client_id,),
    ).fetchone()
    assert calls >= 1
    # A deleted client is unknown to each command.
    with pytest.raises(SystemExit, match="No client"):
        oauth_admin.delete_client(superuser, client_id)
    with pytest.raises(SystemExit, match="No client"):
        oauth_admin.reset_secret(superuser, box, client_id)
    assert oauth_admin.disable(superuser, client_id) is False
    # A delete of Claude hides the old row. The next Claude connection makes a new row.
    forget_step(superuser, username, totp_secret)
    tok = claude_tokens(client, username, totp_secret)
    assert oauth_admin.delete_client(superuser, CLAUDE_ID) >= 2
    assert CLAUDE_ID not in [row[0] for row in oauth_admin.list_clients(superuser)]
    assert mcp_call(client, tok["access_token"], "tools/list").status_code == 401
    forget_step(superuser, username, totp_secret)
    tok = claude_tokens(client, username, totp_secret)
    assert mcp_call(client, tok["access_token"], "tools/list").status_code == 200

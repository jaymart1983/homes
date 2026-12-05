"""AG-4a tests against a real database (set SCOUT_TEST_PG_URL, see conftest.py).

The tests run the OAuth flow for the agent endpoint /mcp/agent with raw HTTP requests and with the
official MCP SDK client. They check the role boundary between /mcp and /mcp/agent with real tokens.
"""

from __future__ import annotations

import asyncio
import base64
import html
import json
import re
import time
from collections.abc import Iterator
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from fastapi.testclient import TestClient
from mcp.client.auth import OAuthClientProvider
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import AuthorizationCodeResult, OAuthClientMetadata

from scout.api.app import create_app
from scout.api.config import Settings
from scout.auth import cli, totp
from scout.auth import oauth_config as cfg
from scout.auth.crypto import SecretBox
from scout.auth.routes import totp_context
from scout.mcp import agent_server
from tests.app.conftest import ORIGIN, PASSWORD, ROLE_PASSWORD, make_user
from tests.app.test_mcp00_oauth_db import (
    CLAUDE_ID,
    CLAUDE_REDIRECT,
    MCP_HEADERS,
    approve,
    auth_params,
    claude_tokens,
    code_now,
    enroll,
    get_code,
    new_verifier,
    query_of,
    return_url,
    token_request,
)
from tests.app.test_mcp00_sdk_client import MemoryStorage

AGENT_RESOURCE = f"{ORIGIN}/mcp/agent"
COUPLE_RESOURCE = f"{ORIGIN}/mcp"
_HIDDEN = re.compile(r'<input type="hidden" name="([^"]+)" value="([^"]*)">')


@pytest.fixture(scope="module")
def client(db_settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(db_settings), base_url=ORIGIN) as c:
        yield c


def call(c: TestClient, path: str, token: str, method: str, params: dict | None = None, rid: int = 1):
    body = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}
    headers = dict(MCP_HEADERS, Authorization=f"Bearer {token}")
    if method != "initialize":
        headers["MCP-Protocol-Version"] = "2025-11-25"
    return c.post(path, content=json.dumps(body), headers=headers, follow_redirects=False)


def initialize(c: TestClient, path: str, token: str):
    return call(
        c,
        path,
        token,
        "initialize",
        {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
    )


def agent_tokens(c: TestClient, username: str, secret: bytes, **kw) -> dict:
    """Run the Claude CIMD flow for the agent resource. Return the token response."""
    verifier = new_verifier()
    params = auth_params(CLAUDE_ID, CLAUDE_REDIRECT, verifier, resource=AGENT_RESOURCE)
    q = get_code(c, params, username, secret, **kw)
    assert q["iss"] == ORIGIN
    r = token_request(
        c,
        {
            "grant_type": "authorization_code",
            "code": q["code"],
            "redirect_uri": CLAUDE_REDIRECT,
            "client_id": CLAUDE_ID,
            "code_verifier": verifier,
            "resource": AGENT_RESOURCE,
        },
    )
    assert r.status_code == 200, r.text
    return r.json()


# Flow and boundary --------------------------------------------------------------------------------------


def test_agent_flow_token_works_only_on_agent_endpoint(client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings, role="agent")
    tok = agent_tokens(client, username, secret)
    assert tok["scope"] == "scout:read scout:write"
    row = superuser.execute(
        "SELECT t.resource FROM auth.oauth_token t JOIN auth.app_user u ON u.id = t.user_id"
        " WHERE u.username = %s AND t.kind = 'access'",
        (username,),
    ).fetchone()
    assert row == (AGENT_RESOURCE,)
    access = tok["access_token"]
    r = initialize(client, "/mcp/agent", access)
    assert r.status_code == 200, r.text
    assert r.json()["result"]["serverInfo"]["name"] == "scout-agent"
    r = call(client, "/mcp/agent", access, "tools/list", rid=2)
    assert r.status_code == 200, r.text
    names = {t["name"] for t in r.json()["result"]["tools"]}
    assert "get_overview" not in names
    # The same token on /mcp: 403 (acceptance check).
    r = call(client, "/mcp", access, "tools/list")
    assert r.status_code == 403
    assert 'error="insufficient_scope"' in r.headers["www-authenticate"]
    assert initialize(client, "/mcp", access).status_code == 403


def test_member_token_on_agent_endpoint_gives_403(client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings, role="member")
    tok = claude_tokens(client, username, secret)
    access = tok["access_token"]
    assert initialize(client, "/mcp", access).status_code == 200
    r = call(client, "/mcp/agent", access, "tools/list")
    assert r.status_code == 403
    header = r.headers["www-authenticate"]
    assert 'error="insufficient_scope"' in header
    assert f'resource_metadata="{ORIGIN}/.well-known/oauth-protected-resource/mcp/agent"' in header
    assert initialize(client, "/mcp/agent", access).status_code == 403


def test_admin_token_on_agent_endpoint_gives_403(client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings, role="admin")
    access = claude_tokens(client, username, secret)["access_token"]
    assert call(client, "/mcp/agent", access, "tools/list").status_code == 403


def test_member_cannot_approve_for_agent_resource(client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings, role="member")
    params = auth_params(CLAUDE_ID, CLAUDE_REDIRECT, new_verifier(), resource=AGENT_RESOURCE)
    assert client.get("/authorize", params=params).status_code == 200
    r = approve(client, params, username, PASSWORD, code_now(secret))
    assert r.status_code == 401
    assert "code=" not in r.text


def test_agent_cannot_approve_for_couple_resource(client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings, role="agent")
    params = auth_params(CLAUDE_ID, CLAUDE_REDIRECT, new_verifier(), resource=COUPLE_RESOURCE)
    assert approve(client, params, username, PASSWORD, code_now(secret)).status_code == 401


def test_agent_without_totp_cannot_approve(client: TestClient, superuser, db_settings) -> None:
    username, _secret = enroll(superuser, db_settings, role="agent")
    superuser.execute(
        "UPDATE auth.app_user SET totp_secret_enc = NULL, totp_enrolled_at = NULL WHERE username = %s",
        (username,),
    )
    params = auth_params(CLAUDE_ID, CLAUDE_REDIRECT, new_verifier(), resource=AGENT_RESOURCE)
    assert approve(client, params, username, PASSWORD, "000000").status_code == 401


def test_agent_grant_never_gets_mail_scope(client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings, role="agent")
    tok = agent_tokens(client, username, secret, mail=True)
    assert "mail:read" not in tok["scope"].split()
    # The consent page of the agent resource does not offer mail:read.
    params = auth_params(CLAUDE_ID, CLAUDE_REDIRECT, new_verifier(), resource=AGENT_RESOURCE)
    page = client.get("/authorize", params=params)
    assert page.status_code == 200
    assert 'name="grant_mail"' not in page.text
    assert "Scout Agent" in page.text


def test_unknown_resource_is_refused(client: TestClient) -> None:
    params = auth_params(CLAUDE_ID, CLAUDE_REDIRECT, new_verifier(), resource=f"{ORIGIN}/mcp/other")
    r = client.get("/authorize", params=params)
    assert "invalid_target" in return_url(r)


def test_code_for_agent_resource_cannot_change_resource(client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings, role="agent")
    verifier = new_verifier()
    params = auth_params(CLAUDE_ID, CLAUDE_REDIRECT, verifier, resource=AGENT_RESOURCE)
    q = get_code(client, params, username, secret)
    r = token_request(
        client,
        {
            "grant_type": "authorization_code",
            "code": q["code"],
            "redirect_uri": CLAUDE_REDIRECT,
            "client_id": CLAUDE_ID,
            "code_verifier": verifier,
            "resource": COUPLE_RESOURCE,
        },
    )
    assert r.status_code == 400 and r.json()["error"] == "invalid_target"


def test_agent_refresh_keeps_resource(client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings, role="agent")
    tok = agent_tokens(client, username, secret)
    r = token_request(
        client,
        {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": CLAUDE_ID},
    )
    assert r.status_code == 200, r.text
    new = r.json()["access_token"]
    assert initialize(client, "/mcp/agent", new).status_code == 200
    assert call(client, "/mcp", new, "tools/list").status_code == 403


def test_role_change_stops_refresh_and_access(client: TestClient, superuser, db_settings) -> None:
    """A user whose role changes cannot use or refresh the old grant on either endpoint."""
    username, secret = enroll(superuser, db_settings, role="agent")
    tok = agent_tokens(client, username, secret)
    superuser.execute("UPDATE auth.app_user SET role = 'member' WHERE username = %s", (username,))
    assert call(client, "/mcp/agent", tok["access_token"], "tools/list").status_code == 403
    assert call(client, "/mcp", tok["access_token"], "tools/list").status_code == 401
    r = token_request(
        client,
        {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": CLAUDE_ID},
    )
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


def test_disabled_agent_user_gets_401(client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings, role="agent")
    access = agent_tokens(client, username, secret)["access_token"]
    superuser.execute("UPDATE auth.app_user SET disabled_at = now() WHERE username = %s", (username,))
    assert call(client, "/mcp/agent", access, "tools/list").status_code == 401


def test_agent_read_only_grant_is_accepted(client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings, role="agent")
    tok = agent_tokens(client, username, secret, write=False)
    assert tok["scope"] == "scout:read"
    assert initialize(client, "/mcp/agent", tok["access_token"]).status_code == 200


# Context and audit for AG-4b tools ---------------------------------------------------------------------


def test_agent_tool_gets_context_and_writes_audit(superuser, db_settings) -> None:
    """A tool registered on the agent server reads the agent context and writes one mcp_agent row."""
    seen: dict = {}

    async def probe_tool() -> str:
        ctx = agent_server.current_agent()
        seen["actor"] = ctx.actor
        seen["can_write"] = ctx.can_write
        started = time.monotonic()
        result = json.dumps({"ok": True})
        async with ctx.pools.app.connection() as conn:
            await agent_server.audit(conn, ctx, "probe_tool", "ok", started=started, result=result, rows=1)
        return result

    def register(server) -> None:
        server.tool(name="probe_tool", description="Test only.", structured_output=False)(probe_tool)

    original = agent_server.register_agent_tools
    agent_server.register_agent_tools = register
    try:
        with TestClient(create_app(db_settings), base_url=ORIGIN) as c:
            username, secret = enroll(superuser, db_settings, role="agent")
            access = agent_tokens(c, username, secret)["access_token"]
            r = call(c, "/mcp/agent", access, "tools/call", {"name": "probe_tool", "arguments": {}})
            assert r.status_code == 200, r.text
            assert r.json()["result"].get("isError") is not True, r.text
            # The couple endpoint does not have the agent tool.
            m_user, m_secret = enroll(superuser, db_settings, role="member")
            m_access = claude_tokens(c, m_user, m_secret)["access_token"]
            r = call(c, "/mcp", m_access, "tools/call", {"name": "probe_tool", "arguments": {}})
            assert r.status_code == 200
            assert r.json()["result"].get("isError") is True
    finally:
        agent_server.register_agent_tools = original
    (user_id,) = superuser.execute("SELECT id FROM auth.app_user WHERE username = %s", (username,)).fetchone()
    assert seen == {"actor": f"ai:{user_id}:claude-task", "can_write": True}
    rows = superuser.execute(
        "SELECT endpoint, tool, status FROM ops.mcp_call WHERE user_id = %s", (user_id,)
    ).fetchall()
    assert rows == [("mcp_agent", "probe_tool", "ok")]


# The official SDK client (stand-in for the claude.ai connector) ---------------------------------------


async def _sdk_run(db_settings: Settings, username: str, secret: bytes) -> dict:
    app = create_app(db_settings)
    seen: dict = {}
    async with app.router.lifespan_context(app):
        transport = httpx2.ASGITransport(app=app)
        browser = httpx2.AsyncClient(transport=transport, base_url=ORIGIN)

        async def redirect_handler(url: str) -> None:
            seen["authorize_url"] = url
            page = await browser.get(url)
            assert page.status_code == 200, page.text[:300]
            form = {html.unescape(k): html.unescape(v) for k, v in _HIDDEN.findall(page.text)}
            form.update(
                {
                    "username": username,
                    "password": PASSWORD,
                    "totp": code_now(secret),
                    "grant_write": "1",
                    "decision": "approve",
                }
            )
            done = await browser.post("/authorize", data=form, headers={"Origin": ORIGIN})
            assert done.status_code == 200, done.text[:300]
            match = re.search(r'content="0;url=([^"]+)"', done.text)
            assert match
            seen["callback"] = html.unescape(match.group(1))

        async def callback_handler() -> AuthorizationCodeResult:
            q = {k: v[0] for k, v in parse_qs(urlsplit(seen["callback"]).query).items()}
            return AuthorizationCodeResult(code=q["code"], state=q.get("state"), iss=q.get("iss"))

        storage = MemoryStorage()
        provider = OAuthClientProvider(
            server_url=AGENT_RESOURCE,
            client_metadata=OAuthClientMetadata(
                redirect_uris=[cfg.CLAUDE_CIMD.redirect_uris[0]],
                token_endpoint_auth_method="none",
                grant_types=["authorization_code", "refresh_token"],
                response_types=["code"],
                client_name="Claude",
            ),
            storage=storage,
            redirect_handler=redirect_handler,
            callback_handler=callback_handler,
            client_metadata_url=cfg.CLAUDE_CIMD.client_id,
        )
        async with httpx2.AsyncClient(transport=transport, base_url=ORIGIN, auth=provider) as http:
            async with streamable_http_client(AGENT_RESOURCE, http_client=http) as streams:
                async with ClientSession(streams[0], streams[1]) as session:
                    info = await session.initialize()
                    tools = await session.list_tools()
        await browser.aclose()
    seen["server"] = info.server_info.name
    seen["tools"] = [t.name for t in tools.tools]
    seen["tokens"] = storage.tokens
    return seen


def test_sdk_client_connects_to_agent_endpoint(superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings, role="agent")
    seen = asyncio.run(_sdk_run(db_settings, username, secret))
    query = query_of(seen["authorize_url"])
    assert query["resource"] == AGENT_RESOURCE
    assert query["client_id"] == CLAUDE_ID
    assert seen["server"] == "scout-agent"
    assert "get_overview" not in seen["tools"]
    assert seen["tokens"].access_token.startswith(cfg.ACCESS_PREFIX)


# Owner action 5.2: the CLI makes the agent user with password and TOTP ---------------------------------


def test_cli_creates_agent_user_with_totp(superuser, db_settings, database, monkeypatch, capsys) -> None:
    monkeypatch.setenv("SCOUT_DB_HOST", str(database["host"]))
    monkeypatch.setenv("SCOUT_DB_PORT", str(database["port"]))
    monkeypatch.setenv("SCOUT_DB_NAME", database["name"])
    monkeypatch.setenv("SCOUT_DB_APP_PASSWORD", ROLE_PASSWORD)
    monkeypatch.setenv("SCOUT_DB_EXPLORER_PASSWORD", ROLE_PASSWORD)
    monkeypatch.setenv("SCOUT_DB_READONLY_PASSWORD", ROLE_PASSWORD)
    monkeypatch.setenv("SCOUT_PUBLIC_ORIGIN", ORIGIN)
    monkeypatch.setenv("SCOUT_WEB_DIR", "/nonexistent")
    monkeypatch.setenv("SCOUT_SESSION_KEY", base64.b64encode(db_settings.session_key).decode())
    monkeypatch.setenv("SCOUT_SECRET_STORE_KEY", base64.b64encode(db_settings.secret_store_key).decode())
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": PASSWORD)
    name = "agent" + str(int(time.time() * 1000) % 100000)
    assert cli.main(["create-user", name, "Scout agent", "agent"]) == 0
    out = capsys.readouterr().out
    match = re.search(r"otpauth://totp/[^\s]+", out)
    assert match, out
    secret_b32 = parse_qs(urlsplit(match.group(0)).query)["secret"][0]
    row = superuser.execute(
        "SELECT id, role, totp_secret_enc, totp_enrolled_at IS NOT NULL FROM auth.app_user"
        " WHERE username = %s",
        (name,),
    ).fetchone()
    assert row[1] == "agent" and row[3] is True
    stored = SecretBox(db_settings.secret_store_key).decrypt(bytes(row[2]), totp_context(row[0]))
    assert totp.secret_base32(stored) == secret_b32
    # agent-totp makes a new secret and ends the OAuth grants of the agent user.
    assert cli.main(["agent-totp", name]) == 0
    out2 = capsys.readouterr().out
    assert "otpauth://totp/" in out2 and secret_b32 not in out2
    # agent-totp refuses a person account.
    member = make_user(superuser, role="member")
    assert cli.main(["agent-totp", member]) == 1
    # create-user for a person still does not enroll TOTP (the person enrolls at the first login).
    person = "person" + str(int(time.time() * 1000) % 100000)
    assert cli.main(["create-user", person, "Person", "member"]) == 0
    assert "otpauth://" not in capsys.readouterr().out

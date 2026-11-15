"""MCP-00: the official MCP Python SDK client connects to Scout with OAuth (set SCOUT_TEST_PG_URL).

This is the local stand-in for the MCP Inspector and for Claude. The SDK client:
1. calls /mcp with no token and gets 401 with resource_metadata,
2. reads the protected resource metadata and the authorization server metadata,
3. uses the Claude CIMD client ID (no registration, because /register is closed),
4. opens /authorize. The test plays the person: it fills the consent form with password and TOTP,
5. checks the iss value, exchanges the code with PKCE, and calls get_overview with the token.
"""

from __future__ import annotations

import asyncio
import html
import re
from urllib.parse import parse_qs, urlsplit

import httpx2
from mcp.client.auth import OAuthClientProvider
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import (
    AuthorizationCodeResult,
    OAuthClientInformationFull,
    OAuthClientMetadata,
    OAuthToken,
)

from scout.api.app import create_app
from scout.auth import oauth_config as cfg
from tests.app.conftest import ORIGIN, PASSWORD
from tests.app.test_mcp00_oauth_db import code_now, enroll

_HIDDEN = re.compile(r'<input type="hidden" name="([^"]+)" value="([^"]*)">')


class MemoryStorage:
    def __init__(self) -> None:
        self.tokens: OAuthToken | None = None
        self.client: OAuthClientInformationFull | None = None

    async def get_tokens(self) -> OAuthToken | None:
        return self.tokens

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self.tokens = tokens

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        return self.client

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self.client = client_info


async def _run(db_settings, username: str, secret: bytes) -> dict:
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
            server_url=f"{ORIGIN}/mcp",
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
            async with streamable_http_client(f"{ORIGIN}/mcp", http_client=http) as streams:
                read, write = streams[0], streams[1]
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    tools = await session.list_tools()
                    result = await session.call_tool("get_overview", {})
        await browser.aclose()
    seen["tools"] = [t.name for t in tools.tools]
    seen["result"] = result
    seen["tokens"] = storage.tokens
    seen["client"] = storage.client
    return seen


def test_sdk_client_full_oauth_flow(superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings)
    seen = asyncio.run(_run(db_settings, username, secret))
    # The SDK used the CIMD client ID. It did not register a client.
    assert (
        f"client_id={cfg.CLAUDE_CIMD.client_id}".replace(":", "%3A").replace("/", "%2F")
        in seen["authorize_url"]
    )
    assert "resource=" in seen["authorize_url"]
    assert "code_challenge_method=S256" in seen["authorize_url"]
    assert seen["tools"][0] == "get_overview"
    assert seen["result"].is_error is not True
    text = seen["result"].content[0].text
    assert '"total": 249' in text
    assert seen["tokens"].access_token.startswith(cfg.ACCESS_PREFIX)
    row = superuser.execute(
        "SELECT client_kind FROM ops.mcp_call m JOIN auth.app_user u ON u.id = m.user_id"
        " WHERE u.username = %s",
        (username,),
    ).fetchone()
    assert row == ("claude",)

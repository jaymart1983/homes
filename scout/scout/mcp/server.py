"""The couple MCP endpoint /mcp (PLAN.md sections 7.1 and 7.2). Work package MCP-00 (spike).

- Transport: Streamable HTTP, stateless, JSON responses. The route is exactly /mcp on the root app.
  The route is not a mount, so /mcp gives no redirect.
- Each request needs a Bearer access token from the Scout OAuth server. A request without a valid token
  gets 401 with "WWW-Authenticate: Bearer resource_metadata=...". Claude and Gemini start OAuth from it.
- The token must be for the resource https://<app host>/mcp. A token of the agent role gets 403.
- The SDK host check permits only the host of SCOUT_PUBLIC_ORIGIN (421 for another host).
- MCP-02 adds the read tools of phase 2 (scout.mcp.tools.read_tools). Each call writes one ops.mcp_call row.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from mcp.server.mcpserver import MCPServer
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from scout import __version__
from scout.api import photos
from scout.api.config import Settings
from scout.api.db import Pools
from scout.auth import oauth_config as cfg
from scout.auth.oauth_store import MCP_ROLES, Caller, verify_access_token
from scout.core import links
from scout.mcp import instructions as mcp_instructions
from scout.mcp import prompts as mcp_prompts
from scout.mcp.tools import read_tools
from scout.mcp.tools.base import RequestContext, ScoutMcpServer, current, request_var  # noqa: F401

log = logging.getLogger("scout.mcp")

# Server instructions: the text of PLAN.md section 7.6 (work package CH-6).
INSTRUCTIONS = mcp_instructions.INSTRUCTIONS

# MCP-02: the request context, the audit and the read tools live in scout.mcp.tools.
# The names RequestContext and current stay here for the modules that import them from this module.
_request = request_var


def build_server() -> MCPServer:
    """Make the MCP server with the read tools, the prompts and (from SUB-01) send_to_scout."""
    server: MCPServer = ScoutMcpServer(
        name="scout",
        title="Scout Guide",
        instructions=INSTRUCTIONS,
        version=__version__,
        website_url=links.DEFAULT_ORIGIN,
    )
    # MCP-02: the read tools of phase 2 (PLAN.md section 7.2).
    read_tools.register(server)
    # CH-6: the Scouting plan read tools and the three prompts. The plan module imports this module.
    from scout.mcp.tools import plan as plan_tools

    plan_tools.register(server)
    mcp_prompts.register(server)
    # SUB-01: send_to_scout, the only write tool on /mcp.
    from scout.mcp.tools import send_to_scout

    send_to_scout.register(server)
    # M10: the mail read tools. Each one needs the scope mail:read.
    from scout.mcp.tools import mail as mail_tools

    mail_tools.register(server)
    return server


def transport_security(public_origin: str) -> TransportSecuritySettings:
    """Permit only the host and the origin of the app (the SDK gives 421 for another host)."""
    parts = urlsplit(public_origin)
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[parts.netloc],
        allowed_origins=[cfg.issuer(public_origin)],
    )


def _challenge(public_origin: str, error: str | None = None, description: str | None = None) -> str:
    parts = [
        f'resource_metadata="{cfg.resource_metadata_url(public_origin)}"',
        f'scope="{" ".join(cfg.CHALLENGE_SCOPES)}"',
    ]
    if error:
        parts.append(f'error="{error}"')
    if description:
        parts.append(f'error_description="{description}"')
    return "Bearer " + ", ".join(parts)


def _bearer(scope: Scope) -> str | None:
    for name, value in scope.get("headers", []):
        if name == b"authorization":
            text = value.decode("latin-1")
            if text[:7].lower() == "bearer ":
                token = text[7:].strip()
                return token or None
            return None
    return None


class McpEndpoint:
    """ASGI app for /mcp: the token check, then the SDK Streamable HTTP handler.

    The app factory makes the endpoint. The app lifespan starts the session manager with running(),
    because the public origin (for the host check) is known only after the settings load.
    """

    def __init__(self) -> None:
        self.session_manager: StreamableHTTPSessionManager | None = None

    @asynccontextmanager
    async def running(self, public_origin: str) -> AsyncIterator[None]:
        """Make the MCP server and run its session manager until the app stops."""
        server = build_server()
        # The SDK makes its session manager in streamable_http_app(). Scout uses only the session
        # manager. Scout does not use the returned Starlette app or the SDK auth routes.
        server.streamable_http_app(
            streamable_http_path=cfg.MCP_PATH,
            json_response=True,
            stateless_http=True,
            transport_security=transport_security(public_origin),
            host=urlsplit(public_origin).hostname or "",
        )
        manager = server.session_manager
        async with manager.run():
            self.session_manager = manager
            try:
                yield
            finally:
                self.session_manager = None

    def route(self) -> Route:
        """Return the exact route /mcp. It is not a mount, so the path gives no redirect."""
        return Route(cfg.MCP_PATH, endpoint=self, methods=["GET", "POST", "DELETE"])

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        app = scope.get("app")
        settings: Settings | None = getattr(app.state, "settings", None) if app else None
        pools: Pools | None = getattr(app.state, "pools", None) if app else None
        manager = self.session_manager
        if settings is None or pools is None or manager is None:
            await JSONResponse({"error": "The app did not start."}, status_code=503)(scope, receive, send)
            return
        origin = settings.public_origin
        token = _bearer(scope)
        caller: Caller | None = None
        # A token with a wrong form fails before a database read.
        if token is not None and token.startswith(cfg.ACCESS_PREFIX) and len(token) <= 200:
            async with pools.app.connection() as conn:
                caller = await verify_access_token(
                    conn, settings.session_key, token, cfg.resource_url(origin)
                )
        if caller is None:
            error = "invalid_token" if token is not None else None
            text = "The access token is not valid or expired." if token is not None else None
            response = JSONResponse(
                {"error": error or "unauthorized", "error_description": text or "Sign in to Scout first."},
                status_code=401,
                headers={"WWW-Authenticate": _challenge(origin, error, text), "Cache-Control": "no-store"},
            )
            await response(scope, receive, send)
            return
        if caller.role not in MCP_ROLES or cfg.SCOPE_READ not in caller.scopes:
            response = JSONResponse(
                {"error": "insufficient_scope", "error_description": "This token cannot use /mcp."},
                status_code=403,
                headers={
                    "WWW-Authenticate": _challenge(origin, "insufficient_scope"),
                    "Cache-Control": "no-store",
                },
            )
            await response(scope, receive, send)
            return
        if getattr(app.state, "img_proxy", None) is None:
            app.state.img_proxy = photos.load_proxy_config()
        ctx = RequestContext(caller=caller, pools=pools, settings=settings, img_proxy=app.state.img_proxy)
        reset = _request.set(ctx)
        try:
            await manager.handle_request(scope, receive, send)
        finally:
            _request.reset(reset)

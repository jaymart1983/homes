"""The couple MCP endpoint /mcp (PLAN.md sections 7.1 and 7.2). Work package MCP-00 (spike).

- Transport: Streamable HTTP, stateless, JSON responses. The route is exactly /mcp on the root app.
  The route is not a mount, so /mcp gives no redirect.
- Each request needs a Bearer access token from the Scout OAuth server. A request without a valid token
  gets 401 with "WWW-Authenticate: Bearer resource_metadata=...". Claude and Gemini start OAuth from it.
- The token must be for the resource https://<app host>/mcp. A token of the agent role gets 403.
  The agent endpoint /mcp/agent (agent_server.py, AG-4a) uses the same class with its own resource.
- The SDK host check permits only the host of SCOUT_PUBLIC_ORIGIN (421 for another host).
- MCP-02 adds the read tools of phase 2 (scout.mcp.tools.read_tools). Each call writes one ops.mcp_call row.
"""

from __future__ import annotations

import contextvars
import logging
import time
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
from scout.auth import oauth_resources as res
from scout.auth.oauth_store import Caller, token_role, verify_access_token
from scout.core import links
from scout.mcp import compare_tools
from scout.mcp import instructions as mcp_instructions
from scout.mcp import prompts as mcp_prompts
from scout.mcp.tools import base as tool_base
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
    # CMP-01: compare_areas and get_market_trend (phase 7 read tools).
    compare_tools.register(server)
    # CH-6: the Scouting plan read tools and the three prompts. The plan module imports this module.
    from scout.mcp.tools import plan as plan_tools

    plan_tools.register(server)
    mcp_prompts.register(server)
    # SUB-01: send_to_scout, the only write tool on /mcp.
    from scout.mcp.tools import send_to_scout

    send_to_scout.register(server)
    # AG-12: the agent result read tools. The import is local, because the tool module imports this module.
    from scout.mcp.tools import candidates

    candidates.register(server)
    # CH-6b: the thread read tools, with the gate of the Gemini rule.
    from scout.mcp.tools import threads

    threads.register(server)
    # JRN-02: the preference profile and the journal read tools.
    from scout.mcp.tools import preferences

    preferences.register(server)
    # OPT-SNAP: the optional map snapshot tool. Its gate hides it until the owner turns the switch on.
    from scout.mcp.tools import map_snapshot

    map_snapshot.register(server)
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


# CH-6b: the largest request body that the hidden tool check reads.
MAX_GATE_BODY_BYTES = 1024 * 1024
# JSON-RPC error code of a refused call. The value is in the range of server errors.
HIDDEN_TOOL_RPC_CODE = -32003


async def _read_body(receive: Receive, limit: int) -> tuple[bytes | None, bool]:
    """Read the request body. Return the body and True when the client is still connected.

    Return None for a body that is larger than the limit.
    """
    chunks: list[bytes] = []
    size = 0
    while True:
        message = await receive()
        if message["type"] != "http.request":
            return b"".join(chunks), False
        chunk = message.get("body", b"")
        size += len(chunk)
        if size > limit:
            return None, True
        chunks.append(chunk)
        if not message.get("more_body", False):
            return b"".join(chunks), True


def _replay(body: bytes, receive: Receive) -> Receive:
    """Return a receive function that gives the body one time and then uses the first function."""
    sent = False

    async def replay() -> dict:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()

    return replay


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
    """ASGI app for one MCP endpoint: the token check, then the SDK Streamable HTTP handler.

    The app factory makes the endpoint. The app lifespan starts the session manager with running(),
    because the public origin (for the host check) is known only after the settings load.
    A subclass sets another resource and overrides build(), enter() and leave() (agent_server.py).
    """

    resource: res.ProtectedResource = res.COUPLE_MCP

    def __init__(self) -> None:
        self.session_manager: StreamableHTTPSessionManager | None = None
        # The MCP server of the endpoint. running() sets it. The hidden tool check uses it (CH-6b).
        self.server: MCPServer | None = None
        # The image proxy settings of the photo tools (MCP-02). __call__ loads them one time.
        self.img_proxy: photos.ProxyConfig | None = None

    def build(self) -> MCPServer:
        """Make the MCP server of this endpoint."""
        return build_server()

    def enter(self, caller: Caller, pools: Pools, settings: Settings) -> contextvars.Token:
        """Set the request context for the tools. Return the token for leave()."""
        proxy = self.img_proxy if self.img_proxy is not None else photos.ProxyConfig(key=None)
        return _request.set(RequestContext(caller=caller, pools=pools, settings=settings, img_proxy=proxy))

    def leave(self, token: contextvars.Token) -> None:
        """Remove the request context that enter() set."""
        _request.reset(token)

    @asynccontextmanager
    async def running(self, public_origin: str) -> AsyncIterator[None]:
        """Make the MCP server and run its session manager until the app stops."""
        server = self.build()
        # The SDK makes its session manager in streamable_http_app(). Scout uses only the session
        # manager. Scout does not use the returned Starlette app or the SDK auth routes.
        server.streamable_http_app(
            streamable_http_path=self.resource.path,
            json_response=True,
            stateless_http=True,
            transport_security=transport_security(public_origin),
            host=urlsplit(public_origin).hostname or "",
        )
        manager = server.session_manager
        async with manager.run():
            self.session_manager = manager
            self.server = server
            try:
                yield
            finally:
                self.session_manager = None
                self.server = None

    async def hidden_tool_check(self, scope: Scope, receive: Receive) -> tuple[Receive, JSONResponse | None]:
        """Refuse a tools/call request for a tool that a gate hides from the caller (CH-6b).

        Return the receive function for the SDK and no response when the request can continue.
        Return a 403 response when the request calls a hidden tool. The check reads the body only when a
        gate hides a tool from this caller. ScoutMcpServer.call_tool() applies the same rule again.
        """
        server = self.server
        ctx = request_var.get()
        if scope.get("method") != "POST" or ctx is None or not isinstance(server, ScoutMcpServer):
            return receive, None
        started = time.monotonic()
        hidden = await server.hidden_tools(ctx)
        if not hidden:
            return receive, None
        body, connected = await _read_body(receive, MAX_GATE_BODY_BYTES)
        if body is None:
            return receive, JSONResponse(
                {"error": "payload_too_large", "error_description": "The request body is too large."},
                status_code=413,
                headers={"Cache-Control": "no-store"},
            )
        if not connected:
            return _replay(body, receive), None
        refused = [(rid, name) for rid, name in tool_base.called_tools(body) if name in hidden]
        if not refused:
            return _replay(body, receive), None
        request_id, name = refused[0]
        await tool_base.audit_alone(ctx, name, "forbidden", started, tool_base.HIDDEN_TOOL_CODE)
        return receive, JSONResponse(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": HIDDEN_TOOL_RPC_CODE, "message": tool_base.HIDDEN_TOOL_MESSAGE},
            },
            status_code=403,
            headers={"Cache-Control": "no-store"},
        )

    def route(self) -> Route:
        """Return the exact route of the endpoint. It is not a mount, so the path gives no redirect."""
        return Route(self.resource.path, endpoint=self, methods=["GET", "POST", "DELETE"])

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        app = scope.get("app")
        settings: Settings | None = getattr(app.state, "settings", None) if app else None
        pools: Pools | None = getattr(app.state, "pools", None) if app else None
        manager = self.session_manager
        if settings is None or pools is None or manager is None:
            await JSONResponse({"error": "The app did not start."}, status_code=503)(scope, receive, send)
            return
        origin = settings.public_origin
        resource = self.resource
        token = _bearer(scope)
        caller: Caller | None = None
        role: str | None = None
        # A token with a wrong form fails before a database read.
        if token is not None and token.startswith(cfg.ACCESS_PREFIX) and len(token) <= 200:
            async with pools.app.connection() as conn:
                caller = await verify_access_token(conn, settings.session_key, token, resource.url(origin))
                if caller is None:
                    # The token can be valid for the other endpoint. A wrong role then gets 403.
                    role = await token_role(conn, settings.session_key, token)
        decision = res.bearer_decision(
            resource,
            has_token=token is not None,
            role=caller.role if caller is not None else role,
            resource_match=caller is not None,
            scopes=caller.scopes if caller is not None else (),
        )
        if not decision.allowed or caller is None:
            # A 401 with an error code carries the description. A 403 carries the code only.
            text = decision.description if decision.status == 401 and decision.error else None
            response = JSONResponse(
                {
                    "error": decision.error or "unauthorized",
                    "error_description": decision.description or "Sign in to Scout first.",
                },
                status_code=decision.status if not decision.allowed else 401,
                headers={
                    "WWW-Authenticate": res.challenge(resource, origin, decision.error, text),
                    "Cache-Control": "no-store",
                },
            )
            await response(scope, receive, send)
            return
        if getattr(app.state, "img_proxy", None) is None:
            app.state.img_proxy = photos.load_proxy_config()
        self.img_proxy = app.state.img_proxy
        reset = self.enter(caller, pools, settings)
        try:
            receive, refusal = await self.hidden_tool_check(scope, receive)
            if refusal is not None:
                await refusal(scope, receive, send)
                return
            await manager.handle_request(scope, receive, send)
        finally:
            self.leave(reset)

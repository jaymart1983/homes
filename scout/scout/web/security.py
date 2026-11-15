"""Security headers for each response (proposal-data-first.md 12.1, subsystem-mail.md 9.3, PLAN.md E-7).

This middleware only adds headers. It is not an auth gate. The route guards are FastAPI dependencies.

The img-src directive is exactly the E-7 policy. The web app cannot load an image from a portal
image host (judge must_fix: portal images).
"""

from __future__ import annotations

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# E-7: the exact img-src policy. Do not add a host here without a plan change.
IMG_SRC = "img-src 'self' https://img.scoutguide.net data: blob:"

# OpenFreeMap serves the basemap tiles, the style, the glyphs and the sprites from one host.
TILE_HOST = "https://tiles.openfreemap.org"

CONTENT_SECURITY_POLICY = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        IMG_SRC,
        "font-src 'self'",
        f"connect-src 'self' {TILE_HOST}",
        "worker-src 'self' blob:",
        "child-src 'self' blob:",
        "object-src 'none'",
        "base-uri 'none'",
        "frame-ancestors 'none'",
        "form-action 'self'",
        "manifest-src 'self'",
    ]
)

SECURITY_HEADERS: dict[str, str] = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Strict-Transport-Security": "max-age=31536000",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), payment=(), usb=(), geolocation=(self)",
}

# A route can set its own value for these headers. The middleware then keeps the route value.
# Only the OAuth pages of /authorize use this (COOP unsafe-none for a client popup, MCP-00).
ROUTE_MAY_SET = frozenset({"cross-origin-opener-policy"})


# The second origin content.scoutguide.net serves attachment blobs only (subsystem-mail.md 9.3, layer 4).
# The sandbox policy gives each response an opaque origin with no script, no form and no plugin.
CONTENT_PATH_PREFIX = "/content/"
CONTENT_HEADERS: dict[str, str] = {
    "Content-Security-Policy": "sandbox; default-src 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Strict-Transport-Security": "max-age=31536000",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cache-Control": "private, no-store",
    "X-Robots-Tag": "noindex",
}
_NOT_FOUND = b"Not found.\n"


def request_host(scope: Scope) -> str:
    """Return the host name of the Host header in lower case, with no port."""
    for name, value in scope.get("headers") or []:
        if name == b"host":
            host = value.decode("latin-1").strip().lower()
            if host.startswith("["):
                return host.split("]", 1)[0] + "]"
            return host.rsplit(":", 1)[0] if ":" in host else host
    return ""


class SecurityHeadersMiddleware:
    """Add the security headers to each HTTP response. API responses get Cache-Control: no-store.

    With content_host, the middleware also keeps the two origins apart:
    - A request for the content host gets only GET and HEAD on /content/*. Each other request gets 404.
      The response gets CONTENT_HEADERS and never a Set-Cookie header.
    - A request for each other host gets 404 on /content/*. An attachment thus never has the app origin.
    """

    def __init__(self, app: ASGIApp, content_host: str | None = None) -> None:
        self.app = app
        self.content_host = content_host.lower() if content_host else None

    async def _not_found(self, send: Send, base: dict[str, str]) -> None:
        headers = {
            **base,
            "Content-Type": "text/plain; charset=utf-8",
            "Content-Length": str(len(_NOT_FOUND)),
        }
        raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
        await send({"type": "http.response.start", "status": 404, "headers": raw})
        await send({"type": "http.response.body", "body": _NOT_FOUND})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            if self.content_host and request_host(scope) == self.content_host:
                # No WebSocket on the content host.
                await send({"type": "websocket.close", "code": 1008})
                return
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if self.content_host and request_host(scope) == self.content_host:
            if scope.get("method") not in ("GET", "HEAD") or not path.startswith(CONTENT_PATH_PREFIX):
                await self._not_found(send, CONTENT_HEADERS)
                return

            async def send_content(message: Message) -> None:
                if message["type"] == "http.response.start":
                    headers = MutableHeaders(scope=message)
                    del headers["set-cookie"]
                    for name, value in CONTENT_HEADERS.items():
                        headers[name] = value
                await send(message)

            await self.app(scope, receive, send_content)
            return
        if path == CONTENT_PATH_PREFIX.rstrip("/") or path.startswith(CONTENT_PATH_PREFIX):
            await self._not_found(send, SECURITY_HEADERS)
            return
        is_api = path.startswith("/api/")

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    if name.lower() in ROUTE_MAY_SET and name in headers:
                        continue
                    headers[name] = value
                if is_api and "cache-control" not in headers:
                    headers["Cache-Control"] = "no-store"
            await send(message)

        await self.app(scope, receive, send_with_headers)

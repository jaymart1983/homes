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


class SecurityHeadersMiddleware:
    """Add the security headers to each HTTP response. API responses get Cache-Control: no-store."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        is_api = scope.get("path", "").startswith("/api/")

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

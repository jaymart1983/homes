"""Public CAPTCHA surface over the app tunnel.

The Cloudflare tunnel points at backend:8000 directly (Caddy only fronts the
:8443 tailnet hosts), so the noVNC screen can't be exposed via Caddy. This
proxies noVNC (HTTP + the websockify WebSocket) through FastAPI instead, so a
CAPTCHA can be solved from any phone without Tailscale.

Access control: an unguessable path token, checked in constant time. The path IS
the credential — it reaches a live browser session — so it is exempt from the
normal auth gate (see main._auth_gate) and must be rotated if it ever leaks.
Rotate by changing SCRAPER_CAPTCHA_TOKEN (and SCRAPER_NOVNC_URL) in compose.
"""
from __future__ import annotations

import asyncio
import os
from secrets import compare_digest

import httpx
import websockets
from fastapi import APIRouter, HTTPException, Request, WebSocket
from fastapi.responses import Response
from starlette.websockets import WebSocketDisconnect

router = APIRouter(tags=["captcha"])

_UPSTREAM = os.environ.get("SCRAPER_NOVNC_ORIGIN", "scraper:6080")
# Hop-by-hop headers must not be forwarded.
_STRIP = {"connection", "keep-alive", "transfer-encoding", "upgrade",
          "proxy-authenticate", "proxy-authorization", "te", "trailer", "host"}


def _token() -> str:
    return os.environ.get("SCRAPER_CAPTCHA_TOKEN", "").strip()


def _check(token: str) -> None:
    want = _token()
    if not want or not compare_digest(token, want):
        raise HTTPException(404, "not found")   # 404, not 403 — don't confirm the path exists


@router.api_route("/captcha-{token}/{path:path}", methods=["GET", "POST", "HEAD"])
async def novnc_http(token: str, path: str, request: Request):
    _check(token)
    url = f"http://{_UPSTREAM}/{path}"
    body = await request.body()
    headers = {k: v for k, v in request.headers.items() if k.lower() not in _STRIP}
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=False) as c:
            r = await c.request(request.method, url, params=request.query_params,
                                content=body or None, headers=headers)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"noVNC upstream unreachable: {exc}")
    out = {k: v for k, v in r.headers.items() if k.lower() not in _STRIP}
    return Response(content=r.content, status_code=r.status_code, headers=out,
                    media_type=r.headers.get("content-type"))


@router.websocket("/captcha-{token}/websockify")
async def novnc_ws(ws: WebSocket, token: str):
    """Bridge the browser's VNC socket to websockify. noVNC speaks the 'binary'
    subprotocol; we must echo it back or the client refuses the connection."""
    if not _token() or not compare_digest(token, _token()):
        await ws.close(code=1008)
        return
    requested = ws.scope.get("subprotocols") or []
    sub = "binary" if "binary" in requested else (requested[0] if requested else None)
    await ws.accept(subprotocol=sub)
    try:
        async with websockets.connect(
            f"ws://{_UPSTREAM}/websockify",
            subprotocols=[sub] if sub else None,
            max_size=None, open_timeout=15, ping_interval=None,
        ) as up:
            async def c2s():
                while True:
                    msg = await ws.receive()
                    if msg.get("type") == "websocket.disconnect":
                        raise WebSocketDisconnect()
                    data = msg.get("bytes")
                    await up.send(data if data is not None else msg.get("text", ""))

            async def s2c():
                async for frame in up:
                    if isinstance(frame, bytes):
                        await ws.send_bytes(frame)
                    else:
                        await ws.send_text(frame)

            done, pending = await asyncio.wait(
                {asyncio.create_task(c2s()), asyncio.create_task(s2c())},
                return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
    except Exception:  # noqa: BLE001 — normal on disconnect/timeout
        pass
    finally:
        try:
            await ws.close()
        except Exception:  # noqa: BLE001
            pass

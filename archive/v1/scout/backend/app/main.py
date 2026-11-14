"""
Scout backend — FastAPI entrypoint.

Boots even without Postgres (degraded mode) so it can be inspected standalone.
Data endpoints return 503 until PostGIS is reachable.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import db, scheduler
from .config import settings
from .routers import (activity, ai, auth, campgrounds, captcha_proxy, collections, events, jobs, listings,
                      locations, mail, meta, n8n, news, pages, realestate, research, routing,
                      scrape, scrapers, secrets, tokens)

_WEB_DIR = Path(__file__).parent / "web"


@asynccontextmanager
async def lifespan(app: FastAPI):
    from . import mcp_server
    async with mcp_server.mcp.session_manager.run():   # MCP Streamable-HTTP session manager
        await db.connect()
        worker_task = None
        if settings.scheduler_enabled:
            worker_task = asyncio.create_task(scheduler.worker())
        yield
        if worker_task:
            worker_task.cancel()
        await db.disconnect()


app = FastAPI(title="Scout Backend", version="0.1.0", lifespan=lifespan)

# The phone/web clients connect over Tailscale; lock this down to your tailnet in prod.
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
)

app.include_router(listings.router)
app.include_router(routing.router)
app.include_router(activity.router)
app.include_router(campgrounds.router)
app.include_router(jobs.router)
app.include_router(realestate.router)
app.include_router(events.router)
app.include_router(scrape.router)
app.include_router(locations.router)
app.include_router(secrets.router)
app.include_router(ai.router)
app.include_router(auth.router)
app.include_router(mail.router)
app.include_router(tokens.router)
app.include_router(collections.router)
app.include_router(pages.router)
app.include_router(n8n.router)
app.include_router(scrapers.router)
app.include_router(captcha_proxy.router)
app.include_router(research.router)
app.include_router(news.router)
app.include_router(meta.router)


# Auth gate — enforced ONLY when SCOUT_AUTH_REQUIRED is on (default off → fully open,
# current behavior). When on, everything except auth/ui/health needs a valid session.
@app.middleware("http")
async def _auth_gate(request, call_next):
    import os as _os
    from .services import auth as _A
    # Resolve the caller (user session JWT first, then API token) on every request so
    # routers can enforce scopes — independent of whether the gate is on.
    from . import permissions as _P
    request.state.principal = None
    request.state.scopes = []
    request.state.perms = frozenset()
    tok = _A.token_from_request(request)
    if tok:
        sess = _A.read_token(tok)
        if sess:
            request.state.principal = sess.get("sub")
            request.state.scopes = ["user"]
            request.state.perms = await _P.perms_for_user(sess.get("sub"))
        else:
            apt = await _A.verify_api_token(tok)
            if apt:
                request.state.principal = apt["name"]
                request.state.scopes = apt["scopes"]
                request.state.perms = _P.perms_for_scopes(apt["scopes"])
    if _os.environ.get("SCOUT_AUTH_REQUIRED", "false").lower() in ("1", "true", "yes"):
        path = request.url.path
        if request.method != "OPTIONS" and not (
            path.startswith("/auth") or path.startswith("/ui") or path.startswith("/static")
            or path.startswith("/mcp") or path.startswith("/captcha-")  # both authenticate internally
            or path == "/n8n/sso"   # redirects to login itself rather than returning 401 JSON
            or path in ("/health", "/")
        ):
            if request.state.principal is None:
                from fastapi.responses import JSONResponse
                return JSONResponse({"detail": "authentication required"}, status_code=401)
    return await call_next(request)


@app.get("/health")
async def health() -> dict:
    return {
        "status": "ok" if db.is_up() else "degraded",
        "database": "up" if db.is_up() else "down",
        "ntfy_advance_topic": settings.ntfy_topic_advance,
    }


@app.get("/")
async def root() -> RedirectResponse:
    return RedirectResponse(url="/ui/")


# MCP server (Streamable HTTP) — Claude Desktop connects here with an mcp-scoped token.
from . import mcp_server  # noqa: E402
app.mount("/mcp", mcp_server.mcp_asgi)

@app.middleware("http")
async def _ui_no_cache(request, call_next):
    """Force revalidation of the SPA's HTML/JS/CSS.

    The APK's WebView runs cacheMode=LOAD_DEFAULT, so without this it happily
    serves a months-old app.js and never sees new features. `no-cache` means
    "revalidate every time", not "don't cache" — StaticFiles' ETag still answers
    304, so this costs a conditional request, not a re-download. Binary assets
    (the APK, images) keep normal caching.
    """
    resp = await call_next(request)
    p = request.url.path
    if p.startswith("/ui") and (p.endswith((".html", ".js", ".css", ".json")) or p.rstrip("/") == "/ui"):
        resp.headers["Cache-Control"] = "no-cache, must-revalidate"
    return resp


# Web UI (served over Tailscale). Mounted last so API routes take precedence.
# html=True serves index.html for /ui/ and the APK download lives at /ui/scout.apk.
app.mount("/ui", StaticFiles(directory=str(_WEB_DIR), html=True), name="ui")

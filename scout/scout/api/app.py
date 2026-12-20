"""App factory.

The app loads and checks its settings in the lifespan start step. A missing key or password stops the
start (uvicorn exits). Each API router has its own auth dependency. No setting turns auth off.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

from scout import __version__
from scout.api import (
    admin_users,
    agent_air_photos,
    agent_manifest,
    area_demographics,
    area_report,
    area_research,
    backup,  # Work package DB-BACKUP.
    candidates,
    changes,
    clusters,
    criteria,
    deeplinks,
    extensions,
    heat,
    jobs,
    listing_refresh,
    listing_ui,
    listings,
    map_layers,
    news,
    optional_layers,
    photos,
    places,
    property_context,
    pwa,
    read,
    settings_ai,
    sharing,
)
from scout.api.config import Settings, load_settings
from scout.api.db import make_pools
from scout.api.output_filter import OutputGuardMiddleware
from scout.auth import google_oidc, oauth_routes, oauth_settings
from scout.auth import routes as auth_routes
from scout.core import favorites  # noqa: F401 - registers the needs_research review handler (AG-12)
from scout.explorer import quote_routes as explorer_quote_routes
from scout.explorer import routes as explorer_routes
from scout.explorer import write_routes as explorer_write_routes
from scout.mcp import agent_server
from scout.mcp import server as mcp_server
from scout.web import tiles
from scout.web.security import SecurityHeadersMiddleware

log = logging.getLogger("scout.app")

INDEX_CACHE = "no-cache"
IMMUTABLE_CACHE = "public, max-age=31536000, immutable"


# Optional PWA display names from the environment (manifest and iPhone home screen title).
# Empty values keep the defaults of the build ("Scout Guide" and "Scout").
APP_NAME_ENV = "SCOUT_APP_NAME"
APP_SHORT_NAME_ENV = "SCOUT_APP_SHORT_NAME"
_BUILD_NAME = '"name": "Scout Guide"'
_BUILD_SHORT_NAME = '"short_name": "Scout"'
_BUILD_IOS_TITLE = '<meta name="apple-mobile-web-app-title" content="Scout" />'
_BUILD_IMG_PROXY_META = '<meta name="scout-img-proxy" content="" />'


def _html_attr(value: str) -> str:
    return value.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")


def app_label_response(
    file: Path, status_code: int, *, img_proxy_origin: str | None = None
) -> Response | None:
    """Return index.html or manifest.webmanifest patched with runtime app labels and photo-proxy origin."""
    name = (os.environ.get(APP_NAME_ENV) or "").strip()
    short = (os.environ.get(APP_SHORT_NAME_ENV) or "").strip() or name
    if file.name == "manifest.webmanifest":
        if not name:
            return None
        text = file.read_text(encoding="utf-8")
        body = text.replace(_BUILD_NAME, f'"name": {json.dumps(name)}').replace(
            _BUILD_SHORT_NAME, f'"short_name": {json.dumps(short)}'
        )
        return Response(
            body,
            status_code=status_code,
            media_type="application/manifest+json",
            headers={"Cache-Control": INDEX_CACHE},
        )
    if file.name == "index.html":
        proxy = img_proxy_origin or photos.resolve_proxy_origin()
        if not name and proxy == photos.DEFAULT_PROXY_ORIGIN:
            return None
        text = file.read_text(encoding="utf-8")
        body = text
        if name:
            body = body.replace(
                _BUILD_IOS_TITLE,
                f'<meta name="apple-mobile-web-app-title" content="{_html_attr(short)}" />',
            )
        if _BUILD_IMG_PROXY_META in body:
            body = body.replace(
                _BUILD_IMG_PROXY_META,
                f'<meta name="scout-img-proxy" content="{_html_attr(proxy)}" />',
            )
        return Response(
            body,
            status_code=status_code,
            media_type="text/html; charset=utf-8",
            headers={"Cache-Control": INDEX_CACHE},
        )
    return None


class SpaStaticFiles(StaticFiles):
    """Serve the static web app. A path with no file gets index.html (client-side routes).

    The web app files hold no data. The data routes under /api need a session.
    A missing asset under _app/ or map/ gets 404, not index.html. A module script that gets
    index.html fails under nosniff, and the page stays blank.
    index.html has "no-cache", so that a phone gets the new asset names after a deploy.
    """

    _NO_FALLBACK = ("api", "auth", "_app", "map", ".well-known")
    # DL-01: the deep link /map?c=... is a client route. Only the files under map/ get no fallback.
    _CLIENT_ROUTES = ("map",)

    def __init__(self, *args: object, img_proxy_origin: str | None = None, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]
        self._img_proxy_origin = img_proxy_origin

    def _no_fallback(self, path: str) -> bool:
        clean = path.replace("\\", "/").strip("/")
        if clean in self._CLIENT_ROUTES:
            return False
        first = clean.split("/", 1)[0]
        return first in self._NO_FALLBACK

    async def get_response(self, path: str, scope: Scope):  # type: ignore[override]
        try:
            return await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code != 404 or self._no_fallback(path):
                raise
            return await super().get_response("index.html", scope)

    def file_response(  # type: ignore[override]
        self,
        full_path: str | os.PathLike[str],
        stat_result: os.stat_result,
        scope: Scope,
        status_code: int = 200,
    ) -> Response:
        file = Path(full_path)
        named = app_label_response(file, status_code, img_proxy_origin=self._img_proxy_origin)
        if named is not None:
            return named
        # Set the header here, so that a 304 response gets it too.
        response = super().file_response(full_path, stat_result, scope, status_code)
        if file.suffix == ".html":
            response.headers["Cache-Control"] = INDEX_CACHE
        elif "_app/immutable" in "/".join(file.parts):
            response.headers["Cache-Control"] = IMMUTABLE_CACHE
        return response


def create_app(settings: Settings | None = None) -> FastAPI:
    """Make the app. When settings is None, the lifespan step reads them from the environment."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        active = settings or load_settings()
        pools = make_pools(active)
        await pools.open()
        app.state.settings = active
        app.state.pools = pools
        log.info("The app started. Authentication is always on.")
        try:
            async with (
                mcp_endpoint.running(active.public_origin),
                agent_endpoint.running(active.public_origin),
            ):
                yield
        finally:
            # AIR-PLAN 3.1: the shutdown of the optional extension routers.
            await extensions.shutdown_extensions(app)
            await pools.close()
            app.state.pools = None

    app = FastAPI(
        title="Scout Guide",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.settings = None
    app.state.pools = None
    img_proxy_origin = photos.resolve_proxy_origin()
    app.add_middleware(SecurityHeadersMiddleware, img_proxy_origin=img_proxy_origin)
    # E-8 last guard: no /api/ response can hold a portal image URL.
    app.add_middleware(OutputGuardMiddleware)
    # MCP-00: the OAuth routes and the exact route /mcp sit on the root app, before the web app mount.
    mcp_endpoint = mcp_server.McpEndpoint()
    # AG-4a: the exact route /mcp/agent for the cloud agents. Only the role agent can use it.
    agent_endpoint = agent_server.AgentMcpEndpoint()
    app.include_router(oauth_routes.router)
    app.router.routes.append(mcp_endpoint.route())
    app.router.routes.append(agent_endpoint.route())

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict[str, str]:
        """Return a static status. This route reads no data."""
        return {"status": "ok"}

    app.include_router(auth_routes.public_router)
    app.include_router(auth_routes.step_router)
    app.include_router(auth_routes.user_router)
    app.include_router(google_oidc.public_router)
    app.include_router(google_oidc.user_router)
    app.include_router(admin_users.router)
    app.include_router(sharing.router)
    app.include_router(read.router)
    app.include_router(listings.router)
    app.include_router(clusters.router)
    # AI-8a: the area report button, the stored report and its map features.
    app.include_router(area_report.router)
    # PC-9: the property context of the listing panel (insurance, tax, hazards). Stored rows only.
    app.include_router(property_context.router)
    app.include_router(listing_ui.router)
    app.include_router(listing_refresh.router)
    app.include_router(pwa.router)
    app.include_router(jobs.router)
    app.include_router(news.router)
    app.include_router(places.router)
    app.include_router(map_layers.router)
    app.include_router(photos.router)
    app.include_router(photos.alert_router)
    app.include_router(explorer_routes.router)
    app.include_router(explorer_write_routes.router)
    # PC-8: the quote entry form and the calibration of the insurance model.
    app.include_router(explorer_quote_routes.router)
    app.include_router(changes.router)
    app.include_router(criteria.router)
    # AG-9: candidate inbox, research tab and Settings > AI agents.
    app.include_router(candidates.router)
    app.include_router(oauth_settings.router)
    app.include_router(oauth_settings.admin_router)
    # CH-5: Settings > AI cost. The caps of the AI features and their settings.
    app.include_router(settings_ai.router)
    # DB-BACKUP: Admin > Settings > Backups. The settings and the runs of the database backup job.
    app.include_router(backup.router)
    app.include_router(tiles.router)
    # OPT-HEAT: optional price heat layer and Census demographics. Both are off after install.
    app.include_router(heat.router)
    app.include_router(area_demographics.router)
    # OPT-RESEARCH: optional free-text area research (third cloud task). It is off after install.
    app.include_router(area_research.router)
    # OPT-LAYERS: optional crime, air quality and weather layers. Each provider is off after install.
    app.include_router(optional_layers.router)
    # DL-01: deep link views.
    app.include_router(deeplinks.router)
    # AG-5: the run manifest of the cloud agents. The manifest token is its only credential.
    app.include_router(agent_manifest.router)
    # AiR cloud research: the photo lists of an air claim. The manifest token is its only credential.
    app.include_router(agent_air_photos.router)

    # AIR-PLAN 3.1: the optional routers (saved areas, files, notifications, AiR). Before the web app mount.
    extensions.include_extensions(app)

    web_dir = Path(settings.web_dir if settings else os.environ.get("SCOUT_WEB_DIR", "/opt/scout/web"))
    if web_dir.is_dir() and (web_dir / "index.html").is_file():
        app.mount(
            "/",
            SpaStaticFiles(directory=web_dir, html=True, img_proxy_origin=img_proxy_origin),
            name="web",
        )
    return app

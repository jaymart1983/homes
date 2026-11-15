"""App factory.

The app loads and checks its settings in the lifespan start step. A missing key or password stops the
start (uvicorn exits). Each API router has its own auth dependency. No setting turns auth off.
"""

from __future__ import annotations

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
    area_report,
    changes,
    clusters,
    deeplinks,
    jobs,
    listing_ui,
    listings,
    map_layers,
    news,
    photos,
    places,
    plan,
    property_context,
    pwa,
    read,
    wellknown,
)
from scout.api.config import Settings, load_settings
from scout.api.db import make_pools
from scout.api.output_filter import OutputGuardMiddleware
from scout.auth import oauth_routes, oauth_settings
from scout.auth import routes as auth_routes
from scout.explorer import quote_routes as explorer_quote_routes
from scout.explorer import routes as explorer_routes
from scout.explorer import write_routes as explorer_write_routes
from scout.mcp import server as mcp_server
from scout.web import tiles
from scout.web.security import SecurityHeadersMiddleware

log = logging.getLogger("scout.app")

INDEX_CACHE = "no-cache"
IMMUTABLE_CACHE = "public, max-age=31536000, immutable"


class SpaStaticFiles(StaticFiles):
    """Serve the static web app. A path with no file gets index.html (client-side routes).

    The web app files hold no data. The data routes under /api need a session.
    A missing asset under _app/ or map/ gets 404, not index.html. A module script that gets
    index.html fails under nosniff, and the page stays blank.
    index.html has "no-cache", so that a phone gets the new asset names after a deploy.
    """

    _NO_FALLBACK = ("api", "_app", "map", ".well-known")
    # DL-01: the deep link /map?c=... is a client route. Only the files under map/ get no fallback.
    _CLIENT_ROUTES = ("map",)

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
        # Set the header here, so that a 304 response gets it too.
        response = super().file_response(full_path, stat_result, scope, status_code)
        file = Path(full_path)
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
            async with mcp_endpoint.running(active.public_origin):
                yield
        finally:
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
    app.add_middleware(SecurityHeadersMiddleware)
    # E-8 last guard: no /api/ response can hold a portal image URL.
    app.add_middleware(OutputGuardMiddleware)
    # MCP-00: the OAuth routes and the exact route /mcp sit on the root app, before the web app mount.
    mcp_endpoint = mcp_server.McpEndpoint()
    app.include_router(oauth_routes.router)
    app.router.routes.append(mcp_endpoint.route())

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict[str, str]:
        """Return a static status. This route reads no data."""
        return {"status": "ok"}

    app.include_router(auth_routes.public_router)
    app.include_router(auth_routes.step_router)
    app.include_router(auth_routes.user_router)
    app.include_router(read.router)
    app.include_router(listings.router)
    app.include_router(news.router)
    app.include_router(places.router)
    app.include_router(clusters.router)
    # AI-8a: the area report button, the stored report and its map features.
    app.include_router(area_report.router)
    # PC-9: the property context of the listing panel (insurance, tax, hazards). Stored rows only.
    app.include_router(property_context.router)
    app.include_router(map_layers.router)
    app.include_router(listing_ui.router)
    app.include_router(pwa.router)
    app.include_router(jobs.router)
    app.include_router(photos.router)
    app.include_router(photos.alert_router)
    app.include_router(explorer_routes.router)
    app.include_router(explorer_write_routes.router)
    # PC-8: the quote entry form and the calibration of the insurance model.
    app.include_router(explorer_quote_routes.router)
    app.include_router(changes.router)
    app.include_router(oauth_settings.router)
    app.include_router(oauth_settings.admin_router)
    app.include_router(plan.router)
    app.include_router(tiles.router)
    # DL-01: the deep link views and the two app-link documents of the phone shells.
    app.include_router(deeplinks.router)
    app.include_router(wellknown.router)

    web_dir = Path(settings.web_dir if settings else os.environ.get("SCOUT_WEB_DIR", "/opt/scout/web"))
    if web_dir.is_dir() and (web_dir / "index.html").is_file():
        app.mount("/", SpaStaticFiles(directory=web_dir, html=True), name="web")
    return app

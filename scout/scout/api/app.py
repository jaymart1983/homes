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
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

from scout import __version__
from scout.api import read
from scout.api.config import Settings, load_settings
from scout.api.db import make_pools
from scout.auth import routes as auth_routes
from scout.explorer import routes as explorer_routes
from scout.web import tiles
from scout.web.security import SecurityHeadersMiddleware

log = logging.getLogger("scout.app")


class SpaStaticFiles(StaticFiles):
    """Serve the static web app. A path with no file gets index.html (client-side routes).

    The web app files hold no data. The data routes under /api need a session.
    """

    async def get_response(self, path: str, scope: Scope):  # type: ignore[override]
        try:
            return await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code != 404 or path.startswith("api/") or path == "api":
                raise
            return await super().get_response("index.html", scope)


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

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict[str, str]:
        """Return a static status. This route reads no data."""
        return {"status": "ok"}

    app.include_router(auth_routes.public_router)
    app.include_router(auth_routes.step_router)
    app.include_router(auth_routes.user_router)
    app.include_router(read.router)
    app.include_router(explorer_routes.router)
    app.include_router(tiles.router)

    web_dir = Path(settings.web_dir if settings else os.environ.get("SCOUT_WEB_DIR", "/opt/scout/web"))
    if web_dir.is_dir() and (web_dir / "index.html").is_file():
        app.mount("/", SpaStaticFiles(directory=web_dir, html=True), name="web")
    return app

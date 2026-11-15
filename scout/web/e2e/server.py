"""Test server for the browser tests (P0-07).

The server uses the production parts that matter for the map:
- SecurityHeadersMiddleware: the exact E-7 Content Security Policy of the app.
- The tiles route of the app (HTTP Range) with the mock PMTiles file from fixture.py.
- SpaStaticFiles of the app for the web build (scout/web/build).

The session check of the tiles route is replaced, because the tests have no database.
The tests answer each /api/ request in the browser (Playwright routes). This server sends no request.

Run: uv run --project .. --locked python e2e/server.py --port 55471 (from scout/web).
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import uvicorn
from fastapi import FastAPI

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import fixture  # noqa: E402

from scout.api.app import SpaStaticFiles  # noqa: E402
from scout.auth.deps import require_user  # noqa: E402
from scout.web import tiles  # noqa: E402
from scout.web.security import SecurityHeadersMiddleware  # noqa: E402


def make_app(build: Path, tiles_dir: Path) -> FastAPI:
    os.environ[tiles.TILES_DIR_ENV] = str(tiles_dir)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(SecurityHeadersMiddleware)
    app.include_router(tiles.router)
    app.dependency_overrides[require_user] = lambda: None
    app.mount("/", SpaStaticFiles(directory=build, html=True), name="web")
    return app


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=55471)
    args = parser.parse_args()
    out = HERE / ".out"
    fixture.write(out)
    build = HERE.parent / "build"
    if not (build / "index.html").is_file():
        sys.exit("The web build is missing. Run npm run build first.")
    uvicorn.run(make_app(build, out), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()

"""Minimal ASGI entry point for the phase 0 skeleton.

Work package P0-06 replaces this file with the real app factory.
Keep the health route: the image health check calls it.
"""

from fastapi import FastAPI

from scout import __version__

app = FastAPI(title="Scout Guide", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/healthz", include_in_schema=False)
def healthz() -> dict[str, str]:
    """Return a static status. This route reads no data."""
    return {"status": "ok"}

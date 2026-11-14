"""Smoke tests for the phase 0 package skeleton."""

from scout import __version__
from scout.main import app


def test_version_is_set() -> None:
    assert __version__


def test_health_route_exists() -> None:
    # FastAPI wraps each included router. Only plain routes have a path attribute.
    paths = {getattr(route, "path", None) for route in app.routes}
    assert "/healthz" in paths

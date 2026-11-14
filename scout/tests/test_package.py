"""Smoke tests for the phase 0 package skeleton."""

from scout import __version__
from scout.main import app


def test_version_is_set() -> None:
    assert __version__


def test_health_route_exists() -> None:
    paths = {route.path for route in app.routes}
    assert "/healthz" in paths

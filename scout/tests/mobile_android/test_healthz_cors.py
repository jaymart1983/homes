"""GET /healthz and the offline page of the phone shells (MOB-03 review fix).

The offline page (scout/mobile/src/offline.ts) reads /healthz with a CORS request from the local origin of
the shell. The route must permit only the two shell origins. A Cloudflare error page has no such header,
so the offline page does not count it as an answer of the server.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from scout.api.app import SHELL_ORIGINS, create_app
from scout.api.config import load_settings
from tests.app.conftest import ORIGIN, make_env


@pytest.fixture(scope="module")
def client() -> TestClient:
    return TestClient(create_app(load_settings(make_env())), base_url=ORIGIN)


def test_shell_origins_are_the_two_local_origins() -> None:
    assert frozenset({"https://localhost", "capacitor://localhost"}) == SHELL_ORIGINS


@pytest.mark.parametrize("origin", ["https://localhost", "capacitor://localhost"])
def test_healthz_permits_a_shell_origin(client: TestClient, origin: str) -> None:
    resp = client.get("/healthz", headers={"Origin": origin})
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}
    assert resp.headers["access-control-allow-origin"] == origin
    assert "access-control-allow-credentials" not in resp.headers
    assert "Origin" in resp.headers["vary"]


@pytest.mark.parametrize(
    "origin",
    [
        None,
        ORIGIN,
        "http://localhost",
        "https://localhost:8080",
        "https://evil.example",
        "null",
        "https://localhost.evil.example",
    ],
)
def test_healthz_gives_no_cors_header_to_other_origins(client: TestClient, origin: str | None) -> None:
    resp = client.get("/healthz", headers={"Origin": origin} if origin else {})
    assert resp.status_code == 200
    assert "access-control-allow-origin" not in resp.headers
    assert "Origin" in resp.headers["vary"]


def test_no_other_route_gets_the_shell_cors_header(client: TestClient) -> None:
    resp = client.get("/api/auth/me", headers={"Origin": "https://localhost"})
    assert "access-control-allow-origin" not in resp.headers

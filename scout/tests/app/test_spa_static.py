"""Static web app files (P0-07): the index.html fallback and the cache headers. No database."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from scout.api.app import IMMUTABLE_CACHE, INDEX_CACHE, SpaStaticFiles
from scout.web.security import SecurityHeadersMiddleware

INDEX = "<!doctype html><title>Scout</title>"


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    (tmp_path / "index.html").write_text(INDEX)
    (tmp_path / "_app" / "immutable").mkdir(parents=True)
    (tmp_path / "_app" / "immutable" / "start.abc.js").write_text("export {};")
    (tmp_path / "_app" / "boot.abc.js").write_text("export {};")
    (tmp_path / "map" / "fonts").mkdir(parents=True)
    app = FastAPI()
    app.add_middleware(SecurityHeadersMiddleware)
    app.mount("/", SpaStaticFiles(directory=tmp_path, html=True), name="web")
    return TestClient(app)


def test_root_index_has_no_cache(client: TestClient) -> None:
    res = client.get("/")
    assert res.status_code == 200
    assert res.text == INDEX
    assert res.headers["cache-control"] == INDEX_CACHE


@pytest.mark.parametrize("path", ["/plan", "/settings", "/feed/x"])
def test_client_route_gets_index_with_no_cache(client: TestClient, path: str) -> None:
    res = client.get(path)
    assert res.status_code == 200
    assert res.text == INDEX
    assert res.headers["cache-control"] == INDEX_CACHE


@pytest.mark.parametrize(
    "path",
    [
        "/_app/immutable/x.js",
        "/_app/immutable/chunks/old.js",
        "/_app/boot.old.js",
        "/_app/version.json",
        "/map/fonts/Noto Sans Regular/0-255.pbf",
        "/map/sprites/light.json",
        "/api/nothing",
    ],
)
def test_missing_asset_gets_404_not_index(client: TestClient, path: str) -> None:
    res = client.get(path)
    assert res.status_code == 404
    assert INDEX not in res.text


def test_immutable_asset_has_long_cache(client: TestClient) -> None:
    res = client.get("/_app/immutable/start.abc.js")
    assert res.status_code == 200
    assert res.headers["cache-control"] == IMMUTABLE_CACHE
    assert res.headers["x-content-type-options"] == "nosniff"


def test_boot_script_has_no_immutable_cache(client: TestClient) -> None:
    res = client.get("/_app/boot.abc.js")
    assert res.status_code == 200
    assert res.headers.get("cache-control") != IMMUTABLE_CACHE


def test_conditional_index_request_keeps_no_cache(client: TestClient) -> None:
    first = client.get("/")
    res = client.get("/", headers={"if-none-match": first.headers["etag"]})
    assert res.status_code == 304
    assert res.headers["cache-control"] == INDEX_CACHE

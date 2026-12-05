"""P0-07 tests for the basemap file route. No database: the tests replace the session check."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from scout.api.app import create_app
from scout.auth.deps import require_user
from scout.web import tiles

DATA = bytes(range(256)) * 4


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    (tmp_path / "ut_id.pmtiles").write_bytes(DATA)
    (tmp_path / "notes.txt").write_text("not a tile file")
    monkeypatch.setenv(tiles.TILES_DIR_ENV, str(tmp_path))
    app = create_app()
    app.dependency_overrides[require_user] = lambda: object()
    # No lifespan: the route reads no settings and no database.
    return TestClient(app)


def test_full_file(client: TestClient) -> None:
    r = client.get("/tiles/ut_id.pmtiles")
    assert r.status_code == 200
    assert r.content == DATA
    assert r.headers["content-type"] == tiles.MEDIA_TYPE
    assert r.headers["accept-ranges"] == "bytes"


def test_range_request(client: TestClient) -> None:
    r = client.get("/tiles/ut_id.pmtiles", headers={"Range": "bytes=0-126"})
    assert r.status_code == 206
    assert r.content == DATA[:127]
    assert r.headers["content-range"] == f"bytes 0-126/{len(DATA)}"


def test_head_request(client: TestClient) -> None:
    r = client.head("/tiles/ut_id.pmtiles")
    assert r.status_code == 200
    assert int(r.headers["content-length"]) == len(DATA)


@pytest.mark.parametrize("name", ["missing.pmtiles", "notes.txt", "..%2Fnotes.pmtiles", "UT.pmtiles"])
def test_other_names(client: TestClient, name: str) -> None:
    assert client.get(f"/tiles/{name}").status_code in (404, 422)


def test_route_needs_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "ut_id.pmtiles").write_bytes(DATA)
    monkeypatch.setenv(tiles.TILES_DIR_ENV, str(tmp_path))
    assert TestClient(create_app()).get("/tiles/ut_id.pmtiles").status_code in (401, 503)

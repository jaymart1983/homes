"""DL-01 tests with no database: the well-known files, the client routes of the deep links, the agent role.

Covered checks (PLAN.md section 13.4 row DL-01, section 7.5):
- /.well-known/apple-app-site-association and /.well-known/assetlinks.json answer with application/json,
  with no session and no redirect. They are placeholders until the owner sets the app values (phase 6).
- With the app values set, the documents list the app and the URL forms of section 7.5.
- Each URL form of scout.core.links gets the web app (index.html), so the web app can route it.
- The files under map/ and an unknown /.well-known/ path still get 404, not index.html.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from scout.api import wellknown
from scout.api.app import INDEX_CACHE, create_app
from scout.api.config import load_settings
from scout.api.deeplinks import require_person
from scout.auth.sessions import SessionInfo
from scout.core import links
from tests.app.conftest import ORIGIN, make_env

INDEX = "<!doctype html><title>Scout</title>"
TEAM_APP_ID = "ABCDE12345.net.scoutguide.app"
FINGERPRINT = (
    "14:6D:E9:83:C5:73:06:50:D8:EE:B9:95:2F:34:FC:64:16:A0:83:42:E6:1D:BE:A8:8A:04:96:B2:3F:CF:44:E5"
)


@pytest.fixture
def web_dir(tmp_path: Path) -> Path:
    (tmp_path / "index.html").write_text(INDEX)
    (tmp_path / "map" / "fonts").mkdir(parents=True)
    (tmp_path / "map" / "sprites").mkdir(parents=True)
    (tmp_path / "map" / "sprites" / "light.json").write_text("{}")
    return tmp_path


@pytest.fixture
def client(web_dir: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.delenv(wellknown.IOS_ENV, raising=False)
    monkeypatch.delenv(wellknown.ANDROID_ENV, raising=False)
    app = create_app(load_settings(make_env(SCOUT_WEB_DIR=str(web_dir))))
    return TestClient(app, base_url=ORIGIN, follow_redirects=False)


# Well-known files ---------------------------------------------------------------------------------


@pytest.mark.parametrize("path", [wellknown.AASA_PATH, wellknown.ASSETLINKS_PATH])
def test_well_known_file_is_json_with_no_session(client: TestClient, path: str) -> None:
    r = client.get(path)
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/json"
    assert r.headers["cache-control"] == wellknown.CACHE_CONTROL
    assert "set-cookie" not in r.headers
    # The security headers of the app stay on.
    assert "content-security-policy" in r.headers
    assert client.head(path).status_code == 200


def test_placeholders_list_no_app(client: TestClient) -> None:
    assert client.get(wellknown.AASA_PATH).json() == {"applinks": {"details": []}}
    assert client.get(wellknown.ASSETLINKS_PATH).json() == []


def test_documents_with_app_values(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(wellknown.IOS_ENV, f" {TEAM_APP_ID} ")
    # A fingerprint with no colons and lower case is normalized.
    monkeypatch.setenv(wellknown.ANDROID_ENV, FINGERPRINT.replace(":", "").lower())
    aasa = client.get(wellknown.AASA_PATH).json()
    detail = aasa["applinks"]["details"][0]
    assert detail["appIDs"] == [TEAM_APP_ID]
    assert [c["/"] for c in detail["components"]] == ["/l/*", "/p/*", "/e/*", "/a/*", "/n/*", "/s/*", "/map"]
    statements = client.get(wellknown.ASSETLINKS_PATH).json()
    assert statements == [
        {
            "relation": ["delegate_permission/common.handle_all_urls"],
            "target": {
                "namespace": "android_app",
                "package_name": "net.scoutguide.app",
                "sha256_cert_fingerprints": [FINGERPRINT],
            },
        }
    ]


def test_bad_app_values_are_not_used(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(wellknown.IOS_ENV, "net.scoutguide.app,<script>")
    monkeypatch.setenv(wellknown.ANDROID_ENV, "AA:BB")
    with caplog.at_level(logging.ERROR, logger="scout.wellknown"):
        assert client.get(wellknown.AASA_PATH).json() == {"applinks": {"details": []}}
        assert client.get(wellknown.ASSETLINKS_PATH).json() == []
    assert any(wellknown.IOS_ENV in m for m in caplog.messages)
    assert any(wellknown.ANDROID_ENV in m for m in caplog.messages)
    # The log gives the variable name, never the value.
    assert not any("<script>" in m or "AA:BB" in m for m in caplog.messages)


def test_the_documents_cover_each_link_form() -> None:
    """Each path form of scout.core.links has a pattern in the universal-link document."""
    patterns = set(wellknown.LINK_PATTERNS)
    for prefix in links.RECORD_PATHS.values():
        assert f"{prefix}*" in patterns
    assert "/map" in patterns


# Client routes of the deep links --------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        links.listing_url(12, ORIGIN),
        links.listing_gallery_url(12, ORIGIN),
        links.place_url(3, ORIGIN),
        links.event_url(4, ORIGIN),
        links.area_url("millcreek", ORIGIN),
        links.note_url(5, ORIGIN),
        links.submission_url(6, ORIGIN),
        links.map_url(
            center=(40.7, -111.9), zoom=14, layers=["listings"], sel=("listing", 12), origin=ORIGIN
        ),
        links.map_url(origin=ORIGIN),
        links.map_url(origin=ORIGIN) + "/",
        links.feed_url(ORIGIN),
        links.home_url(ORIGIN),
    ],
)
def test_each_link_form_gets_the_web_app(client: TestClient, url: str) -> None:
    r = client.get(url)
    assert r.status_code == 200, url
    assert r.text == INDEX
    assert r.headers["cache-control"] == INDEX_CACHE


@pytest.mark.parametrize(
    "path",
    ["/map/sprites/missing.json", "/map/fonts/Noto Sans Regular/0-255.pbf", "/.well-known/security.txt"],
)
def test_files_under_map_and_well_known_get_404(client: TestClient, path: str) -> None:
    r = client.get(path)
    assert r.status_code == 404
    assert INDEX not in r.text


def test_a_map_file_still_loads(client: TestClient) -> None:
    r = client.get("/map/sprites/light.json")
    assert r.status_code == 200 and r.text == "{}"


# Roles ----------------------------------------------------------------------------------------------


def _session(role: str) -> SessionInfo:
    return SessionInfo(
        id=1,
        user_id=3,
        username=role,
        display_name=role,
        role=role,
        mfa_passed=True,
        totp_enrolled=True,
        csrf_token_hash=None,
    )


def test_agent_role_cannot_open_link_views() -> None:
    with pytest.raises(HTTPException) as err:
        asyncio.run(require_person(_session("agent")))
    assert err.value.status_code == 403
    for role in ("admin", "member"):
        assert asyncio.run(require_person(_session(role))).role == role

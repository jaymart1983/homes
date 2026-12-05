"""NEWS-01: the news feed API (tiles, filters, hide) and the admin feed list.

Set SCOUT_TEST_PG_URL to run the tests (see conftest.py). The app connects as scout_app, so the tests
also prove the grants of the app role.

Checks:
- Each route needs a session. A change needs the CSRF token.
- Feed tiles with filters: region, category, text, keyset paging.
- URL scheme check: a link that fails the check goes out as null.
- The publisher feed list is a table that the admin edits. A member cannot change it.
- An enabled feed sets the host of the provider row. A 17th enabled feed is refused.
"""

from __future__ import annotations

import base64
import time
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from scout.api.app import create_app
from scout.api.config import Settings
from scout.auth import totp
from scout.auth.sessions import CSRF_COOKIE, CSRF_HEADER
from tests.app.conftest import ORIGIN, PASSWORD, make_user

TAG = "news01-api"


def _csrf(c: TestClient) -> dict[str, str]:
    return {CSRF_HEADER: c.cookies.get(CSRF_COOKIE) or ""}


def _code(secret_b32: str) -> str:
    secret = base64.b32decode(secret_b32 + "=" * (-len(secret_b32) % 8))
    return totp.code_at(secret, int(time.time() // totp.STEP_SECONDS))


def _login(c: TestClient, username: str) -> None:
    r = c.post("/api/auth/login", json={"username": username, "password": PASSWORD, "device_label": "t"})
    assert r.status_code == 200, r.text
    r = c.post("/api/auth/totp/enroll/start", json={"password": PASSWORD}, headers=_csrf(c))
    assert r.status_code == 200, r.text
    start = r.json()
    r = c.post(
        "/api/auth/totp/enroll/confirm",
        json={"enroll_token": start["enroll_token"], "code": _code(start["secret"])},
        headers=_csrf(c),
    )
    assert r.status_code == 200, r.text


@pytest.fixture(scope="module")
def news_rows(database: dict) -> Iterator[None]:
    """45 Boise items, 5 Utah items, one item with a portal link. Remove the test feeds at the end."""
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        conn.execute(
            """
            INSERT INTO core.news_item (url, url_hash, title, publisher, summary, category, published_at,
                                        region, source_id, created_by, updated_by)
            SELECT 'https://news.example/' || g, sha256(convert_to('news01-' || g, 'UTF8')),
                   CASE WHEN g <= 45 THEN 'Boise story ' || g ELSE 'Salt Lake story ' || g END,
                   'Test Publisher', CASE WHEN g = 3 THEN 'A zoning vote in Meridian' END,
                   CASE WHEN mod(g, 3) = 0 THEN 'development' ELSE 'local' END,
                   timestamptz '2026-11-01 12:00Z' + g * interval '1 hour',
                   CASE WHEN g <= 45 THEN 'boise' ELSE 'utah' END,
                   s.id, 'test:news01', 'test:news01'
              FROM generate_series(1, 50) g, core.source s WHERE s.slug = 'news-rss'
            """
        )
        conn.execute(
            """
            INSERT INTO core.news_item (url, url_hash, title, region, source_id, created_by, updated_by,
                                        published_at)
            SELECT 'https://www.zillow.com/research/x', sha256('news01-portal'), 'Portal link story', 'utah',
                   id, 'test:news01', 'test:news01', timestamptz '2026-11-01 00:00Z'
              FROM core.source WHERE slug = 'news-rss'
            """
        )
    try:
        yield
    finally:
        with psycopg.connect(database["dsn"], autocommit=True) as conn:
            conn.execute("DELETE FROM core.news_item WHERE created_by = 'test:news01'")
            conn.execute("DELETE FROM core.news_feed WHERE created_by LIKE 'user:%%'")


@pytest.fixture(scope="module")
def member(db_settings: Settings, database: dict, news_rows: None) -> Iterator[TestClient]:
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        username = make_user(conn, "member")
    with TestClient(create_app(db_settings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        _login(c, username)
        yield c


@pytest.fixture(scope="module")
def admin(db_settings: Settings, database: dict, news_rows: None) -> Iterator[TestClient]:
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        username = make_user(conn, "admin")
    with TestClient(create_app(db_settings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        _login(c, username)
        yield c


def test_each_route_needs_a_session(db_settings: Settings, news_rows: None) -> None:
    with TestClient(create_app(db_settings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        for path in ("/api/news", "/api/news/meta", "/api/news/feeds"):
            assert c.get(path).status_code == 401
        assert c.post("/api/news/1/hide").status_code == 401
        assert c.post("/api/news/feeds", json={}).status_code == 401


def _titles(body: dict[str, Any]) -> list[str]:
    return [i["title"] for i in body["items"]]


def test_tiles_with_filters_and_paging(member: TestClient) -> None:
    r = member.get("/api/news", params={"region": "boise", "limit": 20})
    assert r.status_code == 200, r.text
    first = r.json()
    assert _titles(first)[:2] == ["Boise story 45", "Boise story 44"]
    assert set(first["items"][0]) == {
        "id",
        "title",
        "publisher",
        "summary",
        "url",
        "category",
        "published_at",
        "region",
        "source",
        "hidden",
    }
    seen = _titles(first)
    cursor = first["next_cursor"]
    while cursor:
        page = member.get("/api/news", params={"region": "boise", "limit": 20, "cursor": cursor}).json()
        seen += _titles(page)
        cursor = page["next_cursor"]
    assert len(seen) == 45 and len(set(seen)) == 45

    dev = member.get("/api/news", params={"region": "utah", "category": "development"}).json()
    assert _titles(dev) == ["Salt Lake story 48"]
    text = member.get("/api/news", params={"q": "zoning vote"}).json()
    assert _titles(text) == ["Boise story 3"]
    # LIKE wildcards in the text are plain characters.
    assert member.get("/api/news", params={"q": "%"}).json()["items"] == []
    assert member.get("/api/news", params={"region": "idaho"}).status_code == 422
    assert member.get("/api/news", params={"cursor": "not-a-cursor"}).status_code == 400


def test_a_link_that_fails_the_scheme_check_goes_out_as_null(member: TestClient) -> None:
    body = member.get("/api/news", params={"q": "Portal link"}).json()
    assert body["items"][0]["url"] is None
    good = member.get("/api/news", params={"q": "Boise story 7"}).json()
    assert good["items"][0]["url"] == "https://news.example/7"


def test_meta_lists_the_categories(member: TestClient) -> None:
    body = member.get("/api/news/meta").json()
    assert body["regions"] == ["utah", "boise"]
    keys = {c["key"] for c in body["categories"]}
    assert {"development", "local"} <= keys
    assert "real_estate" in body["feed_categories"]


def test_hide_and_unhide(member: TestClient, database: dict) -> None:
    item = member.get("/api/news", params={"q": "Boise story 9"}).json()["items"][0]
    assert member.post(f"/api/news/{item['id']}/hide").status_code == 403  # No CSRF token.
    r = member.post(f"/api/news/{item['id']}/hide", headers=_csrf(member))
    assert r.status_code == 200, r.text
    assert member.get("/api/news", params={"q": "Boise story 9"}).json()["items"] == []
    hidden = member.get("/api/news", params={"q": "Boise story 9", "hidden": "true"}).json()["items"]
    assert [h["hidden"] for h in hidden] == [True]
    r = member.post(f"/api/news/{item['id']}/unhide", headers=_csrf(member))
    assert r.status_code == 200
    assert _titles(member.get("/api/news", params={"q": "Boise story 9"}).json()) == ["Boise story 9"]
    with psycopg.connect(database["dsn"]) as conn:
        actions = [
            r[0]
            for r in conn.execute(
                "SELECT action FROM ops.audit_log WHERE table_name = 'core.news_item' AND row_id = %s "
                "ORDER BY id",
                (str(item["id"]),),
            )
        ]
    assert actions == ["hide", "unhide"]
    assert member.post("/api/news/999999999/hide", headers=_csrf(member)).status_code == 404


def test_a_member_cannot_change_the_feed_list(member: TestClient) -> None:
    assert member.get("/api/news/feeds").status_code == 200
    body = {"name": "X", "feed_url": "https://x.example/feed/", "region": "utah"}
    assert member.post("/api/news/feeds", json=body, headers=_csrf(member)).status_code == 403
    assert member.patch("/api/news/feeds/1", json={"enabled": True}, headers=_csrf(member)).status_code == 403
    assert member.delete("/api/news/feeds/1", headers=_csrf(member)).status_code == 403


@pytest.mark.parametrize(
    "url",
    [
        "http://plain.example/feed/",
        "https://www.zillow.com/feed/",
        "https://news.google.com/rss/search?q=Boise",
        "https://192.0.2.1/feed/",
        "https://x.example:8443/feed/",
        "javascript:alert(1)",
        "https://x.example/feed/#frag",
    ],
)
def test_the_admin_cannot_add_an_unsafe_feed(admin: TestClient, url: str) -> None:
    body = {"name": "Bad", "feed_url": url, "region": "utah"}
    assert admin.post("/api/news/feeds", json=body, headers=_csrf(admin)).status_code == 422


def test_the_admin_edits_the_feed_list(admin: TestClient, database: dict) -> None:
    body = {
        "name": "Boise Test Weekly",
        "feed_url": "https://boiseweekly.example/feed/",
        "region": "boise",
        "category": "community",
        "match_terms": ["Boise", " Boise ", "Garden City"],
    }
    r = admin.post("/api/news/feeds", json=body, headers=_csrf(admin))
    assert r.status_code == 201, r.text
    feed = r.json()
    assert feed["enabled"] is False and feed["area_filter"] is True
    assert feed["match_terms"] == ["Boise", "Garden City"]
    assert feed["host"] == "boiseweekly.example"
    assert admin.post("/api/news/feeds", json=body, headers=_csrf(admin)).status_code == 409

    r = admin.patch(f"/api/news/feeds/{feed['id']}", json={"enabled": True}, headers=_csrf(admin))
    assert r.status_code == 200, r.text
    with psycopg.connect(database["dsn"]) as conn:
        hosts = conn.execute(
            "SELECT hosts, path_prefixes FROM jobs.provider WHERE key = 'news-publishers'"
        ).fetchone()
        audit = conn.execute(
            "SELECT action, field, old_value, new_value FROM ops.audit_log "
            "WHERE table_name = 'core.news_feed' AND row_id = %s ORDER BY id",
            (str(feed["id"]),),
        ).fetchall()
    assert hosts is not None and "boiseweekly.example" in hosts[0]
    assert "boiseweekly.example/feed/" in hosts[1]
    assert audit[0][0] == "insert"
    assert audit[1] == ("update", "enabled", False, True)

    assert admin.patch(f"/api/news/feeds/{feed['id']}", json={}, headers=_csrf(admin)).status_code == 422
    assert (
        admin.patch(f"/api/news/feeds/{feed['id']}", json={"name": None}, headers=_csrf(admin)).status_code
        == 422
    )
    assert (
        admin.patch(f"/api/news/feeds/{feed['id']}", json={"bogus": 1}, headers=_csrf(admin)).status_code
        == 422
    )
    assert (
        admin.patch("/api/news/feeds/32000", json={"enabled": True}, headers=_csrf(admin)).status_code == 404
    )

    listed = admin.get("/api/news/feeds").json()
    assert listed["max_enabled"] == 16
    assert {p["key"]: p["enabled"] for p in listed["providers"]} == {
        "news-google": False,
        "news-publishers": False,
    }

    r = admin.delete(f"/api/news/feeds/{feed['id']}", headers=_csrf(admin))
    assert r.status_code == 204
    with psycopg.connect(database["dsn"]) as conn:
        hosts = conn.execute("SELECT hosts FROM jobs.provider WHERE key = 'news-publishers'").fetchone()
    assert hosts is not None and "boiseweekly.example" not in hosts[0]


def test_the_17th_enabled_feed_is_refused(admin: TestClient) -> None:
    ids = []
    for i in range(16):
        body = {
            "name": f"Feed {i}",
            "feed_url": f"https://limit{i}.example/feed/",
            "region": "utah",
            "enabled": True,
        }
        r = admin.post("/api/news/feeds", json=body, headers=_csrf(admin))
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])
    body = {"name": "Feed 16", "feed_url": "https://limit16.example/feed/", "region": "utah", "enabled": True}
    r = admin.post("/api/news/feeds", json=body, headers=_csrf(admin))
    assert r.status_code == 409
    assert "16 enabled feeds" in r.json()["detail"]
    for feed_id in ids:
        assert admin.delete(f"/api/news/feeds/{feed_id}", headers=_csrf(admin)).status_code == 204

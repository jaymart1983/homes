"""UI-02: the read API for the place and event map layers (scout.api.map_layers).

Set SCOUT_TEST_PG_URL to run the tests (see conftest.py).

Checks:
- /api/place-categories gives each category with its layer group and the count of visible places.
- /api/events.geojson gives one pin for each series in the date window. A series is the series_key, or
  the same title at the same venue when the source gives no series_key.
- The date window uses the America/Denver day. An event that runs into the window shows.
- Hidden events and events with no point do not show. A cancelled occurrence is not the pin of its series.
- /api/events/{id} gives the event, its safe links and the dates of its series.
- Each route needs a session. The date window is checked.
"""

from __future__ import annotations

import base64
import time
from collections.abc import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient

from scout.api.app import create_app
from scout.api.config import Settings
from scout.auth import totp
from scout.auth.sessions import CSRF_COOKIE, CSRF_HEADER
from tests.app.conftest import ORIGIN, PASSWORD, make_user

PREFIX = "ui02-db "
# Fixed dates far from the other test rows. Each time is UTC. Denver is UTC-6 in June (MDT).
DAY = "2031-06-10"


def _csrf(c: TestClient) -> dict[str, str]:
    return {CSRF_HEADER: c.cookies.get(CSRF_COOKIE) or ""}


def _code(secret_b32: str) -> str:
    secret = base64.b32decode(secret_b32 + "=" * (-len(secret_b32) % 8))
    return totp.code_at(secret, int(time.time() // totp.STEP_SECONDS))


EVENTS = [
    # title, starts_at (UTC), ends_at, series_key, venue (index into VENUES or None), lon, lat, extra
    ("series night", "2031-06-10 02:00+00", None, "npu:900", 0, None, None, {}),  # 2031-06-09 20:00 MDT
    ("series night", "2031-06-11 02:00+00", None, "npu:900", 0, None, None, {}),
    ("series night", "2031-06-12 02:00+00", None, "npu:900", 0, None, None, {}),
    ("series night", "2031-06-13 02:00+00", None, "npu:900", 0, None, None, {}),
    # Same title and venue, no series key: one pin.
    ("Hamilton", "2031-06-11 01:30+00", None, None, 1, None, None, {}),
    ("Hamilton", "2031-06-12 01:30+00", None, None, 1, None, None, {}),
    # Same title at a different venue: a second pin.
    ("Hamilton", "2031-06-12 01:30+00", None, None, 0, None, None, {}),
    # A festival that starts before the window and ends inside it.
    ("long festival", "2031-06-01 16:00+00", "2031-06-10 04:00+00", None, None, -111.80, 40.70, {}),
    # Outside the window.
    ("late show", "2031-07-20 02:00+00", None, None, None, -111.81, 40.71, {}),
    # Hidden.
    ("hidden show", "2031-06-11 02:00+00", None, None, None, -111.82, 40.72, {"hidden": True}),
    # No point.
    ("no point", "2031-06-11 02:00+00", None, None, None, None, None, {}),
    # A cancelled first occurrence: the pin is the next scheduled one.
    ("cancel first", "2031-06-10 18:00+00", None, "npu:901", None, -111.83, 40.73, {"status": "cancelled"}),
    ("cancel first", "2031-06-11 18:00+00", None, "npu:901", None, -111.83, 40.73, {}),
    # Links: one safe, one with a bad scheme. A description.
    (
        "links",
        "2031-06-11 03:00+00",
        None,
        None,
        None,
        -111.84,
        40.74,
        {
            "url": "https://example.org/show?utm_source=x",
            "tickets": ["https://tickets.example.org/a", "http://127.0.0.1/x"],
            "description": "A show.",
        },
    ),
]
VENUES = [("venue A", -111.88, 40.76), ("venue B", -111.89, 40.77)]


@pytest.fixture(scope="module")
def rows(database: dict) -> Iterator[dict[str, int]]:
    """Insert the test venues, places and events. Return the event ids by title and start."""
    ids: dict[str, int] = {}
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        user = conn.execute("SELECT id FROM core.source WHERE slug = 'user'").fetchone()
        assert user
        src = user[0]
        venue_ids = []
        for name, lon, lat in VENUES:
            r = conn.execute(
                """
                INSERT INTO core.place (category, name, geom, source_id, created_by, updated_by)
                VALUES ('venue', %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, %s,
                        'test:ui02', 'test:ui02')
                RETURNING id
                """,
                (PREFIX + name, lon, lat, src),
            ).fetchone()
            assert r
            venue_ids.append(r[0])
        # Places for the category counts: 2 visible wine bars (1 closed), 1 hidden, 1 duplicate, 1 unreviewed.
        wine = []
        for name, extra in [
            ("wine open", {}),
            ("wine closed", {"status_osm": "closed"}),
            ("wine hidden", {"hidden": True}),
            ("wine unreviewed", {"review_state": "unreviewed"}),
        ]:
            r = conn.execute(
                """
                INSERT INTO core.place (category, name, geom, source_id, created_by, updated_by,
                                        status_osm, hidden_at, hidden_by, review_state)
                VALUES ('wine_bar', %s, ST_SetSRID(ST_MakePoint(-111.6, 40.5), 4326)::geography, %s,
                        'test:ui02', 'test:ui02', %s,
                        CASE WHEN %s THEN now() END, CASE WHEN %s THEN 'user:1' END, %s)
                RETURNING id
                """,
                (
                    PREFIX + name,
                    src,
                    extra.get("status_osm"),
                    bool(extra.get("hidden")),
                    bool(extra.get("hidden")),
                    extra.get("review_state", "accepted"),
                ),
            ).fetchone()
            assert r
            wine.append(r[0])
        conn.execute(
            """
            INSERT INTO core.place (category, name, geom, source_id, created_by, updated_by, duplicate_of)
            VALUES ('wine_bar', %s, ST_SetSRID(ST_MakePoint(-111.6, 40.5), 4326)::geography, %s,
                    'test:ui02', 'test:ui02', %s)
            """,
            (PREFIX + "wine duplicate", src, wine[0]),
        )
        for title, starts, ends, series, venue, lon, lat, extra in EVENTS:
            if venue is not None:
                lon, lat = VENUES[venue][1], VENUES[venue][2]
            r = conn.execute(
                """
                INSERT INTO core.event (title, starts_at, ends_at, series_key, venue_place_id, geom, url,
                                        ticket_urls, description, status, source_id, created_by, updated_by,
                                        hidden_at, hidden_by)
                VALUES (%s, %s, %s, %s, %s,
                        CASE WHEN %s::float8 IS NULL THEN NULL
                             ELSE ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography END,
                        %s, %s, %s, %s, %s, 'test:ui02', 'test:ui02',
                        CASE WHEN %s THEN now() END, CASE WHEN %s THEN 'user:1' END)
                RETURNING id
                """,
                (
                    PREFIX + title,
                    starts,
                    ends,
                    series,
                    venue_ids[venue] if venue is not None else None,
                    lon,
                    lon,
                    lat,
                    extra.get("url"),
                    extra.get("tickets", []),
                    extra.get("description"),
                    extra.get("status", "scheduled"),
                    src,
                    bool(extra.get("hidden")),
                    bool(extra.get("hidden")),
                ),
            ).fetchone()
            assert r
            ids[f"{title}|{starts}|{venue}"] = r[0]
    try:
        yield ids
    finally:
        with psycopg.connect(database["dsn"], autocommit=True) as conn:
            conn.execute("DELETE FROM core.event WHERE title LIKE %s", (PREFIX + "%",))
            conn.execute("UPDATE core.place SET duplicate_of = NULL WHERE name LIKE %s", (PREFIX + "%",))
            conn.execute("DELETE FROM core.place WHERE name LIKE %s", (PREFIX + "%",))


@pytest.fixture(scope="module")
def member(db_settings: Settings, database: dict, rows: dict[str, int]) -> Iterator[TestClient]:
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        username = make_user(conn, "member")
    with TestClient(create_app(db_settings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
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
        yield c


def _ours(features: list[dict]) -> list[dict]:
    return [f for f in features if f["properties"]["title"].startswith(PREFIX)]


def _by_title(features: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for f in _ours(features):
        out.setdefault(f["properties"]["title"][len(PREFIX) :], []).append(f)
    return out


def test_routes_need_a_session(db_settings: Settings, rows: dict[str, int]) -> None:
    with TestClient(create_app(db_settings), base_url=ORIGIN) as c:
        assert c.get("/api/place-categories").status_code == 401
        assert c.get("/api/events.geojson").status_code == 401
        assert c.get("/api/events/1").status_code == 401


def test_place_categories_have_groups_and_counts(member: TestClient) -> None:
    r = member.get("/api/place-categories")
    assert r.status_code == 200, r.text
    cats = {c["key"]: c for c in r.json()["categories"]}
    assert cats["wine_bar"]["layer_group"] == "daily_life"
    assert cats["campground"]["layer_group"] == "outdoors"
    assert cats["venue"]["layer_group"] == "events"
    # Visible and accepted only: "wine open" and "wine closed". "wine closed" is not open.
    assert cats["wine_bar"]["count"] == 2
    assert cats["wine_bar"]["open_count"] == 0  # "wine open" has no vote, so its status is unknown.
    assert cats["wine_bar"]["closed_count"] == 1
    keys = [c["key"] for c in r.json()["categories"]]
    assert keys.index("restaurant") < keys.index("campground")


def test_one_pin_for_each_series(member: TestClient) -> None:
    # The first night is 2031-06-09 20:00 in Denver. The window starts on that Denver day.
    r = member.get("/api/events.geojson", params={"from": "2031-06-09", "to": "2031-06-14"})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/geo+json")
    got = _by_title(r.json()["features"])
    assert len(got["series night"]) == 1
    pin = got["series night"][0]["properties"]
    assert pin["count"] == 4
    assert pin["starts_at"].startswith("2031-06-10T02:00:00")
    assert pin["last_at"].startswith("2031-06-13T02:00:00")
    assert pin["venue"] == PREFIX + "venue A"
    # Same title and venue with no series key: one pin. A different venue: a second pin.
    ham = sorted(got["Hamilton"], key=lambda f: f["properties"]["venue"])
    assert [f["properties"]["count"] for f in ham] == [1, 2]
    assert [f["properties"]["venue"] for f in ham] == [PREFIX + "venue A", PREFIX + "venue B"]
    assert ham[1]["geometry"]["coordinates"] == [-111.89, 40.77]


def test_the_window_uses_the_denver_day(member: TestClient) -> None:
    # 2031-06-10 02:00 UTC is 2031-06-09 20:00 in Denver. The window 06-10 to 06-10 does not hold it.
    r = member.get("/api/events.geojson", params={"from": DAY, "to": DAY})
    assert r.status_code == 200, r.text
    got = _by_title(r.json()["features"])
    assert got["series night"][0]["properties"]["count"] == 1
    assert got["series night"][0]["properties"]["starts_at"] == "2031-06-11T02:00:00Z"
    # The festival ends 2031-06-09 22:00 Denver time. It does not run into 06-10.
    assert "long festival" not in got
    r = member.get("/api/events.geojson", params={"from": "2031-06-09", "to": "2031-06-09"})
    got = _by_title(r.json()["features"])
    assert "long festival" in got
    assert got["series night"][0]["properties"]["count"] == 1


def test_hidden_no_point_and_outside_events_do_not_show(member: TestClient) -> None:
    r = member.get("/api/events.geojson", params={"from": DAY, "to": "2031-06-14"})
    got = _by_title(r.json()["features"])
    assert "hidden show" not in got
    assert "no point" not in got
    assert "late show" not in got


def test_a_cancelled_occurrence_is_not_the_pin(member: TestClient) -> None:
    r = member.get("/api/events.geojson", params={"from": DAY, "to": "2031-06-14"})
    got = _by_title(r.json()["features"])
    pin = got["cancel first"][0]["properties"]
    assert pin["count"] == 2
    assert pin["status"] == "scheduled"
    assert pin["starts_at"].startswith("2031-06-11T18:00:00")


def test_the_window_is_checked(member: TestClient) -> None:
    assert (
        member.get("/api/events.geojson", params={"from": "2031-06-10", "to": "2031-06-09"}).status_code
        == 400
    )
    assert (
        member.get("/api/events.geojson", params={"from": "2031-01-01", "to": "2032-06-01"}).status_code
        == 400
    )
    assert member.get("/api/events.geojson", params={"from": "x"}).status_code == 422
    assert member.get("/api/events.geojson", params={"category": "DROP"}).status_code == 422
    # The default window starts today. It has no 2031 test row.
    r = member.get("/api/events.geojson")
    assert r.status_code == 200
    assert _ours(r.json()["features"]) == []


def test_the_category_filter(member: TestClient) -> None:
    r = member.get("/api/events.geojson", params={"from": DAY, "to": "2031-06-14", "category": "sports"})
    assert r.status_code == 200
    assert _ours(r.json()["features"]) == []


def test_event_detail_has_safe_links_and_series_dates(member: TestClient, rows: dict[str, int]) -> None:
    eid = rows["series night|2031-06-11 02:00+00|0"]
    r = member.get(f"/api/events/{eid}")
    assert r.status_code == 200, r.text
    ev = r.json()
    assert ev["title"] == PREFIX + "series night"
    assert ev["venue"] == PREFIX + "venue A"
    assert len(ev["occurrences"]) == 4
    assert [o["id"] == eid for o in ev["occurrences"]].count(True) == 1
    assert ev["lat"] == pytest.approx(40.76)
    lid = rows["links|2031-06-11 03:00+00|None"]
    ev = member.get(f"/api/events/{lid}").json()
    assert ev["url"] == "https://example.org/show"
    assert ev["ticket_urls"] == ["https://tickets.example.org/a"]
    assert ev["description"] == "A show."
    assert ev["occurrences"] == [
        {"id": lid, "starts_at": ev["starts_at"], "ends_at": None, "status": "scheduled"}
    ]


def test_a_hidden_or_missing_event_gives_404(member: TestClient, rows: dict[str, int]) -> None:
    assert member.get(f"/api/events/{rows['hidden show|2031-06-11 02:00+00|None']}").status_code == 404
    assert member.get("/api/events/999999999").status_code == 404

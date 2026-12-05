"""Place card photos: the money guard, the gate, the worker jobs and the API. The egress client is a fake.

Set SCOUT_TEST_PG_URL to run the tests (see tests/app/conftest.py). The app connects as scout_app and the
worker functions connect as scout_worker, so the tests also prove the grants of the two roles.
No test sends a request to Google.
"""

from __future__ import annotations

import asyncio
import base64
import time
from collections.abc import Iterator
from typing import Any

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg_pool import AsyncConnectionPool

from scout.api.app import create_app
from scout.api.config import Settings, load_settings
from scout.auth import totp
from scout.auth.sessions import CSRF_COOKIE, CSRF_HEADER
from scout.core import place_photos as pp
from tests.air import dbutil
from tests.app.conftest import ORIGIN, ROLE_PASSWORD, apply_migrations, make_env

KEY = "AIza" + "k" * 35
ENV = {"SCOUT_GOOGLE_PLACES_API_KEY": KEY}
NO_KEY_ENV = {"SCOUT_GOOGLE_PLACES_API_KEY_FILE": "/nonexistent/google_places_key"}
LAT, LON = 40.7605, -111.8905
GID = "ChIJ" + "m" * 23
IMAGE = b"\xff\xd8\xff\xe0 test jpeg"


@pytest.fixture(scope="module")
def adb() -> Iterator[dict[str, Any]]:
    with dbutil.air_database("plph", apply_migrations, ROLE_PASSWORD) as data:
        yield data


@pytest.fixture(scope="module")
def settings(adb: dict[str, Any]) -> Settings:
    return load_settings(
        make_env(SCOUT_DB_HOST=adb["host"], SCOUT_DB_PORT=str(adb["port"]), SCOUT_DB_NAME=adb["name"])
    )


@pytest.fixture
def su(adb: dict[str, Any]) -> Iterator[psycopg.Connection]:
    with psycopg.connect(adb["dsn"], autocommit=True) as conn:
        conn.execute(
            """
            DELETE FROM jobs.place_photo_set;
            DELETE FROM jobs.place_photo_match;
            DELETE FROM jobs.google_places_usage;
            DELETE FROM jobs.procrastinate_jobs WHERE task_name LIKE 'scout:place_photos.%';
            UPDATE jobs.provider SET enabled = false, paused_until = NULL, pause_reason = NULL
             WHERE key = 'google-places';
            UPDATE ops.setting SET value = 'true'::jsonb WHERE key = 'egress.global_pause';
            UPDATE ops.setting SET value = '40'::jsonb WHERE key LIKE 'google_places.%_daily_cap';
            UPDATE ops.setting SET value = '4500'::jsonb WHERE key = 'google_places.search_monthly_cap';
            UPDATE ops.setting SET value = '900'::jsonb WHERE key = 'google_places.photo_monthly_cap';
            """
        )
        yield conn


def turn_on(su: psycopg.Connection) -> None:
    su.execute("UPDATE jobs.provider SET enabled = true WHERE key = 'google-places'")
    su.execute("UPDATE ops.setting SET value = 'false'::jsonb WHERE key = 'egress.global_pause'")


def make_place(su: psycopg.Connection, name: str = "Liberty Park") -> int:
    row = su.execute(
        """
        INSERT INTO core.place (category, name, geom, source_id, created_by, updated_by)
        SELECT 'park', %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, s.id, 'test', 'test'
          FROM core.source s WHERE s.slug = 'air-test'
        RETURNING id
        """,
        (name, LON, LAT),
    ).fetchone()
    assert row is not None
    return int(row[0])


def one(su: psycopg.Connection, query: str, *args: Any) -> Any:
    row = su.execute(query, args or None).fetchone()  # type: ignore[arg-type]
    return row[0] if row else None


def _csrf(c: TestClient) -> dict[str, str]:
    return {CSRF_HEADER: c.cookies.get(CSRF_COOKIE) or ""}


@pytest.fixture(scope="module")
def client(settings: Settings, adb: dict[str, Any]) -> Iterator[TestClient]:
    with TestClient(create_app(settings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        r = c.post(
            "/api/auth/login", json={"username": "jason", "password": dbutil.PASSWORD, "device_label": "t"}
        )
        assert r.status_code == 200, r.text
        r = c.post("/api/auth/totp/enroll/start", json={"password": dbutil.PASSWORD}, headers=_csrf(c))
        start = r.json()
        secret = base64.b32decode(start["secret"] + "=" * (-len(start["secret"]) % 8))
        code = totp.code_at(secret, int(time.time() // totp.STEP_SECONDS))
        r = c.post(
            "/api/auth/totp/enroll/confirm",
            json={"enroll_token": start["enroll_token"], "code": code},
            headers=_csrf(c),
        )
        assert r.status_code == 200, r.text
        yield c


# ---------------------------------------------------------------- fake Google


def place_json(
    gid: str = GID, name: str = "Liberty Park", lat: float = LAT, lon: float = LON, photos: int = 3
) -> dict:
    return {
        "id": gid,
        "displayName": {"text": name},
        "location": {"latitude": lat, "longitude": lon},
        "photos": [
            {
                "name": f"places/{gid}/photos/PH{i}" + "z" * 40,
                "widthPx": 1600,
                "heightPx": 1200,
                "authorAttributions": [
                    {"displayName": f"Ann {i}", "uri": "https://maps.google.com/maps/contrib/9"}
                ],
            }
            for i in range(photos)
        ],
    }


class FakeGoogle:
    """Stands in for EgressHttpClient. It answers the three request forms and records each request."""

    def __init__(self, places: list[dict] | None = None, *, search_status: int = 200) -> None:
        self.places = [place_json()] if places is None else places
        self.search_status = search_status
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    async def request(self, method: str, url: str, **kw: Any) -> httpx.Response:
        self.calls.append((method, url, kw))
        assert kw["provider_key"] == "google-places"
        if url.endswith("places:searchText"):
            return httpx.Response(self.search_status, json={"places": self.places})
        if url.endswith("/media"):
            return httpx.Response(200, json={"photoUri": "https://lh3.googleusercontent.com/places/X=w800"})
        assert url.startswith("https://lh3.googleusercontent.com/")
        return httpx.Response(200, content=IMAGE, headers={"content-type": "image/jpeg"})

    def kinds(self) -> list[str]:
        out = []
        for _, url, _ in self.calls:
            out.append(
                "search" if url.endswith("searchText") else "media" if url.endswith("/media") else "image"
            )
        return out


def run(adb: dict[str, Any], fn: Any) -> Any:
    async def main() -> Any:
        pool = AsyncConnectionPool(
            adb["worker"], min_size=1, max_size=2, kwargs={"autocommit": True}, open=False
        )
        await pool.open(wait=True)
        try:
            return await fn(pool)
        finally:
            await pool.close()

    return asyncio.run(main())


def reserve(adb: dict[str, Any], kind: str) -> bool:
    async def fn(pool: AsyncConnectionPool) -> bool:
        async with pool.connection() as conn:
            return await pp.reserve(conn, kind)

    return bool(run(adb, fn))


# ---------------------------------------------------------------- install


def test_install_state(su: psycopg.Connection) -> None:
    row = su.execute(
        "SELECT enabled, egress_class, hosts, path_prefixes FROM jobs.provider WHERE key = 'google-places'"
    ).fetchone()
    assert row is not None
    assert row[0] is False and row[1] == "licensed_api"
    assert "places.googleapis.com" in row[2] and "lh3.googleusercontent.com" in row[2]
    values = dict(
        su.execute("SELECT key, value FROM ops.setting WHERE key LIKE 'google_places.%'").fetchall()
    )
    assert values == {
        "google_places.search_daily_cap": 40,
        "google_places.search_monthly_cap": 4500,
        "google_places.photo_daily_cap": 40,
        "google_places.photo_monthly_cap": 900,
    }


# ---------------------------------------------------------------- money guard


def test_reserve_stops_at_the_daily_cap(adb: dict[str, Any], su: psycopg.Connection) -> None:
    su.execute("UPDATE ops.setting SET value = '2'::jsonb WHERE key = 'google_places.photo_daily_cap'")
    assert [reserve(adb, "photo") for _ in range(3)] == [True, True, False]
    assert one(su, "SELECT sum(calls) FROM jobs.google_places_usage WHERE kind = 'photo'") == 2
    # The other kind has its own count.
    assert reserve(adb, "search") is True


def test_reserve_stops_at_the_monthly_cap(adb: dict[str, Any], su: psycopg.Connection) -> None:
    su.execute("UPDATE ops.setting SET value = '5'::jsonb WHERE key = 'google_places.search_monthly_cap'")
    today = one(su, "SELECT (now() AT TIME ZONE 'America/Los_Angeles')::date")
    if today.day == 1:
        su.execute(
            "INSERT INTO jobs.google_places_usage (day, kind, calls) VALUES (%s, 'search', 5)", (today,)
        )
    else:
        su.execute(
            "INSERT INTO jobs.google_places_usage (day, kind, calls) VALUES (%s - 1, 'search', 5)", (today,)
        )
    assert reserve(adb, "search") is False
    # A day of the month before does not count.
    su.execute("DELETE FROM jobs.google_places_usage")
    su.execute(
        "INSERT INTO jobs.google_places_usage (day, kind, calls)"
        " VALUES ((date_trunc('month', %s::date) - interval '1 day')::date, 'search', 99)",
        (today,),
    )
    assert reserve(adb, "search") is True


def test_a_setting_above_the_free_events_is_cut(adb: dict[str, Any], su: psycopg.Connection) -> None:
    su.execute("UPDATE ops.setting SET value = '50000'::jsonb WHERE key LIKE 'google_places.photo_%'")
    today = one(su, "SELECT (now() AT TIME ZONE 'America/Los_Angeles')::date")
    su.execute("INSERT INTO jobs.google_places_usage (day, kind, calls) VALUES (%s, 'photo', 1000)", (today,))
    assert reserve(adb, "photo") is False


def test_the_app_cannot_count(adb: dict[str, Any]) -> None:
    with (
        psycopg.connect(adb["app"], autocommit=True) as conn,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        conn.execute("INSERT INTO jobs.google_places_usage (day, kind) VALUES (current_date, 'search')")


# ---------------------------------------------------------------- API and gate


def test_routes_need_a_session_and_csrf(
    settings: Settings, client: TestClient, su: psycopg.Connection
) -> None:
    pid = make_place(su)
    with TestClient(create_app(settings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as anon:
        assert anon.get(f"/api/places/{pid}/photos").status_code == 401
        assert anon.post(f"/api/places/{pid}/photos").status_code == 401
    assert client.post(f"/api/places/{pid}/photos").status_code == 403
    assert client.post("/api/places/999999999/photos", headers=_csrf(client)).status_code == 404


def test_provider_off_gives_no_photo_and_no_job(client: TestClient, su: psycopg.Connection) -> None:
    pid = make_place(su)
    r = client.post(f"/api/places/{pid}/photos", headers=_csrf(client))
    assert r.status_code == 200
    assert r.json() == {"place_id": pid, "state": "none", "reason": "off", "photos": [], "attribution": None}
    assert (
        one(su, "SELECT count(*) FROM jobs.procrastinate_jobs WHERE task_name LIKE 'scout:place_photos.%'")
        == 0
    )
    assert one(su, "SELECT count(*) FROM jobs.place_photo_set") == 0


def test_search_cap_gives_no_photo_and_no_job(client: TestClient, su: psycopg.Connection) -> None:
    turn_on(su)
    su.execute("UPDATE ops.setting SET value = '0'::jsonb WHERE key = 'google_places.search_daily_cap'")
    pid = make_place(su)
    r = client.post(f"/api/places/{pid}/photos", headers=_csrf(client))
    assert r.json()["state"] == "none" and r.json()["reason"] == "cap"
    assert (
        one(su, "SELECT count(*) FROM jobs.procrastinate_jobs WHERE task_name LIKE 'scout:place_photos.%'")
        == 0
    )


def test_full_flow(adb: dict[str, Any], client: TestClient, su: psycopg.Connection) -> None:
    turn_on(su)
    pid = make_place(su)
    r = client.post(f"/api/places/{pid}/photos", headers=_csrf(client))
    assert r.json()["state"] == "pending"
    # A second open does not queue a second search.
    client.post(f"/api/places/{pid}/photos", headers=_csrf(client))
    jobs = su.execute(
        "SELECT task_name, queue_name, lock, args FROM jobs.procrastinate_jobs"
        " WHERE task_name LIKE 'scout:place_photos.%'"
    ).fetchall()
    assert jobs == [("scout:place_photos.search", "interactive", f"place-photos:{pid}", {"place_id": pid})]

    google = FakeGoogle()
    assert run(adb, lambda pool: pp.run_search(pool, google, pid, env=ENV)) == "ready"
    # One search, then photo 0: one media call and one free image GET.
    assert google.kinds() == ["search", "media", "image"]
    assert (
        google.calls[0][2]["headers"]["X-Goog-FieldMask"]
        == "places.id,places.displayName,places.location,places.photos"
    )
    assert "headers" not in google.calls[2][2]
    assert dict(su.execute("SELECT kind, calls FROM jobs.google_places_usage").fetchall()) == {
        "search": 1,
        "photo": 1,
    }
    assert su.execute(
        "SELECT outcome, google_place_id, photo_count FROM jobs.place_photo_match WHERE place_id = %s", (pid,)
    ).fetchone() == ("match", GID, 3)

    view = client.get(f"/api/places/{pid}/photos").json()
    assert view["state"] == "ready" and view["attribution"] == "Google Maps"
    assert [p["state"] for p in view["photos"]] == ["ready", "idle", "idle"]
    assert view["photos"][0]["authors"] == [
        {"name": "Ann 0", "uri": "https://maps.google.com/maps/contrib/9"}
    ]
    # The browser gets no photo name and no Google image URL.
    assert "/photos/PH" not in str(view) and "googleusercontent" not in str(view)
    src = view["photos"][0]["src"]
    img = client.get(src)
    assert img.status_code == 200 and img.content == IMAGE
    assert img.headers["content-type"] == "image/jpeg"
    assert img.headers["cache-control"] == "private, max-age=600"
    assert client.get(src.replace("v=", "v=9")).status_code == 404

    # An arrow asks for photo 1. The worker loads it.
    view = client.post(f"/api/places/{pid}/photos/1", headers=_csrf(client)).json()
    assert view["photos"][1]["state"] == "pending"
    client.post(f"/api/places/{pid}/photos/1", headers=_csrf(client))
    assert (
        one(su, "SELECT count(*) FROM jobs.procrastinate_jobs WHERE task_name = 'scout:place_photos.image'")
        == 1
    )
    assert run(adb, lambda pool: pp.run_image(pool, google, pid, 1, env=ENV)) == "ready"
    assert client.get(f"/api/places/{pid}/photos").json()["photos"][1]["state"] == "ready"
    assert one(su, "SELECT calls FROM jobs.google_places_usage WHERE kind = 'photo'") == 2

    # The tick deletes the expired hand-off rows with their bytes.
    su.execute("UPDATE jobs.place_photo_set SET expires_at = now() - interval '1 second'")

    async def purge(pool: AsyncConnectionPool) -> int:
        async with pool.connection() as conn:
            return await pp.purge(conn)

    assert run(adb, purge) == 1
    assert one(su, "SELECT count(*) FROM jobs.place_photo_image") == 0
    assert client.get(src).status_code == 404
    # The Google place ID stays.
    assert one(su, "SELECT google_place_id FROM jobs.place_photo_match WHERE place_id = %s", pid) == GID


def test_no_key_sends_nothing(adb: dict[str, Any], client: TestClient, su: psycopg.Connection) -> None:
    turn_on(su)
    pid = make_place(su)
    client.post(f"/api/places/{pid}/photos", headers=_csrf(client))
    google = FakeGoogle()
    assert run(adb, lambda pool: pp.run_search(pool, google, pid, env=NO_KEY_ENV)) == "no_key"
    assert google.calls == []
    assert one(su, "SELECT count(*) FROM jobs.google_places_usage") == 0
    view = client.get(f"/api/places/{pid}/photos").json()
    assert view["state"] == "none" and view["photos"] == []


def test_worker_at_the_cap_sends_nothing(
    adb: dict[str, Any], client: TestClient, su: psycopg.Connection
) -> None:
    turn_on(su)
    pid = make_place(su)
    client.post(f"/api/places/{pid}/photos", headers=_csrf(client))
    su.execute("UPDATE ops.setting SET value = '0'::jsonb WHERE key = 'google_places.search_daily_cap'")
    google = FakeGoogle()
    assert run(adb, lambda pool: pp.run_search(pool, google, pid, env=ENV)) == "cap"
    assert google.calls == []


def test_photo_cap_gives_no_photo(adb: dict[str, Any], client: TestClient, su: psycopg.Connection) -> None:
    turn_on(su)
    su.execute("UPDATE ops.setting SET value = '0'::jsonb WHERE key = 'google_places.photo_daily_cap'")
    pid = make_place(su)
    client.post(f"/api/places/{pid}/photos", headers=_csrf(client))
    google = FakeGoogle()
    run(adb, lambda pool: pp.run_search(pool, google, pid, env=ENV))
    assert google.kinds() == ["search"]
    view = client.get(f"/api/places/{pid}/photos").json()
    assert view["photos"][0]["state"] == "none"
    # An arrow at the cap writes "none" and queues no job.
    view = client.post(f"/api/places/{pid}/photos/1", headers=_csrf(client)).json()
    assert view["photos"][1]["state"] == "none"
    assert (
        one(su, "SELECT count(*) FROM jobs.procrastinate_jobs WHERE task_name = 'scout:place_photos.image'")
        == 0
    )


def test_no_match_is_kept_30_days(adb: dict[str, Any], client: TestClient, su: psycopg.Connection) -> None:
    turn_on(su)
    pid = make_place(su, "Harmons")
    client.post(f"/api/places/{pid}/photos", headers=_csrf(client))
    far = FakeGoogle([place_json(name="Harmons", lat=LAT + 0.01)])
    assert run(adb, lambda pool: pp.run_search(pool, far, pid, env=ENV)) == "no_match"
    assert one(su, "SELECT outcome FROM jobs.place_photo_match WHERE place_id = %s", pid) == "none"
    su.execute("UPDATE jobs.place_photo_set SET expires_at = now() - interval '1 second'")
    su.execute("DELETE FROM jobs.procrastinate_jobs WHERE task_name LIKE 'scout:place_photos.%'")
    r = client.post(f"/api/places/{pid}/photos", headers=_csrf(client)).json()
    assert r["state"] == "none" and r["reason"] == "no_match"
    assert (
        one(su, "SELECT count(*) FROM jobs.procrastinate_jobs WHERE task_name LIKE 'scout:place_photos.%'")
        == 0
    )
    # After 30 days the place gets one new search.
    su.execute("UPDATE jobs.place_photo_match SET looked_up_at = now() - interval '31 days'")
    assert client.post(f"/api/places/{pid}/photos", headers=_csrf(client)).json()["state"] == "pending"


def test_http_error_gives_no_photo(adb: dict[str, Any], client: TestClient, su: psycopg.Connection) -> None:
    turn_on(su)
    pid = make_place(su)
    client.post(f"/api/places/{pid}/photos", headers=_csrf(client))
    google = FakeGoogle(search_status=403)
    assert run(adb, lambda pool: pp.run_search(pool, google, pid, env=ENV)) == "error"
    assert one(su, "SELECT outcome FROM jobs.place_photo_match WHERE place_id = %s", pid) == "error"
    # The failed call counts.
    assert one(su, "SELECT calls FROM jobs.google_places_usage WHERE kind = 'search'") == 1


def test_field_mask_failure_turns_off_the_provider(
    adb: dict[str, Any], client: TestClient, su: psycopg.Connection
) -> None:
    turn_on(su)
    pid = make_place(su)
    client.post(f"/api/places/{pid}/photos", headers=_csrf(client))
    google = FakeGoogle([{**place_json(), "rating": 4.6}])
    assert run(adb, lambda pool: pp.run_search(pool, google, pid, env=ENV)) == "error"
    assert one(su, "SELECT enabled FROM jobs.provider WHERE key = 'google-places'") is False
    assert one(su, "SELECT count(*) FROM ops.notification WHERE refs->>'provider' = 'google-places'") >= 1

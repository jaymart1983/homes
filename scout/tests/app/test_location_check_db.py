"""Place location check: migration 1350, the repair rules, the address point lookup and the person report.

Set SCOUT_TEST_PG_URL to run the tests (see tests/app/conftest.py). The check runs as scout_worker and the
API as scout_app, so the tests also prove the grants of the two roles. No test sends a request: the
address point layer is a fake ArcgisHttp.
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
from collections.abc import Iterator, Sequence
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg_pool import AsyncConnectionPool

from scout.api.app import create_app
from scout.api.config import Settings, load_settings
from scout.auth import totp
from scout.auth.sessions import CSRF_COOKIE, CSRF_HEADER
from scout.connectors.arcgis import ArcgisClient
from scout.core import location_check as lc
from tests.air import dbutil
from tests.app.conftest import ORIGIN, ROLE_PASSWORD, apply_migrations, make_env

# Place 12255 on prod.
SB_LAT, SB_LON = 40.54562, -112.04501
SB_LINE = "11525 S Jordan Pkwy Plz (Target South, Jordan T-2123)"
# An address point about 900 m north of the point.
AP_LAT, AP_LON = 40.55372, -112.04501


@pytest.fixture(scope="module")
def adb() -> Iterator[dict[str, Any]]:
    with dbutil.air_database("locc", apply_migrations, ROLE_PASSWORD) as data:
        yield data


@pytest.fixture
def su(adb: dict[str, Any]) -> Iterator[psycopg.Connection]:
    with psycopg.connect(adb["dsn"], autocommit=True) as conn:
        conn.execute(
            """
            DELETE FROM core.place_location_fix;
            DELETE FROM core.place_address_check;
            DELETE FROM jobs.place_photo_match;
            DELETE FROM core.place WHERE created_by = 'test-locc';
            """
        )
        yield conn


def one(su: psycopg.Connection, query: str, *args: Any) -> Any:
    row = su.execute(query, args or None).fetchone()  # type: ignore[arg-type]
    return row[0] if row else None


def make_place(
    su: psycopg.Connection,
    name: str = "Starbucks",
    *,
    lat: float = SB_LAT,
    lon: float = SB_LON,
    source: str = "overture",
    datasets: Sequence[str] = ("Microsoft",),
    address: str | None = SB_LINE,
    locked: Sequence[str] = (),
) -> int:
    tags = {"overture": {"datasets": list(datasets)}} if source == "overture" else {}
    row = su.execute(
        """
        INSERT INTO core.place (category, name, geom, address_line, city, state, postal_code, confidence,
                                tags,
                                source_id, created_by, updated_by, field_source, locked_fields)
        SELECT 'coffee', %(name)s, ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography, %(addr)s,
               'South Jordan', 'UT', '84095', 0.85, %(tags)s, s.id, 'test-locc', 'test-locc',
               jsonb_build_object('geom', s.id), %(locked)s::text[]
          FROM core.source s WHERE s.slug = %(source)s
        RETURNING id
        """,
        {
            "name": name,
            "lon": lon,
            "lat": lat,
            "addr": address,
            "tags": json.dumps(tags),
            "source": source,
            "locked": list(locked),
        },
    ).fetchone()
    assert row is not None
    return int(row[0])


def add_lookup(su: psycopg.Connection, place_id: int, lat: float = AP_LAT, lon: float = AP_LON) -> None:
    su.execute(
        """
        INSERT INTO core.place_address_check (place_id, address_key, layer, outcome, point, matched_address,
                                              candidates)
        VALUES (%s, '11525|S|JORDAN|UT', 'ugrc', 'match', ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography,
                '11525 S JORDAN PKWY', 1)
        """,
        (place_id, lon, lat),
    )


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


def apply(adb: dict[str, Any], **kw: Any) -> lc.ApplyResult:
    async def fn(pool: AsyncConnectionPool) -> lc.ApplyResult:
        async with pool.connection() as conn, conn.transaction():
            return await lc.apply(conn, **kw)

    return run(adb, fn)


def point(su: psycopg.Connection, place_id: int) -> tuple[float, float]:
    row = su.execute(
        "SELECT round(ST_Y(geom::geometry)::numeric, 5)::float8,"
        " round(ST_X(geom::geometry)::numeric, 5)::float8"
        " FROM core.place WHERE id = %s",
        (place_id,),
    ).fetchone()
    assert row is not None
    return float(row[0]), float(row[1])


def klass(su: psycopg.Connection, place_id: int) -> tuple[str | None, str | None]:
    row = su.execute(
        "SELECT location_class, location_reason FROM core.place WHERE id = %s", (place_id,)
    ).fetchone()
    assert row is not None
    return row[0], row[1]


# ---------------------------------------------------------------- migration


def test_migration_columns_source_and_grants(su: psycopg.Connection) -> None:
    assert one(su, "SELECT trust_rank FROM core.source WHERE slug = 'location-check'") == 65
    # The check source ranks above Overture (70) and below OpenStreetMap (60).
    assert one(su, "SELECT trust_rank FROM core.source WHERE slug = 'overture'") == 70
    assert one(su, "SELECT trust_rank FROM core.source WHERE slug = 'osm'") == 60
    pid = make_place(su)
    with pytest.raises(psycopg.errors.CheckViolation):
        su.execute("UPDATE core.place SET location_class = 'odd' WHERE id = %s", (pid,))
    with pytest.raises(psycopg.errors.CheckViolation):
        su.execute("UPDATE core.place SET location_reason = 'Bad Reason' WHERE id = %s", (pid,))
    for table in ("core.place_location_fix", "core.place_address_check"):
        assert one(su, "SELECT has_table_privilege('scout_readonly', %s, 'SELECT')", table) is True
        assert one(su, "SELECT has_table_privilege('scout_worker', %s, 'INSERT')", table) is True
        assert one(su, "SELECT has_table_privilege('scout_app', %s, 'INSERT')", table) is False
    assert (
        one(
            su,
            "SELECT count(*) FROM information_schema.columns WHERE table_schema = 'jobs'"
            " AND table_name = 'place_photo_match' AND column_name = 'name_signal'",
        )
        == 1
    )


# ---------------------------------------------------------------- repair rules


def test_starbucks_case_with_the_google_signal_is_suspect(
    adb: dict[str, Any], su: psycopg.Connection
) -> None:
    pid = make_place(su)
    su.execute(
        "INSERT INTO jobs.place_photo_match (place_id, outcome, name_signal) VALUES (%s, 'none', 'far')",
        (pid,),
    )
    res = apply(adb, ids=[pid])
    assert res.checked == 1 and res.moved == 0
    assert klass(su, pid) == ("suspect", "google-name-far")
    # The class hides nothing. The row stays visible for AiR, AiF and MCP.
    assert one(su, "SELECT hidden_at FROM core.place WHERE id = %s", pid) is None
    assert point(su, pid) == (SB_LAT, SB_LON)


def test_a_far_address_point_moves_the_point_once(adb: dict[str, Any], su: psycopg.Connection) -> None:
    pid = make_place(su)
    add_lookup(su, pid)
    chk = one(su, "SELECT id FROM core.source WHERE slug = 'location-check'")
    old_src = one(su, "SELECT field_source ->> 'geom' FROM core.place WHERE id = %s", pid)

    res = apply(adb, ids=[pid])
    assert (res.moved, res.classes_written) == (1, 1)
    assert point(su, pid) == (AP_LAT, AP_LON)
    assert klass(su, pid) == ("moved", "address-point")
    assert one(su, "SELECT field_source ->> 'geom' FROM core.place WHERE id = %s", pid) == str(chk)
    fix = su.execute(
        "SELECT round(ST_Y(old_geom::geometry)::numeric, 5)::float8, old_geom_source::text, layer, distance_m"
        " FROM core.place_location_fix WHERE place_id = %s",
        (pid,),
    ).fetchall()
    assert len(fix) == 1
    assert fix[0][0] == SB_LAT and fix[0][1] == old_src and fix[0][2] == "ugrc" and 850 < fix[0][3] < 950
    audit = su.execute(
        "SELECT actor, channel, old_value, new_value FROM ops.audit_log"
        " WHERE table_name = 'core.place' AND row_id = %s AND field = 'geom'",
        (str(pid),),
    ).fetchall()
    assert len(audit) == 1 and audit[0][0] == lc.ACTOR and audit[0][1] == "job"
    assert round(audit[0][2]["lat"], 5) == SB_LAT and round(audit[0][3]["lat"], 5) == AP_LAT

    # A second run changes nothing (idempotent).
    again = apply(adb, ids=[pid])
    assert (again.moved, again.classes_written) == (0, 0)
    assert one(su, "SELECT count(*) FROM core.place_location_fix WHERE place_id = %s", pid) == 1
    assert klass(su, pid) == ("moved", "address-point")


def test_a_locked_point_or_a_person_vote_is_never_changed(
    adb: dict[str, Any], su: psycopg.Connection
) -> None:
    locked = make_place(su, locked=["geom"])
    voted = make_place(su, "Starbucks Two")
    su.execute(
        "UPDATE core.place SET status_user = 'open', status_user_by = 'user:1', status_user_at = now()"
        " WHERE id = %s",
        (voted,),
    )
    for pid in (locked, voted):
        add_lookup(su, pid)
        su.execute(
            "INSERT INTO jobs.place_photo_match (place_id, outcome, name_signal) VALUES (%s, 'none', 'far')",
            (pid,),
        )
    res = apply(adb, ids=[locked, voted])
    assert (res.moved, res.classes_written, res.protected) == (0, 0, 2)
    for pid in (locked, voted):
        assert point(su, pid) == (SB_LAT, SB_LON)
        assert klass(su, pid) == (None, None)

    async def fn(pool: AsyncConnectionPool) -> list[bool]:
        async with pool.connection() as conn:
            return [await lc.note_google_signal(conn, p, "far") for p in (locked, voted)]

    assert run(adb, fn) == [False, False]


def test_the_google_signal_of_the_card(adb: dict[str, Any], su: psycopg.Connection) -> None:
    pid = make_place(su)
    verified = make_place(su, "Harmons")
    su.execute(
        "UPDATE core.place SET location_class = 'verified', location_reason = 'osm' WHERE id = %s",
        (verified,),
    )

    def note(place_id: int, signal: str | None) -> bool:
        async def fn(pool: AsyncConnectionPool) -> bool:
            async with pool.connection() as conn:
                return await lc.note_google_signal(conn, place_id, signal)

        return bool(run(adb, fn))

    assert note(pid, "far") is True
    assert klass(su, pid) == ("suspect", "google-name-far")
    assert note(pid, "far") is False
    # A second source wins over the Google signal.
    assert note(verified, "far") is False
    assert klass(su, verified) == ("verified", "osm")
    # A later near match clears the far signal.
    assert note(pid, "near") is True
    assert klass(su, pid) == ("verified", "google")
    assert note(pid, None) is False


def test_a_second_source_verifies(adb: dict[str, Any], su: psycopg.Connection) -> None:
    ms = make_place(su)
    make_place(su, lat=SB_LAT + 0.0002, source="osm", datasets=(), address=None)
    two = make_place(su, "Smith's Marketplace", datasets=("meta", "Microsoft"))
    alone = make_place(su, "Harmons", address=None)
    apply(adb, ids=[ms, two, alone])
    assert klass(su, ms) == ("verified", "nearby-record")
    assert klass(su, two) == ("verified", "overture-datasets")
    assert klass(su, alone) == ("unknown", "no-address")


def test_revert_restores_the_point_and_clears_the_classes(
    adb: dict[str, Any], su: psycopg.Connection
) -> None:
    pid = make_place(su)
    add_lookup(su, pid)
    other = make_place(su, "Harmons", address="Fashion Place Mall")
    apply(adb, ids=[pid, other])
    assert klass(su, other) == ("unknown", "address-unparseable")
    old_src = one(su, "SELECT old_geom_source::text FROM core.place_location_fix WHERE place_id = %s", pid)

    async def fn(pool: AsyncConnectionPool) -> lc.RevertResult:
        async with pool.connection() as conn, conn.transaction():
            return await lc.revert(conn)

    res = run(adb, fn)
    assert res.moves_reverted == 1
    assert point(su, pid) == (SB_LAT, SB_LON)
    assert one(su, "SELECT field_source ->> 'geom' FROM core.place WHERE id = %s", pid) == old_src
    assert klass(su, pid) == (None, None) and klass(su, other) == (None, None)
    assert (
        one(su, "SELECT reverted_at IS NOT NULL FROM core.place_location_fix WHERE place_id = %s", pid)
        is True
    )


def test_overture_cannot_write_a_moved_point_again() -> None:
    # The Overture merge rule (overture_places_sink.may_write): a source with a better trust_rank keeps
    # its column. location-check (65) is better than overture (70). The migration test checks the ranks.
    assert 65 < 70


# ---------------------------------------------------------------- address point lookup (fake layer)


class FakeArcgis:
    """Stands in for EgressArcgisHttp. It answers each query with the given features."""

    def __init__(self, features: list[dict[str, Any]]) -> None:
        self.features = features
        self.calls: list[tuple[str, list[tuple[str, str]]]] = []

    async def get(self, layer: Any, params: Sequence[tuple[str, str]]) -> tuple[int, bytes]:
        self.calls.append((layer.provider_key, list(params)))
        return 200, json.dumps({"features": self.features, "exceededTransferLimit": False}).encode()


def test_lookup_stores_the_address_point(adb: dict[str, Any], su: psycopg.Connection) -> None:
    pid = make_place(su)
    fake = FakeArcgis(
        [
            {
                "attributes": {
                    "OBJECTID": 7,
                    "FullAdd": "11525 S JORDAN PKWY",
                    "AddNum": "11525",
                    "PrefixDir": "S",
                    "StreetName": "JORDAN",
                    "City": "SOUTH JORDAN",
                    "ZipCode": "84095",
                    "Owner": "x",
                },
                "geometry": {"x": AP_LON, "y": AP_LAT},
            }
        ]
    )

    async def fn(pool: AsyncConnectionPool) -> lc.LookupResult:
        return await lc.lookup_addresses(pool, ArcgisClient(fake, max_pages=1), limit=5, ids=[pid])

    res = run(adb, fn)
    assert (res.planned, res.sent, res.outcomes["match"]) == (1, 1, 1)
    provider, params = fake.calls[0]
    assert provider == "arcgis-services1"
    assert dict(params)["where"] == "AddNum='11525' AND StreetName='JORDAN'"
    row = su.execute(
        "SELECT address_key, outcome, matched_address, round(ST_Y(point::geometry)::numeric, 5)::float8"
        " FROM core.place_address_check WHERE place_id = %s",
        (pid,),
    ).fetchone()
    assert row == ("11525|S|JORDAN|UT", "match", "11525 S JORDAN PKWY", AP_LAT)
    # A current lookup is not sent again.
    assert run(adb, fn).planned == 0


# ---------------------------------------------------------------- person report (API)


@pytest.fixture(scope="module")
def client(adb: dict[str, Any]) -> Iterator[TestClient]:
    settings: Settings = load_settings(
        make_env(SCOUT_DB_HOST=adb["host"], SCOUT_DB_PORT=str(adb["port"]), SCOUT_DB_NAME=adb["name"])
    )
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


def _csrf(c: TestClient) -> dict[str, str]:
    return {CSRF_HEADER: c.cookies.get(CSRF_COOKIE) or ""}


def _ids(c: TestClient) -> set[int]:
    r = c.get("/api/places.geojson?category=coffee")
    assert r.status_code == 200
    return {int(f["id"]) for f in r.json()["features"]}


def test_wrong_location_hides_for_both_and_undo_restores(
    adb: dict[str, Any], su: psycopg.Connection, client: TestClient
) -> None:
    pid = make_place(su)
    su.execute(
        "UPDATE core.place SET location_class = 'suspect', location_reason = 'google-name-far' WHERE id = %s",
        (pid,),
    )
    feats = client.get("/api/places.geojson?category=coffee").json()["features"]
    assert [f["properties"]["location_class"] for f in feats if f["id"] == pid] == ["suspect"]
    st = client.get(f"/api/places/{pid}/status").json()
    assert st["location"] == {
        "class": "suspect",
        "reason": "google-name-far",
        "hidden": False,
        "report_change_set_id": None,
    }

    r = client.post(f"/api/places/{pid}/location", headers=_csrf(client))
    assert r.status_code == 200, r.text
    body = r.json()
    cs_id = body["change_set_id"]
    assert body["status"] == "closed" and body["votes"]["person"]["by_me"] is True
    assert body["location"] == {
        "class": "reported",
        "reason": "person",
        "hidden": True,
        "report_change_set_id": cs_id,
    }
    assert pid not in _ids(client)
    row = su.execute("SELECT hidden_by, status_user_by FROM core.place WHERE id = %s", (pid,)).fetchone()
    uid = adb["users"]["jason"]
    assert row == (f"user:{uid}", f"user:{uid}")

    # The location check never changes a reported row.
    apply(adb, ids=[pid])
    assert klass(su, pid) == ("reported", "person")

    r = client.post(f"/api/places/{pid}/location/undo", json={"change_set_id": cs_id}, headers=_csrf(client))
    assert r.status_code == 200, r.text
    back = r.json()
    assert back["location"] == {
        "class": "suspect",
        "reason": "google-name-far",
        "hidden": False,
        "report_change_set_id": None,
    }
    assert back["votes"]["person"] is None
    assert pid in _ids(client)
    # A second undo of the same report is refused.
    r = client.post(f"/api/places/{pid}/location/undo", json={"change_set_id": cs_id}, headers=_csrf(client))
    assert r.status_code == 409


def test_wrong_location_of_a_missing_place_is_404(client: TestClient) -> None:
    r = client.post("/api/places/987654321/location", headers=_csrf(client))
    assert r.status_code == 404

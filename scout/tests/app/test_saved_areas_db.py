"""S5 Saved Areas: the API of AIR-PLAN section 3.3 and the functions of scout.core.saved_areas.

Set SCOUT_TEST_PG_URL to run the tests (see conftest.py). The app connects as scout_app.

Checks:
- The routes need a session. A change needs the CSRF token.
- The seed areas Utah and Boise exist.
- Create, rename, change the shape and delete an area. A deleted name is free again.
- A duplicate name (case-insensitive) gives 409.
- Bounds become a closed rectangle polygon. A drawn polygon keeps its points.
- The listing ids of an area are the visible listings inside it.
- Both persons see the areas of the other person.
- The worker role can call the core functions (the AiR tools of stream S3 run in the worker).
"""

from __future__ import annotations

import asyncio
import base64
import math
import secrets
import time
from collections.abc import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient

from scout.api.app import create_app
from scout.api.config import Settings
from scout.auth import totp
from scout.auth.sessions import CSRF_COOKIE, CSRF_HEADER
from scout.core import saved_areas as sa
from tests.app.conftest import ORIGIN, PASSWORD, make_user

# The seed listings of conftest.py: listing g is at (-116.2 + g * 0.0001, 43.6 + g * 0.0001).
# This box holds the listings 1 to 20. Listing 7 is hidden.
BOX = [-116.19995, 43.60005, -116.19795, 43.60205]
BOX_IDS = [g for g in range(1, 21) if g != 7]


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


def _person(db_settings: Settings, database: dict) -> Iterator[TestClient]:
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        username = make_user(conn, "member")
    with TestClient(create_app(db_settings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        _login(c, username)
        yield c


@pytest.fixture(scope="module")
def one(db_settings: Settings, database: dict) -> Iterator[TestClient]:
    yield from _person(db_settings, database)


@pytest.fixture(scope="module")
def two(db_settings: Settings, database: dict) -> Iterator[TestClient]:
    yield from _person(db_settings, database)


def _name(prefix: str) -> str:
    return f"{prefix} {secrets.token_hex(3)}"


def _create(c: TestClient, **body: object) -> dict:
    r = c.post("/api/saved-areas", json=body, headers=_csrf(c))
    assert r.status_code == 201, r.text
    return r.json()


def _names(c: TestClient) -> list[str]:
    r = c.get("/api/saved-areas")
    assert r.status_code == 200, r.text
    return [a["name"] for a in r.json()["areas"]]


def test_routes_need_a_session(db_settings: Settings) -> None:
    with TestClient(create_app(db_settings), base_url=ORIGIN) as c:
        assert c.get("/api/saved-areas").status_code == 401
        assert c.get("/api/saved-areas/1/listing-ids").status_code == 401


def test_a_change_needs_the_csrf_token(one: TestClient) -> None:
    r = one.post("/api/saved-areas", json={"name": _name("No token"), "bounds": BOX})
    assert r.status_code == 403, r.text


def test_the_seed_areas_exist(one: TestClient) -> None:
    areas = {a["name"]: a for a in one.get("/api/saved-areas").json()["areas"]}
    assert {"Utah", "Boise"} <= set(areas)
    boise = areas["Boise"]
    assert boise["source"] == "seed"
    assert boise["created_by"] is None
    w, s, e, n = boise["bounds"]
    assert w < -116.2 < e and s < 43.6 < n
    # The seed listings are in Boise. Listing 7 is hidden.
    assert boise["listing_count"] >= 249


def test_bounds_become_a_closed_rectangle(one: TestClient) -> None:
    area = _create(one, name=_name("Box"), bounds=BOX)
    assert area["source"] == "bounds"
    assert area["bounds"] == pytest.approx(BOX)
    ring = area["geometry"]["coordinates"][0]
    assert area["geometry"]["type"] == "Polygon"
    assert len(ring) == 5 and ring[0] == ring[-1]
    assert area["listing_count"] == len(BOX_IDS)
    assert isinstance(area["created_by"], int)


def test_listing_ids_are_the_visible_listings_inside(one: TestClient) -> None:
    area = _create(one, name=_name("Ids"), bounds=BOX)
    r = one.get(f"/api/saved-areas/{area['id']}/listing-ids")
    assert r.status_code == 200, r.text
    assert r.json() == {"ids": BOX_IDS}
    assert one.get("/api/saved-areas/999999999/listing-ids").status_code == 404


def test_a_drawn_polygon_keeps_its_points(one: TestClient) -> None:
    # A triangle over the listings 1 to 20. The ring is open. The server closes it.
    tri = [[-116.19995, 43.60005], [-116.19795, 43.60005], [-116.19995, 43.60205]]
    area = _create(one, name=_name("Drawn"), geometry={"type": "Polygon", "coordinates": [tri]})
    assert area["source"] == "drawn"
    ring = area["geometry"]["coordinates"][0]
    assert len(ring) == 4 and ring[0] == ring[-1]
    # Points on the diagonal or below it: lon offset + lat offset <= 0.0021 (listings g = 1 to 10).
    ids = one.get(f"/api/saved-areas/{area['id']}/listing-ids").json()["ids"]
    assert ids == [g for g in range(1, 11) if g != 7]


def test_bad_shapes_give_422(one: TestClient) -> None:
    h = _csrf(one)
    bad_bounds = [[1, 2, 3], [10, 0, 5, 1], [0, 0, 1, 95]]
    for b in bad_bounds:
        r = one.post("/api/saved-areas", json={"name": _name("Bad"), "bounds": b}, headers=h)
        assert r.status_code == 422, (b, r.text)
    bow_tie = [[0, 0], [1, 1], [1, 0], [0, 1], [0, 0]]
    r = one.post(
        "/api/saved-areas",
        json={"name": _name("Bow tie"), "geometry": {"type": "Polygon", "coordinates": [bow_tie]}},
        headers=h,
    )
    assert r.status_code == 422, r.text
    r = one.post("/api/saved-areas", json={"name": _name("Both"), "bounds": BOX, "geometry": None}, headers=h)
    assert r.status_code == 201, r.text
    both = {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [0, 1]]]}
    r = one.post("/api/saved-areas", json={"name": _name("Both"), "bounds": BOX, "geometry": both}, headers=h)
    assert r.status_code == 422, r.text
    r = one.post("/api/saved-areas", json={"name": "   ", "bounds": BOX}, headers=h)
    assert r.status_code == 422, r.text
    r = one.post("/api/saved-areas", json={"name": "x" * 61, "bounds": BOX}, headers=h)
    assert r.status_code == 422, r.text


def test_duplicate_name_gives_409(one: TestClient, two: TestClient) -> None:
    name = _name("Twice")
    _create(one, name=name, bounds=BOX)
    # Same user gets 409 on case-insensitive duplicate.
    r = one.post("/api/saved-areas", json={"name": name.upper(), "bounds": BOX}, headers=_csrf(one))
    assert r.status_code == 409, r.text
    # Colliding with a seed area gives 409.
    r = one.post("/api/saved-areas", json={"name": "utah", "bounds": BOX}, headers=_csrf(one))
    assert r.status_code == 409, r.text
    # A different user can use the same name for their own private saved area.
    r = two.post("/api/saved-areas", json={"name": name.upper(), "bounds": BOX}, headers=_csrf(two))
    assert r.status_code == 201, r.text


def test_rename_reshape_and_delete(one: TestClient) -> None:
    area = _create(one, name=_name("Edit"), bounds=BOX)
    new_name = _name("Renamed")
    r = one.patch(f"/api/saved-areas/{area['id']}", json={"name": f"  {new_name} "}, headers=_csrf(one))
    assert r.status_code == 200, r.text
    assert r.json()["name"] == new_name
    r = one.patch(f"/api/saved-areas/{area['id']}", json={"name": "Boise"}, headers=_csrf(one))
    assert r.status_code == 409, r.text
    small = [BOX[0], BOX[1], -116.19895, 43.60105]
    r = one.patch(f"/api/saved-areas/{area['id']}", json={"bounds": small}, headers=_csrf(one))
    assert r.status_code == 200, r.text
    assert r.json()["listing_count"] == len([g for g in range(1, 11) if g != 7])
    r = one.delete(f"/api/saved-areas/{area['id']}", headers=_csrf(one))
    assert r.status_code == 204, r.text
    assert new_name not in _names(one)
    assert one.delete(f"/api/saved-areas/{area['id']}", headers=_csrf(one)).status_code == 404
    r = one.patch(f"/api/saved-areas/{area['id']}", json={"name": "x"}, headers=_csrf(one))
    assert r.status_code == 404
    assert one.get(f"/api/saved-areas/{area['id']}/listing-ids").status_code == 404
    # The name of a deleted area is free again.
    _create(one, name=new_name, bounds=BOX)


def test_both_persons_see_the_areas(one: TestClient, two: TestClient) -> None:
    name = _name("Shared")
    area = _create(one, name=name, bounds=BOX)
    # Private by default until shared.
    assert name not in _names(two)
    two_id = two.get("/api/auth/me").json()["id"]
    r_share = one.post(
        "/api/sharing/account",
        json={"user_id": two_id, "permission": "edit"},
        headers=_csrf(one),
    )
    assert r_share.status_code == 201, r_share.text
    assert name in _names(two)
    # The edit collaborator can rename it too.
    r = two.patch(f"/api/saved-areas/{area['id']}", json={"name": name + " 2"}, headers=_csrf(two))
    assert r.status_code == 200, r.text
    assert name + " 2" in _names(one)


def test_new_areas_come_last(one: TestClient) -> None:
    first = _create(one, name=_name("First"), bounds=BOX)
    second = _create(one, name=_name("Second"), bounds=BOX)
    ids = [a["id"] for a in one.get("/api/saved-areas").json()["areas"]]
    assert ids.index(first["id"]) < ids.index(second["id"])
    assert ids[-1] == second["id"]


def test_the_worker_role_can_call_the_core_functions(database: dict) -> None:
    async def run() -> tuple[list[dict], dict | None, list[int]]:
        async with await psycopg.AsyncConnection.connect(database["dsn"], autocommit=True) as conn:
            await conn.execute("SET ROLE scout_worker")
            areas = await sa.list_areas(conn)
            boise = next(a for a in areas if a["name"] == "Boise")
            return areas, await sa.get_area(conn, boise["id"]), await sa.listing_ids(conn, boise["id"])

    areas, boise, ids = asyncio.run(run())
    assert boise is not None and boise["name"] == "Boise"
    assert 1 in ids and 7 not in ids
    assert all("geometry" in a for a in areas)


def test_the_worker_saves_an_ai_area_and_replaces_only_its_own(one: TestClient, database: dict) -> None:
    """Round 4: AiR and AiF save an area from research. A person's area with the same name stays."""
    name = _name("Daybreak")
    ring = [[BOX[0], BOX[1]], [BOX[2], BOX[1]], [BOX[2], BOX[3]], [BOX[0], BOX[3]]]
    person = _create(one, name=_name("Mine"), bounds=BOX)

    async def run() -> tuple[dict, bool, dict, bool]:
        async with await psycopg.AsyncConnection.connect(database["dsn"], autocommit=True) as conn:
            await conn.execute("SET ROLE scout_worker")
            first, new1 = await sa.save_ai_area(
                conn, name=name, actor="aif", note="Box from a city map", bounds=BOX
            )
            second, new2 = await sa.save_ai_area(
                conn,
                name=name.upper(),
                actor="aif",
                note="County GIS polygon",
                geometry={"type": "Polygon", "coordinates": [ring]},
            )
            with pytest.raises(sa.DuplicateName):
                await sa.save_ai_area(conn, name=person["name"], actor="air", note="x", bounds=BOX)
            with pytest.raises(sa.BadShape):
                await sa.save_ai_area(conn, name=_name("Bad"), actor="air", note="x", bounds=[1, 2, 3])
            return first, new1, second, new2

    first, new1, second, new2 = asyncio.run(run())
    assert new1 is True and new2 is False and first["id"] == second["id"]
    assert second["source"] == "aif" and second["note"] == "County GIS polygon" and second["name"] == name
    assert second["listing_count"] == len(BOX_IDS)
    areas = {a["name"]: a for a in one.get("/api/saved-areas").json()["areas"]}
    assert areas[name]["source"] == "aif" and areas[person["name"]]["source"] == "bounds"


def _box_ring(w: float, s: float, e: float, n: float) -> list[list[float]]:
    return [[w, s], [e, s], [e, n], [w, n], [w, s]]


def test_a_drawn_polygon_with_a_spike_is_repaired(one: TestClient) -> None:
    """Owner, 2026-11-18: a snapped segment can go out and back on a road. ST_MakeValid removes the spike."""
    w, s, e, n = BOX
    spiky = [[w, s], [e, s], [e, n], [e + 0.001, n], [e, n], [w, n], [w, s]]
    area = _create(one, name=_name("Spike"), geometry={"type": "Polygon", "coordinates": [spiky]})
    assert area["geometry"]["type"] == "Polygon"
    assert area["listing_count"] == len(BOX_IDS)
    assert max(p[0] for p in area["geometry"]["coordinates"][0]) == pytest.approx(e)


def test_a_drawn_loop_keeps_the_largest_part_and_a_bow_tie_names_the_crossing(one: TestClient) -> None:
    """Owner, 2026-11-18: a small loop of a snapped road (a figure eight at a corner) must not block Save.

    The repair splits the ring. The main part holds 99 percent of the area, so the area keeps it. A bow tie
    has two equal halves. Its error names the place where the edges cross.
    """
    w, s, e, _ = BOX
    k = (e - w) / 10

    def at(x: float, y: float) -> list[float]:
        return [w + x * k, s + y * k]

    loop = [at(0, 0), at(10, 0), at(10, 10), at(2, 10), at(0, 12), at(2, 12), at(0, 10), at(0, 0)]
    area = _create(one, name=_name("Loop"), geometry={"type": "Polygon", "coordinates": [loop]})
    assert area["geometry"]["type"] == "Polygon"
    assert max(p[1] for p in area["geometry"]["coordinates"][0]) == pytest.approx(s + 11 * k)
    tie = [at(0, 0), at(10, 10), at(10, 0), at(0, 10), at(0, 0)]
    r = one.post(
        "/api/saved-areas",
        json={"name": _name("Tie"), "geometry": {"type": "Polygon", "coordinates": [tie]}},
        headers=_csrf(one),
    )
    assert r.status_code == 422, r.text
    assert "cross near 43.60" in r.json()["detail"]


def test_the_worker_saves_complex_areas(database: dict) -> None:
    """AiR and AiF save a MultiPolygon, a repaired bow tie and a boundary with many points (cap 2000)."""
    part_a = _box_ring(-116.19995, 43.60005, -116.19945, 43.60055)  # listings 1 to 5
    part_b = _box_ring(-116.19895, 43.60105, -116.19845, 43.60155)  # listings 11 to 15
    multi = {"type": "MultiPolygon", "coordinates": [[part_a], [part_b]]}
    w, s, e, n = BOX
    bow_tie = {"type": "Polygon", "coordinates": [[[w, s], [e, n], [e, s], [w, n], [w, s]]]}
    lon0, lat0 = -116.199, 43.601
    circle = [
        [lon0 + 0.003 * math.cos(2 * math.pi * i / 1500), lat0 + 0.002 * math.sin(2 * math.pi * i / 1500)]
        for i in range(1500)
    ]
    too_many = circle + [[lon0 + 0.0031, lat0 + i * 1e-7] for i in range(sa.MAX_VERTICES)]

    async def run() -> tuple[dict, list[int], dict, dict, list[int]]:
        async with await psycopg.AsyncConnection.connect(database["dsn"], autocommit=True) as conn:
            await conn.execute("SET ROLE scout_worker")
            two, _ = await sa.save_ai_area(
                conn, name=_name("Two parts"), actor="aif", note="GIS", geometry=multi
            )
            ids = await sa.listing_ids(conn, two["id"])
            tie, _ = await sa.save_ai_area(conn, name=_name("Tie"), actor="air", note="x", geometry=bow_tie)
            round_area, _ = await sa.save_ai_area(
                conn,
                name=_name("Round"),
                actor="aif",
                note="x",
                geometry={"type": "Polygon", "coordinates": [circle]},
            )
            with pytest.raises(sa.BadShape):
                await sa.save_ai_area(
                    conn,
                    name=_name("Huge"),
                    actor="aif",
                    note="x",
                    geometry={"type": "Polygon", "coordinates": [too_many]},
                )
            inside = await sa.ids_in_geometry(conn, {"type": "Polygon", "coordinates": [part_a]})
            return two, ids, tie, round_area, inside

    two, ids, tie, round_area, inside = asyncio.run(run())
    assert two["geometry"]["type"] == "MultiPolygon" and len(two["geometry"]["coordinates"]) == 2
    assert ids == [1, 2, 3, 4, 5, 11, 12, 13, 14, 15] and two["listing_count"] == 10
    assert tie["geometry"]["type"] == "MultiPolygon"
    assert (
        round_area["geometry"]["type"] == "Polygon" and len(round_area["geometry"]["coordinates"][0]) == 1501
    )
    assert inside == [1, 2, 3, 4, 5]


def test_a_person_cannot_save_a_multipolygon(one: TestClient) -> None:
    ring = _box_ring(*BOX)
    r = one.post(
        "/api/saved-areas",
        json={"name": _name("Multi"), "geometry": {"type": "MultiPolygon", "coordinates": [[ring]]}},
        headers=_csrf(one),
    )
    assert r.status_code == 422, r.text

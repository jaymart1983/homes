"""A new Saved Area drives the data pulls (owner, 2026-11-18): scout.core.area_coverage.

Set SCOUT_TEST_PG_URL to run the tests (see conftest.py). The app connects as scout_app.

Checks:
- An area inside a collection area adds no pull ("covered") and shows "ready".
- An area outside adds a collection area (kind custom), one search tile for each 10 x 10 km cell, and one
  queued listing run. The preview gives the same searches a day before the save.
- An area inside that new collection area adds no pull. A delete of the first area turns its tiles off,
  and the second area then gets its own pull.
- A very large area adds no pull (too_large). The budget guard refuses tiles over the search share.
"""

from __future__ import annotations

from collections.abc import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient

from scout.core import area_coverage
from tests.app.test_saved_areas_db import _create, _csrf, _name, _person


@pytest.fixture(scope="module")
def one(db_settings, database: dict) -> Iterator[TestClient]:  # type: ignore[no-untyped-def]
    yield from _person(db_settings, database)


def _poly(w: float, s: float, e: float, n: float) -> dict:
    return {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}


@pytest.fixture(scope="module")
def boise_collect(database: dict) -> None:
    """A collection area around the seed listings of Boise, as the Ada County area of the seed file."""
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        conn.execute(
            """
            INSERT INTO core.area (slug, name, kind, region, geom, collect, source_id, created_by, updated_by)
            VALUES ('id-ada-county', 'Test Ada', 'county', 'boise',
                    ST_Multi(ST_MakeEnvelope(-116.5, 43.4, -115.9, 43.9, 4326))::geography, true,
                    (SELECT id FROM core.source WHERE slug = 'user'), 'test', 'test')
            ON CONFLICT (slug) DO NOTHING
            """,
        )


def _rows(database: dict, query: str, *args: object) -> list[tuple]:
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        return conn.execute(query, args).fetchall()  # type: ignore[arg-type]


def test_an_area_inside_the_coverage_adds_no_pull(one: TestClient, boise_collect: None) -> None:
    shape = _poly(-116.25, 43.55, -116.15, 43.65)
    r = one.post("/api/saved-areas/coverage", json={"geometry": shape}, headers=_csrf(one))
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "covered" and r.json()["searches_per_day"] == 0
    area = _create(one, name=_name("Inside"), geometry=shape)
    assert area["coverage"] == {
        "state": "covered",
        "searches_per_day": 0,
        "note": None,
        "data": "ready",
        "parcels": True,
    }


def test_a_new_area_adds_tiles_and_a_run_and_a_delete_removes_them(
    one: TestClient, database: dict, boise_collect: None
) -> None:
    # About 17 x 11 km in Utah, far from each collection area: 2 x 2 tiles.
    shape = _poly(-111.3, 40.9, -111.1, 41.0)
    preview = one.post("/api/saved-areas/coverage", json={"geometry": shape}, headers=_csrf(one)).json()
    assert preview["state"] == "added" and preview["searches_per_day"] == 4
    first = _create(one, name=_name("Far"), geometry=shape)
    assert first["coverage"]["state"] == "added" and first["coverage"]["searches_per_day"] == 4
    assert first["coverage"]["data"] == "loading"
    (cov,) = _rows(database, "SELECT coverage_area_id FROM core.saved_area WHERE id = %s", first["id"])
    area_id = cov[0]
    assert _rows(database, "SELECT kind, region, collect, slug FROM core.area WHERE id = %s", area_id) == [
        ("custom", "utah", True, f"zz-saved-{first['id']}")
    ]
    parts = _rows(
        database,
        "SELECT label, enabled, jsonb_array_length(query -> 'polygon') >= 4 FROM jobs.search_part"
        " WHERE area_id = %s ORDER BY label",
        area_id,
    )
    assert [p[0] for p in parts] == [f"zz-saved-{first['id']}-t0{i}" for i in range(1, 5)]
    assert all(p[1] and p[2] for p in parts)
    jobs = _rows(
        database,
        "SELECT task_name, args ->> 'connector', (args ->> 'area_id')::int FROM jobs.procrastinate_jobs"
        " WHERE queueing_lock = %s AND status = 'todo'",
        f"run:realtyapi-redfin:{area_id}",
    )
    assert jobs == [("scout:connector.run", "realtyapi-redfin", area_id)]
    # The Overture places load of the new region is queued too.
    places = _rows(
        database,
        "SELECT args ->> 'connector', args -> 'params' -> 'regions' ->> 0 FROM jobs.procrastinate_jobs"
        " WHERE queueing_lock = %s AND status = 'todo'",
        f"run:overture-places:saved-{area_id}",
    )
    assert places == [("overture-places", f"saved-{area_id}")]
    # The area is outside the parcel counties.
    assert first["coverage"]["parcels"] is False

    # A second area inside the first one adds no pull.
    inner = _create(one, name=_name("Inner"), geometry=_poly(-111.25, 40.92, -111.2, 40.96))
    assert inner["coverage"]["state"] == "covered"

    # A delete of the first area turns its pull off. The second area then gets its own pull.
    r = one.delete(f"/api/saved-areas/{first['id']}", headers=_csrf(one))
    assert r.status_code == 204, r.text
    assert _rows(database, "SELECT bool_or(enabled) FROM jobs.search_part WHERE area_id = %s", area_id) == [
        (False,)
    ]
    assert _rows(database, "SELECT collect FROM core.area WHERE id = %s", area_id) == [(False,)]
    areas = {a["id"]: a for a in one.get("/api/saved-areas").json()["areas"]}
    assert areas[inner["id"]]["coverage"]["state"] == "added"
    assert areas[inner["id"]]["coverage"]["searches_per_day"] == 1


def test_a_very_large_area_adds_no_pull(one: TestClient) -> None:
    area = _create(one, name=_name("Huge"), geometry=_poly(-113.5, 38.5, -111.5, 40.5))
    assert area["coverage"]["state"] == "too_large" and area["coverage"]["data"] == "none"
    assert "searches a day" in area["coverage"]["note"]


def test_the_budget_guard() -> None:
    fits = area_coverage.budget_note(
        parts_now=17, new=4, credits_per_request=1, daily_limit=200, monthly_cap=9000
    )
    assert fits is None
    daily = area_coverage.budget_note(
        parts_now=17, new=4, credits_per_request=2, daily_limit=60, monthly_cap=None
    )
    assert daily and "daily" in daily
    monthly = area_coverage.budget_note(
        parts_now=17, new=4, credits_per_request=1, daily_limit=None, monthly_cap=1000
    )
    assert monthly and "month" in monthly


def test_the_grid_covers_the_box_with_equal_tiles() -> None:
    tiles = area_coverage.grid(-111.6, 40.5, -111.4, 40.6)
    assert len(tiles) == 4
    assert tiles[0][0] == -111.6 and tiles[-1][2] == -111.4 and tiles[-1][3] == 40.6
    assert len(area_coverage.grid(0, 0, 0.05, 0.05)) == 1

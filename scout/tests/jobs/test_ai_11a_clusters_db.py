"""AI-11a: the cluster function core.amenity_clusters(), the stored clusters and the recompute job.

The tests run only when SCOUT_TEST_PG_URL is set (see tests/jobs/conftest.py).
scout/ops/ci/clusters.sh starts an empty postgis/postgis:16-3.6 server and sets the variable.
The job sends no request. The recompute runs through the real framework (execute_run) as scout_worker.

Each fixture point is an offset in meters (EPSG 5070) from a center inside one rule area.
Thus the distances of the tests are exact in the units of the function.

Acceptance checks of subsystem-area-intel.md row AI-11a:
- Density fixture: 4 open places at the corners of an 80 m square. buffer_acres is 65.3 (240 m),
  30.9 (150 m) and 22.2 (120 m), each within 2 %. Density mode with 3 units for each acre:
  units = 6 x buffer_acres give 1 cluster, units = 1.5 x buffer_acres give 0.
  1 place marked closed and p_min_count = 4 give 0 clusters.
- "Your rule" fixture: 1 home at 0.9 x eps outside the hull gives 1 cluster. 1 home at 1.2 x eps gives 0.
  Mode off with 0 homes gives 1 cluster.
- A rule with area distances over Salt Lake City and Lehi stores 2 rows without a key error.
- Saved rules recompute after a load.
- A listing 300 m from a stored cluster shows in core.listing_cluster.
PLAN.md section 7.4: a place with review_state unreviewed is not in a cluster.
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Awaitable, Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row

from scout.core import clusters as cl
from scout.ingest.registry import get_connector
from scout.ingest.runner import RunResult, execute_run
from scout.jobs import cluster_recompute as job
from scout.jobs.kinds import get_schedule_kind
from tests.jobs import fakes
from tests.jobs.conftest import CLEAN_SQL, database  # noqa: F401

AREA_SEED = Path(__file__).resolve().parents[2] / "db" / "seeds" / "areas.sql"
APP_PASSWORD = "ai11a-app-role-test"

#: Centers (lon, lat) inside the four rule areas, and the block distance of each area.
SLC = (-111.8653, 40.7503)  # 9th and 9th, Salt Lake City: 240 m
UNION = (-111.8722, 40.6205)  # Fort Union area, other Salt Lake County cities: 150 m
LEHI = (-111.8493, 40.3877)  # Lehi Main Street: 150 m
BOISE = (-116.2030, 43.6297)  # Hyde Park, Boise: 120 m
OUTSIDE = (-112.0260, 41.2230)  # Ogden: outside each rule area
BLOCK = {SLC: 240.0, UNION: 150.0, LEHI: 150.0, BOISE: 120.0}
RULE_SLUG = {
    SLC: "ut-rule-salt-lake-city",
    UNION: "ut-rule-salt-lake-county-other",
    LEHI: "ut-rule-lehi",
    BOISE: "id-rule-ada-county",
}
SQUARE = ((-40.0, -40.0), (40.0, -40.0), (40.0, 40.0), (-40.0, 40.0))
ACRE_M2 = 4046.8564

CLEAN_CLUSTER_SQL = """
DELETE FROM core.cluster_rule WHERE created_by <> 'migration:ai-11a';
DELETE FROM core.amenity_cluster;
DELETE FROM core.cluster_rule_state;
DELETE FROM core.parcel_point;
DELETE FROM core.listing;
UPDATE core.place SET duplicate_of = NULL WHERE duplicate_of IS NOT NULL;
DELETE FROM core.place;
"""


@pytest.fixture
def db(database: dict[str, str]) -> Iterator[dict[str, str]]:  # noqa: F811
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        conn.execute(AREA_SEED.read_text(encoding="utf-8"))  # type: ignore[arg-type]
        conn.execute(CLEAN_CLUSTER_SQL)  # type: ignore[arg-type]
        conn.execute(CLEAN_SQL)  # type: ignore[arg-type]
        conn.execute(sql.SQL("ALTER ROLE scout_app LOGIN PASSWORD {}").format(sql.Literal(APP_PASSWORD)))
    fakes.reset()
    try:
        yield database
    finally:
        with psycopg.connect(database["dsn"], autocommit=True) as conn:
            conn.execute(CLEAN_CLUSTER_SQL)  # type: ignore[arg-type]


@pytest.fixture
def su(db: dict[str, str]) -> Iterator[psycopg.Connection]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        yield conn


# ------------------------------------------------------------------------------------------ helpers

_POINT_M = """
ST_Translate(ST_Transform(ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326), 5070), %(dx)s, %(dy)s)
"""


def add_place(
    conn: psycopg.Connection,
    center: tuple[float, float],
    dx: float,
    dy: float,
    *,
    category: str = "restaurant",
    name: str | None = None,
    **cols: Any,
) -> int:
    """Insert one open place at an offset in meters from the center. Return its id."""
    values: dict[str, Any] = {"status_overture": "open", **cols}
    names = sql.SQL(", ").join(sql.Identifier(k) for k in values)
    marks = sql.SQL(", ").join(sql.Placeholder(k) for k in values)
    query = sql.SQL(
        """
        INSERT INTO core.place (category, name, geom, source_id, created_by, updated_by, {names})
        SELECT %(category)s, %(name)s, ST_Transform({point}, 4326)::geography,
               (SELECT id FROM core.source WHERE slug = 'overture'), 'test:ai-11a', 'test:ai-11a', {marks}
        RETURNING id
        """
    ).format(names=names, marks=marks, point=sql.SQL(_POINT_M))
    row = conn.execute(
        query,
        {
            "category": category,
            "name": name or f"Place {dx:.0f} {dy:.0f}",
            "lon": center[0],
            "lat": center[1],
            "dx": dx,
            "dy": dy,
            **values,
        },
    ).fetchone()
    assert row is not None
    return int(row[0])


def add_square(conn: psycopg.Connection, center: tuple[float, float], **cols: Any) -> list[int]:
    """Insert 4 open places at the corners of an 80 m square (diagonal 113 m)."""
    return [add_place(conn, center, dx, dy, **cols) for dx, dy in SQUARE]


_HOME_NO = iter(range(1, 10_000_000))


def add_home(
    conn: psycopg.Connection,
    center: tuple[float, float],
    dx: float,
    dy: float,
    units: float = 1.0,
    *,
    is_res: bool = True,
) -> None:
    """Insert one parcel point at an offset in meters from the center."""
    conn.execute(
        sql.SQL(
            """
            INSERT INTO core.parcel_point (county_fips, apn_norm, is_res, units, geom_m, as_of, source_id)
            SELECT '49035', %(apn)s, %(is_res)s, %(units)s, {point}, DATE '2026-11-01',
                   (SELECT id FROM core.source WHERE slug = 'slco-res-units')
            """
        ).format(point=sql.SQL(_POINT_M)),
        {
            "apn": f"T{next(_HOME_NO):09d}",
            "is_res": is_res,
            "units": units,
            "lon": center[0],
            "lat": center[1],
            "dx": dx,
            "dy": dy,
        },
    )


def add_listing(conn: psycopg.Connection, center: tuple[float, float], dx: float, dy: float) -> int:
    row = conn.execute(
        sql.SQL(
            """
            INSERT INTO core.listing
                   (address_line, address_key, geom, status, source_id, created_by, updated_by)
            SELECT %(addr)s, %(addr)s, ST_Transform({point}, 4326)::geography, 'active',
                   (SELECT id FROM core.source WHERE slug = 'realtyapi-redfin'), 'test:ai-11a', 'test:ai-11a'
            RETURNING id
            """
        ).format(point=sql.SQL(_POINT_M)),
        {"addr": f"listing {dx:.0f} {dy:.0f}", "lon": center[0], "lat": center[1], "dx": dx, "dy": dy},
    ).fetchone()
    assert row is not None
    return int(row[0])


def add_rule(conn: psycopg.Connection, name: str = "Test rule", **cols: Any) -> int:
    values: dict[str, Any] = {
        "name": name,
        "intent": "live_near",
        "color": "#2E7D32",
        "categories": list(cl.YOUR_RULE.categories),
        "min_count": 3,
        "created_by": "test:ai-11a",
        **cols,
    }
    query = sql.SQL("INSERT INTO core.cluster_rule ({}) VALUES ({}) RETURNING id").format(
        sql.SQL(", ").join(sql.Identifier(k) for k in values),
        sql.SQL(", ").join(sql.Placeholder(k) for k in values),
    )
    row = conn.execute(query, values).fetchone()
    assert row is not None
    return int(row[0])


def area_id(conn: psycopg.Connection, center: tuple[float, float]) -> int:
    row = conn.execute("SELECT id FROM core.area WHERE slug = %s", (RULE_SLUG[center],)).fetchone()
    assert row is not None
    return int(row[0])


def find(conn: psycopg.Connection, **params: Any) -> list[dict[str, Any]]:
    """Call core.amenity_clusters() with named arguments. No argument gives "Your rule"."""
    args = sql.SQL(", ").join(
        sql.SQL("{} => {}").format(sql.Identifier(k), sql.Placeholder(k)) for k in params
    )
    query = sql.SQL(
        "SELECT c.*, ST_Area(c.shape_m) AS shape_area, ST_SRID(c.shape_m) AS srid_m, "
        "ST_SRID(c.shape) AS srid, ST_IsValid(c.shape_m) AS valid, GeometryType(c.shape_m) AS gtype "
        "FROM core.amenity_clusters({}) c"
    ).format(args)
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(query, params)
        return list(cur.fetchall())


async def _with_conn(dsn: str, fn: Callable[[psycopg.AsyncConnection], Awaitable[Any]]) -> Any:
    async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
        return await fn(conn)


def with_conn(dsn: str, fn: Callable[[psycopg.AsyncConnection], Awaitable[Any]]) -> Any:
    return asyncio.run(_with_conn(dsn, fn))


async def _run(dsn: str, params: Mapping[str, Any] | None) -> RunResult:
    pool = fakes.worker_pool(dsn)
    await pool.open(wait=True, timeout=30)
    try:
        return await execute_run(
            pool, get_connector(job.CONNECTOR_KEY), params=params, requested_by="test:ai-11a"
        )
    finally:
        await pool.close()


def run_job(db: Mapping[str, str], params: Mapping[str, Any] | None = None) -> RunResult:
    """Run the recompute job through the framework as scout_worker."""
    result = asyncio.run(_run(db["worker"], params))
    assert result.outcome == "ok", result.error
    assert result.requests_made == 0
    return result


def stored(conn: psycopg.Connection, rule_id: int) -> list[dict[str, Any]]:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT c.*, (SELECT array_agg(p.place_id ORDER BY p.place_id) FROM core.amenity_cluster_place p
                          WHERE (p.rule_id, p.part_key, p.cluster_no) = (c.rule_id, c.part_key, c.cluster_no))
                        AS place_ids
              FROM core.amenity_cluster c WHERE c.rule_id = %s ORDER BY c.part_key, c.cluster_no
            """,
            (rule_id,),
        )
        return list(cur.fetchall())


def state(conn: psycopg.Connection, rule_id: int) -> dict[str, Any] | None:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT * FROM core.cluster_rule_state WHERE rule_id = %s", (rule_id,))
        return cur.fetchone()


def app_dsn(db: Mapping[str, str]) -> str:
    params = conninfo_to_dict(db["dsn"])
    return make_conninfo(**{**params, "user": "scout_app", "password": APP_PASSWORD})


# ------------------------------------------------------------------------- density fixture (function)

EXPECTED_ACRES = {240.0: 65.3, 150.0: 30.9, 120.0: 22.2}


@pytest.mark.parametrize("eps", [240.0, 150.0, 120.0])
def test_buffer_acres_of_the_80_m_square(su: psycopg.Connection, eps: float) -> None:
    ids = add_square(su, SLC)
    rows = find(su, p_eps_m=eps, p_res_mode="off")
    assert len(rows) == 1
    row = rows[0]
    assert row["n_places"] == 4 and row["n_restaurant"] == 4
    assert row["place_ids"] == sorted(ids)
    assert row["buffer_acres"] == pytest.approx(EXPECTED_ACRES[eps], rel=0.02)
    assert row["res_units"] == 0 and row["units_per_acre"] == 0
    # A distance for all areas makes the region the partition.
    assert row["part_key"] == "utah" and row["cluster_no"] == 0
    # Map footprint: the hull plus half the cluster distance.
    half = eps / 2
    assert row["shape_area"] == pytest.approx(80 * 80 + 4 * 80 * half + math.pi * half * half, rel=0.02)
    assert row["valid"] and row["gtype"] == "POLYGON"
    assert (row["srid_m"], row["srid"]) == (5070, 4326)


@pytest.mark.parametrize("eps", [240.0, 150.0, 120.0])
def test_density_mode_needs_3_units_for_each_acre(su: psycopg.Connection, eps: float) -> None:
    add_square(su, SLC)
    acres = find(su, p_eps_m=eps, p_res_mode="off")[0]["buffer_acres"]
    # Homes inside the hull: 1.5 units for each acre fail the test.
    add_home(su, SLC, 0, 0, units=1.5 * acres)
    density = {"p_eps_m": eps, "p_res_mode": "density", "p_min_units_acre": 3}
    assert find(su, **density) == []
    off = find(su, p_eps_m=eps, p_res_mode="off")[0]
    assert off["units_per_acre"] == pytest.approx(1.5, rel=1e-4)
    # 6 units for each acre pass it.
    add_home(su, SLC, 10, -10, units=4.5 * acres)
    rows = find(su, **density)
    assert len(rows) == 1
    assert rows[0]["res_units"] == pytest.approx(6 * acres, rel=1e-4)
    assert rows[0]["units_per_acre"] == pytest.approx(6.0, rel=1e-4)
    # A parcel that is not residential adds no unit.
    add_home(su, SLC, 5, 5, units=1000, is_res=False)
    assert find(su, **density)[0]["res_units"] == pytest.approx(6 * acres, rel=1e-4)


@pytest.mark.parametrize("closed", ["user", "osm", "overture"])
def test_one_closed_place_and_min_count_4_give_no_cluster(su: psycopg.Connection, closed: str) -> None:
    ids = add_square(su, SLC)
    add_home(su, SLC, 0, 0, units=500)
    density = {"p_min_count": 4, "p_eps_m": 240.0, "p_res_mode": "density", "p_min_units_acre": 3}
    assert len(find(su, **density)) == 1
    if closed == "user":
        su.execute(
            "UPDATE core.place SET status_user = 'closed', status_user_by = 'user:1', status_user_at = now() "
            "WHERE id = %s",
            (ids[0],),
        )
    elif closed == "osm":
        su.execute("UPDATE core.place SET status_osm = 'closed' WHERE id = %s", (ids[0],))
    else:
        su.execute("UPDATE core.place SET status_overture = 'permanently_closed' WHERE id = %s", (ids[0],))
    assert find(su, **density) == []
    # 3 open places stay. "Your rule" (3 or more) still finds them.
    rows = find(su)
    assert len(rows) == 1 and rows[0]["place_ids"] == sorted(ids[1:])


# ---------------------------------------------------------------------------------- "Your rule" fixture


@pytest.mark.parametrize("center", [SLC, UNION, LEHI, BOISE])
def test_your_rule_home_within_one_block(su: psycopg.Connection, center: tuple[float, float]) -> None:
    eps = BLOCK[center]
    ids = add_square(su, center)
    # No argument: "Your rule". Count mode, 1 home, the block distance of the rule area.
    assert find(su) == []
    # Mode off with 0 homes gives 1 cluster.
    off = find(su, p_res_mode="off")
    assert len(off) == 1 and off[0]["place_ids"] == sorted(ids)
    assert off[0]["part_key"] == f"a{area_id(su, center)}"
    assert off[0]["buffer_acres"] == pytest.approx(EXPECTED_ACRES[eps], rel=0.02)
    # 1 home at 1.2 x eps outside the hull gives 0.
    add_home(su, center, 40 + 1.2 * eps, 0)
    assert find(su) == []
    # 1 home at 0.9 x eps outside the hull gives 1 cluster.
    add_home(su, center, 0, -(40 + 0.9 * eps))
    rows = find(su)
    assert len(rows) == 1
    assert rows[0]["res_units"] == 1 and rows[0]["n_places"] == 4
    # A longer residential distance also finds the first home.
    assert find(su, p_res_dist_m=1.3 * eps)[0]["res_units"] == 2
    # A shorter residential distance finds no home.
    assert find(su, p_res_dist_m=0.5 * eps) == []
    # 2 homes are necessary: only the longer distance passes.
    assert find(su, p_min_res_units=2) == []
    assert len(find(su, p_min_res_units=2, p_res_dist_m=1.3 * eps)) == 1


def test_block_distance_of_each_area_joins_the_places(su: psycopg.Connection) -> None:
    """3 places in a line, 200 m apart: 1 block in Salt Lake City (240 m), not in Lehi (150 m)."""
    for center in (SLC, LEHI):
        for i in range(3):
            add_place(su, center, 200.0 * i, 0)
    rows = find(su, p_res_mode="off")
    assert [r["part_key"] for r in rows] == [f"a{area_id(su, SLC)}"]
    # The hull is a line. The footprint is still a valid polygon.
    assert rows[0]["valid"] and rows[0]["gtype"] == "POLYGON"
    assert rows[0]["shape_area"] == pytest.approx(400 * 240 + math.pi * 120 * 120, rel=0.02)
    # One distance for all areas: the two areas are one partition, with one cluster for each group.
    rows = find(su, p_eps_m=205.0, p_res_mode="off")
    assert sorted((r["part_key"], r["n_places"]) for r in rows) == [("utah", 3), ("utah", 3)]
    assert sorted(r["cluster_no"] for r in rows) == [0, 1]


def test_min_count_counts_the_place_itself(su: psycopg.Connection) -> None:
    """DBSCAN: a place is a core point when min_count places (itself included) are within the distance."""
    a = add_place(su, SLC, 0, 0)
    b = add_place(su, SLC, 100, 0)
    assert find(su, p_res_mode="off") == []
    assert len(find(su, p_res_mode="off", p_min_count=2)) == 1
    c = add_place(su, SLC, 200, 0)
    # A chain: the end places are within 240 m of the center place.
    d = add_place(su, SLC, 430, 0)
    rows = find(su, p_res_mode="off")
    assert len(rows) == 1 and rows[0]["place_ids"] == [a, b, c, d]
    # A place 250 m from the end of the chain is not in the cluster.
    add_place(su, SLC, 680, 0)
    assert find(su, p_res_mode="off")[0]["place_ids"] == [a, b, c, d]


def test_places_at_one_point_show_as_a_circle(su: psycopg.Connection) -> None:
    for i in range(3):
        add_place(su, BOISE, 0, 0, name=f"Mall place {i}")
    rows = find(su, p_res_mode="off")
    assert len(rows) == 1 and rows[0]["valid"] and rows[0]["gtype"] == "POLYGON"
    assert rows[0]["shape_area"] == pytest.approx(math.pi * 60 * 60, rel=0.02)
    assert rows[0]["buffer_acres"] == pytest.approx(math.pi * 120 * 120 / ACRE_M2, rel=0.02)


# ------------------------------------------------------------------------------------------- filters


def test_input_filters(su: psycopg.Connection) -> None:
    ids = add_square(su, SLC)
    add_home(su, SLC, 0, 0)
    base = sorted(ids)
    assert find(su)[0]["place_ids"] == base
    # Each of these places is near the square, but it is not in the cluster input.
    add_place(su, SLC, 0, 0, name="Hidden duplicate", hidden_at="2026-11-01T00:00:00Z", hidden_by="test")
    add_place(su, SLC, 5, 0, name="Not reviewed", review_state="unreviewed")
    add_place(su, SLC, 0, 5, name="Other category", category="grocery")
    add_place(su, SLC, 5, 5, name="Closed", status_overture="permanently_closed")
    add_place(su, SLC, 5, 5, name="Gone", status_overture="gone")
    unknown = add_place(su, SLC, -5, 0, name="Unknown status", status_overture=None)
    assert find(su)[0]["place_ids"] == base
    # "Open and unknown" adds the place with no status vote and the gone place. A closed place stays out.
    rows = find(su, p_include_unknown=True)
    assert unknown in rows[0]["place_ids"] and rows[0]["n_places"] == 6
    # A category list selects the categories.
    assert find(su, p_categories=["coffee"]) == []
    assert find(su, p_categories=["grocery", "restaurant"])[0]["n_places"] == 5


def test_no_chains_removes_places_with_a_brand(su: psycopg.Connection) -> None:
    ids = add_square(su, SLC)
    add_home(su, SLC, 0, 0)
    su.execute("UPDATE core.place SET brand = 'Starbucks' WHERE id = ANY(%s)", (ids[:2],))
    assert find(su)[0]["n_places"] == 4
    assert find(su, p_exclude_chains=True) == []
    assert find(su, p_exclude_chains=True, p_min_count=2)[0]["place_ids"] == sorted(ids[2:])


def test_category_counts_and_groups(su: psycopg.Connection) -> None:
    cats = ["restaurant", "fast_food", "coffee", "wine_bar", "winery", "brewery", "restaurant"]
    for i, cat in enumerate(cats):
        add_place(su, UNION, 20.0 * i, 0, category=cat)
    add_home(su, UNION, 0, 10)
    row = find(su)[0]
    assert row["n_places"] == 7
    assert (row["n_restaurant"], row["n_fast_food"], row["n_coffee"], row["n_wine"], row["n_brewery"]) == (
        2,
        1,
        1,
        2,
        1,
    )


def test_region_and_places_outside_the_rule_areas(su: psycopg.Connection) -> None:
    add_square(su, SLC)
    add_square(su, BOISE)
    outside = add_square(su, OUTSIDE)
    assert su.execute(
        "SELECT count(*) FROM core.place WHERE id = ANY(%s) AND rule_area_id IS NULL", (outside,)
    ).fetchone() == (4,)
    rows = find(su, p_res_mode="off")
    assert sorted(r["part_key"] for r in rows) == sorted([f"a{area_id(su, SLC)}", f"a{area_id(su, BOISE)}"])
    assert [r["part_key"] for r in find(su, p_res_mode="off", p_region="boise")] == [f"a{area_id(su, BOISE)}"]
    assert [r["part_key"] for r in find(su, p_res_mode="off", p_region="utah")] == [f"a{area_id(su, SLC)}"]
    rows = find(su, p_res_mode="off", p_eps_m=100.0)
    assert sorted(r["part_key"] for r in rows) == ["boise", "utah"]
    assert [r["cluster_no"] for r in rows] == [0, 0]


def test_the_result_is_repeatable_and_largest_first(su: psycopg.Connection) -> None:
    add_square(su, SLC)
    for i in range(6):
        add_place(su, SLC, 2000 + 30.0 * i, 0)
    add_square(su, LEHI)
    first = find(su, p_res_mode="off")
    assert [r["n_places"] for r in first] == [6, 4, 4]
    for _ in range(3):
        again = find(su, p_res_mode="off")
        assert [(r["part_key"], r["cluster_no"], r["place_ids"]) for r in again] == [
            (r["part_key"], r["cluster_no"], r["place_ids"]) for r in first
        ]


def test_an_unknown_mode_is_an_error(su: psycopg.Connection) -> None:
    add_square(su, SLC)
    with pytest.raises(psycopg.errors.RaiseException, match="p_res_mode"):
        find(su, p_res_mode="maybe")
    with pytest.raises(psycopg.errors.RaiseException, match="p_min_count"):
        find(su, p_min_count=1)
    with pytest.raises(psycopg.errors.RaiseException, match="p_eps_m"):
        find(su, p_eps_m=0)


# ----------------------------------------------------------------------------------- Python interface


def test_find_clusters_reads_the_function_as_the_app_role(db: dict[str, str], su: psycopg.Connection) -> None:
    ids = add_square(su, LEHI, category="coffee")
    add_home(su, LEHI, 0, 0, units=3)
    rows = with_conn(app_dsn(db), lambda conn: cl.find_clusters(conn, cl.YOUR_RULE))
    assert len(rows) == 1
    c = rows[0]
    assert (c.part_key, c.cluster_no, c.n_places) == (f"a{area_id(su, LEHI)}", 0, 4)
    assert c.place_ids == tuple(sorted(ids))
    assert c.counts == {"restaurant": 0, "fast_food": 0, "coffee": 4, "wine": 0, "brewery": 0}
    assert c.res_units == 3 and c.buffer_acres == pytest.approx(30.9, rel=0.02)
    # "Suggested": 4 or more places, no chains, 3 units for each acre. 3 units in 30.9 acres fail.
    assert with_conn(app_dsn(db), lambda conn: cl.find_clusters(conn, cl.SUGGESTED)) == []
    # The app role cannot write a stored cluster.
    with psycopg.connect(app_dsn(db), autocommit=True) as app:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            app.execute("DELETE FROM core.amenity_cluster")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            app.execute("DELETE FROM core.cluster_rule_state")
        assert app.execute("SELECT count(*) FROM core.listing_cluster").fetchone() == (0,)


def test_preset_rules_are_seeded(su: psycopg.Connection) -> None:
    with su.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT * FROM core.cluster_rule WHERE created_by = 'migration:ai-11a' ORDER BY id")
        rows = list(cur.fetchall())
    assert [r["name"] for r in rows] == ["Your rule", "Suggested"]
    for row, preset in zip(rows, (cl.YOUR_RULE, cl.SUGGESTED), strict=True):
        assert cl.ClusterParams.from_rule(row) == preset
        assert row["intent"] == "live_near"
    yours, suggested = rows
    assert set(yours["categories"]) == {"restaurant", "fast_food", "coffee", "wine_bar", "winery", "brewery"}
    assert (yours["min_count"], yours["eps_m"], yours["res_mode"], yours["min_res_units"]) == (
        3,
        None,
        "count",
        1,
    )
    assert not yours["exclude_chains"] and not yours["include_unknown"] and yours["res_dist_m"] is None
    assert "fast_food" not in suggested["categories"]
    assert (suggested["min_count"], suggested["eps_m"], suggested["res_mode"]) == (4, None, "density")
    assert suggested["exclude_chains"] and suggested["min_units_acre"] == 3


# -------------------------------------------------------------------------------- recompute and store


def test_rule_over_two_areas_stores_two_rows(db: dict[str, str], su: psycopg.Connection) -> None:
    slc_ids = add_square(su, SLC)
    lehi_ids = add_square(su, LEHI, category="brewery")
    add_home(su, SLC, 0, 0, units=12)
    add_home(su, LEHI, 0, 0, units=2)
    rule = add_rule(su, "Two areas")
    run_job(db)
    rows = stored(su, rule)
    # Each partition starts at cluster number 0. The key holds the partition, so no key error occurs.
    assert [(r["part_key"], r["cluster_no"]) for r in rows] == sorted(
        [(f"a{area_id(su, SLC)}", 0), (f"a{area_id(su, LEHI)}", 0)]
    )
    by_part = {r["part_key"]: r for r in rows}
    slc, lehi = by_part[f"a{area_id(su, SLC)}"], by_part[f"a{area_id(su, LEHI)}"]
    assert slc["place_ids"] == sorted(slc_ids) and lehi["place_ids"] == sorted(lehi_ids)
    assert slc["counts"] == {"restaurant": 4, "fast_food": 0, "coffee": 0, "wine": 0, "brewery": 0}
    assert lehi["counts"] == {"restaurant": 0, "fast_food": 0, "coffee": 0, "wine": 0, "brewery": 4}
    assert (slc["n_places"], slc["res_units"], lehi["res_units"]) == (4, 12, 2)
    assert slc["units_per_acre"] == pytest.approx(12 / 65.3, rel=0.02)
    assert lehi["units_per_acre"] == pytest.approx(2 / 30.9, rel=0.02)
    row = su.execute(
        "SELECT ST_SRID(geom_m), ST_SRID(geom::geometry), ST_Area(geom_m), ST_Area(geom) "
        "FROM core.amenity_cluster WHERE rule_id = %s AND part_key = %s",
        (rule, slc["part_key"]),
    ).fetchone()
    assert row is not None and (row[0], row[1]) == (5070, 4326)
    assert row[2] == pytest.approx(80 * 80 + 4 * 80 * 120 + math.pi * 120 * 120, rel=0.02)
    # The WGS 84 shape has the same area on the ground, within the distortion of the projection.
    assert row[3] == pytest.approx(row[2], rel=0.01)
    st = state(su, rule)
    assert st is not None and (st["n_clusters"], st["n_places"]) == (2, 8)
    assert st["computed_at"] == slc["computed_at"] == lehi["computed_at"]
    # The two seeded presets have a state row too.
    assert su.execute("SELECT count(*) FROM core.cluster_rule_state").fetchone() == (3,)


def test_saved_rules_recompute_after_a_load_only(db: dict[str, str], su: psycopg.Connection) -> None:
    ids = add_square(su, SLC)
    add_home(su, SLC, 0, 0)
    rule = add_rule(su, "After a load")
    first = run_job(db)
    assert first.counters.rows_updated == 3  # the test rule and the two presets
    st1 = state(su, rule)
    assert st1 is not None and st1["n_clusters"] == 1
    # No input change: the job writes nothing.
    second = run_job(db)
    assert second.counters.rows_updated == 0
    assert state(su, rule) == st1
    # A places load adds a place: each rule with the category gets new clusters.
    new = add_place(su, SLC, 0, 0, name="New place", category="coffee")
    third = run_job(db)
    assert third.counters.rows_updated == 3
    st3 = state(su, rule)
    assert (
        st3 is not None and st3["computed_at"] > st1["computed_at"] and st3["input_hash"] != st1["input_hash"]
    )
    assert stored(su, rule)[0]["place_ids"] == sorted([*ids, new])
    # A person marks 2 places closed: 3 open places stay in the cluster.
    su.execute(
        "UPDATE core.place SET status_user = 'closed', status_user_by = 'user:1', status_user_at = now() "
        "WHERE id = ANY(%s)",
        (ids[:2],),
    )
    run_job(db)
    assert stored(su, rule)[0]["place_ids"] == sorted([*ids[2:], new])
    # The third closed place ends the cluster. The job deletes the stored rows and keeps the state row.
    su.execute(
        "UPDATE core.place SET status_user = 'closed', status_user_by = 'user:1', status_user_at = now() "
        "WHERE id = %s",
        (ids[2],),
    )
    run_job(db)
    assert stored(su, rule) == []
    assert su.execute(
        "SELECT count(*) FROM core.amenity_cluster_place WHERE rule_id = %s", (rule,)
    ).fetchone() == (0,)
    st5 = state(su, rule)
    assert st5 is not None and (st5["n_clusters"], st5["n_places"]) == (0, 0)


def test_other_input_changes_start_a_recompute(db: dict[str, str], su: psycopg.Connection) -> None:
    add_square(su, SLC)
    rule = add_rule(su, "Homes", res_mode="count", min_res_units=1)
    other = add_rule(su, "Coffee only", categories=["coffee"], res_mode="off")
    run_job(db)
    assert stored(su, rule) == []
    hashes = {r: state(su, r)["input_hash"] for r in (rule, other)}  # type: ignore[index]
    # The parcel import adds a home: the rule with a residential test changes.
    add_home(su, SLC, 0, 0)
    run_job(db)
    assert len(stored(su, rule)) == 1
    assert state(su, rule)["input_hash"] != hashes[rule]  # type: ignore[index]
    # A person edits the rule in the UI: only that rule gets new clusters.
    before_other = state(su, other)
    su.execute("UPDATE core.cluster_rule SET min_count = 5, updated_at = now() WHERE id = %s", (rule,))
    result = run_job(db)
    assert result.counters.rows_updated == 1
    assert stored(su, rule) == [] and state(su, other) == before_other
    # A place of another category changes no input of the rule "Coffee only".
    add_place(su, SLC, 500, 500, category="brewery")
    run_job(db)
    assert state(su, other) == before_other
    # The admin changes the block distance of the area: each rule changes.
    su.execute("UPDATE core.area SET block_m = 100 WHERE slug = %s", (RULE_SLUG[SLC],))
    try:
        run_job(db)
        assert state(su, other)["input_hash"] != before_other["input_hash"]  # type: ignore[index]
    finally:
        su.execute("UPDATE core.area SET block_m = 240 WHERE slug = %s", (RULE_SLUG[SLC],))
    # The parameter force writes each rule again.
    assert run_job(db, {"force": True}).counters.rows_updated == 4


def test_recompute_one_rule_and_a_deleted_rule(db: dict[str, str], su: psycopg.Connection) -> None:
    add_square(su, BOISE)
    rule = add_rule(su, "Boise", res_mode="off", region="boise", eps_m=120)
    result = with_conn(db["worker"], lambda conn: cl.recompute_rule(conn, rule))
    assert result is not None and (result.n_clusters, result.n_places) == (1, 4)
    assert [r["part_key"] for r in stored(su, rule)] == ["boise"]
    # A rule that does not exist gives None and writes nothing.
    assert with_conn(db["worker"], lambda conn: cl.recompute_rule(conn, 987654)) is None
    # A deleted rule takes its clusters and its state with it.
    su.execute("DELETE FROM core.cluster_rule WHERE id = %s", (rule,))
    assert su.execute("SELECT count(*) FROM core.amenity_cluster").fetchone() == (0,)
    assert state(su, rule) is None


def test_schedule_and_connector(su: psycopg.Connection) -> None:
    connector = get_connector(job.CONNECTOR_KEY)
    assert connector.provider_key is None and connector.source_slug == "scout-clusters"
    entry = get_schedule_kind(job.SCHEDULE_KIND)
    assert entry is not None and entry.connector == job.CONNECTOR_KEY and not entry.reprocess
    # CLEAN_SQL of the fixture empties jobs.schedule. Read the seed row from the migration text.
    up = next(Path(AREA_SEED.parents[1] / "migrations").glob("0500_ai_11a_*.sql")).read_text(encoding="utf-8")
    assert "('clusters.recompute', NULL, NULL, '{}', interval '1 hour', true)" in up
    assert su.execute(
        "SELECT kind, provider_key FROM core.source WHERE slug = 'scout-clusters'"
    ).fetchone() == (
        "import",
        None,
    )


# ------------------------------------------------------------------------------------ listing relation


def test_listing_near_a_stored_cluster(db: dict[str, str], su: psycopg.Connection) -> None:
    add_square(su, SLC)
    rule = add_rule(su, "Listings", res_mode="off")
    # The footprint reaches 40 + 120 = 160 m from the center on each axis.
    inside = add_listing(su, SLC, 10, 10)
    near = add_listing(su, SLC, 160 + 300, 0)
    edge = add_listing(su, SLC, 0, 160 + 790)
    far = add_listing(su, SLC, 0, -(160 + 900))
    run_job(db)
    with psycopg.connect(app_dsn(db), autocommit=True) as app:
        rows = app.execute(
            "SELECT listing_id, part_key, cluster_no, distance_m FROM core.listing_cluster "
            "WHERE rule_id = %s",
            (rule,),
        ).fetchall()
    got = {r[0]: r for r in rows}
    assert set(got) == {inside, near, edge} and far not in got
    assert got[inside][3] == 0
    assert got[near][1:3] == (f"a{area_id(su, SLC)}", 0)
    assert got[near][3] == pytest.approx(300, abs=1.0)
    assert got[edge][3] == pytest.approx(790, abs=1.0)


# -------------------------------------------------------------------------------- measure and report


def test_measure_reports_the_median_of_5_runs(db: dict[str, str], su: psycopg.Connection) -> None:
    add_square(su, SLC)
    result = with_conn(db["worker"], lambda conn: cl.measure(conn, cl.YOUR_RULE.replace(res_mode="off")))
    assert len(result.seconds) == 5 and result.n_clusters == 1 and result.n_places == 4
    assert result.median_s == sorted(result.seconds)[2]
    assert result.input_places == 4


def test_density_report_lists_each_cluster_of_both_presets(
    db: dict[str, str], su: psycopg.Connection
) -> None:
    # 9th and 9th: 4 restaurants and 100 homes. Hyde Park: 4 places, 1 of them a chain, and no home.
    add_square(su, SLC)
    add_home(su, SLC, 0, 0, units=100)
    ids = add_square(su, BOISE, category="coffee")
    su.execute("UPDATE core.place SET brand = 'Chain' WHERE id = %s", (ids[0],))
    text = with_conn(db["worker"], lambda conn: cl.density_report(conn))
    lines = [ln for ln in text.splitlines() if ln.startswith("| ")]
    header, rows = lines[0], lines[1:]
    assert header.startswith("| Area | Preset | Cluster | Places | Homes | Acres | Homes per acre |")
    by_key = {
        (r.split("|")[1].strip(), r.split("|")[2].strip()): [c.strip() for c in r.split("|")[1:-1]]
        for r in rows
    }
    slc_yours = by_key[("9th and 9th", "Your rule")]
    assert slc_yours[3:5] == ["4", "100"] and slc_yours[7] == "yes"
    assert float(slc_yours[6]) == pytest.approx(100 / 65.3, rel=0.03)
    # "Suggested" needs 3 homes for each acre: the cluster shows in the table with the result "no".
    assert by_key[("9th and 9th", "Suggested")][7] == "no"
    # Hyde Park: "Your rule" finds the 4 places, but no home is near them.
    assert by_key[("Hyde Park, Boise", "Your rule")][3:5] == ["4", "0"]
    assert by_key[("Hyde Park, Boise", "Your rule")][7] == "no"
    # "Suggested" has no chains and needs 4 places: no cluster at Hyde Park.
    assert by_key[("Hyde Park, Boise", "Suggested")][2] == "no cluster"
    # Each of the 6 areas shows for both presets.
    assert len({k[0] for k in by_key}) == 6 and len(by_key) >= 12
    assert "not calibrated" in text

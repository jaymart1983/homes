"""AI-13 tests against a real database (set SCOUT_TEST_PG_URL, see conftest.py).

Covered checks of the AI-13 row (subsystem-area-intel.md section 11):
- The place loader trigger works for the roles that write places (scout_worker, scout_app).
- A role that changes a rule area (scout_explorer) does not need UPDATE on core.place.
- The city link seed keeps the verified flag that a person set. A second load changes no row.
- The trigger is fast enough for a full places load (measured, with a generous bound).

scout/db/tests/ai_13_checks.sql has the other database checks. scout/ops/ci/migrations.sh runs it.
"""

from __future__ import annotations

import random
import secrets
import time
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from tests.app.conftest import apply_migrations

SEEDS = Path(__file__).resolve().parents[2] / "db" / "seeds"
# Boxes inside the rule areas: (lon min, lat min, lon max, lat max).
BOXES = [
    (-112.05, 40.55, -111.80, 40.80),  # Salt Lake Valley
    (-111.90, 40.36, -111.82, 40.43),  # Lehi
    (-116.40, 43.55, -116.15, 43.68),  # Boise and Meridian
]


def _load_seed(conn: psycopg.Connection, name: str) -> None:
    # Each seed file has its own BEGIN and COMMIT.
    conn.execute((SEEDS / name).read_text(encoding="utf-8"))  # type: ignore[arg-type]


@pytest.fixture(scope="module")
def db(database: dict) -> Iterator[str]:
    """Make a new database with the migrations and the area and city link seeds. Yield its DSN."""
    params = conninfo_to_dict(database["dsn"])
    admin_params = dict(params)
    admin_params["dbname"] = "postgres"
    name = "ai13_" + secrets.token_hex(4)
    with psycopg.connect(make_conninfo(**admin_params), autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
    params["dbname"] = name
    dsn = make_conninfo(**params)
    try:
        apply_migrations(dsn)
        with psycopg.connect(dsn, autocommit=True) as conn:
            _load_seed(conn, "areas.sql")
            _load_seed(conn, "city_links.sql")
            conn.execute(
                "INSERT INTO core.source (slug, name, kind) VALUES ('user', 'Scout users', 'user')"
                " ON CONFLICT (slug) DO NOTHING"
            )
        yield dsn
    finally:
        with psycopg.connect(make_conninfo(**admin_params), autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def _rule_slug(conn: psycopg.Connection, place_name: str) -> str | None:
    row = conn.execute(
        "SELECT a.slug FROM core.place p LEFT JOIN core.area a ON a.id = p.rule_area_id WHERE p.name = %s",
        (place_name,),
    ).fetchone()
    assert row is not None, place_name
    return row[0]


def _insert_place(conn: psycopg.Connection, name: str, lon: float, lat: float) -> None:
    conn.execute(
        """
        INSERT INTO core.place (category, name, geom, source_id, created_by, updated_by)
        SELECT 'restaurant', %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, id,
               'test:ai13', 'test:ai13'
          FROM core.source WHERE slug = 'user'
        """,
        (name, lon, lat),
    )


@pytest.mark.parametrize("role", ["scout_worker", "scout_app"])
def test_loader_roles_get_the_rule_area(db: str, role: str) -> None:
    with psycopg.connect(db) as conn:
        conn.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role)))
        _insert_place(conn, "ai13 sugar house", -111.8590, 40.7250)
        _insert_place(conn, "ai13 midvale", -111.8955, 40.6110)
        assert _rule_slug(conn, "ai13 sugar house") == "ut-rule-salt-lake-city"
        assert _rule_slug(conn, "ai13 midvale") == "ut-rule-salt-lake-county-other"
        conn.rollback()


def test_explorer_rule_area_change_updates_places(db: str) -> None:
    with psycopg.connect(db) as conn:
        _insert_place(conn, "ai13 meridian", -116.3915, 43.6121)
        assert _rule_slug(conn, "ai13 meridian") == "id-rule-ada-county"
        conn.execute("SET LOCAL ROLE scout_explorer")
        conn.execute(
            """
            UPDATE core.area
               SET geom = ST_Multi(ST_Buffer(ST_SetSRID(ST_MakePoint(-116.2, 43.6), 4326)::geography,
                                             500)::geometry)::geography
             WHERE slug = 'id-rule-ada-county'
            """
        )
        conn.execute("RESET ROLE")
        assert _rule_slug(conn, "ai13 meridian") is None
        conn.rollback()


def test_city_link_seed_keeps_a_person_verified_flag(db: str) -> None:
    with psycopg.connect(db, autocommit=True) as conn:
        key = "(SELECT id FROM core.area WHERE slug = 'ut-lehi')"
        where = f"WHERE kind = 'recorder_search' AND area_id = {key}"
        conn.execute(
            "UPDATE core.city_link SET verified = true, verified_on = DATE '2026-12-01'"
            f" WHERE kind = 'recorder_search' AND area_id = {key}"
        )
        before = conn.execute(
            "SELECT xmin::text, area_id, kind FROM core.city_link ORDER BY area_id, kind"
        ).fetchall()
        _load_seed(conn, "city_links.sql")
        after = conn.execute(
            "SELECT xmin::text, area_id, kind FROM core.city_link ORDER BY area_id, kind"
        ).fetchall()
        # A second load changes no row, also not the row that a person verified.
        assert before == after
        row = conn.execute(f"SELECT verified, verified_on::text FROM core.city_link {where}").fetchone()
        assert row == (True, "2026-12-01")

        # A person changes the URL. The seed puts back its own URL and its own verified flag.
        conn.execute(
            "UPDATE core.city_link SET url = 'https://example.org/other'"
            f" WHERE kind = 'recorder_search' AND area_id = {key}"
        )
        _load_seed(conn, "city_links.sql")
        row = conn.execute(f"SELECT url, verified, verified_on FROM core.city_link {where}").fetchone()
        assert row == ("https://recorder.utahcounty.gov/find-records", False, None)


def test_trigger_speed_for_a_full_load(db: str) -> None:
    rng = random.Random(13)
    points = []
    for i in range(2000):
        x0, y0, x1, y1 = BOXES[i % len(BOXES)]
        points.append((f"ai13 speed {i}", rng.uniform(x0, x1), rng.uniform(y0, y1)))
    with psycopg.connect(db) as conn:
        source_id = conn.execute("SELECT id FROM core.source WHERE slug = 'user'").fetchone()
        assert source_id is not None
        start = time.monotonic()
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO core.place (category, name, geom, source_id, created_by, updated_by)
                VALUES ('restaurant', %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, %s,
                        'test:ai13', 'test:ai13')
                """,
                [(n, x, y, source_id[0]) for n, x, y in points],
            )
        elapsed = time.monotonic() - start
        missing = conn.execute(
            "SELECT count(*) FROM core.place WHERE name LIKE 'ai13 speed %%' AND rule_area_id IS NULL"
        ).fetchone()
        conn.rollback()
    print(f"AI-13: 2000 place inserts with the rule-area trigger took {elapsed:.2f} s.")
    # Design value: a full places load of about 20,000 rows must not take minutes because of the trigger.
    assert elapsed < 60
    # Some random points fall outside the county lines (for example the Great Salt Lake). Most are inside.
    assert missing is not None and missing[0] < 400

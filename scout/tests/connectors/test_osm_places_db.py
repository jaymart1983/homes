"""Database tests of the OSM places connector (work package PLC-02).

The tests run only when SCOUT_TEST_PG_URL is set (see tests/jobs/conftest.py).
scout/ops/ci/osm-places.sh starts an empty postgis/postgis:16-3.6 server and sets the variable.

Each run uses the real egress client (scout.egress.http) with an httpx mock transport. The transport
answers with fixture Overpass JSON, so no request leaves the computer. The tests connect as scout_worker,
so they also prove the grants of the worker role.

Checks of row PLC-02:
- The provider row: gap 30 s, 10 requests each day, off after install. The code stops at 10 requests.
- Lifecycle tags set status_osm. A name match within 60 m merges the OSM place into the Overture place.
- tourism=camp_site merges with the legacy campground rows.
- Campground scope: Utah within 100 miles of Salt Lake County and Lehi, Idaho inside Ada County only.
- The source row has the OSM attribution.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import psycopg
import pytest
from psycopg.rows import dict_row

from scout.connectors import osm_places as osm
from scout.egress.http import EgressHttpClient
from scout.ingest.registry import get_connector
from scout.ingest.runner import RunError, execute_run
from tests.jobs import fakes
from tests.jobs.conftest import CLEAN_SQL, database, superuser, test_sink  # noqa: F401

AREA_SEED = Path(__file__).resolve().parents[2] / "db" / "seeds" / "areas.sql"
OVERTURE = "plc02-overture"

PLC02_CLEAN_SQL = """
DELETE FROM ops.audit_log WHERE table_name = 'core.place';
DELETE FROM core.place;
"""

PLC02_READY_SQL = """
UPDATE ops.setting SET value = 'false', updated_by = 'test' WHERE key = 'egress.global_pause';
UPDATE jobs.provider SET enabled = true, min_gap_ms = 0 WHERE key = 'osm-overpass';
DELETE FROM jobs.egress_host;
"""


@pytest.fixture(scope="module")
def seeded(database: dict[str, str]) -> dict[str, str]:  # noqa: F811
    """Load the area seed and a test source for the Overture rows."""
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        conn.execute(AREA_SEED.read_text(encoding="utf-8"))  # type: ignore[arg-type]
        conn.execute(
            "INSERT INTO core.source (slug, name, kind, trust_rank) VALUES (%s, 'Overture test', 'file', 50) "
            "ON CONFLICT (slug) DO NOTHING",
            (OVERTURE,),
        )
    return database


@pytest.fixture
def db(seeded: dict[str, str]) -> Iterator[dict[str, str]]:
    with psycopg.connect(seeded["dsn"], autocommit=True) as conn:
        conn.execute(PLC02_CLEAN_SQL)  # type: ignore[arg-type]
        conn.execute(CLEAN_SQL)  # type: ignore[arg-type]
        conn.execute(PLC02_READY_SQL)  # type: ignore[arg-type]
    fakes.reset()
    yield seeded


@pytest.fixture
def su(db: dict[str, str]) -> Iterator[psycopg.Connection]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        yield conn


# ------------------------------------------------------------------ fixture data


def node(
    el_id: int,
    lat: float,
    lon: float,
    tags: dict[str, str],
    *,
    el_type: str = "node",
    timestamp: str = "2026-06-01T12:00:00Z",
) -> dict[str, Any]:
    point = {"lat": lat, "lon": lon} if el_type == "node" else {"center": {"lat": lat, "lon": lon}}
    return {
        "type": el_type,
        "id": el_id,
        **point,
        "timestamp": timestamp,
        "version": 2,
        "user": "mapper",
        "uid": 7,
        "tags": tags,
    }


def utah_places() -> list[dict[str, Any]]:
    return [
        # Closed business. Overture says open (research/amenity-clusters.md section 4.1).
        node(
            1,
            40.75900,
            -111.88800,
            {"was:amenity": "restaurant", "was:name": "Current Fish & Oyster"},
            timestamp="2025-11-21T09:00:00Z",
        ),
        # Open business near an Overture row with the same name.
        node(
            2,
            40.75000,
            -111.90000,
            {
                "amenity": "restaurant",
                "name": "Laziz Kitchen",
                "opening_hours": "Mo-Su 11:00-21:00",
                "cuisine": "lebanese",
                "website": "https://lazizkitchen.example/",
            },
        ),
        # Same name as an Overture row, but about 100 m away: no match, a new row.
        node(
            3,
            40.74090,
            -111.87000,
            {"amenity": "cafe", "name": "Blue Plate Diner", "opening_hours": "Mo-Fr 07:00-15:00"},
        ),
        # Closed business that no other source knows: no row.
        node(4, 40.73000, -111.86000, {"disused:amenity": "bar", "disused:name": "Gone Bar"}),
        # Outside Salt Lake County and Lehi (Bountiful, Davis County): no row.
        node(5, 40.88940, -111.88080, {"amenity": "restaurant", "name": "Davis Diner"}),
        # The Overture row has a locked opening_hours column.
        node(6, 40.72000, -111.85000, {"amenity": "cafe", "name": "Caffe Expresso", "opening_hours": "24/7"}),
        # Lehi: a new row.
        node(7, 40.39100, -111.85000, {"amenity": "fast_food", "name": "Lehi Burgers"}),
    ]


def ada() -> list[dict[str, Any]]:
    return [
        node(20, 43.61500, -116.20230, {"amenity": "cafe", "name": "Boise Coffee"}),
        node(22, 43.66000, -116.30000, {"tourism": "camp_site", "name": "Ada Camp"}),
        # Nampa, Canyon County: outside Ada County, no row.
        node(21, 43.54070, -116.56350, {"tourism": "camp_site", "name": "Nampa Camp"}, el_type="way"),
    ]


def utah_campgrounds() -> list[dict[str, Any]]:
    return [
        # Legacy OSM row with the same OSM id.
        node(30, 40.64180, -111.63860, {"tourism": "camp_site", "name": "Spruces Campground"}, el_type="way"),
        # Legacy Recreation.gov row with the same name about 150 m away.
        node(31, 40.62000, -111.42000, {"tourism": "camp_site", "name": "Jordanelle State Park Campground"}),
        # More than 100 miles from Salt Lake County (Moab): no row.
        node(32, 38.57330, -109.54980, {"tourism": "camp_site", "name": "Moab Camp"}),
        # Wyoming, in the box but outside the Utah outline: no row.
        node(33, 41.50000, -110.50000, {"tourism": "camp_site", "name": "Wyoming Camp"}),
        # Tooele County, inside 100 miles: a new row.
        node(34, 40.50000, -112.50000, {"tourism": "camp_site", "name": "Tooele Camp"}),
    ]


class Overpass:
    """Mock Overpass server. It answers each query with its fixture list."""

    def __init__(
        self, answers: dict[str, list[dict[str, Any]]] | None = None, status: list[int] | None = None
    ):
        self.answers = answers or {
            "utah_places": utah_places(),
            "ada_places_campgrounds": ada(),
            "utah_campgrounds": utah_campgrounds(),
        }
        self.status = list(status or [])
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert request.url.host == "overpass-api.de" and request.url.path == "/api/interpreter"
        if self.status:
            code = self.status.pop(0)
            if code != 200:
                return httpx.Response(code, text="busy")
        query = parse_qs(request.content.decode())["data"][0]
        key = next(q.key for q in osm.plan_queries() if q.text == query)
        body = {
            "version": 0.6,
            "osm3s": {"timestamp_osm_base": "2026-11-14T17:36:00Z"},
            "elements": self.answers.get(key, []),
        }
        return httpx.Response(
            200, content=json.dumps(body).encode(), headers={"content-type": "application/json"}
        )


def run(dsn: str, server: Overpass) -> Any:
    async def go() -> Any:
        pool = fakes.worker_pool(dsn)
        await pool.open(wait=True)
        client = EgressHttpClient(pool, container="worker", transport=httpx.MockTransport(server.handler))
        try:
            return await execute_run(pool, get_connector(osm.CONNECTOR_KEY), egress=client)
        finally:
            await client.aclose()
            await pool.close()

    return asyncio.run(go())


def overture(su: psycopg.Connection, name: str, lat: float, lon: float, **cols: Any) -> int:
    extra = "".join(f", {k}" for k in cols)
    marks = "".join(", %s" for _ in cols)
    row = su.execute(
        f"""
        INSERT INTO core.place (category, name, geom, status_overture, source_id, created_by, updated_by,
                                field_source{extra})
        SELECT 'restaurant', %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, 'open', id,
               'connector:overture', 'connector:overture', jsonb_build_object('name', id, 'geom', id){marks}
          FROM core.source WHERE slug = %s
        RETURNING id
        """,  # noqa: S608
        (name, lon, lat, *cols.values(), OVERTURE),
    ).fetchone()
    assert row is not None
    return int(row[0])


def legacy_campground(
    su: psycopg.Connection, slug: str, old_id: str, name: str, lat: float, lon: float
) -> int:
    row = su.execute(
        """
        INSERT INTO core.place (category, name, geom, state, source_id, created_by, updated_by, field_source)
        SELECT 'campground', %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, 'UT', id,
               'migration:legacy', 'migration:legacy', jsonb_build_object('name', id, 'geom', id)
          FROM core.source WHERE slug = %s
        RETURNING id, source_id
        """,
        (name, lon, lat, slug),
    ).fetchone()
    assert row is not None
    su.execute(
        """
        INSERT INTO raw.record (source_id, external_id, content_hash, payload, entity_type, entity_id)
        VALUES (%s, %s, sha256('x'), '{"legacy": true}', 'place', %s)
        """,
        (row[1], f"campgrounds:{old_id}", row[0]),
    )
    return int(row[0])


def place(su: psycopg.Connection, place_id: int) -> dict[str, Any]:
    cur = su.cursor(row_factory=dict_row)
    row = cur.execute(
        """
        SELECT p.*, s.slug AS source, ST_Y(p.geom::geometry) AS lat, ST_X(p.geom::geometry) AS lon,
               (SELECT slug FROM core.area WHERE id = p.city_area_id) AS city_area
          FROM core.place p JOIN core.source s ON s.id = p.source_id WHERE p.id = %s
        """,
        (place_id,),
    ).fetchone()
    assert row is not None
    return row


def by_name(su: psycopg.Connection) -> dict[str, dict[str, Any]]:
    ids = [r[0] for r in su.execute("SELECT id FROM core.place ORDER BY id")]
    return {p["name"]: p for p in (place(su, i) for i in ids)}


# ------------------------------------------------------------------ tests


def test_the_migration_adds_the_provider_the_source_and_the_schedule(su: psycopg.Connection) -> None:
    # The test fixture sets min_gap_ms 0. The migration value is 30 s.
    text = (
        Path(__file__).resolve().parents[2] / "db" / "migrations" / "0390_plc_02_osm_places.sql"
    ).read_text()
    assert "ARRAY['overpass-api.de'], ARRAY['/api/interpreter'], 30000, 10" in text
    row = su.execute(
        "SELECT enabled, egress_class, hosts, path_prefixes, daily_request_budget FROM jobs.provider "
        "WHERE key = 'osm-overpass'"
    ).fetchone()
    assert row == (True, "open_data", ["overpass-api.de"], ["/api/interpreter"], 10)
    src = su.execute(
        "SELECT kind, provider_key, licence, attribution, terms_url FROM core.source WHERE slug = 'osm'"
    ).fetchone()
    assert src == (
        "api",
        "osm-overpass",
        "ODbL 1.0",
        "© OpenStreetMap contributors",
        "https://www.openstreetmap.org/copyright",
    )
    sched = su.execute(
        "SELECT provider_key, run_interval::text, enabled FROM jobs.schedule WHERE kind = 'places.osm'"
    ).fetchone()
    # CLEAN_SQL of the worker tests deletes the schedule rows. Check the migration text then.
    if sched is None:
        assert "('places.osm', 'osm-overpass', NULL, '{}', interval '7 days', false)" in text
    else:
        assert sched == ("osm-overpass", "7 days", False)


def test_a_new_install_has_the_provider_off(database: dict[str, str]) -> None:  # noqa: F811
    # A fresh copy of the up part leaves the provider and the schedule off.
    text = (
        Path(__file__).resolve().parents[2] / "db" / "migrations" / "0390_plc_02_osm_places.sql"
    ).read_text()
    up = text.split("-- migrate:down", 1)[0]
    assert "'open_data',\n        ARRAY['overpass-api.de'], ARRAY['/api/interpreter'], 30000, 10" in up
    assert "VALUES ('osm-overpass', 'OpenStreetMap Overpass API (overpass-api.de)', false," in up
    assert "interval '7 days', false)" in up


def test_full_run_merges_scopes_and_votes(su: psycopg.Connection, db: dict[str, str]) -> None:
    fish = overture(su, "Current Fish & Oyster", 40.75915, -111.88810)  # About 20 m from node 1.
    laziz = overture(su, "Laziz Kitchen", 40.75030, -111.90010, phone="+1 801 555 0100")  # About 35 m.
    diner = overture(su, "Blue Plate Diner", 40.74000, -111.87000)  # About 100 m from node 3.
    caffe = overture(
        su,
        "Caffe Expresso",
        40.72010,
        -111.85000,
        opening_hours="Owner value",
        locked_fields=["opening_hours"],
    )
    spruces = legacy_campground(su, "legacy-osm", "osm:way/30", "Spruces Campgrnd", 40.64200, -111.63900)
    jordanelle = legacy_campground(
        su, "legacy-recgov", "123456", "Jordanelle State Park Campground", 40.62130, -111.42050
    )

    server = Overpass()
    result = run(db["worker"], server)
    assert result.outcome == "ok" and result.complete_pull
    assert result.requests_made == len(server.requests) == 3
    assert result.counters.records_seen == 15

    # Lifecycle tag: closed vote on the Overture row. No new row.
    p = place(su, fish)
    assert (p["status_osm"], p["status"], str(p["status_osm_at"])) == ("closed", "closed", "2025-11-21")
    assert p["tags"]["osm"]["id"] == "node/1" and p["source"] == OVERTURE

    # Open vote, hours and cuisine copied, empty website filled, the Overture phone and name stay.
    p = place(su, laziz)
    assert (p["status_osm"], p["status"]) == ("open", "open")
    assert p["opening_hours"] == "Mo-Su 11:00-21:00" and p["cuisine"] == ["lebanese"]
    assert p["website"] == "https://lazizkitchen.example/" and p["phone"] == "+1 801 555 0100"
    assert p["field_source"]["opening_hours"] == p["field_source"]["status_osm"] != p["field_source"]["name"]

    # A locked column stays. The vote still applies.
    p = place(su, caffe)
    assert p["opening_hours"] == "Owner value" and p["status_osm"] == "open"

    # 100 m away: no merge. The Overture row gets no vote and OSM adds a row.
    assert place(su, diner)["status_osm"] is None
    rows = by_name(su)
    assert sum(1 for p in rows.values() if p["name"] == "Blue Plate Diner") == 1  # by_name keeps the last.
    n_diner = su.execute("SELECT count(*) FROM core.place WHERE name = 'Blue Plate Diner'").fetchone()
    assert n_diner == (2,)
    new_diner = rows["Blue Plate Diner"]
    assert new_diner["source"] == "osm" and new_diner["category"] == "coffee" and new_diner["state"] == "UT"
    assert new_diner["created_by"] == "connector:osm" and new_diner["city_area"] is not None

    # Scope: Davis County, a closed place with no match, Nampa, Moab and Wyoming give no row.
    for name in ("Davis Diner", "Gone Bar", "Nampa Camp", "Moab Camp", "Wyoming Camp"):
        assert name not in rows, name
    assert rows["Lehi Burgers"]["state"] == "UT" and rows["Lehi Burgers"]["city_area"] == "ut-lehi"
    assert rows["Boise Coffee"]["state"] == "ID"
    assert rows["Ada Camp"]["category"] == "campground" and rows["Ada Camp"]["state"] == "ID"
    assert rows["Tooele Camp"]["category"] == "campground" and rows["Tooele Camp"]["state"] == "UT"

    # Campgrounds merge with the legacy rows.
    p = place(su, spruces)
    assert p["name"] == "Spruces Campground" and p["source"] == "legacy-osm"
    assert abs(p["lat"] - 40.6418) < 1e-6 and p["status_osm"] == "open"
    osm_id = su.execute("SELECT id FROM core.source WHERE slug = 'osm'").fetchone()[0]  # type: ignore[index]
    assert p["field_source"]["name"] == osm_id
    p = place(su, jordanelle)
    assert p["source"] == "legacy-recgov" and p["tags"]["osm"]["id"] == "node/31"
    assert su.execute("SELECT count(*) FROM core.place WHERE category = 'campground'").fetchone() == (4,)

    # Raw records link each element to its place. No OSM user name is stored.
    link = su.execute(
        "SELECT entity_id FROM raw.record r JOIN core.source s ON s.id = r.source_id "
        "WHERE s.slug = 'osm' AND external_id = 'osm:way/30'"
    ).fetchone()
    assert link == (spruces,)
    assert su.execute(
        "SELECT count(*) FROM raw.record r JOIN core.source s ON s.id = r.source_id "
        "WHERE s.slug = 'osm' AND (payload ? 'user' OR payload ? 'uid')"
    ).fetchone() == (0,)

    # Each change has an audit row of the connector.
    audit = su.execute(
        "SELECT action, field FROM ops.audit_log WHERE row_id = %s AND actor = 'connector:osm' ORDER BY id",
        (str(laziz),),
    ).fetchall()
    assert ("update", "opening_hours") in audit and ("update", "status_osm") in audit
    assert ("update", "name") not in audit
    assert su.execute(
        "SELECT count(*) FROM ops.audit_log WHERE actor = 'connector:osm' AND action = 'insert'"
    ).fetchone() == (5,)

    # The ledger has 3 rows for the provider and only the host, never the query.
    ledger = su.execute(
        "SELECT host, method, outcome FROM jobs.request_log WHERE provider_key = 'osm-overpass'"
    ).fetchall()
    assert ledger == [("overpass-api.de", "POST", "ok")] * 3


def test_a_second_run_updates_the_same_rows(su: psycopg.Connection, db: dict[str, str]) -> None:
    run(db["worker"], Overpass())
    before = su.execute("SELECT count(*) FROM core.place").fetchone()
    su.execute("DELETE FROM jobs.request_log")
    places = utah_places()
    places[2]["tags"]["opening_hours"] = "Mo-Sa 07:00-15:00"
    # The Lehi place closes.
    places[6]["tags"] = {"disused:amenity": "fast_food", "disused:name": "Lehi Burgers"}
    server = Overpass(
        {"utah_places": places, "ada_places_campgrounds": ada(), "utah_campgrounds": utah_campgrounds()}
    )
    result = run(db["worker"], server)
    assert result.outcome == "ok"
    assert su.execute("SELECT count(*) FROM core.place").fetchone() == before
    rows = by_name(su)
    assert rows["Blue Plate Diner"]["opening_hours"] == "Mo-Sa 07:00-15:00"
    assert rows["Blue Plate Diner"]["last_run_id"] == result.run_id
    assert (rows["Lehi Burgers"]["status_osm"], rows["Lehi Burgers"]["status"]) == ("closed", "closed")


def test_a_hidden_place_stays_hidden(su: psycopg.Connection, db: dict[str, str]) -> None:
    laziz = overture(su, "Laziz Kitchen", 40.75030, -111.90010)
    su.execute("UPDATE core.place SET hidden_at = now(), hidden_by = 'user:1' WHERE id = %s", (laziz,))
    run(db["worker"], Overpass())
    p = place(su, laziz)
    assert p["hidden_at"] is not None and p["status_osm"] == "open"
    assert su.execute("SELECT count(*) FROM core.place WHERE name = 'Laziz Kitchen'").fetchone() == (1,)


def test_the_code_stops_at_10_requests_each_day(su: psycopg.Connection, db: dict[str, str]) -> None:
    su.execute(
        """
        INSERT INTO jobs.request_log (container, provider_key, host, method, status_code, outcome)
        SELECT 'worker', 'osm-overpass', 'overpass-api.de', 'POST', 200, 'ok' FROM generate_series(1, 8)
        """
    )
    server = Overpass()
    result = run(db["worker"], server)
    # Requests 9 and 10 leave. The third query is refused. The run keeps no partial data.
    assert result.outcome == "budget" and "limit is 10" in (result.error or "")
    assert len(server.requests) == 2
    assert su.execute("SELECT count(*) FROM core.place").fetchone() == (0,)
    assert su.execute(
        "SELECT count(*) FROM jobs.request_log WHERE provider_key = 'osm-overpass' AND outcome = 'ok'"
    ).fetchone() == (10,)
    # A further run sends nothing.
    server = Overpass()
    assert run(db["worker"], server).outcome == "budget" and server.requests == []


def test_a_lower_provider_budget_lowers_the_limit(su: psycopg.Connection, db: dict[str, str]) -> None:
    su.execute("UPDATE jobs.provider SET daily_request_budget = 1 WHERE key = 'osm-overpass'")
    try:
        server = Overpass()
        result = run(db["worker"], server)
        assert result.outcome == "budget" and len(server.requests) == 1
    finally:
        su.execute("UPDATE jobs.provider SET daily_request_budget = 10 WHERE key = 'osm-overpass'")


def test_retry_after_502_and_no_partial_data_after_three_failures(
    su: psycopg.Connection, db: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    waits: list[float] = []

    async def sleep(s: float) -> None:
        waits.append(s)

    monkeypatch.setattr(osm.OsmPlacesConnector, "sleep", staticmethod(sleep))
    server = Overpass(status=[502, 200, 200, 200])
    assert run(db["worker"], server).outcome == "ok"
    assert len(server.requests) == 4 and waits == [osm.RETRY_WAITS_S[0]]

    su.execute("DELETE FROM jobs.request_log")
    su.execute("DELETE FROM ops.audit_log WHERE table_name = 'core.place'")
    su.execute("DELETE FROM core.place")
    server = Overpass(status=[200, 504, 504, 504])
    with pytest.raises(RunError) as err:
        run(db["worker"], server)
    assert err.value.result.outcome == "error" and len(server.requests) == 4
    assert su.execute("SELECT count(*) FROM core.place").fetchone() == (0,)


def test_the_global_pause_sends_nothing(su: psycopg.Connection, db: dict[str, str]) -> None:
    su.execute("UPDATE ops.setting SET value = 'true' WHERE key = 'egress.global_pause'")
    server = Overpass()
    assert run(db["worker"], server).outcome == "blocked" and server.requests == []


def test_a_missing_area_seed_stops_the_run(su: psycopg.Connection, db: dict[str, str]) -> None:
    su.execute("UPDATE core.area SET slug = 'ut-lehi-moved' WHERE slug = 'ut-lehi'")
    try:
        with pytest.raises(RunError, match="area"):
            run(db["worker"], Overpass())
    finally:
        su.execute("UPDATE core.area SET slug = 'ut-lehi' WHERE slug = 'ut-lehi-moved'")
    assert su.execute("SELECT count(*) FROM core.place").fetchone() == (0,)


# ------------------------------------------------------------------ link check and absent elements


def answers(places: list[dict[str, Any]]) -> Overpass:
    return Overpass(
        {"utah_places": places, "ada_places_campgrounds": ada(), "utah_campgrounds": utah_campgrounds()}
    )


def osm_link(su: psycopg.Connection, external_id: str) -> int | None:
    row = su.execute(
        "SELECT r.entity_id FROM raw.record r JOIN core.source s ON s.id = r.source_id "
        "WHERE s.slug = 'osm' AND r.external_id = %s AND r.is_current",
        (external_id,),
    ).fetchone()
    return None if row is None else row[0]


def audit_rows(su: psycopg.Connection, place_id: int) -> list[tuple[str, str | None]]:
    return su.execute(
        "SELECT action, field FROM ops.audit_log WHERE row_id = %s AND actor = 'connector:osm' ORDER BY id",
        (str(place_id),),
    ).fetchall()


def test_a_reused_element_with_a_new_name_leaves_the_old_place(
    su: psycopg.Connection, db: dict[str, str]
) -> None:
    laziz = overture(su, "Laziz Kitchen", 40.75030, -111.90010)
    run(db["worker"], Overpass())
    assert place(su, laziz)["status_osm"] == "open" and osm_link(su, "osm:node/2") == laziz

    # A mapper uses node 2 again for the next business. The Overture row still has the old name.
    places = utah_places()
    places[1]["tags"] = {
        "amenity": "restaurant",
        "name": "Sapa Sushi Bar",
        "old_name": "Laziz Kitchen",
        "opening_hours": "Mo-Su 17:00-22:00",
        "cuisine": "sushi",
    }
    result = run(db["worker"], answers(places))
    assert result.outcome == "ok" and result.complete_pull

    old = place(su, laziz)
    # The old place has no open vote and no data of the new business.
    assert old["status_osm"] is None and old["status_osm_at"] is None
    assert old["opening_hours"] == "Mo-Su 11:00-21:00" and old["cuisine"] == ["lebanese"]
    assert "osm" not in old["tags"] and "status_osm" not in old["field_source"]
    assert ("update", "status_osm") in audit_rows(su, laziz)[-3:]
    new = by_name(su)["Sapa Sushi Bar"]
    assert new["source"] == "osm" and new["status_osm"] == "open" and new["cuisine"] == ["sushi"]
    assert osm_link(su, "osm:node/2") == new["id"]

    # The next run follows the link to the new row. It adds no row.
    count = su.execute("SELECT count(*) FROM core.place").fetchone()
    run(db["worker"], answers(places))
    assert su.execute("SELECT count(*) FROM core.place").fetchone() == count
    assert place(su, laziz)["status_osm"] is None


def test_a_link_stays_for_a_small_name_change_and_ends_for_a_far_move(
    su: psycopg.Connection, db: dict[str, str]
) -> None:
    laziz = overture(su, "Laziz Kitchen", 40.75030, -111.90010)
    run(db["worker"], Overpass())
    places = utah_places()
    places[1]["tags"]["name"] = "Laziz Kitchen SLC"
    run(db["worker"], answers(places))
    assert place(su, laziz)["status_osm"] == "open" and osm_link(su, "osm:node/2") == laziz

    # The element moves about 550 m. The distance limit of the match is 60 m.
    places[1]["lat"] = 40.75500
    assert run(db["worker"], answers(places)).outcome == "ok"
    assert place(su, laziz)["status_osm"] is None
    assert su.execute("SELECT count(*) FROM core.place WHERE name = 'Laziz Kitchen SLC'").fetchone() == (1,)


def test_an_absent_element_releases_its_vote_and_hides_its_own_row(
    su: psycopg.Connection, db: dict[str, str]
) -> None:
    laziz = overture(su, "Laziz Kitchen", 40.75030, -111.90010)
    su.execute("UPDATE core.place SET status_overture = 'gone' WHERE id = %s", (laziz,))
    caffe = overture(su, "Caffe Expresso", 40.72010, -111.85000)
    run(db["worker"], Overpass())
    assert place(su, laziz)["status"] == "open"
    lehi = by_name(su)["Lehi Burgers"]["id"]
    blue = by_name(su)["Blue Plate Diner"]["id"]

    # Run 2: node 2 (Overture match) and node 7 (OSM row) are deleted. Node 3 has no target tag.
    places = [e for e in utah_places() if e["id"] not in (2, 7)]
    places[1]["tags"] = {"office": "company", "name": "Blue Plate Diner"}
    result = run(db["worker"], answers(places))
    assert result.outcome == "ok" and result.complete_pull

    p = place(su, laziz)
    assert (p["status_osm"], p["status_osm_at"], p["status"]) == (None, None, "unknown")
    assert "osm" not in p["tags"] and "status_osm" not in p["field_source"] and p["hidden_at"] is None
    assert ("update", "status_osm") in audit_rows(su, laziz)
    for own in (lehi, blue):
        p = place(su, own)
        assert p["status_osm"] is None and p["hidden_by"] == "rule:osm-gone" and p["hidden_at"] is not None
        assert ("hide", "hidden_by") in audit_rows(su, own)
    # An element that is present keeps its vote.
    assert place(su, caffe)["status_osm"] == "open"
    assert by_name(su)["Boise Coffee"]["hidden_at"] is None

    # Run 3 changes nothing more and writes no audit row.
    n_audit = su.execute("SELECT count(*) FROM ops.audit_log WHERE table_name = 'core.place'").fetchone()
    run(db["worker"], answers(places))
    assert (
        su.execute("SELECT count(*) FROM ops.audit_log WHERE table_name = 'core.place'").fetchone() == n_audit
    )

    # Run 4: the elements are back. The votes come back and the OSM row shows again.
    su.execute("DELETE FROM jobs.request_log")  # The daily limit is 10 requests.
    assert run(db["worker"], Overpass()).outcome == "ok"
    assert place(su, laziz)["status_osm"] == "open"
    p = place(su, lehi)
    assert (p["status_osm"], p["hidden_at"], p["hidden_by"]) == ("open", None, None)
    assert ("unhide", "hidden_by") in audit_rows(su, lehi)
    assert su.execute("SELECT count(*) FROM core.place WHERE name = 'Lehi Burgers'").fetchone() == (1,)


def test_a_locked_vote_and_a_person_hide_stay_when_the_element_is_absent(
    su: psycopg.Connection, db: dict[str, str]
) -> None:
    laziz = overture(su, "Laziz Kitchen", 40.75030, -111.90010)
    run(db["worker"], Overpass())
    lehi = by_name(su)["Lehi Burgers"]["id"]
    su.execute("UPDATE core.place SET locked_fields = '{status_osm}' WHERE id = %s", (laziz,))
    su.execute("UPDATE core.place SET hidden_at = now(), hidden_by = 'user:1' WHERE id = %s", (lehi,))
    run(db["worker"], answers([e for e in utah_places() if e["id"] not in (2, 7)]))
    assert place(su, laziz)["status_osm"] == "open"
    p = place(su, lehi)
    assert p["hidden_by"] == "user:1" and p["status_osm"] is None
    # The element comes back. The hide of the person stays.
    run(db["worker"], Overpass())
    assert place(su, lehi)["hidden_by"] == "user:1"


def test_a_lifecycle_element_with_no_name_votes_closed_on_its_linked_place(
    su: psycopg.Connection, db: dict[str, str]
) -> None:
    laziz = overture(su, "Laziz Kitchen", 40.75030, -111.90010)
    run(db["worker"], Overpass())
    lehi = by_name(su)["Lehi Burgers"]["id"]
    count = su.execute("SELECT count(*) FROM core.place").fetchone()

    places = utah_places()
    places[1]["tags"] = {"disused:amenity": "restaurant"}
    places[6]["tags"] = {"shop": "vacant"}
    # An element with no link and no name gives no row and no vote.
    places.append(node(8, 40.75001, -111.90001, {"abandoned:amenity": "restaurant"}))
    result = run(db["worker"], answers(places))
    assert result.outcome == "ok"
    assert su.execute("SELECT count(*) FROM core.place").fetchone() == count
    p = place(su, laziz)
    assert (p["status_osm"], p["status"], p["name"]) == ("closed", "closed", "Laziz Kitchen")
    assert p["tags"]["osm"]["id"] == "node/2"
    p = place(su, lehi)
    assert (p["status_osm"], p["name"], p["category"], p["hidden_at"]) == (
        "closed",
        "Lehi Burgers",
        "fast_food",
        None,
    )


def test_many_absent_elements_stop_the_release(
    su: psycopg.Connection, db: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    laziz = overture(su, "Laziz Kitchen", 40.75030, -111.90010)
    run(db["worker"], Overpass())
    monkeypatch.setattr(osm, "GONE_GUARD_MIN", 3)
    # The server answers with empty lists. This is a source fault. It is not a set of closures.
    result = run(
        db["worker"], Overpass({"utah_places": [], "ada_places_campgrounds": [], "utah_campgrounds": []})
    )
    assert result.outcome == "ok" and not result.complete_pull
    assert place(su, laziz)["status_osm"] == "open"
    assert su.execute("SELECT count(*) FROM core.place WHERE hidden_at IS NOT NULL").fetchone() == (0,)

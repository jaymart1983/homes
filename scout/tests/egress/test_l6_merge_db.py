"""Database tests of the listing sink: raw records, merge, photos and events (work package L6).

Each run goes through the real framework, the real egress chain and the real listing sink:
execute_run -> prepare -> fetch (L4 client -> GatedHttp -> BudgetedClient -> EgressHttpClient ->
httpx.MockTransport) -> raw store (hash basis) -> normalize -> scout.ingest.merge.
No test sends a request to the network. Each test connects as scout_worker.

Acceptance checks (subsystem-listings.md section 11, row L6):
- Same payload twice gives no new raw row and no event.
- A price change gives one price_change event.
- A change in day count only gives no new raw row.
- Locked fields survive.
- Hidden rows stay hidden.
- Photo upsert by (listing_id, seq) works.
- A photo that is absent from a complete run gets gone_at.

The tests run only when SCOUT_TEST_PG_URL is set (scout/ops/ci/egress.sh).
"""

from __future__ import annotations

import copy
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from scout.connectors import realtyapi_redfin as r
from scout.connectors.realtyapi_redfin_client import PROVIDER_KEY, SOURCE_SLUG, ApiKey
from scout.ingest import merge, sinks
from scout.ingest.runner import RunResult, execute_run
from tests.connectors.test_realtyapi_redfin import MIDVALE, make_home, page
from tests.egress.test_l5_redfin_db import RING, Mock, _seed_areas, chain

FAKE_KEY = "fake-realtyapi-key-L6db-" + "3c9e51b0"
PID = "990600001"
ACTOR = "connector:realtyapi-redfin"

L6_SQL = f"""
DELETE FROM jobs.egress_host;
UPDATE ops.setting SET value = 'false', updated_by = 'l6-test' WHERE key = 'egress.global_pause';
UPDATE jobs.provider SET enabled = true, min_gap_ms = 0, paused_until = NULL, pause_reason = NULL
 WHERE key = '{PROVIDER_KEY}';
"""

# The listings of these tests hold foreign keys to jobs.run and raw.record. The clean step of the
# worker fixtures deletes those tables, so this step deletes the listings first.
L6_CLEAN_SQL = """
DELETE FROM core.listing
 WHERE created_by IN ('l6-test', 'connector:realtyapi-redfin')
    OR id IN (SELECT listing_id FROM core.listing_external_id WHERE external_id LIKE '9906%');
DELETE FROM ops.audit_log WHERE actor IN ('connector:realtyapi-redfin', 'l6-test');
DELETE FROM jobs.search_part WHERE label LIKE 'l6-test-%';
"""


def photo(n: int, version: int = 1) -> tuple[str, str]:
    return (
        f"https://ssl.cdn-redfin.com/photo/999/islphoto/001/genIslnoResize.SYN06_{n}_{version}.jpg",
        f"https://ssl.cdn-redfin.com/photo/999/bigphoto/001/SYN06_{n}_{version}.jpg",
    )


def home(pid: str = PID, *, photos: list[tuple[str, str]] | None = None, **kw: Any) -> dict[str, Any]:
    data = make_home(pid, **kw)
    if photos is not None:
        data["photoUrls"] = {"mediumRes": [a for a, _ in photos], "highRes": [b for _, b in photos]}
    return data


@pytest.fixture
def l6(db: dict[str, str]) -> Iterator[dict[str, Any]]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        _seed_areas(conn)
        conn.execute(L6_CLEAN_SQL)  # type: ignore[arg-type]
        conn.execute(L6_SQL)  # type: ignore[arg-type]
        source = conn.execute("SELECT id FROM core.source WHERE slug = %s", (SOURCE_SLUG,)).fetchone()
        assert source is not None
        slco = conn.execute("SELECT id FROM core.area WHERE slug = 'ut-salt-lake-county'").fetchone()
        assert slco is not None
        conn.execute(
            """
            INSERT INTO jobs.search_part (provider_key, area_id, kind, query, label)
            VALUES (%s, %s, 'polygon', %s, 'l6-test-a')
            """,
            (PROVIDER_KEY, slco[0], Jsonb({"polygon": RING})),
        )
    old = sinks._SINKS.pop("listing", None)
    sinks._SINKS["listing"] = merge.LISTING_SINK
    try:
        yield {**db, "source_id": source[0]}
    finally:
        sinks._SINKS.pop("listing", None)
        if old is not None:
            sinks._SINKS["listing"] = old
        with psycopg.connect(db["dsn"], autocommit=True) as conn:
            conn.execute(L6_CLEAN_SQL)  # type: ignore[arg-type]


async def run(dsn: str, *homes: dict[str, Any], reprocess: bool = False) -> RunResult:
    """Run the connector one time. The mock returns one page with the homes."""
    mock = Mock([page(*homes)])
    connector = r.RealtyApiRedfinConnector(api_key=ApiKey(FAKE_KEY))
    async with chain(dsn, mock) as (pool, budgeted):
        result = await execute_run(pool, connector, reprocess=reprocess, egress=budgeted)
    assert result.outcome == "ok"
    assert len(mock.requests) == (0 if reprocess else 1)
    return result


def q(dsn: str, query: str, *args: Any) -> list[tuple[Any, ...]]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        return conn.execute(query, args).fetchall()  # type: ignore[arg-type]


def listing_id(dsn: str, pid: str = PID) -> int:
    rows = q(
        dsn,
        "SELECT listing_id FROM core.listing_external_id WHERE scheme = 'redfin' AND external_id = %s",
        pid,
    )
    assert len(rows) == 1
    return int(rows[0][0])


def row(dsn: str, lid: int) -> dict[str, Any]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        cur = conn.cursor(row_factory=psycopg.rows.dict_row)
        cur.execute("SELECT * FROM core.listing WHERE id = %s", (lid,))
        found = cur.fetchone()
    assert found is not None
    return found


def events(dsn: str, lid: int) -> list[tuple[str, int | None, str | None]]:
    return [
        (r[0], r[1], r[2])
        for r in q(
            dsn, "SELECT kind, price, status FROM core.listing_event WHERE listing_id = %s ORDER BY id", lid
        )
    ]


def raw_count(dsn: str, pid: str = PID) -> int:
    rows = q(dsn, "SELECT count(*) FROM raw.record WHERE external_id = %s", f"redfin:{pid}")
    return int(rows[0][0])


def audit(dsn: str, lid: int) -> list[tuple[str, str | None]]:
    return [
        (r[0], r[1])
        for r in q(
            dsn,
            "SELECT action, field FROM ops.audit_log WHERE table_name = 'core.listing' AND row_id = %s "
            "ORDER BY id",
            str(lid),
        )
    ]


def photo_rows(dsn: str, lid: int) -> dict[int, tuple[str, str | None, bool]]:
    rows = q(
        dsn,
        "SELECT seq, url_medium, url_large, gone_at IS NOT NULL FROM core.listing_photo "
        "WHERE listing_id = %s ORDER BY seq",
        lid,
    )
    return {int(r[0]): (r[1], r[2], r[3]) for r in rows}


# ------------------------------------------------------------------------------------------ checks


async def test_a_new_row_creates_the_listing_the_id_the_photos_and_one_listed_event(
    l6: dict[str, Any],
) -> None:
    result = await run(l6["worker"], home(photos=[photo(0), photo(1), photo(2)]))
    assert result.counters.rows_created == 1
    lid = listing_id(l6["dsn"])
    listing = row(l6["dsn"], lid)
    assert listing["created_by"] == ACTOR and listing["source_id"] == l6["source_id"]
    assert listing["list_price"] == 401000 and listing["status"] == "active" and listing["miss_count"] == 0
    assert listing["field_source"]["list_price"] == l6["source_id"]
    assert events(l6["dsn"], lid)[0] == ("listed", 401000, "active")
    # The fixture row has one open house. It gives one open_house event.
    assert [e[0] for e in events(l6["dsn"], lid)] == ["listed", "open_house"]
    assert audit(l6["dsn"], lid) == [("insert", None)]
    assert sorted(photo_rows(l6["dsn"], lid)) == [0, 1, 2]
    ext = q(
        l6["dsn"], "SELECT listing_ref, portal_path FROM core.listing_external_id WHERE listing_id = %s", lid
    )
    assert ext == [("890600001", f"/UT/Testville/101-Example-Way-84999/home/{PID}")]


async def test_the_same_payload_twice_gives_no_new_raw_row_and_no_event(l6: dict[str, Any]) -> None:
    await run(l6["worker"], home())
    lid = listing_id(l6["dsn"])
    before = row(l6["dsn"], lid)
    first_events = events(l6["dsn"], lid)
    second = await run(l6["worker"], home())
    assert raw_count(l6["dsn"]) == 1
    assert second.counters.records_changed == 0 and second.counters.rows_updated == 0
    assert events(l6["dsn"], lid) == first_events
    assert audit(l6["dsn"], lid) == [("insert", None)]
    after = row(l6["dsn"], lid)
    assert after["updated_at"] == before["updated_at"]
    assert after["last_run_id"] == second.run_id and after["last_seen_at"] > before["last_seen_at"]


async def test_a_change_in_day_count_only_gives_no_new_raw_row(l6: dict[str, Any]) -> None:
    first = home()
    await run(l6["worker"], first)
    later = copy.deepcopy(first)
    later["daysOnMarket"]["daysOnMarket"] = "6"
    later["daysOnMarket"]["timeOnRedfin"] = "6 days"
    result = await run(l6["worker"], later)
    assert raw_count(l6["dsn"]) == 1 and result.counters.records_changed == 0
    assert [e[0] for e in events(l6["dsn"], listing_id(l6["dsn"]))] == ["listed", "open_house"]


async def test_a_price_change_gives_one_price_change_event(l6: dict[str, Any]) -> None:
    await run(l6["worker"], home())
    lid = listing_id(l6["dsn"])
    result = await run(l6["worker"], home(price="395000"))
    assert raw_count(l6["dsn"]) == 2 and result.counters.rows_updated == 1
    price_events = [e for e in events(l6["dsn"], lid) if e[0] == "price_change"]
    assert price_events == [("price_change", 395000, "active")]
    detail = q(
        l6["dsn"],
        "SELECT detail FROM core.listing_event WHERE listing_id = %s AND kind = 'price_change'",
        lid,
    )
    assert detail == [({"previous_price": 401000},)]
    assert row(l6["dsn"], lid)["list_price"] == 395000
    assert audit(l6["dsn"], lid) == [("insert", None), ("update", "list_price")]
    # The same new price again gives no second event.
    await run(l6["worker"], home(price="395000"))
    assert len([e for e in events(l6["dsn"], lid) if e[0] == "price_change"]) == 1


async def test_a_status_change_gives_one_status_change_event(l6: dict[str, Any]) -> None:
    await run(l6["worker"], home())
    lid = listing_id(l6["dsn"])
    await run(l6["worker"], home(status=128))
    assert [e for e in events(l6["dsn"], lid) if e[0] == "status_change"] == [
        ("status_change", 401000, "pending")
    ]


async def test_locked_fields_survive(l6: dict[str, Any]) -> None:
    await run(l6["worker"], home())
    lid = listing_id(l6["dsn"])
    q(
        l6["dsn"],
        "UPDATE core.listing SET list_price = 390000, beds = 5, locked_fields = '{list_price,beds}', "
        "updated_by = 'user:1' WHERE id = %s RETURNING id",
        lid,
    )
    await run(l6["worker"], home(price="380000", beds=4, sqftInfo={"amount": "2000", "displayLevel": 1}))
    listing = row(l6["dsn"], lid)
    assert (listing["list_price"], listing["beds"], listing["sqft"]) == (390000, 5, 2000)
    assert not [e for e in events(l6["dsn"], lid) if e[0] == "price_change"]


async def test_a_better_source_keeps_its_value(l6: dict[str, Any]) -> None:
    await run(l6["worker"], home())
    lid = listing_id(l6["dsn"])
    user = q(l6["dsn"], "SELECT id FROM core.source WHERE slug = 'user'")[0][0]
    q(
        l6["dsn"],
        "UPDATE core.listing SET year_built = 1990, field_source = field_source || jsonb_build_object("
        "'year_built', %s::int) WHERE id = %s RETURNING id",
        user,
        lid,
    )
    await run(l6["worker"], home(yearBuilt={"yearBuilt": 1995, "displayLevel": 1}))
    assert row(l6["dsn"], lid)["year_built"] == 1990


async def test_hidden_rows_stay_hidden(l6: dict[str, Any]) -> None:
    await run(l6["worker"], home(photos=[photo(0)]))
    lid = listing_id(l6["dsn"])
    q(
        l6["dsn"],
        "UPDATE core.listing SET hidden_at = now(), hidden_by = 'user:1', miss_count = 1 "
        "WHERE id = %s RETURNING id",
        lid,
    )
    before = row(l6["dsn"], lid)
    second = await run(l6["worker"], home(price="395000", photos=[photo(0), photo(1)]))
    after = row(l6["dsn"], lid)
    assert after["hidden_at"] == before["hidden_at"] and after["hidden_by"] == "user:1"
    assert after["list_price"] == 401000 and after["updated_at"] == before["updated_at"]
    assert after["last_run_id"] == second.run_id and after["miss_count"] == 0
    assert not [e for e in events(l6["dsn"], lid) if e[0] == "price_change"]
    assert sorted(photo_rows(l6["dsn"], lid)) == [0]


async def test_photo_upsert_by_listing_and_seq(l6: dict[str, Any]) -> None:
    await run(l6["worker"], home(photos=[photo(0), photo(1), photo(2)]))
    lid = listing_id(l6["dsn"])
    # The source gives a new version of photo 1. The row of seq 1 changes. No row is added.
    await run(l6["worker"], home(photos=[photo(0), photo(1, version=2), photo(2)]))
    rows = photo_rows(l6["dsn"], lid)
    assert sorted(rows) == [0, 1, 2]
    assert rows[1][:2] == photo(1, version=2) and not any(gone for _, _, gone in rows.values())
    count = q(l6["dsn"], "SELECT count(*) FROM core.listing_photo WHERE listing_id = %s", lid)
    assert count == [(3,)]


async def test_a_photo_absent_from_a_complete_run_gets_gone_at_and_comes_back(l6: dict[str, Any]) -> None:
    await run(l6["worker"], home(photos=[photo(0), photo(1), photo(2)]))
    lid = listing_id(l6["dsn"])
    result = await run(l6["worker"], home(photos=[photo(0), photo(1)]))
    assert result.complete_pull is True
    rows = photo_rows(l6["dsn"], lid)
    assert sorted(rows) == [0, 1, 2]  # The row stays.
    assert (rows[0][2], rows[1][2], rows[2][2]) == (False, False, True)
    await run(l6["worker"], home(photos=[photo(0), photo(1), photo(2)]))
    assert not any(gone for _, _, gone in photo_rows(l6["dsn"], lid).values())


async def test_a_portal_image_url_of_another_host_is_not_stored(l6: dict[str, Any]) -> None:
    bad = ("https://photos.zillowstatic.com/fp/a.jpg", "https://photos.zillowstatic.com/fp/b.jpg")
    await run(l6["worker"], home(photos=[photo(0), bad]))
    lid = listing_id(l6["dsn"])
    assert sorted(photo_rows(l6["dsn"], lid)) == [0]
    assert merge.LISTING_SINK.stats["rejected_photo_urls"] == 2
    hits = q(l6["dsn"], "SELECT count(*) FROM core.listing_photo WHERE url_medium LIKE %s", "%zillowstatic%")
    assert hits == [(0,)]


async def test_a_rejected_photo_url_keeps_the_stored_photo_rows(l6: dict[str, Any]) -> None:
    await run(l6["worker"], home(photos=[photo(0), photo(1), photo(2)]))
    lid = listing_id(l6["dsn"])
    # The source gives each photo on another host. A rejected URL is not proof that the photo is gone.
    bad = [
        (f"https://cdn.example.invalid/photo/{n}.jpg", f"https://cdn.example.invalid/big/{n}.jpg")
        for n in range(3)
    ]
    await run(l6["worker"], home(photos=bad))
    rows = photo_rows(l6["dsn"], lid)
    assert {seq: value[:2] for seq, value in rows.items()} == {0: photo(0), 1: photo(1), 2: photo(2)}
    assert not any(gone for _, _, gone in rows.values())
    assert merge.LISTING_SINK.stats["rejected_photo_urls"] == 6
    assert merge.LISTING_SINK.stats["rejected_photo_listings"] == 1
    # One rejected pair in the middle of the list keeps its stored row. The row beyond the list is gone.
    await run(l6["worker"], home(photos=[photo(0), bad[1]]))
    rows = photo_rows(l6["dsn"], lid)
    assert (rows[0][2], rows[1][2], rows[2][2]) == (False, False, True)
    assert rows[1][:2] == photo(1)


async def test_an_empty_photo_list_keeps_the_stored_photo_rows(l6: dict[str, Any]) -> None:
    await run(l6["worker"], home(photos=[photo(0), photo(1)]))
    lid = listing_id(l6["dsn"])
    await run(l6["worker"], home(photos=[]))
    rows = photo_rows(l6["dsn"], lid)
    assert sorted(rows) == [0, 1] and not any(gone for _, _, gone in rows.values())


async def test_a_reprocess_run_keeps_a_value_that_is_newer_than_the_raw_record(l6: dict[str, Any]) -> None:
    await run(l6["worker"], home())
    lid = listing_id(l6["dsn"])
    first_events = events(l6["dsn"], lid)
    # Another writer sets sold after the raw record. It writes its audit row, as each writer does.
    q(
        l6["dsn"],
        "UPDATE core.listing SET status = 'sold', off_market_date = current_date WHERE id = %s RETURNING id",
        lid,
    )
    q(
        l6["dsn"],
        "INSERT INTO ops.audit_log (actor, channel, table_name, row_id, action, field, old_value, new_value) "
        "VALUES ('l6-test', 'job', 'core.listing', %s, 'update', 'status', '\"active\"', '\"sold\"') "
        "RETURNING id",
        str(lid),
    )
    result = await run(l6["worker"], reprocess=True)
    assert result.requests_made == 0
    after = row(l6["dsn"], lid)
    assert after["status"] == "sold" and after["off_market_date"] is not None
    assert events(l6["dsn"], lid) == first_events
    # The next sighting of the source is newer than that write. It can change the status again.
    await run(l6["worker"], home())
    back = row(l6["dsn"], lid)
    assert (back["status"], back["off_market_date"]) == ("active", None)
    assert [e[0] for e in events(l6["dsn"], lid)].count("relisted") == 1


async def test_a_return_after_off_market_gives_a_relisted_event(l6: dict[str, Any]) -> None:
    await run(l6["worker"], home())
    lid = listing_id(l6["dsn"])
    q(
        l6["dsn"],
        "UPDATE core.listing SET status = 'off_market', off_market_date = current_date, miss_count = 2 "
        "WHERE id = %s RETURNING id",
        lid,
    )
    await run(l6["worker"], home())
    listing = row(l6["dsn"], lid)
    assert (listing["status"], listing["off_market_date"], listing["miss_count"]) == ("active", None, 0)
    kinds = [e[0] for e in events(l6["dsn"], lid)]
    assert kinds.count("relisted") == 1 and "status_change" not in kinds


async def test_a_new_listing_id_for_a_known_property_is_a_relist(l6: dict[str, Any]) -> None:
    await run(l6["worker"], home())
    lid = listing_id(l6["dsn"])
    await run(l6["worker"], home(listingId="890600099"))
    assert [e[0] for e in events(l6["dsn"], lid)].count("relisted") == 1
    ref = q(l6["dsn"], "SELECT listing_ref FROM core.listing_external_id WHERE listing_id = %s", lid)
    assert ref == [("890600099",)]


async def test_open_house_events_are_not_duplicated(l6: dict[str, Any]) -> None:
    two = [
        {"openHouseStart": "2026-11-21T13:00:00-07:00", "openHouseEnd": "2026-11-21T15:00:00-07:00"},
        {"openHouseStart": "2026-11-22T13:00:00-07:00", "openHouseEnd": "2026-11-22T15:00:00-07:00"},
    ]
    await run(l6["worker"], home(openHouses=two[:1]))
    lid = listing_id(l6["dsn"])
    await run(l6["worker"], home(openHouses=two))
    await run(l6["worker"], home(openHouses=two))
    assert [e[0] for e in events(l6["dsn"], lid)].count("open_house") == 2


async def test_a_legacy_row_is_updated_and_not_duplicated(l6: dict[str, Any]) -> None:
    with psycopg.connect(l6["dsn"], autocommit=True) as conn:
        legacy = conn.execute("SELECT id FROM core.source WHERE slug = 'legacy-redfin'").fetchone()
        assert legacy is not None
        found = conn.execute(
            """
            INSERT INTO core.listing (address_line, address_key, geom, status, status_detail, list_price,
                                      beds, source_id, first_seen_at, created_by, updated_by, field_source)
            VALUES ('101 Example Way', '101 example way||84999',
                    ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, 'unknown', 'Old status: active',
                    410000, 3, %s, '2026-01-02T00:00:00Z', 'l6-test', 'l6-test',
                    jsonb_build_object('list_price', %s::int, 'beds', %s::int))
            RETURNING id
            """,
            (*MIDVALE, legacy[0], legacy[0], legacy[0]),
        ).fetchone()
        assert found is not None
        conn.execute(
            "INSERT INTO core.listing_external_id (scheme, external_id, listing_id) "
            "VALUES ('redfin', %s, %s)",
            (PID, found[0]),
        )
    await run(l6["worker"], home())
    assert q(l6["dsn"], "SELECT count(*) FROM core.listing_external_id WHERE external_id = %s", PID) == [(1,)]
    listing = row(l6["dsn"], found[0])
    assert (listing["list_price"], listing["status"], listing["source_id"]) == (401000, "active", legacy[0])
    assert listing["first_seen_at"].year == 2026 and listing["first_seen_at"].month == 1
    assert listing["field_source"]["list_price"] == l6["source_id"]
    kinds = [e[0] for e in events(l6["dsn"], found[0])]
    assert "listed" not in kinds and kinds.count("price_change") == 1


async def test_an_address_match_links_a_row_with_no_id(l6: dict[str, Any]) -> None:
    with psycopg.connect(l6["dsn"], autocommit=True) as conn:
        legacy = conn.execute("SELECT id FROM core.source WHERE slug = 'legacy-zillow'").fetchone()
        assert legacy is not None
        found = conn.execute(
            """
            INSERT INTO core.listing (address_line, address_key, geom, status, source_id,
                                      created_by, updated_by)
            VALUES ('101 Example Way', '101 example way||84999',
                    ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, 'unknown', %s, 'l6-test', 'l6-test')
            RETURNING id
            """,
            (MIDVALE[0] + 0.0001, MIDVALE[1], legacy[0]),  # About 8 m to the east.
        ).fetchone()
        assert found is not None
    await run(l6["worker"], home())
    assert listing_id(l6["dsn"]) == found[0]
    assert q(l6["dsn"], "SELECT count(*) FROM core.listing WHERE address_key = '101 example way||84999'") == [
        (1,)
    ]


def point(dsn: str, lid: int) -> tuple[float, float]:
    rows = q(dsn, "SELECT ST_X(geom::geometry), ST_Y(geom::geometry) FROM core.listing WHERE id = %s", lid)
    return (float(rows[0][0]), float(rows[0][1]))


# About 600 m to the east of MIDVALE. The point stays in the collection area.
FAR = (MIDVALE[0] + 0.007, MIDVALE[1])


async def test_an_approximate_point_keeps_the_stored_point(l6: dict[str, Any]) -> None:
    await run(l6["worker"], home())
    lid = listing_id(l6["dsn"])
    before = row(l6["dsn"], lid)
    await run(l6["worker"], home(at=FAR, centroid_level=5, price="395000"))
    after = row(l6["dsn"], lid)
    assert point(l6["dsn"], lid) == pytest.approx(MIDVALE, abs=1e-9)
    assert (after["city_area_id"], after["zip_area_id"]) == (before["city_area_id"], before["zip_area_id"])
    assert after["list_price"] == 395000
    fields = {f for _, f in audit(l6["dsn"], lid)}
    assert "geom" not in fields and "list_price" in fields


async def test_an_approximate_point_matches_a_row_with_no_id_by_key(l6: dict[str, Any]) -> None:
    with psycopg.connect(l6["dsn"], autocommit=True) as conn:
        legacy = conn.execute("SELECT id FROM core.source WHERE slug = 'legacy-zillow'").fetchone()
        assert legacy is not None
        found = conn.execute(
            """
            INSERT INTO core.listing (address_line, address_key, geom, status, source_id,
                                      created_by, updated_by)
            VALUES ('101 Example Way', '101 example way||84999',
                    ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, 'unknown', %s, 'l6-test', 'l6-test')
            RETURNING id
            """,
            (*MIDVALE, legacy[0]),
        ).fetchone()
        assert found is not None
    await run(l6["worker"], home(at=FAR, centroid_level=5))
    assert listing_id(l6["dsn"]) == found[0]
    assert q(l6["dsn"], "SELECT count(*) FROM core.listing WHERE address_key = '101 example way||84999'") == [
        (1,)
    ]
    assert point(l6["dsn"], found[0]) == pytest.approx(MIDVALE, abs=1e-9)


async def test_an_exact_point_far_away_does_not_match_a_row_with_no_id(l6: dict[str, Any]) -> None:
    with psycopg.connect(l6["dsn"], autocommit=True) as conn:
        legacy = conn.execute("SELECT id FROM core.source WHERE slug = 'legacy-zillow'").fetchone()
        assert legacy is not None
        found = conn.execute(
            """
            INSERT INTO core.listing (address_line, address_key, geom, status, source_id,
                                      created_by, updated_by)
            VALUES ('101 Example Way', '101 example way||84999',
                    ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, 'unknown', %s, 'l6-test', 'l6-test')
            RETURNING id
            """,
            (*MIDVALE, legacy[0]),
        ).fetchone()
        assert found is not None
    await run(l6["worker"], home(at=FAR))
    assert listing_id(l6["dsn"]) != found[0]


async def test_a_reprocess_run_writes_no_event_and_keeps_the_last_sighting(l6: dict[str, Any]) -> None:
    await run(l6["worker"], home(photos=[photo(0)]))
    lid = listing_id(l6["dsn"])
    before = row(l6["dsn"], lid)
    first_events = events(l6["dsn"], lid)
    result = await run(l6["worker"], reprocess=True)
    assert result.requests_made == 0
    after = row(l6["dsn"], lid)
    assert after["last_seen_at"] == before["last_seen_at"] and after["last_run_id"] == before["last_run_id"]
    assert events(l6["dsn"], lid) == first_events

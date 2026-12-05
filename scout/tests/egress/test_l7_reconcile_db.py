"""Database tests of the reconcile (work package L7).

Each run goes through the real framework, the real egress chain, the real listing sink and the reconcile:
execute_run -> prepare -> fetch (L4 client -> GatedHttp -> BudgetedClient -> EgressHttpClient ->
httpx.MockTransport) -> raw store -> normalize -> scout.ingest.merge -> finish -> scout.ingest.reconcile.
No test sends a request to the network. Each run connects as scout_worker.

Acceptance checks (subsystem-listings.md section 11, row L7, and PLAN.md section 13.3, row L7):
- An incomplete run counts no miss.
- A run with a "full" part counts no miss for that area.
- Two complete misses give off_market.
- A 35% count drop sets complete_pull = false and sends an alert.
- A unique count that differs from the sum of the parts sets complete_pull = false.
- A listing at a new high price, a skipped row and a rejected row seen in the search count no miss.

The tests run only when SCOUT_TEST_PG_URL is set (scout/ops/ci/egress.sh).
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from typing import Any

import httpx
import psycopg
import pytest
from psycopg.types.json import Jsonb

from scout.connectors import realtyapi_redfin as r
from scout.connectors.realtyapi_redfin_client import PROVIDER_KEY, SOURCE_SLUG, ApiKey
from scout.ingest import merge, sinks
from scout.ingest.runner import RunError, RunResult, execute_run
from tests.connectors.test_realtyapi_redfin import LEHI, MIDVALE, PARK_CITY, make_home, page
from tests.egress.test_l5_redfin_db import _seed_areas, chain

FAKE_KEY = "fake-realtyapi-key-L7db-" + "51e0c2d4"
ACTOR = "connector:realtyapi-redfin"

RING_A = [[-112.0, 40.55], [-111.75, 40.55], [-111.75, 40.65], [-112.0, 40.65], [-112.0, 40.55]]
RING_B = [[-111.95, 40.66], [-111.7, 40.66], [-111.7, 40.75], [-111.95, 40.75], [-111.95, 40.66]]
#: The polygon parameter of each part starts with its first point (client: "lon lat,lon lat,...").
POLYGON_TOKENS = {"a": "-112 40.55,", "b": "-111.95 40.66,"}

L7_SQL = f"""
DELETE FROM jobs.egress_host;
UPDATE ops.setting SET value = 'false', updated_by = 'l7-test' WHERE key = 'egress.global_pause';
UPDATE ops.setting SET value = '2', updated_by = 'l7-test' WHERE key = 'listing_miss_limit';
UPDATE jobs.provider SET enabled = true, min_gap_ms = 0, paused_until = NULL, pause_reason = NULL
 WHERE key = '{PROVIDER_KEY}';
"""

# The listings hold foreign keys to jobs.run and raw.record. The clean step of the worker fixtures
# deletes those tables, so this step deletes the listings first.
L7_CLEAN_SQL = """
DELETE FROM core.listing
 WHERE created_by IN ('l7-test', 'connector:realtyapi-redfin')
    OR id IN (SELECT listing_id FROM core.listing_external_id WHERE external_id LIKE '9907%');
DELETE FROM ops.audit_log WHERE actor IN ('connector:realtyapi-redfin', 'l7-test');
DELETE FROM jobs.search_part WHERE label LIKE 'l7-test-%';
"""


# ------------------------------------------------------------------------------------------ helpers


def pid(group: int, n: int) -> str:
    return f"9907{group:02d}{n:04d}"


def homes(
    group: int, count: int, *, at: tuple[float, float] = MIDVALE, skip: Sequence[int] = ()
) -> list[dict]:
    return [make_home(pid(group, n), at=at) for n in range(count) if n not in skip]


class RouteMock:
    """The mock RealtyAPI host. It returns the next body of the part that the request names."""

    def __init__(self, routes: Mapping[str, Sequence[dict[str, Any]]]) -> None:
        self.routes = {key: list(bodies) for key, bodies in routes.items()}
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        i = len(self.requests)
        self.requests.append(request)
        if request.url.path.endswith("/bylocation"):
            key = "lehi"
        else:
            polygon = request.url.params.get("polygon", "")
            key = next(k for k, token in POLYGON_TOKENS.items() if polygon.startswith(token))
        body = self.routes[key].pop(0)
        return httpx.Response(
            200,
            json=body,
            headers={"x-credits-limit": "20000", "x-credits-remaining": str(19000 - i)},
        )


def q(dsn: str, query: str, *args: Any) -> list[tuple[Any, ...]]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        return conn.execute(query, args).fetchall()  # type: ignore[arg-type]


def listing(dsn: str, property_id: str) -> dict[str, Any]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        cur = conn.cursor(row_factory=psycopg.rows.dict_row)
        cur.execute(
            """
            SELECT l.* FROM core.listing l
              JOIN core.listing_external_id x ON x.listing_id = l.id AND x.scheme = 'redfin'
             WHERE x.external_id = %s
            """,
            (property_id,),
        )
        found = cur.fetchone()
    assert found is not None
    return found


def events(dsn: str, listing_id: int) -> list[str]:
    """Return the event kinds of a listing in order. Open-house events of the fixture rows are left out."""
    rows = q(
        dsn,
        "SELECT kind FROM core.listing_event WHERE listing_id = %s AND kind <> 'open_house' ORDER BY id",
        listing_id,
    )
    return [row[0] for row in rows]


def run_areas(dsn: str, run_id: int) -> dict[str, dict[str, Any]]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        cur = conn.cursor(row_factory=psycopg.rows.dict_row)
        cur.execute(
            """
            SELECT a.slug, ra.* FROM jobs.run_area ra JOIN core.area a ON a.id = ra.area_id
             WHERE ra.run_id = %s
            """,
            (run_id,),
        )
        return {row["slug"]: row for row in cur.fetchall()}


def notifications(dsn: str) -> list[tuple[str, str, str]]:
    return [
        (row[0], row[1], row[2])
        for row in q(dsn, "SELECT kind, severity, coalesce(body, '') FROM ops.notification ORDER BY id")
    ]


def part_id(dsn: str, key: str) -> int:
    rows = q(dsn, "SELECT id FROM jobs.search_part WHERE label = %s", f"l7-test-{key}")
    return int(rows[0][0])


@pytest.fixture
def l7(db: dict[str, str]) -> Iterator[dict[str, Any]]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        _seed_areas(conn)
        conn.execute(L7_CLEAN_SQL)  # type: ignore[arg-type]
        conn.execute(L7_SQL)  # type: ignore[arg-type]
        source = conn.execute("SELECT id FROM core.source WHERE slug = %s", (SOURCE_SLUG,)).fetchone()
        assert source is not None
        area_ids = dict(
            conn.execute(
                "SELECT slug, id FROM core.area WHERE slug IN ('ut-salt-lake-county', 'ut-lehi')"
            ).fetchall()
        )
    old = sinks._SINKS.pop("listing", None)
    sinks._SINKS["listing"] = merge.LISTING_SINK
    try:
        yield {
            **db,
            "source_id": source[0],
            "slco": area_ids["ut-salt-lake-county"],
            "lehi": area_ids["ut-lehi"],
        }
    finally:
        sinks._SINKS.pop("listing", None)
        if old is not None:
            sinks._SINKS["listing"] = old
        with psycopg.connect(db["dsn"], autocommit=True) as conn:
            conn.execute(L7_CLEAN_SQL)  # type: ignore[arg-type]


def add_parts(l7: dict[str, Any], *keys: str) -> None:
    """Add the search parts: "a" and "b" are SLCo polygon tiles, "lehi" is the Lehi location search."""
    rows = {
        "a": (l7["slco"], "polygon", {"polygon": RING_A}),
        "b": (l7["slco"], "polygon", {"polygon": RING_B}),
        "lehi": (l7["lehi"], "location", {"locationName": "Lehi, UT"}),
    }
    with psycopg.connect(l7["dsn"], autocommit=True) as conn:
        for key in keys:
            area, kind, query = rows[key]
            conn.execute(
                "INSERT INTO jobs.search_part (provider_key, area_id, kind, query, label) "
                "VALUES (%s, %s, %s, %s, %s)",
                (PROVIDER_KEY, area, kind, Jsonb(query), f"l7-test-{key}"),
            )


async def run(
    l7: dict[str, Any],
    routes: Mapping[str, Sequence[dict[str, Any]]],
    *,
    params: Mapping[str, Any] | None = None,
) -> tuple[RunResult, r.RealtyApiRedfinConnector]:
    mock = RouteMock(routes)
    connector = r.RealtyApiRedfinConnector(api_key=ApiKey(FAKE_KEY))
    async with chain(l7["worker"], mock) as (pool, budgeted):
        result = await execute_run(pool, connector, params=params, egress=budgeted)
    assert result.outcome == "ok"
    assert all(not bodies for bodies in mock.routes.values()), "Each prepared page must be read."
    return result, connector


def complete_pull(dsn: str, run_id: int) -> bool:
    return bool(q(dsn, "SELECT complete_pull FROM jobs.run WHERE id = %s", run_id)[0][0])


# ------------------------------------------------------------------------------------------ tests


async def test_two_complete_misses_give_off_market_and_a_return_gives_relisted(l7: dict[str, Any]) -> None:
    add_parts(l7, "a", "b", "lehi")
    dsn = l7["dsn"]
    # A listing with no Redfin id (for example a legacy Zillow row) is not a row of this source.
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(
            """
            INSERT INTO core.listing (address_line, address_key, geom, status, source_id,
                                      created_by, updated_by)
            VALUES ('9 Other Way', '9 other way||84047',
                    ST_SetSRID(ST_MakePoint(-111.8987, 40.6011), 4326)::geography, 'unknown',
                    (SELECT id FROM core.source WHERE slug = 'legacy-zillow'), 'l7-test', 'l7-test')
            """
        )

    def routes(skip: Sequence[int] = ()) -> dict[str, list[dict[str, Any]]]:
        return {
            "a": [page(*homes(1, 5, skip=skip))],
            "b": [page(*homes(2, 2))],
            "lehi": [page(*homes(3, 4, at=LEHI))],
        }

    first, _ = await run(l7, routes())
    assert first.complete_pull and complete_pull(dsn, first.run_id)
    areas = run_areas(dsn, first.run_id)
    assert set(areas) == {"ut-salt-lake-county", "ut-lehi"}
    slco = areas["ut-salt-lake-county"]
    assert slco["complete"] and slco["reasons"] == [] and slco["unique_rows"] == 7 and slco["misses"] == 0
    assert q(dsn, "SELECT last_rows FROM jobs.search_part WHERE label = 'l7-test-a'") == [(5,)]

    second, conn2 = await run(l7, routes(skip=[4]))
    assert second.complete_pull
    gone = listing(dsn, pid(1, 4))
    assert (gone["miss_count"], gone["status"]) == (1, "active")
    assert run_areas(dsn, second.run_id)["ut-salt-lake-county"]["misses"] == 1
    assert conn2.reconcile is not None and conn2.reconcile.complete

    third, _ = await run(l7, routes(skip=[4]))
    gone = listing(dsn, pid(1, 4))
    assert (gone["miss_count"], gone["status"]) == (2, "off_market")
    assert gone["off_market_date"] is not None and gone["updated_by"] == ACTOR
    assert gone["field_source"]["status"] == l7["source_id"]
    assert events(dsn, gone["id"]) == ["listed", "off_market"]
    detail, run_id, raw_id = q(
        dsn,
        "SELECT detail, run_id, raw_record_id FROM core.listing_event "
        "WHERE listing_id = %s AND kind = 'off_market'",
        gone["id"],
    )[0]
    assert (
        detail == {"previous_status": "active", "misses": 2} and run_id == third.run_id and raw_id is not None
    )
    audit = q(
        dsn,
        "SELECT field, old_value, new_value FROM ops.audit_log WHERE row_id = %s AND field = 'status'",
        str(gone["id"]),
    )
    assert audit == [("status", "active", "off_market")]
    area = run_areas(dsn, third.run_id)["ut-salt-lake-county"]
    assert (area["misses"], area["off_market"], area["held"]) == (1, 1, 0)

    # Each other row of this source was seen. The row with no Redfin id and the Lehi rows have no miss.
    assert all(listing(dsn, pid(1, n))["miss_count"] == 0 for n in range(4))
    assert all(listing(dsn, pid(3, n))["miss_count"] == 0 for n in range(4))
    assert q(dsn, "SELECT miss_count, status FROM core.listing WHERE address_line = '9 Other Way'") == [
        (0, "unknown")
    ]

    # A fourth complete run does not write a second off_market event.
    await run(l7, routes(skip=[4]))
    assert events(dsn, gone["id"]) == ["listed", "off_market"]

    # The row comes back: the listing sink writes relisted (design 6.5, rule 6).
    await run(l7, routes())
    back = listing(dsn, pid(1, 4))
    assert (back["status"], back["miss_count"], back["off_market_date"]) == ("active", 0, None)
    assert events(dsn, back["id"]) == ["listed", "off_market", "relisted"]


async def test_a_run_that_does_not_read_each_part_counts_no_miss(l7: dict[str, Any]) -> None:
    add_parts(l7, "a", "b", "lehi")
    dsn = l7["dsn"]
    await run(
        l7, {"a": [page(*homes(1, 5))], "b": [page(*homes(2, 2))], "lehi": [page(*homes(3, 4, at=LEHI))]}
    )

    # The run reads part a and the Lehi part only. Part b of SLCo is missing.
    params = {"part_ids": [part_id(dsn, "a"), part_id(dsn, "lehi")]}
    result, _ = await run(
        l7, {"a": [page(*homes(1, 5, skip=[4]))], "lehi": [page(*homes(3, 4, at=LEHI))]}, params=params
    )
    assert not result.complete_pull and not complete_pull(dsn, result.run_id)
    areas = run_areas(dsn, result.run_id)
    assert areas["ut-salt-lake-county"]["reasons"] == ["part_missing"]
    assert not areas["ut-salt-lake-county"]["complete"] and areas["ut-salt-lake-county"]["misses"] == 0
    assert areas["ut-lehi"]["complete"]
    assert listing(dsn, pid(1, 4))["miss_count"] == 0
    assert all(listing(dsn, pid(2, n))["miss_count"] == 0 for n in range(2))
    # An incomplete area keeps the counts of the last complete run.
    assert q(dsn, "SELECT last_rows FROM jobs.search_part WHERE label = 'l7-test-a'") == [(5,)]


async def test_a_run_that_stops_with_an_error_counts_no_miss(l7: dict[str, Any]) -> None:
    add_parts(l7, "a", "b")
    dsn = l7["dsn"]
    await run(l7, {"a": [page(*homes(1, 5))], "b": [page(*homes(2, 2))]})
    before = q(dsn, "SELECT count(*) FROM jobs.run_area")

    # Part b fails the schema check. The run ends with outcome error and keeps no data.
    mock = RouteMock({"a": [page(*homes(1, 5, skip=[4]))], "b": [{"message": "Success", "nextPage": False}]})
    async with chain(l7["worker"], mock) as (pool, budgeted):
        with pytest.raises(RunError) as err:
            await execute_run(pool, r.RealtyApiRedfinConnector(api_key=ApiKey(FAKE_KEY)), egress=budgeted)
    assert err.value.result.outcome == "error" and not err.value.result.complete_pull
    assert listing(dsn, pid(1, 4))["miss_count"] == 0
    assert q(dsn, "SELECT count(*) FROM jobs.run_area") == before


async def test_a_full_part_counts_no_miss_for_its_area_only(l7: dict[str, Any]) -> None:
    add_parts(l7, "a", "b", "lehi")
    dsn = l7["dsn"]
    await run(
        l7, {"a": [page(*homes(1, 5))], "b": [page(*homes(2, 2))], "lehi": [page(*homes(3, 4, at=LEHI))]}
    )

    # Part a is full: page 1 says nextPage true. The run reads page 2. Lehi is complete and misses row 3.
    result, _ = await run(
        l7,
        {
            "a": [page(*homes(1, 3), next_page=True), page(make_home(pid(1, 3)))],
            "b": [page(*homes(2, 2))],
            "lehi": [page(*homes(3, 4, at=LEHI, skip=[3]))],
        },
    )
    assert not result.complete_pull
    areas = run_areas(dsn, result.run_id)
    slco = areas["ut-salt-lake-county"]
    assert not slco["complete"] and slco["reasons"] == ["part_full"] and slco["parts_full"] == 1
    assert listing(dsn, pid(1, 4))["miss_count"] == 0
    assert areas["ut-lehi"]["complete"] and areas["ut-lehi"]["misses"] == 1
    assert listing(dsn, pid(3, 3))["miss_count"] == 1
    kinds = [n[0] for n in notifications(dsn)]
    assert kinds == ["listings.part_full"]


async def test_a_35_percent_drop_sets_complete_pull_false_and_sends_an_alert(l7: dict[str, Any]) -> None:
    add_parts(l7, "a")
    dsn = l7["dsn"]
    await run(l7, {"a": [page(*homes(1, 20))]})
    assert q(dsn, "SELECT last_rows FROM jobs.search_part WHERE label = 'l7-test-a'") == [(20,)]

    # 13 of 20 rows: a drop of 35 percent.
    result, _ = await run(l7, {"a": [page(*homes(1, 13))]})
    assert not result.complete_pull and not complete_pull(dsn, result.run_id)
    area = run_areas(dsn, result.run_id)["ut-salt-lake-county"]
    assert area["reasons"] == ["part_count_change", "area_count_change"]
    assert (area["previous_rows"], area["unique_rows"], float(area["area_change"])) == (20, 13, 0.35)
    assert area["misses"] == 0
    assert all(listing(dsn, pid(1, n))["miss_count"] == 0 for n in range(13, 20))
    alerts = notifications(dsn)
    assert [(kind, severity) for kind, severity, _ in alerts] == [("listings.count_change", "alert")]
    assert "l7-test-a" in alerts[0][2] and "30 percent" in alerts[0][2]
    refs = q(dsn, "SELECT refs FROM ops.notification")[0][0]
    assert refs == {"run_id": result.run_id, "area_id": l7["slco"], "provider_key": PROVIDER_KEY}
    # The baseline stays at the last complete run.
    assert q(dsn, "SELECT last_rows FROM jobs.search_part WHERE label = 'l7-test-a'") == [(20,)]


async def test_a_unique_count_that_differs_from_the_part_sum_sets_complete_pull_false(
    l7: dict[str, Any],
) -> None:
    add_parts(l7, "a")
    dsn = l7["dsn"]
    await run(l7, {"a": [page(*homes(1, 60))]})

    # Row 59 has no coordinates. The schema check rejects the row (1 of 60, below 2 percent).
    # The row also has no propertyId, so it gets no raw record and the run cannot see it (L5).
    bad = make_home(pid(1, 59))
    del bad["addressInfo"]["centroid"]
    del bad["propertyId"]
    result, _ = await run(l7, {"a": [page(*homes(1, 59), bad)]})
    assert not result.complete_pull
    area = run_areas(dsn, result.run_id)["ut-salt-lake-county"]
    assert area["reasons"] == ["count_mismatch"]
    assert (area["source_rows"], area["unique_rows"], area["duplicate_rows"]) == (60, 59, 0)
    assert listing(dsn, pid(1, 59))["miss_count"] == 0
    assert [n[0] for n in notifications(dsn)] == ["listings.count_mismatch"]


async def test_a_listing_seen_in_the_search_counts_no_miss(l7: dict[str, Any]) -> None:
    add_parts(l7, "a")
    dsn = l7["dsn"]
    await run(l7, {"a": [page(*homes(1, 5))]})

    def later() -> list[dict[str, Any]]:
        rows = homes(1, 5)
        rows[0] = make_home(pid(1, 0), price="1300000")  # Above the old band (no band since 2026-11-20).
        rows[1] = make_home(pid(1, 1), at=PARK_CITY)  # normalize() skips the row: outside_area.
        rows[2] = make_home(pid(1, 2), price="3000000000")  # normalize() rejects the row: int range.
        return rows

    for _ in range(3):
        result, _ = await run(l7, {"a": [page(*later())]})
        assert result.complete_pull

    out = listing(dsn, pid(1, 0))
    assert (out["status"], out["in_band"], out["miss_count"], out["list_price"]) == (
        "active",
        True,
        0,
        1_300_000,
    )
    for n in (1, 2):
        row = listing(dsn, pid(1, n))
        assert (row["status"], row["miss_count"]) == ("active", 0)
    raw = dict(
        q(
            dsn,
            "SELECT external_id, parse_status FROM raw.record WHERE is_current AND external_id LIKE %s",
            "redfin:9907%",
        )
    )
    assert raw[f"redfin:{pid(1, 1)}"] == "skipped" and raw[f"redfin:{pid(1, 2)}"] == "reject"
    assert q(dsn, "SELECT count(*) FROM core.listing_event WHERE kind = 'off_market'") == [(0,)]


async def test_a_sighting_that_does_not_reach_the_sink_resets_the_miss_count(l7: dict[str, Any]) -> None:
    # Design 4.3: each sighting resets miss_count. Design 6.5, rule 5: the misses must be in sequence.
    add_parts(l7, "a")
    dsn = l7["dsn"]
    await run(l7, {"a": [page(*homes(1, 60))]})

    # Run 2 misses rows 1, 2 and 3 (a drop of 5 percent, so the area stays complete).
    second, _ = await run(l7, {"a": [page(*homes(1, 60, skip=[1, 2, 3]))]})
    assert second.complete_pull
    assert [listing(dsn, pid(1, n))["miss_count"] for n in (1, 2, 3)] == [1, 1, 1]

    # Run 3 sees the three rows, but no row reaches the listing sink.
    def seen_not_merged() -> list[dict[str, Any]]:
        rows = homes(1, 60)
        rows[1] = make_home(pid(1, 1), at=PARK_CITY)  # normalize() skips the row: outside_area.
        rows[2] = make_home(pid(1, 2), price="3000000000")  # normalize() rejects the row: int range.
        rows[3] = make_home(pid(1, 3))
        del rows[3]["addressInfo"]["centroid"]  # The schema check of the page rejects the row.
        return rows

    third, conn3 = await run(l7, {"a": [page(*seen_not_merged())]})
    assert third.complete_pull
    assert conn3.reconcile is not None and conn3.reconcile.reset == 3
    area = run_areas(dsn, third.run_id)["ut-salt-lake-county"]
    assert area["complete"] and area["reasons"] == [] and area["misses"] == 0
    assert (area["source_rows"], area["unique_rows"]) == (60, 60)
    assert [listing(dsn, pid(1, n))["miss_count"] for n in (1, 2, 3)] == [0, 0, 0]
    alerts = notifications(dsn)
    assert [(kind, severity) for kind, severity, _ in alerts] == [("listings.row_rejects", "warning")]
    assert "1 of 60 rows" in alerts[0][2]

    # Run 4 misses the rows again. This is the first miss of a new sequence, so no row is off_market.
    await run(l7, {"a": [page(*homes(1, 60, skip=[1, 2, 3]))]})
    for n in (1, 2, 3):
        row = listing(dsn, pid(1, n))
        assert (row["status"], row["miss_count"]) == ("active", 1)
    assert q(dsn, "SELECT count(*) FROM core.listing_event WHERE kind = 'off_market'") == [(0,)]


async def test_a_schema_reject_with_no_raw_record_counts_no_miss(
    l7: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The reconcile reads the reject ids of the part reads. It does not need a raw record of the row.
    add_parts(l7, "a")
    dsn = l7["dsn"]
    await run(l7, {"a": [page(*homes(1, 60))]})
    await run(l7, {"a": [page(*homes(1, 60, skip=[5]))]})
    assert listing(dsn, pid(1, 5))["miss_count"] == 1

    monkeypatch.setattr(r.RealtyApiRedfinConnector, "_reject_item", lambda self, reject: None)
    rows = homes(1, 60)
    del rows[5]["addressInfo"]["centroid"]
    third, conn3 = await run(l7, {"a": [page(*rows)]})
    assert third.complete_pull
    assert conn3.stats.part_reads[part_id(dsn, "a")].reject_ids == (pid(1, 5),)
    assert q(
        dsn,
        "SELECT count(*) FROM raw.record WHERE external_id = %s AND last_run_id = %s",
        f"redfin:{pid(1, 5)}",
        third.run_id,
    ) == [(0,)]
    assert run_areas(dsn, third.run_id)["ut-salt-lake-county"]["misses"] == 0
    assert listing(dsn, pid(1, 5))["miss_count"] == 0

    monkeypatch.undo()
    await run(l7, {"a": [page(*homes(1, 60, skip=[5]))]})
    assert (listing(dsn, pid(1, 5))["status"], listing(dsn, pid(1, 5))["miss_count"]) == ("active", 1)


async def test_hidden_and_locked_rows_keep_their_status(l7: dict[str, Any]) -> None:
    add_parts(l7, "a")
    dsn = l7["dsn"]
    await run(l7, {"a": [page(*homes(1, 10))]})
    hidden, locked = listing(dsn, pid(1, 8)), listing(dsn, pid(1, 9))
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(
            "UPDATE core.listing SET hidden_at = now(), hidden_by = 'l7-test' WHERE id = %s", (hidden["id"],)
        )
        conn.execute("UPDATE core.listing SET locked_fields = '{status}' WHERE id = %s", (locked["id"],))

    for _ in range(2):
        result, _ = await run(l7, {"a": [page(*homes(1, 10, skip=[8, 9]))]})
    area = run_areas(dsn, result.run_id)["ut-salt-lake-county"]
    assert (area["misses"], area["off_market"], area["held"]) == (2, 0, 2)
    for lid in (hidden["id"], locked["id"]):
        row = q(dsn, "SELECT status, miss_count FROM core.listing WHERE id = %s", lid)
        assert row == [("active", 2)]
        assert events(dsn, lid) == ["listed"]

    # The person shows the row again. The next complete miss sets off_market.
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(
            "UPDATE core.listing SET hidden_at = NULL, hidden_by = NULL WHERE id = %s", (hidden["id"],)
        )
    await run(l7, {"a": [page(*homes(1, 10, skip=[8, 9]))]})
    assert q(dsn, "SELECT status, miss_count FROM core.listing WHERE id = %s", hidden["id"]) == [
        ("off_market", 3)
    ]
    assert q(dsn, "SELECT status FROM core.listing WHERE id = %s", locked["id"]) == [("active",)]


async def test_the_miss_limit_setting_can_be_3(l7: dict[str, Any]) -> None:
    add_parts(l7, "a")
    dsn = l7["dsn"]
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("UPDATE ops.setting SET value = '3' WHERE key = 'listing_miss_limit'")
    await run(l7, {"a": [page(*homes(1, 10))]})
    for _ in range(2):
        await run(l7, {"a": [page(*homes(1, 10, skip=[9]))]})
    assert (listing(dsn, pid(1, 9))["status"], listing(dsn, pid(1, 9))["miss_count"]) == ("active", 2)
    result, connector = await run(l7, {"a": [page(*homes(1, 10, skip=[9]))]})
    assert (listing(dsn, pid(1, 9))["status"], listing(dsn, pid(1, 9))["miss_count"]) == ("off_market", 3)
    assert connector.reconcile is not None and connector.reconcile.miss_limit == 3


async def test_a_reprocess_run_does_not_reconcile(l7: dict[str, Any]) -> None:
    add_parts(l7, "a")
    dsn = l7["dsn"]
    await run(l7, {"a": [page(*homes(1, 5))]})
    mock = RouteMock({})
    async with chain(l7["worker"], mock) as (pool, budgeted):
        again = await execute_run(pool, r.RealtyApiRedfinConnector(), reprocess=True, egress=budgeted)
    assert again.outcome == "ok" and again.requests_made == 0 and not mock.requests
    assert run_areas(dsn, again.run_id) == {}
    assert all(listing(dsn, pid(1, n))["miss_count"] == 0 for n in range(5))


async def test_a_reprocess_run_keeps_off_market_and_writes_no_event(l7: dict[str, Any]) -> None:
    # Review finding: raw.record keeps is_current = true for a listing that left the search.
    add_parts(l7, "a")
    dsn = l7["dsn"]
    await run(l7, {"a": [page(*homes(1, 10))]})
    await run(l7, {"a": [page(*homes(1, 10, skip=[9]))]})
    await run(l7, {"a": [page(*homes(1, 10, skip=[9]))]})
    gone = listing(dsn, pid(1, 9))
    assert (gone["status"], gone["miss_count"]) == ("off_market", 2)
    assert events(dsn, gone["id"]) == ["listed", "off_market"]

    mock = RouteMock({})
    async with chain(l7["worker"], mock) as (pool, budgeted):
        again = await execute_run(pool, r.RealtyApiRedfinConnector(), reprocess=True, egress=budgeted)
    assert again.outcome == "ok" and again.requests_made == 0 and not mock.requests

    after = listing(dsn, pid(1, 9))
    assert (after["status"], after["miss_count"]) == ("off_market", 2)
    assert after["off_market_date"] == gone["off_market_date"] and after["updated_at"] == gone["updated_at"]
    assert events(dsn, after["id"]) == ["listed", "off_market"]
    assert all(listing(dsn, pid(1, n))["status"] == "active" for n in range(9))

    # A second complete run without the listing writes no second off_market event.
    await run(l7, {"a": [page(*homes(1, 10, skip=[9]))]})
    assert events(dsn, after["id"]) == ["listed", "off_market"]
    # A real sighting brings the listing back.
    await run(l7, {"a": [page(*homes(1, 10))]})
    assert listing(dsn, pid(1, 9))["status"] == "active"
    assert events(dsn, after["id"]) == ["listed", "off_market", "relisted"]


async def test_rejected_photo_urls_send_one_warning(l7: dict[str, Any]) -> None:
    add_parts(l7, "a")
    dsn = l7["dsn"]
    rows = homes(1, 3)
    await run(l7, {"a": [page(*rows)]})
    assert not [n for n in notifications(dsn) if n[0] == "listings.photo_url_rejects"]
    for home in rows[:2]:
        home["photoUrls"] = {
            "mediumRes": ["https://cdn.example.invalid/photo/1.jpg"],
            "highRes": ["https://cdn.example.invalid/big/1.jpg"],
        }
    result, _ = await run(l7, {"a": [page(*rows)]})
    sent = [n for n in notifications(dsn) if n[0] == "listings.photo_url_rejects"]
    assert len(sent) == 1 and sent[0][1] == "warning"
    assert f"Run {result.run_id}" in sent[0][2] and "4 photo URLs of 2 listings" in sent[0][2]
    assert "example.invalid" not in sent[0][2]

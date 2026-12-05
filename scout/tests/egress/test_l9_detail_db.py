"""Database tests of the RealtyAPI Redfin detail job (work package L9).

Each run goes through the real framework and the real egress chain:
execute_run -> prepare (queue, filter, budget room) -> fetch (L4 client -> GatedHttp -> BudgetedClient ->
EgressHttpClient -> httpx.MockTransport) -> finish (raw record, core.listing_detail, events, queue).
No test sends a request to the network. Each test connects as scout_worker.

Acceptance checks (subsystem-listings.md section 11, row L9, and PLAN.md section 13.3, row L9):
- Only new, non-builder listings are queued.
- Only listings that pass listings.detail_filter are queued.
- The daily limit stops the queue.
- Utah rows go first.
- The detail fixture fills insurance_estimate and property_tax_rate from the
  belowTheFold.publicRecordsInfo.mortgageCalculatorInfo paths.
- listing_office comes from listingAgents[].brokerName.
- History events are not duplicated.

The tests run only when SCOUT_TEST_PG_URL is set (scout/ops/ci/egress.sh).
"""

from __future__ import annotations

import gzip
import json
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from scout.connectors import realtyapi_redfin_detail as d
from scout.connectors import realtyapi_redfin_detail_import as di
from scout.connectors.realtyapi_redfin_client import PROVIDER_KEY, ApiKey
from scout.egress.budget import search_run_credit_limit
from scout.ingest.runner import RunError, RunResult, execute_run
from tests.egress.test_l5_redfin_db import RING, _seed_areas, chain

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "redfin_synthetic"
FAKE_KEY = "fake-realtyapi-key-L9db-" + "8f2a6c14"
ACTOR = "connector:realtyapi-redfin-detail"
MIDVALE = (-111.8987, 40.6011)
MERIDIAN = (-116.3915, 43.6121)

L9_SQL = f"""
DELETE FROM jobs.egress_host;
DELETE FROM ops.setting WHERE key = 'listings.detail_filter';
INSERT INTO ops.setting (key, value, updated_by) VALUES ('{d.IMPORT_SETTING_KEY}', 'false', 'l9-test')
  ON CONFLICT (key) DO UPDATE SET value = 'false', updated_by = 'l9-test';
UPDATE ops.setting SET value = 'false', updated_by = 'l9-test' WHERE key = 'egress.global_pause';
UPDATE jobs.provider SET enabled = true, min_gap_ms = 0, paused_until = NULL, pause_reason = NULL
 WHERE key = '{PROVIDER_KEY}';
UPDATE jobs.search_part SET enabled = false WHERE provider_key = '{PROVIDER_KEY}';
"""

L9_CLEAN_SQL = f"""
DELETE FROM core.listing WHERE created_by = 'l9-test';
DELETE FROM ops.audit_log
 WHERE actor IN ('connector:realtyapi-redfin-detail', 'import:realtyapi-redfin-detail', 'l9-test');
DELETE FROM ops.setting WHERE key IN ('listings.detail_filter', '{d.IMPORT_SETTING_KEY}');
DELETE FROM jobs.search_part WHERE label LIKE 'l9-test-%';
"""


@pytest.fixture
def l9(db: dict[str, str]) -> Iterator[dict[str, Any]]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        _seed_areas(conn)
        conn.execute(L9_CLEAN_SQL)  # type: ignore[arg-type]
        conn.execute(L9_SQL)  # type: ignore[arg-type]
        ids = dict(
            conn.execute(
                "SELECT slug, id FROM core.source "
                "WHERE slug IN ('realtyapi-redfin', 'realtyapi-redfin-detail')"
            ).fetchall()
        )
        assert "realtyapi-redfin-detail" in ids, (
            "The migration 0160_l9_detail_source.sql adds the source row."
        )
        areas = dict(
            conn.execute(
                "SELECT slug, id FROM core.area WHERE slug IN ('ut-salt-lake-county', 'id-ada-county')"
            ).fetchall()
        )
    try:
        yield {
            **db,
            "search_source": ids["realtyapi-redfin"],
            "detail_source": ids["realtyapi-redfin-detail"],
            "slco": areas["ut-salt-lake-county"],
            "ada": areas["id-ada-county"],
        }
    finally:
        with psycopg.connect(db["dsn"], autocommit=True) as conn:
            conn.execute(L9_CLEAN_SQL)  # type: ignore[arg-type]


# ------------------------------------------------------------------------------------------ helpers


def q(dsn: str, query: str, *args: Any) -> list[tuple[Any, ...]]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        return conn.execute(query, args).fetchall()  # type: ignore[arg-type]


def add_listing(
    env: dict[str, Any],
    pid: str,
    *,
    utah: bool = True,
    price: int | None = 450_000,
    list_date: date = date(2026, 11, 1),
    status: str = "active",
    builder: bool = False,
    sqft: int | None = 2000,
    ref: str | None = "auto",
    agent: str | None = None,
    office: str | None = None,
    hidden: bool = False,
    state: str = "none",
    in_band: bool = True,
) -> int:
    # No price band since 2026-11-20: each listing has in_band true. A row of the old band can have false.
    lon, lat = MIDVALE if utah else MERIDIAN
    with psycopg.connect(env["dsn"], autocommit=True) as conn:
        row = conn.execute(
            """
            INSERT INTO core.listing (address_line, address_key, geom, state, city_area_id, status,
                                      list_price, in_band, sqft, beds, list_date, is_builder_plan,
                                      listing_kind, listing_agent, listing_office, hidden_at, detail_state,
                                      source_id, created_by, updated_by)
            VALUES (%(street)s, %(key)s, ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography,
                    %(st)s, %(area)s, %(status)s, %(price)s, %(in_band)s, %(sqft)s, 3, %(list_date)s,
                    %(builder)s, %(kind)s, %(agent)s, %(office)s, %(hidden)s, %(state)s,
                    %(source)s, 'l9-test', 'l9-test')
            RETURNING id
            """,
            {
                "street": f"{pid[-3:]} Test Way",
                "key": f"{pid[-3:]} test way||84047",
                "lon": lon,
                "lat": lat,
                "st": "UT" if utah else "ID",
                "area": env["slco"] if utah else env["ada"],
                "status": status,
                "price": price,
                "in_band": in_band,
                "sqft": sqft,
                "list_date": list_date,
                "builder": builder,
                "kind": "builder_plan" if builder else "mls",
                "agent": agent,
                "office": office,
                "hidden": datetime.now(UTC) if hidden else None,
                "state": state,
                "source": env["search_source"],
            },
        ).fetchone()
        assert row is not None
        listing_ref = ("8" + pid[1:]) if ref == "auto" else ref
        conn.execute(
            "INSERT INTO core.listing_external_id (scheme, external_id, listing_id, listing_ref) "
            "VALUES ('redfin', %s, %s, %s)",
            (pid, row[0], listing_ref),
        )
        return int(row[0])


def states(env: dict[str, Any]) -> dict[str, str]:
    rows = q(
        env["dsn"],
        """
        SELECT x.external_id, l.detail_state FROM core.listing l
          JOIN core.listing_external_id x ON x.listing_id = l.id AND x.scheme = 'redfin'
         WHERE l.created_by = 'l9-test'
        """,
    )
    return {r[0]: r[1] for r in rows}


def detail_body(pid: str, ref: str) -> dict[str, Any]:
    raw = json.loads((FIXTURES / "detail.json").read_text(encoding="utf-8"))
    raw["details"]["aboveTheFold"]["homeViewFactsDTO"]["propertyId"] = int(pid)
    raw["details"]["aboveTheFold"]["mainHouseInfo"]["listingId"] = int(ref)
    raw["details"]["mainHouseInfoPanelInfo"]["mainHouseInfo"]["listingId"] = int(ref)
    raw["details"]["mainHouseInfoPanelInfo"]["mainHouseInfo"]["mlsId"] = f"SYN{pid[-5:]}"
    return raw


class DetailMock:
    """The mock RealtyAPI host for /detailsbyid. statuses maps a propertyId to an HTTP status.

    edits maps a propertyId to a function that changes the response body. on_request runs before each answer.
    """

    def __init__(
        self,
        statuses: dict[str, int] | None = None,
        used: list[int] | None = None,
        edits: dict[str, Callable[[dict[str, Any]], None]] | None = None,
        on_request: Callable[[int], None] | None = None,
    ) -> None:
        self.statuses = statuses or {}
        self.used = used or []
        self.edits = edits or {}
        self.on_request = on_request
        self.requests: list[httpx.Request] = []
        self.balance = 19_000

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "redfin.realtyapi.io" and request.url.path == "/detailsbyid"
        n = len(self.requests)
        self.requests.append(request)
        self.balance -= self.used[n] if n < len(self.used) else 1
        headers = {"x-credits-limit": "20000", "x-credits-remaining": str(self.balance)}
        if self.on_request is not None:
            self.on_request(n)
        pid = request.url.params["property_id"]
        status = self.statuses.get(pid, 200)
        if status != 200:
            return httpx.Response(status, json={"message": "Not found"}, headers=headers)
        body = detail_body(pid, request.url.params["listing_id"])
        if pid in self.edits:
            self.edits[pid](body)
        return httpx.Response(200, json=body, headers=headers)

    @property
    def pids(self) -> list[str]:
        return [r.url.params["property_id"] for r in self.requests]


async def run(
    dsn: str, mock: DetailMock, connector: d.RealtyApiRedfinDetailConnector | None = None, **params: Any
) -> RunResult:
    connector = connector or d.RealtyApiRedfinDetailConnector(api_key=ApiKey(FAKE_KEY))
    async with chain(dsn, mock) as (pool, budgeted):  # type: ignore[arg-type]
        return await execute_run(pool, connector, params=params, egress=budgeted)


async def import_run(dsn: str, folder: Path) -> tuple[RunResult, di.DetailImportConnector]:
    """Run the import of stored detail responses. The run has no egress client."""
    connector = di.DetailImportConnector(folder)
    pool = AsyncConnectionPool(dsn, kwargs={"autocommit": True}, min_size=1, max_size=3, open=False)
    await pool.open(wait=True, timeout=30)
    try:
        return await execute_run(pool, connector, requested_by="l9-test"), connector
    finally:
        await pool.close()


def write_detail_file(folder: Path, pid: str, ref: str | None = None) -> Path:
    """Write one stored response, as the first pull of 2026-11-14 did (gzip JSON)."""
    path = folder / f"{pid}.json.gz"
    path.write_bytes(gzip.compress(json.dumps(detail_body(pid, ref or "8" + pid[1:])).encode()))
    return path


async def queue(dsn: str) -> d.QueueResult:
    async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn, conn.transaction():
        return await d.queue_details(conn)


def set_budget(env: dict[str, Any], **values: Any) -> None:
    sets = ", ".join(f"{k} = %({k})s" for k in values)
    with psycopg.connect(env["dsn"], autocommit=True) as conn:
        conn.execute(f"UPDATE jobs.provider SET {sets} WHERE key = %(key)s", {**values, "key": PROVIDER_KEY})  # type: ignore[arg-type]


# ------------------------------------------------------------------------------------------ queue


async def test_only_new_non_builder_listings_in_the_filter_are_queued(l9: dict[str, Any]) -> None:
    add_listing(l9, "990900001")
    add_listing(l9, "990900002", builder=True)
    add_listing(l9, "990900003", price=1_300_000)  # Above the old band (no price band since 2026-11-20).
    add_listing(l9, "990900004", status="off_market")
    add_listing(l9, "990900005", hidden=True)
    add_listing(l9, "990900006", ref=None)  # No listingId: /detailsbyid cannot run.
    add_listing(l9, "990900007", state="done")  # A detail exists already (rule A).
    done_with_row = add_listing(l9, "990900008")
    add_listing(l9, "990900009", price=None)  # A hidden price is in the band.
    add_listing(l9, "990900010", status="pending")
    add_listing(l9, "990900013", price=1_300_000, in_band=False)  # A row of the old band before the update.
    with psycopg.connect(l9["dsn"], autocommit=True) as conn:
        conn.execute(
            "INSERT INTO core.listing_detail (listing_id, fetched_at, source_id, created_by, updated_by) "
            "VALUES (%s, now(), %s, 'l9-test', 'l9-test')",
            (done_with_row, l9["detail_source"]),
        )
    result = await queue(l9["worker"])
    assert result.queued == 4 and result.builder_skipped == 1
    assert states(l9) == {
        "990900001": "queued",
        "990900002": "skipped",
        "990900003": "queued",
        "990900004": "none",
        "990900005": "none",
        "990900006": "none",
        "990900007": "done",
        "990900008": "none",
        "990900009": "queued",
        "990900010": "queued",
        "990900013": "none",
    }


async def test_a_price_change_of_a_done_listing_queues_nothing(l9: dict[str, Any]) -> None:
    lid = add_listing(l9, "990900011", state="done")
    q(l9["dsn"], "UPDATE core.listing SET list_price = 400000 WHERE id = %s RETURNING id", lid)
    assert (await queue(l9["worker"])).queued == 0
    assert states(l9) == {"990900011": "done"}


async def test_only_listings_that_pass_the_detail_filter_are_queued(l9: dict[str, Any]) -> None:
    q(
        l9["dsn"],
        "INSERT INTO ops.setting (key, value, updated_by) VALUES ('listings.detail_filter', %s, 'l9-test') "
        "RETURNING key",
        Jsonb({"min_sqft": 2500}),
    )
    add_listing(l9, "990900021", sqft=1800)
    add_listing(l9, "990900022", sqft=2600)
    add_listing(l9, "990900023", sqft=None)  # No value for a set minimum fails the filter.
    await queue(l9["worker"])
    assert states(l9) == {"990900021": "none", "990900022": "queued", "990900023": "none"}
    # A filter change takes a queued listing off the queue.
    q(
        l9["dsn"],
        "UPDATE ops.setting SET value = %s WHERE key = 'listings.detail_filter' RETURNING key",
        Jsonb({"min_sqft": 3000}),
    )
    result = await queue(l9["worker"])
    assert result.dequeued == 1
    assert states(l9)["990900022"] == "none"


async def test_a_bad_detail_filter_queues_nothing(l9: dict[str, Any]) -> None:
    q(
        l9["dsn"],
        "INSERT INTO ops.setting (key, value, updated_by) VALUES ('listings.detail_filter', %s, 'l9-test') "
        "RETURNING key",
        Jsonb({"min_sqft": "big"}),
    )
    add_listing(l9, "990900031")
    result = await queue(l9["worker"])
    assert not result.filter_valid and result.queued == 0
    assert states(l9) == {"990900031": "none"}


# ------------------------------------------------------------------------------------------ run


async def test_a_run_writes_the_detail_the_office_and_the_history(l9: dict[str, Any]) -> None:
    lid = add_listing(l9, "990900041", state="queued", agent="Stored Agent")
    mock = DetailMock()
    result = await run(l9["worker"], mock)
    assert result.outcome == "ok" and result.requests_made == 1
    assert mock.pids == ["990900041"]
    assert mock.requests[0].url.params["listing_id"] == "890900041"
    assert states(l9) == {"990900041": "done"}

    rows = q(
        l9["dsn"],
        "SELECT insurance_estimate, property_tax_rate, description, stories, source_id, created_by, "
        "raw_record_id, tax_history -> 0 ->> 'year' FROM core.listing_detail WHERE listing_id = %s",
        lid,
    )
    assert rows == [
        (
            1200,
            Decimal("0.5123"),
            "Synthetic remark one.\n\nSynthetic remark two.",
            2,
            l9["detail_source"],
            ACTOR,
            rows[0][6],
            "2025",
        )
    ]
    # listing_office comes from listingAgents[].brokerName. A stored agent stays (only an empty column fills).
    listing = q(
        l9["dsn"],
        "SELECT listing_agent, listing_office, mls_name, field_source FROM core.listing WHERE id = %s",
        lid,
    )[0]
    assert listing[:3] == ("Stored Agent", "Example Realty", "Synthetic MLS")
    assert listing[3]["listing_office"] == l9["detail_source"]
    assert q(
        l9["dsn"],
        "SELECT scheme, external_id FROM core.listing_external_id WHERE listing_id = %s ORDER BY scheme",
        lid,
    ) == [("mls", "Synthetic MLS:SYN00041"), ("redfin", "990900041")]

    raw = q(
        l9["dsn"],
        "SELECT external_id, source_id, parse_status, entity_type, entity_id, "
        "payload ? 'belowTheFold', payload ? 'avm', payload ? 'popularityInfo' FROM raw.record WHERE id = %s",
        rows[0][6],
    )
    assert raw == [("redfin:990900041:detail", l9["detail_source"], "ok", "listing", lid, True, False, False)]

    events = q(
        l9["dsn"],
        "SELECT kind, price, status, source_id, detail ->> 'origin' FROM core.listing_event "
        "WHERE listing_id = %s ORDER BY at",
        lid,
    )
    assert events == [
        ("sold", None, "sold", l9["detail_source"], "detail_history"),
        ("listed", 401000, "active", l9["detail_source"], "detail_history"),
    ]
    audit = q(
        l9["dsn"],
        "SELECT table_name, action, field FROM ops.audit_log WHERE actor = %s ORDER BY id",
        ACTOR,
    )
    assert audit == [
        ("core.listing_detail", "insert", None),
        ("core.listing", "update", "listing_office"),
        ("core.listing", "update", "mls_name"),
        # PC-3 writes the tax rows of the same stored payload (realtyapi_normalize_records).
        ("core.tax_history", "insert", None),
    ]


async def test_history_events_are_not_duplicated(l9: dict[str, Any]) -> None:
    lid = add_listing(l9, "990900051", state="queued")
    # The search sink wrote "listed" at the first sighting, one day after the list date, with the same price.
    q(
        l9["dsn"],
        "INSERT INTO core.listing_event (listing_id, at, kind, price, status, source_id) "
        "VALUES (%s, %s, 'listed', 401000, 'active', %s) RETURNING id",
        lid,
        datetime(2025, 11, 2, 6, tzinfo=UTC),
        l9["search_source"],
    )
    await run(l9["worker"], DetailMock())
    kinds = q(l9["dsn"], "SELECT kind FROM core.listing_event WHERE listing_id = %s ORDER BY at", lid)
    assert [k[0] for k in kinds] == ["sold", "listed"]

    # A second detail of the same listing (for example an import of a stored response) adds no event.
    async with (
        await psycopg.AsyncConnection.connect(l9["worker"], autocommit=True) as conn,
        conn.transaction(),
    ):
        raw_id = (
            await (
                await conn.execute(
                    "SELECT raw_record_id FROM core.listing_detail WHERE listing_id = %s", (lid,)
                )
            ).fetchone()
        )[0]  # type: ignore[index]
        data = d.detail_data(d.parse_detail(detail_body("990900051", "890900051")))
        result = await d.apply_detail(
            conn,
            listing_id=lid,
            data=data,
            raw_id=raw_id,
            source_id=l9["detail_source"],
            run_id=None,
            fetched_at=datetime.now(UTC),
        )
    assert result is not None and result.events == 0 and not result.created
    assert q(l9["dsn"], "SELECT count(*) FROM core.listing_event WHERE listing_id = %s", lid) == [(2,)]
    assert q(l9["dsn"], "SELECT count(*) FROM core.listing_detail WHERE listing_id = %s", lid) == [(1,)]


async def test_utah_rows_go_first_then_newest_first(l9: dict[str, Any]) -> None:
    add_listing(l9, "990900061", utah=False, list_date=date(2026, 11, 13), state="queued")
    add_listing(l9, "990900062", utah=True, list_date=date(2026, 10, 1), state="queued")
    add_listing(l9, "990900063", utah=True, list_date=date(2026, 11, 10), state="queued")
    mock = DetailMock()
    result = await run(l9["worker"], mock, max_details=2)
    assert result.outcome == "ok"
    assert mock.pids == ["990900063", "990900062"]
    assert states(l9) == {"990900061": "queued", "990900062": "done", "990900063": "done"}
    mock = DetailMock()
    await run(l9["worker"], mock)
    assert mock.pids == ["990900061"]


async def test_the_daily_limit_stops_the_queue(l9: dict[str, Any]) -> None:
    # One enabled search part: the detail job keeps the credits of one search run.
    with psycopg.connect(l9["dsn"], autocommit=True) as conn:
        conn.execute(
            "INSERT INTO jobs.search_part (provider_key, area_id, kind, query, label) "
            "VALUES (%s, %s, 'polygon', %s, 'l9-test-a')",
            (PROVIDER_KEY, l9["slco"], Jsonb({"polygon": RING})),
        )
    reserve = search_run_credit_limit(1)
    set_budget(l9, daily_credit_limit=reserve + 2)
    for n in range(1, 5):
        add_listing(l9, f"99090007{n}", list_date=date(2026, 11, n), state="queued")
    mock = DetailMock()
    result = await run(l9["worker"], mock)
    assert result.outcome == "ok" and result.requests_made == 2
    assert mock.pids == ["990900074", "990900073"]
    # The next run of the same day sends no request. The queue waits for the next day.
    mock = DetailMock()
    result = await run(l9["worker"], mock)
    assert result.outcome == "ok" and mock.requests == []
    assert sorted(states(l9).values()) == ["done", "done", "queued", "queued"]


async def test_a_budget_refusal_stops_the_queue_and_keeps_the_received_details(l9: dict[str, Any]) -> None:
    # The second detail costs 3 credits. The counter corrects the day count to 4. The daily limit of 4
    # then refuses the third request before it leaves.
    set_budget(l9, daily_credit_limit=4)
    for n in range(1, 5):
        add_listing(l9, f"99090008{n}", list_date=date(2026, 11, n), state="queued")
    mock = DetailMock(used=[1, 3])
    result = await run(l9["worker"], mock)
    assert result.outcome == "ok" and result.requests_made == 2
    assert states(l9) == {
        "990900081": "queued",
        "990900082": "queued",
        "990900083": "done",
        "990900084": "done",
    }
    assert q(
        l9["dsn"],
        "SELECT count(*) FROM core.listing_detail l JOIN core.listing c ON c.id = l.listing_id "
        "WHERE c.created_by = 'l9-test'",
    ) == [(2,)]
    refused = q(l9["dsn"], "SELECT refused FROM jobs.provider_usage WHERE provider_key = %s", PROVIDER_KEY)
    assert refused == [(1,)]


async def test_a_404_marks_the_listing_and_the_others_continue(l9: dict[str, Any]) -> None:
    add_listing(l9, "990900091", list_date=date(2026, 11, 2), state="queued")
    add_listing(l9, "990900092", list_date=date(2026, 11, 1), state="queued")
    mock = DetailMock(statuses={"990900091": 404})
    result = await run(l9["worker"], mock)
    assert result.outcome == "ok" and mock.pids == ["990900091", "990900092"]
    assert states(l9) == {"990900091": "error", "990900092": "done"}
    # An error listing is never queued again by the queue step.
    await queue(l9["worker"])
    assert states(l9)["990900091"] == "error"


async def test_a_run_queues_new_listings_for_the_next_run(l9: dict[str, Any]) -> None:
    add_listing(l9, "990900101")
    add_listing(l9, "990900102", builder=True)
    mock = DetailMock()
    result = await run(l9["worker"], mock)
    assert result.outcome == "ok" and mock.requests == []
    assert states(l9) == {"990900101": "queued", "990900102": "skipped"}
    await run(l9["worker"], mock)
    assert mock.pids == ["990900101"]


async def test_a_disabled_provider_sends_no_detail_request(l9: dict[str, Any]) -> None:
    add_listing(l9, "990900111", state="queued")
    q(l9["dsn"], "UPDATE jobs.provider SET enabled = false WHERE key = %s RETURNING key", PROVIDER_KEY)
    mock = DetailMock()
    result = await run(l9["worker"], mock)
    assert result.outcome == "blocked" and mock.requests == []
    assert states(l9) == {"990900111": "queued"}


async def test_a_reprocess_run_is_refused_and_sends_nothing(l9: dict[str, Any]) -> None:
    connector = d.RealtyApiRedfinDetailConnector(api_key=ApiKey(FAKE_KEY))
    mock = DetailMock()
    async with chain(l9["worker"], mock) as (pool, budgeted):  # type: ignore[arg-type]
        with pytest.raises(RunError):
            await execute_run(pool, connector, reprocess=True, egress=budgeted)
    assert mock.requests == []


def test_the_window_constant_is_the_design_value() -> None:
    assert d.HISTORY_MATCH_WINDOW == timedelta(days=2)


async def test_an_open_search_run_makes_the_detail_run_wait(l9: dict[str, Any]) -> None:
    add_listing(l9, "990900121", state="queued")
    q(
        l9["dsn"],
        "INSERT INTO jobs.run (source_id, kind, requested_by) VALUES (%s, 'pull', 'l9-test') RETURNING id",
        l9["search_source"],
    )
    mock = DetailMock()
    result = await run(l9["worker"], mock)
    assert result.outcome == "ok" and mock.requests == []
    assert states(l9) == {"990900121": "queued"}


async def test_the_queue_step_skips_a_row_that_another_transaction_holds(l9: dict[str, Any]) -> None:
    held = add_listing(l9, "990900131")
    add_listing(l9, "990900132")
    with psycopg.connect(l9["dsn"]) as other:
        other.execute("SELECT id FROM core.listing WHERE id = %s FOR UPDATE", (held,))
        result = await queue(l9["worker"])
        other.rollback()
    assert result.queued == 1
    assert states(l9) == {"990900131": "none", "990900132": "queued"}
    await queue(l9["worker"])
    assert states(l9)["990900131"] == "queued"


# ------------------------------------------------------------------------------------------ review findings


def add_nul(body: dict[str, Any]) -> None:
    remarks = body["details"]["aboveTheFold"]["mainHouseInfo"]["marketingRemarks"]
    remarks[0]["marketingRemark"] = "Synthetic\x00 remark one."
    body["details"]["belowTheFold"]["schoolsInfo"]["servingThisHomeSchools"][0]["name"] = "School\x00 One"


async def test_a_nul_character_is_removed_and_the_run_keeps_each_detail(l9: dict[str, Any]) -> None:
    """Review finding of L9: Postgres refuses U+0000. finish() removes it before the writes."""
    nul = add_listing(l9, "990900141", list_date=date(2026, 11, 2), state="queued")
    add_listing(l9, "990900142", list_date=date(2026, 11, 1), state="queued")
    mock = DetailMock(edits={"990900141": add_nul})
    result = await run(l9["worker"], mock)
    assert result.outcome == "ok" and mock.pids == ["990900141", "990900142"]
    assert states(l9) == {"990900141": "done", "990900142": "done"}
    rows = q(
        l9["dsn"],
        "SELECT description, schools -> 0 ->> 'name' FROM core.listing_detail WHERE listing_id = %s",
        nul,
    )
    assert rows == [("Synthetic remark one.\n\nSynthetic remark two.", "School One")]


async def test_a_write_error_of_one_listing_keeps_the_other_details(
    l9: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review finding of L9: each listing has its own savepoint. One bad listing never loses the run."""
    # With no clean step, Postgres refuses the U+0000 character of the first listing.
    monkeypatch.setattr(d, "clean_payload", lambda value: value)
    add_listing(l9, "990900151", list_date=date(2026, 11, 3), state="queued")
    add_listing(l9, "990900152", list_date=date(2026, 11, 2), state="queued")
    add_listing(l9, "990900153", list_date=date(2026, 11, 1), state="queued")
    mock = DetailMock(edits={"990900151": add_nul})
    connector = d.RealtyApiRedfinDetailConnector(api_key=ApiKey(FAKE_KEY))
    result = await run(l9["worker"], mock, connector)
    assert result.outcome == "ok" and len(mock.pids) == 3
    assert states(l9) == {"990900151": "error", "990900152": "done", "990900153": "done"}
    assert connector.stats.errors["write"] == 1 and connector.stats.written == 2
    # The bad listing is not requested again. The next run sends no request.
    mock = DetailMock()
    await run(l9["worker"], mock)
    assert mock.requests == []
    # The owner queues it again (runbook listing-details.md, section 4). A reject raw record is not reused:
    # the next run requests the detail again and writes it.
    monkeypatch.undo()
    q(
        l9["dsn"],
        "UPDATE core.listing SET detail_state = 'queued' WHERE created_by = 'l9-test' "
        "AND detail_state = 'error' RETURNING id",
    )
    mock = DetailMock(edits={"990900151": add_nul})
    result = await run(l9["worker"], mock)
    assert result.outcome == "ok" and mock.pids == ["990900151"]
    assert states(l9)["990900151"] == "done"


async def test_a_listing_that_a_search_transaction_holds_stays_queued_and_is_written_later(
    l9: dict[str, Any],
) -> None:
    """Review finding of L9: finish() never waits for a held listing row. No deadlock, no lost run."""
    held = add_listing(l9, "990900161", list_date=date(2026, 11, 2), state="queued")
    add_listing(l9, "990900162", list_date=date(2026, 11, 1), state="queued")
    with psycopg.connect(l9["dsn"]) as search:
        # The search merge holds the listing row (for example its last_seen_at update).
        search.execute("UPDATE core.listing SET last_seen_at = now() WHERE id = %s", (held,))
        connector = d.RealtyApiRedfinDetailConnector(api_key=ApiKey(FAKE_KEY))
        result = await run(l9["worker"], DetailMock(), connector)
        search.rollback()
    assert result.outcome == "ok"
    assert connector.stats.busy == 1 and connector.stats.written == 1
    assert states(l9) == {"990900161": "queued", "990900162": "done"}
    # The raw record of the held listing is stored. The next run writes it with 0 requests.
    assert q(
        l9["dsn"],
        "SELECT count(*) FROM raw.record WHERE external_id = 'redfin:990900161:detail' AND is_current",
    ) == [(1,)]
    mock = DetailMock()
    connector = d.RealtyApiRedfinDetailConnector(api_key=ApiKey(FAKE_KEY))
    result = await run(l9["worker"], mock, connector)
    assert result.outcome == "ok" and mock.requests == []
    assert connector.stats.stored_written == 1
    assert states(l9) == {"990900161": "done", "990900162": "done"}
    assert q(l9["dsn"], "SELECT count(*) FROM core.listing_detail WHERE listing_id = %s", held) == [(1,)]


async def test_a_search_run_that_starts_during_the_fetch_stops_the_queue(l9: dict[str, Any]) -> None:
    """Review finding of L9: two runs must not overlap. The detail run stops and keeps its details."""
    for n in range(1, 4):
        add_listing(l9, f"99090017{n}", list_date=date(2026, 11, n), state="queued")

    def start_search(n: int) -> None:
        if n == 0:
            q(
                l9["dsn"],
                "INSERT INTO jobs.run (source_id, kind, requested_by) VALUES (%s, 'pull', 'l9-test') "
                "RETURNING id",
                l9["search_source"],
            )

    mock = DetailMock(on_request=start_search)
    connector = d.RealtyApiRedfinDetailConnector(api_key=ApiKey(FAKE_KEY))
    result = await run(l9["worker"], mock, connector)
    assert result.outcome == "ok" and mock.pids == ["990900173"]
    assert connector.stats.stop_reason == "search_run_open"
    assert states(l9) == {"990900171": "queued", "990900172": "queued", "990900173": "done"}


async def test_the_provider_lock_of_another_run_makes_the_detail_run_wait(l9: dict[str, Any]) -> None:
    """Review finding of L9: one provider lock for the search run and the detail run (design 6.3)."""
    add_listing(l9, "990900181", state="queued")
    with psycopg.connect(l9["dsn"], autocommit=True) as other:
        other.execute("SELECT pg_advisory_lock(%s, hashtext(%s))", (d.PROVIDER_LOCK_NS, PROVIDER_KEY))
        mock = DetailMock()
        result = await run(l9["worker"], mock)
        other.execute("SELECT pg_advisory_unlock(%s, hashtext(%s))", (d.PROVIDER_LOCK_NS, PROVIDER_KEY))
    assert result.outcome == "ok" and mock.requests == []
    assert states(l9) == {"990900181": "queued"}
    # A search run that takes the lock with wait=True waits until the detail run ends.
    async with (
        await psycopg.AsyncConnection.connect(l9["worker"], autocommit=True) as conn,
        conn.transaction(),
    ):
        assert await d.take_provider_lock(conn, wait=True) is True
        assert await d.take_provider_lock(conn, wait=False) is True  # The same transaction holds it.


async def test_a_listing_first_seen_30_days_late_gets_one_listed_event(l9: dict[str, Any]) -> None:
    """Review finding of L9: the history "Listed" event and the search sighting are one event."""
    lid = add_listing(l9, "990900191", state="queued")
    # The search sink wrote "listed" at the first sighting, 30 days after the list date, with a new price.
    q(
        l9["dsn"],
        "INSERT INTO core.listing_event (listing_id, at, kind, price, status, source_id) "
        "VALUES (%s, %s, 'listed', 389000, 'active', %s) RETURNING id",
        lid,
        datetime(2025, 12, 1, 6, tzinfo=UTC),
        l9["search_source"],
    )
    await run(l9["worker"], DetailMock())
    kinds = q(
        l9["dsn"], "SELECT kind, source_id FROM core.listing_event WHERE listing_id = %s ORDER BY at", lid
    )
    assert kinds == [("sold", l9["detail_source"]), ("listed", l9["search_source"])]


async def test_the_detail_job_sends_no_request_before_the_first_load_import(
    l9: dict[str, Any], tmp_path: Path
) -> None:
    """Review finding of L9: owner decision "First pull". Import the stored responses. Do not pay again."""
    q(l9["dsn"], "DELETE FROM ops.setting WHERE key = %s RETURNING key", d.IMPORT_SETTING_KEY)
    stored = add_listing(l9, "990900201", list_date=date(2026, 11, 2), state="queued")
    add_listing(l9, "990900202", list_date=date(2026, 11, 1), state="queued")
    mock = DetailMock()
    result = await run(l9["worker"], mock)
    assert result.outcome == "ok" and mock.requests == []
    assert states(l9) == {"990900201": "queued", "990900202": "queued"}

    # The import of the stored responses: one file of a listing, one of a listing that does not exist yet,
    # one bad file and one file with another name.
    write_detail_file(tmp_path, "990900201")
    write_detail_file(tmp_path, "990900203")
    (tmp_path / "990900204.json").write_text("{not json", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("x", encoding="utf-8")
    result, importer = await import_run(l9["worker"], tmp_path)
    assert result.outcome == "ok" and result.requests_made == 0
    assert importer.stats.files == 3 and importer.stats.bad_files == 1
    assert importer.stats.written == 1 and importer.stats.listing_missing == 1
    assert states(l9)["990900201"] == "done"
    assert q(
        l9["dsn"], "SELECT insurance_estimate FROM core.listing_detail WHERE listing_id = %s", stored
    ) == [(1200,)]
    raw = q(
        l9["dsn"],
        "SELECT external_id, parse_status, parse_error FROM raw.record WHERE source_id = %s "
        "ORDER BY external_id",
        l9["detail_source"],
    )
    assert raw == [
        ("redfin:990900201:detail", "ok", None),
        ("redfin:990900203:detail", "skipped", "listing_missing"),
    ]

    # The guard is off after the import. The listing with no stored response gets its request.
    mock = DetailMock()
    result = await run(l9["worker"], mock)
    assert result.outcome == "ok" and mock.pids == ["990900202"]

    # A listing of a stored response that appears later gets the stored detail with 0 requests.
    add_listing(l9, "990900203", state="queued")
    mock = DetailMock()
    result = await run(l9["worker"], mock)
    assert result.outcome == "ok" and mock.requests == []
    assert states(l9)["990900203"] == "done"

    # A second import changes nothing.
    result, importer = await import_run(l9["worker"], tmp_path)
    assert result.outcome == "ok" and importer.stats.skipped_present == 2 and importer.stats.stored == 0


async def test_an_import_of_an_empty_folder_fails_and_keeps_the_guard(
    l9: dict[str, Any], tmp_path: Path
) -> None:
    q(l9["dsn"], "DELETE FROM ops.setting WHERE key = %s RETURNING key", d.IMPORT_SETTING_KEY)
    with pytest.raises(RunError):
        await import_run(l9["worker"], tmp_path)
    async with await psycopg.AsyncConnection.connect(l9["worker"], autocommit=True) as conn:
        assert await d.import_required(conn) is True

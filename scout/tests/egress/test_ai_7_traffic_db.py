"""Database tests of the statewide event cache (work package AI-7, subsystem-area-intel.md row AI-7).

Acceptance checks:
- The provider is disabled without a key.
- A cache younger than 15 minutes gives 0 requests.
- Two calls within 6 s are refused by the gap rule.
- The Idaho field map maps 28 fields and does not need EventCategory or County (also in the unit tests).

Rules of these tests:
- No test sends a request to the network. Each request goes to an httpx.MockTransport.
- The key is a fake test value. A test proves that no log line and no ledger row holds it.
- Each test connects as scout_worker, so the tests also prove the grants of the worker role.
scout/ops/ci/egress.sh runs this folder on an empty postgis/postgis:16-3.6 server.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from scout.connectors import traffic511
from scout.connectors.idaho511 import IDAHO_FEED, idaho_cache
from scout.connectors.traffic511 import StatewideEventCache, TrafficFeed, events_near
from scout.connectors.udot_events import UDOT_FEED, udot_cache
from scout.egress.http import EgressBusy, EgressHttpClient

FIXTURES = Path(__file__).resolve().parents[1] / "connectors" / "fixtures"
FAKE_KEY = "fake-key-AI7-" + "4c2e9b7d1a"
# The test listing of subsystem-area-intel.md (Salt Lake City).
SLC = (-111.8931668, 40.7319291)
BOISE = (-116.1960, 43.5826)
LAYERS = ("udot_events", "idaho511_events")
PROVIDERS = ("udot-traffic", "idaho-511")

SETUP_SQL = """
DELETE FROM core.activity_item WHERE layer_key IN ('udot_events', 'idaho511_events');
UPDATE core.gis_layer SET last_ok_at = NULL, last_error_at = NULL, fail_streak = 0, state = 'active'
 WHERE key IN ('udot_events', 'idaho511_events');
DELETE FROM jobs.egress_host;
UPDATE ops.setting SET value = 'false', updated_by = 'ai7-test' WHERE key = 'egress.global_pause';
UPDATE jobs.provider SET enabled = true, daily_request_budget = 50, paused_until = NULL, block_count = 0
 WHERE key IN ('udot-traffic', 'idaho-511');
"""
# The worker test cleanup deletes jobs.run. The cache rows refer to a run, so they go first.
TEARDOWN_SQL = """
DELETE FROM core.activity_item WHERE layer_key IN ('udot_events', 'idaho511_events');
UPDATE core.gis_layer SET last_ok_at = NULL, fail_streak = 0 WHERE key IN ('udot_events', 'idaho511_events');
"""


class StaticKeys:
    def __init__(self, key: str | None) -> None:
        self.key = key

    def key_for(self, key_file: str) -> str | None:
        return self.key


class Recorder:
    """A mock upstream. It records each request and answers with the next prepared response."""

    def __init__(self, *responses: tuple[int, Any]) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        status, body = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        content = body if isinstance(body, bytes) else json.dumps(body).encode()
        return httpx.Response(status, content=content, headers={"content-type": "application/json"})


def _fixture(name: str) -> list[dict[str, Any]]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture
def ai7(db: dict[str, str]) -> Iterator[dict[str, str]]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute(SETUP_SQL)  # type: ignore[arg-type]
    try:
        yield db
    finally:
        with psycopg.connect(db["dsn"], autocommit=True) as conn:
            conn.execute(TEARDOWN_SQL)  # type: ignore[arg-type]


def _sql(db: dict[str, str], query: str, *args: Any) -> list[tuple[Any, ...]]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        cur = conn.execute(query, args or None)  # type: ignore[arg-type]
        return cur.fetchall() if cur.description else []


@asynccontextmanager
async def cache_for(
    dsn: str, feed: TrafficFeed, recorder: Recorder | None, *, key: str | None = FAKE_KEY, **kwargs: Any
) -> AsyncIterator[tuple[StatewideEventCache, AsyncConnectionPool]]:
    pool = AsyncConnectionPool(dsn, kwargs={"autocommit": True}, min_size=1, max_size=6, open=False)
    await pool.open(wait=True, timeout=30)
    transport = httpx.MockTransport(recorder) if recorder is not None else None
    client = EgressHttpClient(pool, container="worker", transport=transport, **kwargs)
    factory = udot_cache if feed is UDOT_FEED else idaho_cache
    try:
        yield factory(pool, client, keys=StaticKeys(key)), pool
    finally:
        await client.aclose()
        await pool.close()


# ---------------------------------------------------------------- install state


def test_install_rows(ai7: dict[str, str]) -> None:
    rows = _sql(
        ai7,
        """
        SELECT key, egress_class, hosts, path_prefixes, min_gap_ms, daily_request_budget
          FROM jobs.provider WHERE key IN ('udot-traffic', 'idaho-511') ORDER BY key
        """,
    )
    assert rows == [
        ("idaho-511", "open_data", ["511.idaho.gov"], ["/api/v2/get/event"], 6000, 50),
        ("udot-traffic", "open_data", ["www.udottraffic.utah.gov"], ["/api/v2/get/event"], 6000, 50),
    ]
    layers = _sql(
        ai7,
        """
        SELECT key, query_mode, item_table, provider_key
          FROM core.gis_layer WHERE key = ANY(%s) ORDER BY key
        """,
        list(LAYERS),
    )
    assert layers == [
        ("idaho511_events", "statewide_cache", "activity_item", "idaho-511"),
        ("udot_events", "statewide_cache", "activity_item", "udot-traffic"),
    ]
    sources = _sql(
        ai7, "SELECT slug, provider_key, storage_rule FROM core.source WHERE slug = ANY(%s)", list(PROVIDERS)
    )
    assert sorted(sources) == [
        ("idaho-511", "idaho-511", "expire"),
        ("udot-traffic", "udot-traffic", "expire"),
    ]


def test_migration_installs_the_providers_disabled() -> None:
    path = Path(__file__).resolve().parents[2] / "db" / "migrations" / "1040_ai_7_event_cache.sql"
    up = path.read_text(encoding="utf-8").split("-- migrate:down", 1)[0]
    assert up.count("', false, 'open_data',") == 2
    assert "enabled = true" not in up


# ---------------------------------------------------------------- disabled without a key


async def test_no_key_gives_off_and_no_request(ai7: dict[str, str]) -> None:
    recorder = Recorder((200, _fixture("ai7_udot_events.json")))
    async with cache_for(ai7["worker"], UDOT_FEED, recorder, key=None) as (cache, _):
        result = await cache.ensure_fresh()
    assert (result.outcome, result.reason, result.requests_made) == ("off", "no_key", 0)
    assert result.report_outcome == "off"
    assert recorder.requests == []
    assert _sql(ai7, "SELECT count(*) FROM jobs.request_log")[0][0] == 0


async def test_disabled_provider_gives_off_and_no_request(ai7: dict[str, str]) -> None:
    _sql(ai7, "UPDATE jobs.provider SET enabled = false WHERE key = 'udot-traffic'")
    recorder = Recorder((200, _fixture("ai7_udot_events.json")))
    async with cache_for(ai7["worker"], UDOT_FEED, recorder) as (cache, _):
        result = await cache.ensure_fresh()
    assert (result.outcome, result.reason, result.requests_made) == ("off", "provider_disabled", 0)
    assert recorder.requests == []


async def test_layer_off_gives_off(ai7: dict[str, str]) -> None:
    _sql(ai7, "UPDATE core.gis_layer SET state = 'off' WHERE key = 'udot_events'")
    recorder = Recorder((200, []))
    async with cache_for(ai7["worker"], UDOT_FEED, recorder) as (cache, _):
        result = await cache.ensure_fresh()
    assert (result.outcome, result.reason) == ("off", "layer_off")
    assert recorder.requests == []


# ---------------------------------------------------------------- refresh and cache


async def test_refresh_stores_events_and_the_fresh_cache_sends_nothing(
    ai7: dict[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    recorder = Recorder((200, _fixture("ai7_udot_events.json")))
    async with cache_for(ai7["worker"], UDOT_FEED, recorder) as (cache, pool):
        first = await cache.ensure_fresh()
        second = await cache.ensure_fresh()
        async with pool.connection() as conn:
            near = await events_near(conn, "udot_events", *SLC, 1609)
            far = await events_near(conn, "udot_events", -113.5841, 37.1041, 1609)

    assert (first.outcome, first.requests_made, first.items, first.skipped, first.rejects) == (
        "ok",
        1,
        3,
        2,
        1,
    )
    assert (second.outcome, second.requests_made) == ("cached", 0)
    assert second.report_outcome == "cached"
    assert len(recorder.requests) == 1

    request = recorder.requests[0]
    assert request.url.host == "www.udottraffic.utah.gov"
    assert request.url.path == "/api/v2/get/event"
    assert request.url.params["key"] == FAKE_KEY
    assert request.url.params["format"] == "json"

    assert [r["external_id"] for r in near] == ["9001", "9002"]
    assert near[0]["distance_m"] < 50
    assert near[1]["kind"] == "closure" and near[1]["full_closure"] is True
    assert [r["external_id"] for r in far] == ["9006"]

    rows = _sql(
        ai7,
        """
        SELECT a.external_id, a.created_by, s.slug, GeometryType(a.geom::geometry)
          FROM core.activity_item a JOIN core.source s ON s.id = a.source_id
         WHERE a.layer_key = 'udot_events' ORDER BY a.external_id
        """,
    )
    assert rows == [
        ("9001", "connector:udot-traffic", "udot-traffic", "LINESTRING"),
        ("9002", "connector:udot-traffic", "udot-traffic", "POINT"),
        ("9006", "connector:udot-traffic", "udot-traffic", "POINT"),
    ]
    raw = _sql(ai7, "SELECT external_id, payload::text, parse_status, expires_at IS NOT NULL FROM raw.record")
    assert {r[0] for r in raw} == {
        "udot_events:9001",
        "udot_events:9002",
        "udot_events:9005",
        "udot_events:9006",
    }
    assert all("ContactPhone" not in r[1] and "DetourPolyline" not in r[1] and r[3] for r in raw)
    assert {r[0]: r[2] for r in raw}["udot_events:9005"] == "reject"
    run = _sql(
        ai7,
        "SELECT outcome, complete_pull, requests_made, rows_created FROM jobs.run WHERE id = %s",
        first.run_id,
    )
    assert run == [("ok", True, 1, 3)]

    # The key is in no ledger row and in no log line.
    ledger = _sql(ai7, "SELECT host, outcome, provider_key FROM jobs.request_log")
    assert ledger == [("www.udottraffic.utah.gov", "ok", "udot-traffic")]
    assert FAKE_KEY not in caplog.text
    assert FAKE_KEY not in json.dumps(_sql(ai7, "SELECT to_jsonb(r) FROM jobs.request_log r"), default=str)
    assert FAKE_KEY not in json.dumps(_sql(ai7, "SELECT to_jsonb(r) FROM raw.record r"), default=str)


async def test_cache_younger_than_15_minutes_gives_zero_requests(ai7: dict[str, str]) -> None:
    recorder = Recorder((200, _fixture("ai7_udot_events.json")))
    async with cache_for(ai7["worker"], UDOT_FEED, recorder) as (cache, _):
        assert (await cache.ensure_fresh()).outcome == "ok"
        _sql(ai7, "DELETE FROM jobs.egress_host")
        _sql(
            ai7,
            "UPDATE core.gis_layer SET last_ok_at = now() - interval '14 minutes' WHERE key = 'udot_events'",
        )
        young = await cache.ensure_fresh()
        _sql(
            ai7,
            "UPDATE core.gis_layer SET last_ok_at = now() - interval '16 minutes' WHERE key = 'udot_events'",
        )
        old = await cache.ensure_fresh()
    assert (young.outcome, young.requests_made) == ("cached", 0)
    assert (old.outcome, old.requests_made) == ("ok", 1)
    assert len(recorder.requests) == 2


async def test_two_calls_within_6_s_are_refused_by_the_gap_rule(ai7: dict[str, str]) -> None:
    recorder = Recorder((500, b"server error"), (200, _fixture("ai7_udot_events.json")))
    async with cache_for(ai7["worker"], UDOT_FEED, recorder) as (cache, _):
        first = await cache.ensure_fresh()
        second = await cache.ensure_fresh()
        forced = await cache.ensure_fresh(force=True)
    assert (first.outcome, first.reason, first.requests_made) == ("error", "HTTP 500.", 1)
    assert (second.outcome, second.reason, second.requests_made) == ("gap", "gap_rule", 0)
    assert second.report_outcome == "budget"
    assert (forced.outcome, forced.requests_made) == ("gap", 0)
    assert len(recorder.requests) == 1
    assert _sql(ai7, "SELECT fail_streak FROM core.gis_layer WHERE key = 'udot_events'") == [(1,)]


async def test_egress_client_keeps_the_6_s_gap_of_the_provider(ai7: dict[str, str]) -> None:
    """The second layer of the gap rule: the egress client refuses a second request inside 6 s."""
    recorder = Recorder((200, []))
    pool = AsyncConnectionPool(ai7["worker"], kwargs={"autocommit": True}, min_size=1, max_size=4, open=False)
    await pool.open(wait=True, timeout=30)
    client = EgressHttpClient(pool, transport=httpx.MockTransport(recorder), max_gap_wait_s=1.0)
    try:
        await client.get(UDOT_FEED.url, provider_key="udot-traffic", params={"key": FAKE_KEY})
        with pytest.raises(EgressBusy):
            await client.get(UDOT_FEED.url, provider_key="udot-traffic", params={"key": FAKE_KEY})
    finally:
        await client.aclose()
        await pool.close()
    assert len(recorder.requests) == 1


async def test_daily_limit(ai7: dict[str, str]) -> None:
    _sql(ai7, "UPDATE jobs.provider SET daily_request_budget = 1 WHERE key = 'udot-traffic'")
    recorder = Recorder((200, _fixture("ai7_udot_events.json")))
    async with cache_for(ai7["worker"], UDOT_FEED, recorder) as (cache, _):
        assert (await cache.ensure_fresh()).outcome == "ok"
        _sql(ai7, "DELETE FROM jobs.egress_host")
        result = await cache.ensure_fresh(force=True)
    assert (result.outcome, result.reason, result.requests_made) == ("budget", "daily_limit", 0)
    assert len(recorder.requests) == 1


async def test_http_403_pauses_the_provider(ai7: dict[str, str]) -> None:
    recorder = Recorder((403, b"forbidden"))
    async with cache_for(ai7["worker"], UDOT_FEED, recorder) as (cache, _):
        result = await cache.ensure_fresh()
        _sql(ai7, "DELETE FROM jobs.egress_host")
        again = await cache.ensure_fresh()
    assert (result.outcome, result.reason, result.requests_made) == ("blocked", "http_block", 1)
    assert (again.outcome, again.reason, again.requests_made) == ("blocked", "provider_paused", 0)
    assert _sql(
        ai7, "SELECT paused_until > now(), block_count FROM jobs.provider WHERE key = 'udot-traffic'"
    ) == [(True, 1)]


async def test_http_401_and_bad_body_give_error(ai7: dict[str, str]) -> None:
    recorder = Recorder((401, b'{"Message": "Invalid key"}'), (200, {"Message": "not a list"}))
    async with cache_for(ai7["worker"], UDOT_FEED, recorder) as (cache, _):
        first = await cache.ensure_fresh()
        _sql(ai7, "DELETE FROM jobs.egress_host")
        second = await cache.ensure_fresh()
    assert (first.outcome, first.reason) == ("error", "HTTP 401. The key is not valid.")
    assert (second.outcome, second.reason) == ("error", "The response is not a JSON list of events.")
    assert FAKE_KEY not in (first.reason or "") + (second.reason or "")


async def test_an_event_that_left_the_feed_is_not_current(ai7: dict[str, str]) -> None:
    events = _fixture("ai7_udot_events.json")
    without_closure = [e for e in events if e["ID"] != 9002]
    recorder = Recorder((200, events), (200, without_closure))
    async with cache_for(ai7["worker"], UDOT_FEED, recorder) as (cache, pool):
        assert (await cache.ensure_fresh()).outcome == "ok"
        # Move the first refresh one hour back. Then the result does not depend on the order of two now()
        # values of the database. The WSL2 clock can step back a small amount under load.
        _sql(
            ai7,
            """
            UPDATE core.activity_item SET last_seen_at = last_seen_at - interval '1 hour'
             WHERE layer_key = 'udot_events';
            UPDATE core.gis_layer SET last_ok_at = last_ok_at - interval '1 hour' WHERE key = 'udot_events';
            DELETE FROM jobs.egress_host;
            """,
        )
        assert (await cache.ensure_fresh(force=True)).outcome == "ok"
        async with pool.connection() as conn:
            near = await events_near(conn, "udot_events", *SLC, 1609)
    assert [r["external_id"] for r in near] == ["9001"]
    # The row stays until the purge time. A stored report can still show it.
    assert _sql(ai7, "SELECT count(*) FROM core.activity_item WHERE external_id = '9002'") == [(1,)]


async def test_locked_field_keeps_its_value(ai7: dict[str, str]) -> None:
    recorder = Recorder((200, _fixture("ai7_udot_events.json")))
    async with cache_for(ai7["worker"], UDOT_FEED, recorder) as (cache, _):
        assert (await cache.ensure_fresh()).outcome == "ok"
        _sql(
            ai7,
            """
            UPDATE core.activity_item SET title = 'Owner title', locked_fields = '{title}'
             WHERE layer_key = 'udot_events' AND external_id = '9001'
            """,
        )
        _sql(ai7, "DELETE FROM jobs.egress_host")
        assert (await cache.ensure_fresh(force=True)).outcome == "ok"
    assert _sql(ai7, "SELECT title FROM core.activity_item WHERE external_id = '9001'") == [("Owner title",)]


async def test_idaho_refresh(ai7: dict[str, str]) -> None:
    recorder = Recorder((200, _fixture("ai7_idaho511_events.json")))
    async with cache_for(ai7["worker"], IDAHO_FEED, recorder) as (cache, pool):
        result = await cache.ensure_fresh()
        async with pool.connection() as conn:
            near = await events_near(conn, "idaho511_events", *BOISE, 1609)
    assert (result.outcome, result.items, result.rejects) == ("ok", 2, 0)
    assert recorder.requests[0].url.host == "511.idaho.gov"
    assert [r["external_id"] for r in near] == ["501", "502"]
    detail = _sql(
        ai7,
        "SELECT detail FROM core.activity_item WHERE layer_key = 'idaho511_events' AND external_id = '501'",
    )
    assert detail[0][0]["cause"] == "Construction"
    assert "county" not in detail[0][0] and "category" not in detail[0][0]


async def test_global_pause_gives_off(ai7: dict[str, str]) -> None:
    _sql(ai7, "UPDATE ops.setting SET value = 'true' WHERE key = 'egress.global_pause'")
    recorder = Recorder((200, []))
    async with cache_for(ai7["worker"], UDOT_FEED, recorder) as (cache, _):
        result = await cache.ensure_fresh()
    assert (result.outcome, result.reason, result.requests_made) == ("off", "global_pause", 0)
    assert recorder.requests == []


# ---------------------------------------------------------------- review fixes (2026-11-15)


def _event(ident: int, **changes: Any) -> dict[str, Any]:
    """Return a valid closure near Salt Lake City with the given ID."""
    record = dict(next(e for e in _fixture("ai7_udot_events.json") if e["ID"] == 9002))
    record["ID"] = ident
    record.update(changes)
    return record


async def test_nan_and_nul_values_do_not_stop_the_feed(ai7: dict[str, str]) -> None:
    """json.loads accepts NaN. PostgreSQL refuses U+0000. The cache stores both records with clean values."""
    body = json.dumps(
        [
            _event(9101),
            _event(9102, PlannedEndDate=float("nan"), Reported=float("inf")),
            _event(9103, Description="a\x00b", Comment="c\x00d", Restrictions={"W\x00": "x\x00y"}),
            _event(9104),
        ]
    ).encode()
    assert b"NaN" in body and b"\\u0000" in body
    recorder = Recorder((200, body))
    async with cache_for(ai7["worker"], UDOT_FEED, recorder) as (cache, _):
        result = await cache.ensure_fresh()
        again = await cache.ensure_fresh()
    assert (result.outcome, result.items, result.rejects) == ("ok", 4, 0)
    assert (again.outcome, again.requests_made) == ("cached", 0)
    rows = _sql(
        ai7,
        """
        SELECT external_id, description, ends_on, detail->>'comment' FROM core.activity_item
         WHERE layer_key = 'udot_events' ORDER BY external_id
        """,
    )
    assert [r[0] for r in rows] == ["9101", "9102", "9103", "9104"]
    assert rows[1][2] is None
    assert rows[2][1] == "ab" and rows[2][3] == "cd"


async def test_one_record_that_the_database_refuses_is_a_reject(
    ai7: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """One bad record between two good records. The savepoint keeps the good records."""
    # Without the clean step, U+0000 goes to the database. PostgreSQL refuses it.
    monkeypatch.setattr(traffic511, "_clean_text", lambda text: text)
    events = [_event(9201), _event(9202, Description="a\x00b"), _event(9203)]
    recorder = Recorder((200, events))
    async with cache_for(ai7["worker"], UDOT_FEED, recorder) as (cache, pool):
        result = await cache.ensure_fresh()
        again = await cache.ensure_fresh()
        async with pool.connection() as conn:
            near = await events_near(conn, "udot_events", *SLC, 1609)
    assert (result.outcome, result.items, result.rejects, result.requests_made) == ("ok", 2, 1, 1)
    assert (again.outcome, again.requests_made) == ("cached", 0)
    assert sorted(r["external_id"] for r in near) == ["9201", "9203"]
    run = _sql(ai7, "SELECT outcome, rows_created, rejects FROM jobs.run WHERE id = %s", result.run_id)
    assert run == [("ok", 2, 1)]
    assert len(recorder.requests) == 1


async def test_a_mapping_fault_for_one_record_is_a_reject(
    ai7: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    real = traffic511.map_event

    def faulty(feed: TrafficFeed, record: Any, *, now: Any) -> Any:
        if record.get("ID") == 9302:
            raise ValueError("Invalid value NaN")
        return real(feed, record, now=now)

    monkeypatch.setattr(traffic511, "map_event", faulty)
    recorder = Recorder((200, [_event(9301), _event(9302), _event(9303)]))
    async with cache_for(ai7["worker"], UDOT_FEED, recorder) as (cache, _):
        result = await cache.ensure_fresh()
    assert (result.outcome, result.items, result.rejects) == ("ok", 2, 1)
    raw = _sql(ai7, "SELECT parse_status, parse_error FROM raw.record WHERE external_id = 'udot_events:9302'")
    assert raw == [("reject", "The mapping failed: ValueError.")]


async def test_no_egress_client_gives_error_and_a_finished_run(ai7: dict[str, str]) -> None:
    """EgressUnavailable is not a SendRefused error. The run still ends and the layer counts the failure."""
    pool = AsyncConnectionPool(ai7["worker"], kwargs={"autocommit": True}, min_size=1, max_size=4, open=False)
    await pool.open(wait=True, timeout=30)
    try:
        result = await udot_cache(pool, None, keys=StaticKeys(FAKE_KEY)).ensure_fresh()
    finally:
        await pool.close()
    assert (result.outcome, result.reason, result.requests_made) == ("error", "EgressUnavailable", 0)
    assert result.report_outcome == "error"
    run = _sql(
        ai7, "SELECT outcome, finished_at IS NOT NULL, error FROM jobs.run WHERE id = %s", result.run_id
    )
    assert run == [("error", True, "EgressUnavailable")]
    layer = _sql(
        ai7, "SELECT fail_streak, last_error_at IS NOT NULL FROM core.gis_layer WHERE key = 'udot_events'"
    )
    assert layer == [(1, True)]


async def test_a_failure_of_the_final_write_gives_error_and_no_key(
    ai7: dict[str, str], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    async def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(f"https://example.invalid/?key={FAKE_KEY}")

    monkeypatch.setattr(traffic511.StatewideEventCache, "_store", boom)
    recorder = Recorder((200, [_event(9401)]))
    async with cache_for(ai7["worker"], UDOT_FEED, recorder) as (cache, _):
        result = await cache.ensure_fresh()
    assert (result.outcome, result.reason, result.requests_made) == ("error", "RuntimeError", 1)
    run = _sql(
        ai7, "SELECT outcome, finished_at IS NOT NULL, error FROM jobs.run WHERE id = %s", result.run_id
    )
    assert run == [("error", True, "RuntimeError")]
    assert _sql(ai7, "SELECT fail_streak FROM core.gis_layer WHERE key = 'udot_events'") == [(1,)]
    assert FAKE_KEY not in caplog.text


async def test_six_parallel_calls_send_one_request(ai7: dict[str, str]) -> None:
    """Six callers on a pool of 6 connections: 1 request, no exception, no pool timeout."""
    recorder = Recorder((200, _fixture("ai7_udot_events.json")))
    async with cache_for(ai7["worker"], UDOT_FEED, recorder) as (cache, pool):
        results = await asyncio.wait_for(
            asyncio.gather(*(cache.ensure_fresh() for _ in range(6)), return_exceptions=True), 60
        )
        async with pool.connection() as conn:
            cur = await conn.execute("SHOW lock_timeout")
            assert await cur.fetchone() == ("0",)
    assert all(isinstance(r, traffic511.CacheResult) for r in results), results
    outcomes = sorted(r.outcome for r in results)
    assert outcomes.count("ok") == 1
    assert set(outcomes) <= {"ok", "cached", "gap"}
    assert sum(r.requests_made for r in results) == 1
    assert len(recorder.requests) == 1
    assert _sql(ai7, "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory'") == [(0,)]


async def test_a_refresh_in_another_process_gives_gap_and_no_exception(
    ai7: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(traffic511, "FEED_LOCK_WAIT_S", 1.2)
    monkeypatch.setattr(traffic511, "FEED_LOCK_POLL_S", 0.2)
    recorder = Recorder((200, _fixture("ai7_udot_events.json")))
    with psycopg.connect(ai7["worker"], autocommit=True) as other:
        other.execute("SELECT pg_advisory_lock(%s, hashtext(%s))", (traffic511.FEED_LOCK_NS, "udot_events"))
        async with cache_for(ai7["worker"], UDOT_FEED, recorder) as (cache, pool):
            held = await cache.ensure_fresh()
            other.execute(
                "SELECT pg_advisory_unlock(%s, hashtext(%s))", (traffic511.FEED_LOCK_NS, "udot_events")
            )
            free = await cache.ensure_fresh()
            assert pool.get_stats()["pool_available"] == pool.get_stats()["pool_size"]
    assert (held.outcome, held.reason, held.requests_made) == ("gap", "refresh_in_progress", 0)
    assert held.report_outcome == "budget"
    assert (free.outcome, free.requests_made) == ("ok", 1)
    assert len(recorder.requests) == 1

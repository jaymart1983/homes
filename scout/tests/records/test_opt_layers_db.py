"""Database tests of the optional parts (work package OPT-LAYERS).

The tests need SCOUT_TEST_PG_URL (scout/ops/ci/records.sh sets it). Each run uses the real egress client
of scout.egress with a mock transport. No test sends a request to a real host.

Checks:
- Install defaults: each provider and each schedule is off. A run with the provider off ends "blocked"
  and sends 0 requests. The DABS import with its switch off reads no file.
- Crime, air quality and weather runs write core.ref_layer and core.ref_feature. A complete run removes
  the old features. A run that is not complete keeps them.
- No key reaches raw.record, jobs.run or jobs.request_log.
- Google place IDs (money guard): each request has the field mask "places.id". A place gets one lookup
  in 365 days. The daily limit stops the run. A locked column and a closed place get no change.
- Utah DABS: the import sets the licence types, changes nothing the second time, removes a licence that
  left the file, and stops at the shrink guard.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from scout.connectors.optional import airnow, crime, utah_dabs, weather
from scout.connectors.optional import google_place_ids as gpi
from scout.egress.http import EgressHttpClient
from scout.ingest.connector import Connector
from scout.ingest.provider_state import GLOBAL_PAUSE_KEY
from scout.ingest.runner import RunError, RunResult, execute_run
from tests.jobs.conftest import database  # noqa: F401

FIXTURES = Path(__file__).resolve().parents[1] / "connectors" / "fixtures" / "opt_layers"
PROVIDERS = ("opt-crime-boise", "airnow", "nws-weather", "google-place-ids", "utah-dabs")
LAYERS = ("crime_boise", "air_quality", "weather_forecast")
HOSTS = ("services1.arcgis.com", "www.airnowapi.org", "api.weather.gov", "places.googleapis.com")
TEST_KEY = "dbtestkey" + "0" * 23  # Not a real key. Low entropy for the secret scan.
NOW = datetime(2026, 11, 15, 14, 25, tzinfo=UTC)

CLEAN_SQL = """
DELETE FROM core.ref_feature WHERE layer_key = ANY (%(layers)s);
DELETE FROM core.ref_layer WHERE key = ANY (%(layers)s);
DELETE FROM jobs.google_place_lookup;
DELETE FROM ops.notification WHERE kind = 'provider.disabled' AND refs ->> 'provider' = ANY (%(sources)s);
DELETE FROM ops.audit_log WHERE route = ANY (%(sources)s);
DELETE FROM raw.record WHERE source_id IN (SELECT id FROM core.source WHERE slug = ANY (%(sources)s));
DELETE FROM core.place WHERE created_by = 'test:opt-layers';
DELETE FROM jobs.request_log WHERE provider_key = ANY (%(sources)s);
DELETE FROM jobs.run WHERE source_id IN (SELECT id FROM core.source WHERE slug = ANY (%(sources)s));
DELETE FROM jobs.egress_host WHERE host = ANY (%(hosts)s);
UPDATE jobs.provider SET enabled = false, paused_until = NULL, pause_reason = NULL, block_count = 0
 WHERE key = ANY (%(sources)s);
"""


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def clean(conn: psycopg.Connection) -> None:
    args = {"layers": list(LAYERS), "sources": list(PROVIDERS), "hosts": list(HOSTS)}
    for statement in CLEAN_SQL.split(";"):
        if statement.strip():
            conn.execute(statement, args)  # type: ignore[arg-type]


@pytest.fixture
def db(database: dict[str, str]) -> Iterator[dict[str, str]]:  # noqa: F811
    """Remove the rows of this package. Global pause off. Each provider stays off (install default)."""
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        clean(conn)
        conn.execute("UPDATE ops.setting SET value = 'false' WHERE key = %s", (GLOBAL_PAUSE_KEY,))
    try:
        yield database
    finally:
        with psycopg.connect(database["dsn"], autocommit=True) as conn:
            clean(conn)
            conn.execute("UPDATE ops.setting SET value = 'true' WHERE key = %s", (GLOBAL_PAUSE_KEY,))


def sql(db: dict[str, str], query: str, *args: object) -> list[tuple[Any, ...]]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        cur = conn.execute(query, args)  # type: ignore[arg-type]
        return cur.fetchall() if cur.description else []


def one(db: dict[str, str], query: str, *args: object) -> Any:
    return sql(db, query, *args)[0][0]


def enable(db: dict[str, str], key: str) -> None:
    sql(db, "UPDATE jobs.provider SET enabled = true, min_gap_ms = 0 WHERE key = %s", key)


class Mock:
    """Mock transport handler. It keeps each request and gives the answer of the handler function."""

    def __init__(self, handler: Callable[[httpx.Request, int], httpx.Response]) -> None:
        self.handler = handler
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.handler(request, len(self.requests))


def run(
    db: dict[str, str],
    connector: Connector,
    mock: Mock | None = None,
    *,
    params: dict[str, Any] | None = None,
    reprocess: bool = False,
) -> RunResult:
    mock = mock or Mock(lambda request, n: httpx.Response(500))

    async def go() -> RunResult:
        pool = AsyncConnectionPool(
            db["worker"], kwargs={"autocommit": True}, min_size=1, max_size=6, open=False
        )
        await pool.open(wait=True, timeout=30)
        client = EgressHttpClient(pool, container="worker", transport=httpx.MockTransport(mock))
        try:
            return await execute_run(pool, connector, params=params, egress=client, reprocess=reprocess)
        finally:
            await client.aclose()
            await pool.close()

    return asyncio.run(go())


def stored_text(db: dict[str, str]) -> str:
    """Return the text of each stored row that could hold a key."""
    parts = [
        one(db, "SELECT coalesce(string_agg(row_to_json(r)::text, ' '), '') FROM raw.record r"),
        one(db, "SELECT coalesce(string_agg(row_to_json(r)::text, ' '), '') FROM jobs.run r"),
        one(db, "SELECT coalesce(string_agg(row_to_json(r)::text, ' '), '') FROM jobs.request_log r"),
        one(db, "SELECT coalesce(string_agg(row_to_json(r)::text, ' '), '') FROM core.ref_feature r"),
    ]
    return " ".join(parts)


# ---------------------------------------------------------------- install defaults


def test_each_switch_is_off_after_install(db: dict[str, str]) -> None:
    found = sql(db, "SELECT key, enabled FROM jobs.provider WHERE key = ANY (%s)", list(PROVIDERS))
    assert sorted(found) == sorted((key, False) for key in PROVIDERS)
    kinds = sql(db, "SELECT kind, enabled FROM jobs.schedule WHERE kind LIKE 'optional.%%' ORDER BY kind")
    assert kinds == [
        ("optional.air_quality", False),
        ("optional.crime_boise", False),
        ("optional.google_place_ids", False),
        ("optional.weather", False),
    ]
    assert one(db, "SELECT storage_rule FROM core.source WHERE slug = 'google-place-ids'") == "id_only"
    assert one(db, "SELECT cost_per_request_usd FROM jobs.provider WHERE key = 'google-place-ids'") == 0


def test_a_run_with_the_provider_off_sends_no_request(db: dict[str, str]) -> None:
    connectors: list[Connector] = [
        crime.BoiseCrime(),
        airnow.AirNowConnector(env={airnow.KEY_ENV: TEST_KEY}, now=NOW),
        weather.NwsWeatherConnector(),
        gpi.GooglePlaceIdConnector(env={gpi.KEY_ENV: TEST_KEY}),
        utah_dabs.UtahDabsImport(Path("/nonexistent/dabs.csv")),
    ]
    for connector in connectors:
        mock = Mock(lambda request, n: httpx.Response(200, json=[]))
        result = run(db, connector, mock)
        assert result.outcome == "blocked", connector.key
        assert "disabled" in (result.error or "")
        assert mock.requests == []
    assert (
        one(db, "SELECT count(*) FROM jobs.request_log WHERE provider_key = ANY (%s)", list(PROVIDERS)) == 0
    )
    assert one(db, "SELECT count(*) FROM core.ref_layer WHERE key = ANY (%s)", list(LAYERS)) == 0


# ---------------------------------------------------------------- crime


def crime_handler(features: list[dict[str, Any]]) -> Callable[[httpx.Request, int], httpx.Response]:
    def handler(request: httpx.Request, n: int) -> httpx.Response:
        if request.url.params.get("returnIdsOnly") == "true":
            assert "CURRENT_TIMESTAMP - INTERVAL '90' DAY" in request.url.params["where"]
            return httpx.Response(200, json={"objectIds": [f["id"] for f in features]})
        wanted = {int(i) for i in request.url.params["objectIds"].split(",")}
        return httpx.Response(
            200, json={"type": "FeatureCollection", "features": [f for f in features if f["id"] in wanted]}
        )

    return handler


def test_crime_run_writes_features_and_removes_old_ones(db: dict[str, str]) -> None:
    enable(db, "opt-crime-boise")
    features = fixture("boise_crime_chunk.json")["features"]
    result = run(db, crime.BoiseCrime(), Mock(crime_handler(features)))
    assert result.outcome == "ok" and result.complete_pull and result.requests_made == 2
    layer = sql(
        db,
        "SELECT l.name, l.layer_group, l.attribution, l.feature_count, l.imported_at IS NOT NULL, s.slug, "
        "l.map_style ->> 'color_field' FROM core.ref_layer l JOIN core.source s ON s.id = l.source_id "
        "WHERE l.key = 'crime_boise'",
    )
    assert layer == [
        (
            "Crime reports (Boise, last 90 days)",
            "other",
            "Boise Police Department, City of Boise",
            3,
            True,
            "opt-crime-boise",
            "CrimeType",
        )
    ]
    rows = sql(
        db,
        "SELECT external_id, name, properties ->> 'CrimeType', ST_GeometryType(geom::geometry) "
        "FROM core.ref_feature WHERE layer_key = 'crime_boise' ORDER BY external_id",
    )
    assert rows == [
        ("1197394", "Larceny/Theft Offenses", "Property", "ST_Point"),
        ("1197439", "Drug/Narcotic Offenses", "Society", "ST_Point"),
        ("1197441", "Drug/Narcotic Offenses", "Society", "ST_Point"),
    ]
    assert one(db, "SELECT array_agg(DISTINCT host) FROM jobs.request_log") == ["services1.arcgis.com"]

    # The oldest charge left the time window. The next complete run removes it.
    again = run(db, crime.BoiseCrime(), Mock(crime_handler(features[:2])))
    assert again.outcome == "ok"
    assert one(db, "SELECT count(*) FROM core.ref_feature WHERE layer_key = 'crime_boise'") == 2
    assert one(db, "SELECT feature_count FROM core.ref_layer WHERE key = 'crime_boise'") == 2


# ---------------------------------------------------------------- air quality


def air_handler(request: httpx.Request, n: int) -> httpx.Response:
    assert request.url.params["API_KEY"] == TEST_KEY
    name = "airnow_utah.json" if request.url.params["BBOX"].startswith("-112.3") else "airnow_ada.json"
    return httpx.Response(200, json=fixture(name))


def test_air_run_writes_monitors_and_stores_no_key(db: dict[str, str]) -> None:
    enable(db, "airnow")
    connector = airnow.AirNowConnector(env={airnow.KEY_ENV: TEST_KEY}, now=NOW)
    result = run(db, connector, Mock(air_handler))
    assert result.outcome == "ok" and result.complete_pull and result.requests_made == 2
    rows = sql(
        db,
        "SELECT name, (properties ->> 'aqi')::int, properties ->> 'category', properties ->> 'parameter' "
        "FROM core.ref_feature WHERE layer_key = 'air_quality' ORDER BY name",
    )
    assert rows == [
        ("Hawthorne", 62, "2", "PM2.5"),
        ("Herriman", 105, "3", "PM2.5"),
        ("Meridian St. Luke's", 17, "1", "PM2.5"),
        ("White Pine", 30, "1", "OZONE"),
    ]
    assert TEST_KEY not in stored_text(db)
    assert one(db, "SELECT array_agg(DISTINCT host) FROM jobs.request_log") == ["www.airnowapi.org"]
    assert one(db, "SELECT note FROM core.ref_layer WHERE key = 'air_quality'").startswith("Preliminary")

    # A second run with the same data changes no feature.
    again = run(db, airnow.AirNowConnector(env={airnow.KEY_ENV: TEST_KEY}, now=NOW), Mock(air_handler))
    assert again.counters.rows_created == 0 and again.counters.rows_updated == 0


def air_rows(count: int) -> list[dict[str, Any]]:
    """Return one AirNow row for each of count monitors in the Utah box."""
    return [
        {
            "Latitude": 40.5 + n * 0.01,
            "Longitude": -111.9,
            "UTC": "2026-11-15T14:00",
            "Parameter": "PM2.5",
            "AQI": 40 + n,
            "SiteName": f"Monitor {n:02d}",
            "AgencyName": "Test agency",
            "IntlAQSCode": f"8404903530{n:02d}",
        }
        for n in range(count)
    ]


def test_air_run_with_fewer_monitors_removes_the_other_points(db: dict[str, str]) -> None:
    """The layer shows live values. A complete run is the truth: the shrink guard must not keep old values."""
    enable(db, "airnow")

    def handler(count: int) -> Callable[[httpx.Request, int], httpx.Response]:
        def answer(request: httpx.Request, n: int) -> httpx.Response:
            utah = request.url.params["BBOX"].startswith("-112.3")
            return httpx.Response(200, json=air_rows(count) if utah else [])

        return answer

    first = run(db, airnow.AirNowConnector(env={airnow.KEY_ENV: TEST_KEY}, now=NOW), Mock(handler(12)))
    assert first.outcome == "ok" and first.complete_pull
    assert one(db, "SELECT feature_count FROM core.ref_layer WHERE key = 'air_quality'") == 12

    second = run(db, airnow.AirNowConnector(env={airnow.KEY_ENV: TEST_KEY}, now=NOW), Mock(handler(4)))
    assert second.outcome == "ok" and second.complete_pull, second.error
    rows = sql(db, "SELECT name FROM core.ref_feature WHERE layer_key = 'air_quality' ORDER BY name")
    assert rows == [(f"Monitor {n:02d}",) for n in range(4)]
    assert one(db, "SELECT feature_count FROM core.ref_layer WHERE key = 'air_quality'") == 4

    # A run that is not complete (one box fails) removes nothing.
    def one_box_fails(request: httpx.Request, n: int) -> httpx.Response:
        utah = request.url.params["BBOX"].startswith("-112.3")
        return httpx.Response(200, json=air_rows(1)) if utah else httpx.Response(500)

    with pytest.raises(RunError):
        run(db, airnow.AirNowConnector(env={airnow.KEY_ENV: TEST_KEY}, now=NOW), Mock(one_box_fails))
    assert one(db, "SELECT count(*) FROM core.ref_feature WHERE layer_key = 'air_quality'") == 4


def test_air_run_without_a_key_sends_no_request(db: dict[str, str]) -> None:
    enable(db, "airnow")
    mock = Mock(air_handler)
    with pytest.raises(RunError) as info:
        run(db, airnow.AirNowConnector(env={airnow.KEY_FILE_ENV: "/nonexistent/key"}, now=NOW), mock)
    assert "No AirNow API key" in (info.value.result.error or "")
    assert mock.requests == []


def test_air_block_status_pauses_the_provider(db: dict[str, str]) -> None:
    enable(db, "airnow")
    connector = airnow.AirNowConnector(env={airnow.KEY_ENV: TEST_KEY}, now=NOW)
    result = run(db, connector, Mock(lambda request, n: httpx.Response(429)))
    assert result.outcome == "blocked"
    assert one(db, "SELECT paused_until > now() FROM jobs.provider WHERE key = 'airnow'") is True
    assert TEST_KEY not in stored_text(db)


# ---------------------------------------------------------------- weather


def test_weather_run_and_a_failed_point(db: dict[str, str]) -> None:
    enable(db, "nws-weather")
    forecast = fixture("nws_forecast_slc.json")

    def good(request: httpx.Request, n: int) -> httpx.Response:
        assert request.headers["accept"] == "application/geo+json"
        assert request.url.path.startswith("/gridpoints/") and request.url.path.endswith("/forecast")
        return httpx.Response(200, json=forecast)

    result = run(db, weather.NwsWeatherConnector(), Mock(good))
    assert result.outcome == "ok" and result.complete_pull and result.requests_made == 6
    rows = sql(
        db,
        "SELECT external_id, name, properties ->> 'label', jsonb_array_length(properties -> 'periods') "
        "FROM core.ref_feature WHERE layer_key = 'weather_forecast' ORDER BY external_id",
    )
    assert len(rows) == 6
    assert rows[0] == ("boise-downtown", "Boise", "56°F", 6)
    assert "icon" not in stored_text(db)

    # One grid cell fails. The run is not complete. Each point stays.
    colder = json.loads(json.dumps(forecast))
    colder["properties"]["periods"][0]["temperature"] = 31

    def one_fails(request: httpx.Request, n: int) -> httpx.Response:
        return httpx.Response(503) if n == 1 else httpx.Response(200, json=colder)

    again = run(db, weather.NwsWeatherConnector(), Mock(one_fails))
    assert again.outcome == "ok" and not again.complete_pull
    labels = dict(
        sql(
            db,
            "SELECT external_id, properties ->> 'label' FROM core.ref_feature WHERE layer_key = %s",
            LAYERS[2],
        )
    )
    assert labels["slc-downtown"] == "56°F", "The failed point keeps its old forecast."
    assert labels["lehi"] == "31°F" and len(labels) == 6


# ---------------------------------------------------------------- Google place IDs


@pytest.fixture
def places(db: dict[str, str]) -> dict[str, int]:
    """Insert test places near Salt Lake City. Return name -> id."""
    sql(
        db,
        "INSERT INTO core.source (slug, name, kind) VALUES ('opt-test', 'OPT-LAYERS test rows', 'api') "
        "ON CONFLICT (slug) DO NOTHING",
    )
    spec = [
        # name, category, address, city, zip, locked, status_user
        ("Red Rock Tavern", "bar", "254 S 200 W", "Salt Lake City", "84101", False, None),
        ("The Copper Onion", "restaurant", "111 E Broadway", "Salt Lake City", "84111", False, None),
        (
            "Broadway Centre Cinemas",
            "entertainment",
            "111 E Broadway",
            "Salt Lake City",
            "84111",
            False,
            None,
        ),
        ("Lehi Bistro", "restaurant", None, "Lehi", "84043", False, None),
        ("Locked Cafe", "coffee", "10 Main St", "Salt Lake City", "84101", True, None),
        ("Closed Pub", "bar", "12 Main St", "Salt Lake City", "84101", False, "closed"),
    ]
    ids = {}
    for n, (name, category, address, city, zip_code, locked, status) in enumerate(spec):
        ids[name] = one(
            db,
            """
            INSERT INTO core.place (category, name, geom, address_line, city, state, postal_code,
                                    locked_fields, status_user, status_user_by, status_user_at,
                                    source_id, created_by, updated_by)
            SELECT %s, %s, ST_SetSRID(ST_MakePoint(-111.89 + %s * 0.001, 40.76), 4326)::geography, %s, %s,
                   'UT', %s, %s, %s, %s, %s, s.id, 'test:opt-layers', 'test:opt-layers'
              FROM core.source s WHERE s.slug = 'opt-test'
            RETURNING id
            """,
            category,
            name,
            n,
            address,
            city,
            zip_code,
            ["google_place_id", "alcohol_licence"] if locked else [],
            status,
            "user:1" if status else None,
            NOW if status else None,
        )
    return ids


def google_handler(answers: dict[str, list[str]]) -> Callable[[httpx.Request, int], httpx.Response]:
    def handler(request: httpx.Request, n: int) -> httpx.Response:
        assert request.method == "POST" and request.url.path == "/v1/places:searchText"
        assert request.headers["x-goog-fieldmask"] == "places.id"
        assert request.headers["x-goog-api-key"] == TEST_KEY
        assert request.url.query == b""
        body = json.loads(request.content)
        name = body["textQuery"].split(",")[0]
        return httpx.Response(200, json={"places": [{"id": i} for i in answers.get(name, [])]})

    return handler


ANSWERS = {
    "Red Rock Tavern": ["ChIJredrocktavern001"],
    "The Copper Onion": ["ChIJcopperonion0001", "ChIJcopperonion0002"],
}


def test_google_run_stores_ids_only_and_does_not_ask_again(
    db: dict[str, str], places: dict[str, int]
) -> None:
    enable(db, "google-place-ids")
    mock = Mock(google_handler(ANSWERS))
    result = run(db, gpi.GooglePlaceIdConnector(env={gpi.KEY_ENV: TEST_KEY}), mock)
    assert result.outcome == "ok", result.error
    # Red Rock, Copper Onion and Lehi Bistro. Not the cinema (category), the locked cafe or the closed pub.
    assert len(mock.requests) == 3 and result.requests_made == 3
    ids = dict(sql(db, "SELECT name, google_place_id FROM core.place WHERE created_by = 'test:opt-layers'"))
    assert ids["Red Rock Tavern"] == "ChIJredrocktavern001"
    assert [v for k, v in ids.items() if k != "Red Rock Tavern"] == [None] * 5
    lookups = dict(sql(db, "SELECT place_id, outcome FROM jobs.google_place_lookup"))
    assert lookups == {
        places["Red Rock Tavern"]: "match",
        places["The Copper Onion"]: "ambiguous",
        places["Lehi Bistro"]: "none",
    }
    # Provenance and audit of the changed column.
    source_id = one(db, "SELECT id FROM core.source WHERE slug = 'google-place-ids'")
    row = sql(
        db,
        "SELECT (field_source ->> 'google_place_id')::int, updated_by FROM core.place WHERE id = %s",
        places["Red Rock Tavern"],
    )
    assert row == [(source_id, "connector:google-place-ids")]
    audit = sql(
        db, "SELECT row_id, field, old_value, new_value FROM ops.audit_log WHERE route = 'google-place-ids'"
    )
    assert audit == [(str(places["Red Rock Tavern"]), "google_place_id", None, "ChIJredrocktavern001")]
    # Storage rule: a raw record holds the Scout id, the outcome and the place ID only. No key anywhere.
    payloads = [r[0] for r in sql(db, "SELECT payload FROM raw.record ORDER BY id")]
    assert all(set(p) == {"place_id", "outcome", "google_place_id"} for p in payloads)
    assert TEST_KEY not in stored_text(db)
    assert one(db, "SELECT array_agg(DISTINCT host) FROM jobs.request_log") == ["places.googleapis.com"]

    # The next run finds no place without a lookup. It sends 0 requests.
    mock2 = Mock(google_handler(ANSWERS))
    again = run(db, gpi.GooglePlaceIdConnector(env={gpi.KEY_ENV: TEST_KEY}), mock2)
    assert again.outcome == "ok" and mock2.requests == []

    # After 365 days, a place with no ID gets a new lookup. The place with an ID does not.
    sql(db, "UPDATE jobs.google_place_lookup SET looked_up_at = now() - interval '366 days'")
    mock3 = Mock(google_handler(ANSWERS))
    run(db, gpi.GooglePlaceIdConnector(env={gpi.KEY_ENV: TEST_KEY}), mock3)
    assert len(mock3.requests) == 2

    # A reprocess run sends no request and does not move the lookup time.
    before = sql(db, "SELECT place_id, looked_up_at FROM jobs.google_place_lookup ORDER BY 1")
    reprocess = run(db, gpi.GooglePlaceIdConnector(), reprocess=True)
    assert reprocess.outcome == "ok" and reprocess.requests_made == 0
    assert sql(db, "SELECT place_id, looked_up_at FROM jobs.google_place_lookup ORDER BY 1") == before


def test_google_limits(db: dict[str, str], places: dict[str, int]) -> None:
    enable(db, "google-place-ids")
    # The params value limit lowers the run limit.
    mock = Mock(google_handler({}))
    result = run(db, gpi.GooglePlaceIdConnector(env={gpi.KEY_ENV: TEST_KEY}), mock, params={"limit": 1})
    assert result.outcome == "ok" and len(mock.requests) == 1
    # A lower provider budget lowers the daily limit. One request left today: 2 allowed, 1 sent.
    sql(db, "UPDATE jobs.provider SET daily_request_budget = 2 WHERE key = 'google-place-ids'")
    mock = Mock(google_handler({}))
    result = run(db, gpi.GooglePlaceIdConnector(env={gpi.KEY_ENV: TEST_KEY}), mock)
    assert result.outcome == "ok" and len(mock.requests) == 1
    # No request left today: the run ends "budget" and sends 0 requests.
    mock = Mock(google_handler({}))
    result = run(db, gpi.GooglePlaceIdConnector(env={gpi.KEY_ENV: TEST_KEY}), mock)
    assert result.outcome == "budget" and mock.requests == []
    sql(db, "UPDATE jobs.provider SET daily_request_budget = 300 WHERE key = 'google-place-ids'")


def test_google_response_with_other_fields_stops_the_run(db: dict[str, str], places: dict[str, int]) -> None:
    enable(db, "google-place-ids")

    def handler(request: httpx.Request, n: int) -> httpx.Response:
        return httpx.Response(200, json={"places": [{"id": "ChIJredrocktavern001", "rating": 4.5}]})

    mock = Mock(handler)
    with pytest.raises(RunError) as info:
        run(db, gpi.GooglePlaceIdConnector(env={gpi.KEY_ENV: TEST_KEY}), mock)
    assert "field mask" in (info.value.result.error or "")
    assert len(mock.requests) == 1, "The run must stop at the first such response."
    assert one(db, "SELECT count(*) FROM core.place WHERE google_place_id IS NOT NULL") == 0
    assert "rating" not in stored_text(db)
    # The worker turned off the provider. The next run sends no request.
    assert one(db, "SELECT enabled FROM jobs.provider WHERE key = 'google-place-ids'") is False
    assert one(db, "SELECT count(*) FROM ops.notification WHERE kind = 'provider.disabled'") == 1
    again = Mock(handler)
    assert run(db, gpi.GooglePlaceIdConnector(env={gpi.KEY_ENV: TEST_KEY}), again).outcome == "blocked"
    assert again.requests == []


def google_ids(n: int) -> dict[str, Any]:
    return {"places": [{"id": f"ChIJtestplace{n:06d}"}]}


def lookups(db: dict[str, str]) -> dict[int, str]:
    return dict(sql(db, "SELECT place_id, outcome FROM jobs.google_place_lookup"))


@pytest.mark.parametrize("status", [500, 429, 401])
def test_google_failure_after_a_good_answer_keeps_the_earlier_lookups(
    db: dict[str, str], places: dict[str, int], status: int
) -> None:
    """Answer 3 is a failure. The lookups 1 and 2 stay, and the next run does not ask for them again."""
    enable(db, "google-place-ids")
    sql(db, "UPDATE core.place SET category = 'bar' WHERE id = %s", places["Broadway Centre Cinemas"])

    def handler(request: httpx.Request, n: int) -> httpx.Response:
        return httpx.Response(status) if n == 3 else httpx.Response(200, json=google_ids(n))

    mock = Mock(handler)
    result = run(db, gpi.GooglePlaceIdConnector(env={gpi.KEY_ENV: TEST_KEY}), mock)
    assert result.outcome == "ok", result.error
    assert len(mock.requests) == 3, "The request loop must stop at the failure."
    first, second = places["Red Rock Tavern"], places["The Copper Onion"]
    assert lookups(db) == {first: "match", second: "match"}
    assert one(db, "SELECT count(*) FROM core.place WHERE google_place_id IS NOT NULL") == 2

    sql(db, "UPDATE jobs.provider SET paused_until = NULL, block_count = 0 WHERE key = 'google-place-ids'")
    asked: list[str] = []

    def good(request: httpx.Request, n: int) -> httpx.Response:
        asked.append(json.loads(request.content)["textQuery"].split(",")[0])
        return httpx.Response(200, json=google_ids(10 + n))

    again = run(db, gpi.GooglePlaceIdConnector(env={gpi.KEY_ENV: TEST_KEY}), Mock(good))
    assert again.outcome == "ok"
    assert sorted(asked) == ["Broadway Centre Cinemas", "Lehi Bistro"]


def test_google_failure_at_the_first_answer_fails_the_run(db: dict[str, str], places: dict[str, int]) -> None:
    enable(db, "google-place-ids")
    mock = Mock(lambda request, n: httpx.Response(500))
    with pytest.raises(RunError) as info:
        run(db, gpi.GooglePlaceIdConnector(env={gpi.KEY_ENV: TEST_KEY}), mock)
    assert "HTTP 500" in (info.value.result.error or "")
    assert len(mock.requests) == 1 and lookups(db) == {}


def test_google_bad_request_for_one_place_does_not_block_the_queue(
    db: dict[str, str], places: dict[str, int]
) -> None:
    """A place that always gives HTTP 400 gets the outcome "error". The other places get their lookup."""
    enable(db, "google-place-ids")

    def handler(request: httpx.Request, n: int) -> httpx.Response:
        name = json.loads(request.content)["textQuery"].split(",")[0]
        return httpx.Response(400) if name == "Red Rock Tavern" else httpx.Response(200, json=google_ids(n))

    mock = Mock(handler)
    result = run(db, gpi.GooglePlaceIdConnector(env={gpi.KEY_ENV: TEST_KEY}), mock)
    assert result.outcome == "ok", result.error
    assert len(mock.requests) == 3
    assert lookups(db) == {
        places["Red Rock Tavern"]: "error",
        places["The Copper Onion"]: "match",
        places["Lehi Bistro"]: "match",
    }
    payloads = [r[0] for r in sql(db, "SELECT payload FROM raw.record ORDER BY id")]
    assert all(set(p) == {"place_id", "outcome", "google_place_id"} for p in payloads)
    # The next run does not ask again for the place with the error.
    mock2 = Mock(handler)
    assert run(db, gpi.GooglePlaceIdConnector(env={gpi.KEY_ENV: TEST_KEY}), mock2).outcome == "ok"
    assert mock2.requests == []
    # After ERROR_RETRY_DAYS the place gets a new lookup. The 365 days apply to the other outcomes.
    sql(
        db,
        "UPDATE jobs.google_place_lookup SET looked_up_at = now() - make_interval(days => %s)",
        gpi.ERROR_RETRY_DAYS + 1,
    )
    mock3 = Mock(handler)
    run(db, gpi.GooglePlaceIdConnector(env={gpi.KEY_ENV: TEST_KEY}), mock3)
    assert len(mock3.requests) == 1


def test_google_bad_request_for_each_place_stops_the_run(db: dict[str, str], places: dict[str, int]) -> None:
    """HTTP 400 for each place is the sign of a bad key. The run stops and writes no lookup."""
    enable(db, "google-place-ids")
    sql(db, "UPDATE core.place SET category = 'bar' WHERE created_by = 'test:opt-layers'")
    mock = Mock(lambda request, n: httpx.Response(400))
    with pytest.raises(RunError) as info:
        run(db, gpi.GooglePlaceIdConnector(env={gpi.KEY_ENV: TEST_KEY}), mock)
    assert "HTTP 400" in (info.value.result.error or "")
    assert len(mock.requests) == gpi.MAX_ERROR_STREAK and lookups(db) == {}


def test_google_field_mask_failure_after_a_good_answer(db: dict[str, str], places: dict[str, int]) -> None:
    """The first lookup stays. The request loop stops and the worker turns off the provider."""
    enable(db, "google-place-ids")

    def handler(request: httpx.Request, n: int) -> httpx.Response:
        if n == 1:
            return httpx.Response(200, json=google_ids(n))
        return httpx.Response(200, json={"places": [{"id": "ChIJredrocktavern001", "rating": 4.5}]})

    mock = Mock(handler)
    result = run(db, gpi.GooglePlaceIdConnector(env={gpi.KEY_ENV: TEST_KEY}), mock)
    assert result.outcome == "ok", result.error
    assert len(mock.requests) == 2, "The run must send no request after the field mask failure."
    assert lookups(db) == {places["Red Rock Tavern"]: "match"}
    assert one(db, "SELECT enabled FROM jobs.provider WHERE key = 'google-place-ids'") is False
    assert "field mask" in one(db, "SELECT pause_reason FROM jobs.provider WHERE key = 'google-place-ids'")
    assert "rating" not in stored_text(db)


def test_google_run_without_a_key_sends_no_request(db: dict[str, str], places: dict[str, int]) -> None:
    enable(db, "google-place-ids")
    mock = Mock(google_handler(ANSWERS))
    with pytest.raises(RunError) as info:
        run(db, gpi.GooglePlaceIdConnector(env={gpi.KEY_FILE_ENV: "/nonexistent/key"}), mock)
    assert "No Google Places API key" in (info.value.result.error or "")
    assert mock.requests == []


# ---------------------------------------------------------------- Utah DABS


def licences(db: dict[str, str]) -> dict[str, str | None]:
    return dict(sql(db, "SELECT name, alcohol_licence FROM core.place WHERE created_by = 'test:opt-layers'"))


def test_dabs_import_sets_and_removes_licences(
    db: dict[str, str], places: dict[str, int], tmp_path: Path
) -> None:
    enable(db, "utah-dabs")
    path = FIXTURES / "dabs_export.csv"
    result = run(db, utah_dabs.UtahDabsImport(path))
    assert result.outcome == "ok", result.error
    assert result.requests_made == 0 and result.counters.records_seen == 7
    found = licences(db)
    assert found["Red Rock Tavern"] == "Bar"
    assert found["The Copper Onion"] == "Full-Service Restaurant; Off-Premise Beer Retailer"
    assert found["Lehi Bistro"] == "Limited-Service Restaurant"
    assert found["Broadway Centre Cinemas"] is None and found["Locked Cafe"] is None
    statuses = dict(
        sql(db, "SELECT external_id, parse_status || ':' || coalesce(parse_error, '') FROM raw.record")
    )
    assert statuses["lic:RE-0404"] == "skipped:not_active"
    assert statuses["lic:RE-0505"] == "skipped:outside_area"
    assert statuses["lic:RE-0606"] == "skipped:no_place_match"
    # No contact name and no phone number of the file reached storage.
    text = stored_text(db)
    assert "Example" not in text and "555-01" not in text
    assert one(db, "SELECT count(*) FROM jobs.request_log WHERE provider_key = 'utah-dabs'") == 0

    # The second import of the same file changes no row.
    again = run(db, utah_dabs.UtahDabsImport(path))
    assert again.outcome == "ok" and again.counters.rows_updated == 0

    # The bar left the file. The next import removes its licence. The other places keep theirs.
    smaller = tmp_path / "smaller.csv"
    lines = path.read_text(encoding="utf-8").splitlines()
    smaller.write_text("\n".join(line for line in lines if "BAR-0101" not in line) + "\n", encoding="utf-8")
    third = run(db, utah_dabs.UtahDabsImport(smaller))
    assert third.outcome == "ok"
    found = licences(db)
    assert found["Red Rock Tavern"] is None
    assert found["The Copper Onion"] == "Full-Service Restaurant; Off-Premise Beer Retailer"
    audit = sql(
        db,
        "SELECT old_value, new_value FROM ops.audit_log WHERE route = 'utah-dabs' AND row_id = %s "
        "ORDER BY id",
        str(places["Red Rock Tavern"]),
    )
    assert audit == [(None, "Bar"), ("Bar", None)]
    # A place with two licences changed one time only.
    assert (
        one(
            db,
            "SELECT count(*) FROM ops.audit_log WHERE route = 'utah-dabs' AND row_id = %s",
            str(places["The Copper Onion"]),
        )
        == 1
    )

    # A reprocess run sends no request and changes no place. The raw store still holds the row of the bar.
    again = run(db, utah_dabs.UtahDabsImport(), reprocess=True)
    assert again.outcome == "ok" and again.requests_made == 0
    assert licences(db) == found


def test_dabs_shrink_guard(db: dict[str, str], places: dict[str, int], tmp_path: Path) -> None:
    enable(db, "utah-dabs")
    source_id = one(db, "SELECT id FROM core.source WHERE slug = 'utah-dabs'")
    # Twelve places have a licence from an earlier import.
    sql(
        db,
        """
        INSERT INTO core.place (category, name, city, state, alcohol_licence, field_source, source_id,
                                created_by, updated_by)
        SELECT 'bar', 'Old Bar ' || n, 'Salt Lake City', 'UT', 'Bar',
               jsonb_build_object('alcohol_licence', %s::int), s.id, 'test:opt-layers', 'test:opt-layers'
          FROM generate_series(1, 12) n, core.source s WHERE s.slug = 'opt-test'
        """,
        source_id,
    )
    path = FIXTURES / "dabs_export.csv"
    with pytest.raises(RunError) as info:
        run(db, utah_dabs.UtahDabsImport(path))
    assert "DabsShrinkError" in (info.value.result.error or "")
    assert (
        one(db, "SELECT count(*) FROM core.place WHERE name LIKE 'Old Bar %%' AND alcohol_licence = 'Bar'")
        == 12
    )
    assert licences(db)["Red Rock Tavern"] is None, "A stopped run keeps no change."

    ok = run(db, utah_dabs.UtahDabsImport(path), params={"allow_shrink": True})
    assert ok.outcome == "ok"
    assert (
        one(db, "SELECT count(*) FROM core.place WHERE name LIKE 'Old Bar %%' AND alcohol_licence = 'Bar'")
        == 0
    )
    assert licences(db)["Red Rock Tavern"] == "Bar"


def test_dabs_bad_file_stops_the_run(db: dict[str, str], places: dict[str, int], tmp_path: Path) -> None:
    enable(db, "utah-dabs")
    bad = tmp_path / "bad.csv"
    bad.write_text("Name,City\nA,B\n", encoding="utf-8")
    with pytest.raises(RunError) as info:
        run(db, utah_dabs.UtahDabsImport(bad))
    assert "licence type" in (info.value.result.error or "")

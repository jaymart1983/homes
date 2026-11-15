"""Unit tests of the optional parts (work package OPT-LAYERS). No database and no request.

The money guard tests of the Google place ID connector come first in this file.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from scout.api import optional_layers as api
from scout.connectors.optional import airnow, common, crime, utah_dabs, weather
from scout.connectors.optional import google_place_ids as gpi
from scout.connectors.ref_layers import CatalogError, IdsRequest
from scout.egress.deny import is_egress_denied_host
from scout.egress.http import ProviderRule, check_rule
from scout.ingest.connector import RejectRecord, SkipRecord, TransientError
from scout.ingest.registry import get_connector
from scout.ingest.sinks import get_sink
from scout.jobs.kinds import get_schedule_kind

FIXTURES = Path(__file__).parent / "fixtures" / "opt_layers"
MIGRATION = Path(__file__).resolve().parents[2] / "db" / "migrations" / "1080_opt_layers_providers.sql"
TEST_KEY = "testkey" + "0" * 25  # Not a real key. Low entropy for the secret scan.


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class Response:
    def __init__(self, status_code: int = 200, body: Any = None, bad_json: bool = False) -> None:
        self.status_code = status_code
        self.headers: dict[str, str] = {}
        self._body = body
        self._bad = bad_json

    def json(self) -> Any:
        if self._bad:
            raise ValueError("not JSON")
        return self._body


class Http:
    """Scripted ctx.http. It keeps each call."""

    pool = None

    def __init__(self, responses: list[Response]) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    async def _next(self, method: str, url: str, kwargs: dict[str, Any]) -> Response:
        self.calls.append((method, url, kwargs))
        return self.responses[min(len(self.calls), len(self.responses)) - 1]

    async def get(self, url: str, **kwargs: Any) -> Response:
        return await self._next("GET", url, kwargs)

    async def post(self, url: str, **kwargs: Any) -> Response:
        return await self._next("POST", url, kwargs)


class Ctx:
    def __init__(self, http: Http, params: dict[str, Any] | None = None) -> None:
        self.http = http
        self.params = params or {}
        self.run_kind = "pull"
        self.complete = False
        self.log = logging.getLogger("test.opt_layers")

    def mark_complete(self) -> None:
        self.complete = True


@pytest.fixture(autouse=True)
def no_daily_count(monkeypatch: pytest.MonkeyPatch) -> None:
    """The daily count reads the ledger. The unit tests have no database."""

    async def left(*args: Any, **kwargs: Any) -> int:
        return 1000

    monkeypatch.setattr(airnow, "check_daily_limit", left)
    monkeypatch.setattr(weather, "check_daily_limit", left)


def target(**kw: Any) -> gpi.Target:
    values = {
        "place_id": 7,
        "name": "Red  Rock Tavern",
        "address_line": "254 S 200 W",
        "city": "Salt Lake City",
        "state": "UT",
        "lat": 40.7636,
        "lon": -111.8969,
    }
    return gpi.Target(**{**values, **kw})


# -- Google place IDs: money guard (written first) -------------------------------------------------------


def test_google_field_mask_is_ids_only() -> None:
    assert gpi.FIELD_MASK == "places.id"
    headers = gpi.search_headers(TEST_KEY)
    assert headers == {"X-Goog-Api-Key": TEST_KEY, "X-Goog-FieldMask": "places.id"}


def test_google_request_has_the_mask_the_key_in_a_header_and_a_small_box() -> None:
    connector = gpi.GooglePlaceIdConnector()
    connector._api_key = TEST_KEY
    connector._limit = 5
    http = Http([Response(200, {"places": [{"id": "ChIJtestplaceid0001"}]})])
    items = asyncio.run(connector.fetch(Ctx(http), target()))  # type: ignore[arg-type]
    method, url, kwargs = http.calls[0]
    assert (method, url) == ("POST", "https://places.googleapis.com/v1/places:searchText")
    assert kwargs["headers"]["X-Goog-FieldMask"] == "places.id"
    assert "params" not in kwargs, "The key must not be in the query string."
    assert TEST_KEY not in json.dumps(kwargs["json"])
    body = kwargs["json"]
    assert set(body) == {"textQuery", "pageSize", "locationRestriction"}
    assert body["textQuery"] == "Red Rock Tavern, 254 S 200 W, Salt Lake City, UT"
    assert body["pageSize"] == 2
    box = body["locationRestriction"]["rectangle"]
    assert box["high"]["latitude"] - box["low"]["latitude"] == pytest.approx(0.004)
    assert box["high"]["longitude"] - box["low"]["longitude"] == pytest.approx(0.004)
    # Storage rule: the raw record holds the Scout id, the outcome and the place ID only.
    assert [i.payload for i in items] == [
        {"place_id": 7, "outcome": "match", "google_place_id": "ChIJtestplaceid0001"}
    ]
    assert items[0].source_url is None


def test_google_response_with_another_field_stops_the_run() -> None:
    with pytest.raises(gpi.GoogleResponseError, match="field mask"):
        gpi.read_result({"places": [{"id": "ChIJtestplaceid0001", "displayName": {"text": "X"}}]})


def test_google_run_limit_cannot_go_above_the_code_limit() -> None:
    assert gpi.run_limit({}) == gpi.RUN_LIMIT == 100
    assert gpi.run_limit({"limit": 5}) == 5
    assert gpi.run_limit({"limit": 10_000}) == gpi.RUN_LIMIT
    for bad in (0, -1, True, "5", 1.5):
        with pytest.raises(ValueError):
            gpi.run_limit({"limit": bad})


def test_google_fetch_stops_at_the_run_limit() -> None:
    connector = gpi.GooglePlaceIdConnector()
    connector._api_key = TEST_KEY
    connector._limit = 2
    http = Http([Response(200, {})])
    ctx = Ctx(http)
    asyncio.run(connector.fetch(ctx, target(place_id=1)))  # type: ignore[arg-type]
    asyncio.run(connector.fetch(ctx, target(place_id=2)))  # type: ignore[arg-type]
    with pytest.raises(gpi.DailyLimitReached):
        asyncio.run(connector.fetch(ctx, target(place_id=3)))  # type: ignore[arg-type]
    assert len(http.calls) == 2


def test_google_fetch_without_a_key_sends_no_request() -> None:
    connector = gpi.GooglePlaceIdConnector()
    http = Http([Response(200, {})])
    with pytest.raises(common.KeyMissing):
        asyncio.run(connector.fetch(Ctx(http), target()))  # type: ignore[arg-type]
    assert http.calls == []


def test_google_categories_cannot_grow() -> None:
    assert gpi.run_categories({}) == list(gpi.CATEGORIES)
    assert gpi.run_categories({"categories": ["coffee", "bar", "coffee"]}) == ["bar", "coffee"]
    for bad in (["shopping"], [], "coffee", [1]):
        with pytest.raises(ValueError):
            gpi.run_categories({"categories": bad})


def test_google_read_result_outcomes() -> None:
    assert gpi.read_result({}) == ("none", None)
    assert gpi.read_result({"places": []}) == ("none", None)
    assert gpi.read_result({"places": [{"id": "ChIJtestplaceid0001"}]}) == ("match", "ChIJtestplaceid0001")
    two = {"places": [{"id": "ChIJtestplaceid0001"}, {"id": "ChIJtestplaceid0002"}]}
    assert gpi.read_result(two) == ("ambiguous", None)
    for bad in (
        [],
        {"places": {}},
        {"places": ["x"]},
        {"places": [{"id": "short"}]},
        {"places": [{"id": 5}]},
    ):
        with pytest.raises(gpi.GoogleResponseError):
            gpi.read_result(bad)


def test_google_error_statuses() -> None:
    connector = gpi.GooglePlaceIdConnector()
    connector._api_key = TEST_KEY
    connector._limit = 10
    with pytest.raises(TransientError):
        asyncio.run(connector.fetch(Ctx(Http([Response(503)])), target()))  # type: ignore[arg-type]
    with pytest.raises(gpi.GoogleResponseError) as info:
        asyncio.run(connector.fetch(Ctx(Http([Response(401, {"error": {}})])), target()))  # type: ignore[arg-type]
    assert TEST_KEY not in str(info.value)


def test_google_place_error_and_error_streak() -> None:
    """HTTP 400 gives the outcome "error". MAX_ERROR_STREAK of them with no good answer fail the run."""
    connector = gpi.GooglePlaceIdConnector()
    connector._api_key = TEST_KEY
    connector._limit = 10
    http = Http([Response(400, {"error": {}})])
    ctx = Ctx(http)
    for _ in range(gpi.MAX_ERROR_STREAK - 1):
        items = list(asyncio.run(connector.fetch(ctx, target())))  # type: ignore[arg-type]
        assert [i.payload for i in items] == [{"place_id": 7, "outcome": "error", "google_place_id": None}]
    with pytest.raises(gpi.GoogleResponseError) as info:
        asyncio.run(connector.fetch(ctx, target()))  # type: ignore[arg-type]
    assert "HTTP 400" in str(info.value) and TEST_KEY not in str(info.value)
    error = gpi.RawItem("place:7", {"place_id": 7, "outcome": "error", "google_place_id": None})
    assert connector.normalize(error)[0].data == {"place_id": 7, "outcome": "error", "google_place_id": None}


def test_google_failure_after_a_good_answer_stops_the_requests() -> None:
    """Rule 12: the failure does not raise. Each later fetch() sends no request."""
    connector = gpi.GooglePlaceIdConnector()
    connector._api_key = TEST_KEY
    connector._limit = 10
    good = Response(200, {"places": [{"id": "ChIJtestplaceid0001"}]})
    # Good, bad JSON (place error), good (the streak starts again), HTTP 503 (stop).
    http = Http([good, Response(200, bad_json=True), good, Response(503)])
    ctx = Ctx(http)
    outcomes = []
    for _ in range(6):
        items = list(asyncio.run(connector.fetch(ctx, target())))  # type: ignore[arg-type]
        outcomes.append([i.payload["outcome"] for i in items])
    assert outcomes == [["match"], ["error"], ["match"], [], [], []]
    assert len(http.calls) == 4, "No request after the stop."
    assert connector._stopped is not None and "HTTP 503" in connector._stopped


def test_google_normalize() -> None:
    connector = gpi.GooglePlaceIdConnector()
    raw = gpi.RawItem(
        "place:7", {"place_id": 7, "outcome": "match", "google_place_id": "ChIJtestplaceid0001"}
    )
    assert connector.normalize(raw)[0].data == {
        "place_id": 7,
        "outcome": "match",
        "google_place_id": "ChIJtestplaceid0001",
    }
    none = gpi.RawItem("place:7", {"place_id": 7, "outcome": "none", "google_place_id": "ChIJignored00001"})
    assert connector.normalize(none)[0].data["google_place_id"] is None
    for bad in (
        {"place_id": 7, "outcome": "match", "google_place_id": None},
        {"place_id": 7, "outcome": "other", "google_place_id": None},
        {"place_id": True, "outcome": "none"},
        {"place_id": "7", "outcome": "none"},
    ):
        with pytest.raises(RejectRecord):
            connector.normalize(gpi.RawItem("place:7", bad))


# -- registration and egress rules ---------------------------------------------------------------------


def test_connectors_sinks_and_schedule_kinds_are_registered() -> None:
    for key in ("opt-crime-boise", "airnow", "nws-weather", "google-place-ids", "utah-dabs"):
        assert get_connector(key).key == key
    assert get_sink("place", "google-place-ids") is gpi.SINK
    assert get_sink("place", "utah-dabs") is utah_dabs.SINK
    kinds = {
        "optional.crime_boise": "opt-crime-boise",
        "optional.air_quality": "airnow",
        "optional.weather": "nws-weather",
        "optional.google_place_ids": "google-place-ids",
    }
    for kind, connector in kinds.items():
        entry = get_schedule_kind(kind)
        assert entry is not None and entry.connector == connector and not entry.reprocess
    assert get_connector("utah-dabs").provider_key is None


def test_api_layer_list_equals_the_connectors() -> None:
    assert api.LAYERS == {
        crime.BOISE_LAYER: ("crime", crime.KEY),
        airnow.LAYER_KEY: ("air", airnow.KEY),
        weather.LAYER_KEY: ("weather", weather.KEY),
    }
    assert crime.load_crime_catalog().catalog.get(crime.BOISE_LAYER) is not None
    # Each layer has an age limit entry. A live value layer has a limit. The crime layer has none.
    assert set(api.MAX_AGE) == set(api.LAYERS)
    assert api.MAX_AGE[airnow.LAYER_KEY] is not None and api.MAX_AGE[weather.LAYER_KEY] is not None
    assert api.MAX_AGE[crime.BOISE_LAYER] is None


def _provider_rows() -> dict[str, tuple[str, list[str], list[str]]]:
    """Read key, class, hosts and path prefixes of each provider row of the migration."""
    text = MIGRATION.read_text(encoding="utf-8").split("-- migrate:down")[0]
    rows = {}
    pattern = re.compile(
        r"VALUES \('([a-z-]+)', '[^']*',\s*false, '([a-z_]+)', ARRAY\[([^\]]*)\](?:::text\[\])?,\s*"
        r"ARRAY\[([^\]]*)\]",
        re.S,
    )
    for key, klass, hosts, prefixes in pattern.findall(text):
        rows[key] = (klass, re.findall(r"'([^']+)'", hosts), re.findall(r"'([^']+)'", prefixes))
    return rows


def test_migration_provider_rows_allow_only_the_request_urls() -> None:
    rows = _provider_rows()
    assert set(rows) == {"opt-crime-boise", "airnow", "nws-weather", "google-place-ids", "utah-dabs"}
    assert rows["utah-dabs"][1] == [], "The DABS import has no host."
    layer = crime.load_crime_catalog().catalog.get(crime.BOISE_LAYER)
    assert layer is not None
    point = weather.parse_config(common.load_seed()).points[0]
    urls = {
        "opt-crime-boise": layer.query_url,
        "airnow": airnow.API_URL,
        "nws-weather": point.url,
        "google-place-ids": gpi.SEARCH_URL,
    }
    for key, url in urls.items():
        klass, hosts, prefixes = rows[key]
        rule = ProviderRule(
            key=key,
            enabled=True,
            egress_class=klass,
            hosts=tuple(hosts),
            path_prefixes=tuple(prefixes),
            min_gap_ms=0,
            paused=False,
            paused_until=None,
            pause_reason=None,
        )
        parsed = httpx.URL(url)
        assert not is_egress_denied_host(parsed.host)
        check_rule(rule, parsed, parsed.host)
        # Another path on the same host is refused.
        other = parsed.copy_with(path="/other/path")
        with pytest.raises(Exception, match="path"):
            check_rule(rule, other, other.host)


def test_migration_leaves_each_switch_off() -> None:
    text = MIGRATION.read_text(encoding="utf-8").split("-- migrate:down")[0]
    assert "true" not in re.sub(r"--[^\n]*", "", text).lower().replace("'true'", "")
    assert len(re.findall(r",\s+false\)", text)) == 4, "Each of the 4 schedule rows must be off."


# -- shared ---------------------------------------------------------------------------------------------


def test_read_secret(tmp_path: Path) -> None:
    pattern = re.compile(r"^[A-Za-z0-9]{8,}$")
    path = tmp_path / "key"
    path.write_text("filekey123\n", encoding="utf-8")
    assert common.read_secret("K", "KF", "/nonexistent", pattern, {"K": " envkey123 "}) == "envkey123"
    assert common.read_secret("K", "KF", "/nonexistent", pattern, {"KF": str(path)}) == "filekey123"
    assert common.read_secret("K", "KF", "/nonexistent", pattern, {}) is None
    with pytest.raises(common.KeyMissing) as info:
        common.read_secret("K", "KF", "/nonexistent", pattern, {"K": "bad key!"})
    assert "bad key!" not in str(info.value)


def test_seed_file_is_valid() -> None:
    seed = common.load_seed()
    air = airnow.parse_config(seed)
    assert [b.key for b in air.boxes] == ["utah", "ada"]
    wx = weather.parse_config(seed)
    assert len(wx.points) == 6 and wx.periods == 6
    assert {p.office for p in wx.points} == {"SLC", "BOI"}


# -- crime ------------------------------------------------------------------------------------------------


def test_crime_catalog_and_window() -> None:
    cat = crime.load_crime_catalog()
    layer = cat.catalog.get("crime_boise")
    assert layer is not None and layer.source == "opt-crime-boise" and layer.geometry == "point"
    assert cat.windows["crime_boise"].where() == "OccurredDateTime >= CURRENT_TIMESTAMP - INTERVAL '90' DAY"
    assert not {"IncidentAddress", "DRNumber"} & set(layer.out_fields)


def _crime_data() -> dict[str, Any]:
    with crime.find_data_file(crime.CATALOG_FILE_NAME).open(encoding="utf-8") as fh:
        return yaml.safe_load(fh)


@pytest.mark.parametrize(
    "change",
    [
        lambda e: e.pop("window"),
        lambda e: e.update(window={"field": "OccurredDateTime", "days": 0}),
        lambda e: e.update(window={"field": "OccurredDateTime", "days": 400}),
        lambda e: e.update(window={"field": "x' OR 1=1 --", "days": 30}),
        lambda e: e.update(window={"field": "ReportedDate", "days": 30}),
        lambda e: e["out_fields"].append("IncidentAddress"),
        lambda e: e["out_fields"].append("DRNumber"),
        lambda e: e.update(geometry="polygon"),
    ],
)
def test_crime_catalog_refuses_bad_entries(change: Any) -> None:
    data = _crime_data()
    change(data["layers"][0])
    with pytest.raises(CatalogError):
        crime.parse_crime_catalog(data)


def test_crime_id_request_has_the_time_window_and_run_is_complete() -> None:
    connector = crime.BoiseCrime()
    http = Http(
        [Response(200, fixture("boise_crime_ids.json")), Response(200, fixture("boise_crime_chunk.json"))]
    )
    ctx = Ctx(http)
    plan = connector.plan(None, {})
    items = []
    for request in plan:
        items.extend(asyncio.run(connector.fetch(ctx, request)))  # type: ignore[arg-type]
        if isinstance(request, IdsRequest):
            assert http.calls[0][2]["params"]["where"].startswith("OccurredDateTime >= CURRENT_TIMESTAMP")
            assert http.calls[0][2]["params"]["returnIdsOnly"] == "true"
    assert len(http.calls) == 2
    assert all(u.endswith("/BPD_Crimes_Public/FeatureServer/0/query") for _, u, _ in http.calls)
    assert [i.external_id for i in items] == [
        "crime_boise:1197441",
        "crime_boise:1197439",
        "crime_boise:1197394",
        "crime_boise#done",
    ]
    assert ctx.complete
    first = connector.normalize(items[0])[0].data
    assert first["kind"] == "feature" and first["name"] == "Drug/Narcotic Offenses"
    assert set(first["properties"]) == {
        "ChargeID",
        "CrimeCodeGroup",
        "CrimeType",
        "ChargeGroup",
        "Severity",
        "OccurredDateTime",
    }
    done = connector.normalize(items[-1])[0].data
    assert done["kind"] == "layer_done" and done["complete"] is True and done["fetched"] == 3


# -- air quality --------------------------------------------------------------------------------------


def air_connector() -> airnow.AirNowConnector:
    return airnow.AirNowConnector(
        env={airnow.KEY_ENV: TEST_KEY}, now=datetime(2026, 11, 15, 14, 25, tzinfo=UTC)
    )


def test_aqi_values_and_categories() -> None:
    assert [airnow.aqi_category(v)[0] for v in (0, 50, 51, 100, 101, 150, 151, 200, 201, 300, 301, 500)] == [
        1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6,
    ]  # fmt: skip
    assert airnow.to_aqi(42) == 42 and airnow.to_aqi(41.6) == 42
    for bad in (-999, -1, 501, None, "42", True, float("nan")):
        assert airnow.to_aqi(bad) is None


def test_air_run_requests_and_features() -> None:
    connector = air_connector()
    http = Http([Response(200, fixture("airnow_utah.json")), Response(200, fixture("airnow_ada.json"))])
    ctx = Ctx(http)
    items = []
    for request in connector.plan(None, {}):
        items.extend(asyncio.run(connector.fetch(ctx, request)))  # type: ignore[arg-type]
    assert len(http.calls) == 2 and ctx.complete
    _, url, kwargs = http.calls[0]
    assert url == "https://www.airnowapi.org/aq/data/"
    params = kwargs["params"]
    assert params["API_KEY"] == TEST_KEY
    assert params["startDate"] == "2026-11-15T11" and params["endDate"] == "2026-11-15T15"
    assert params["BBOX"] == "-112.3,40.25,-111.5,40.95" and params["parameters"] == "OZONE,PM25,PM10"
    # The stored URL and the stored payload hold no key.
    assert all(TEST_KEY not in (i.source_url or "") + json.dumps(i.payload) for i in items)
    ids = [i.external_id for i in items]
    # Copper View has only the value -999. The last Utah row is outside the box.
    assert ids == [
        "air_quality:840490353006",
        "air_quality:840490353013",
        "air_quality:840160010010",
        "air_quality:840160010017",
        "air_quality#done",
    ]
    hawthorne = connector.normalize(items[0])[0].data
    assert hawthorne["name"] == "Hawthorne"
    assert hawthorne["geometry"] == {"type": "Point", "coordinates": [-111.8721, 40.7343]}
    props = hawthorne["properties"]
    # The newest PM2.5 value (62) wins over the older value (38) and over ozone (21).
    assert (props["aqi"], props["category"], props["category_name"], props["parameter"]) == (
        62,
        "2",
        "Moderate",
        "PM2.5",
    )
    assert props["observed_at"] == "2026-11-15T14:00Z" and props["readings"] == {"PM2.5": 62, "OZONE": 21}
    assert connector.normalize(items[1])[0].data["properties"]["category"] == "3"
    done = connector.normalize(items[-1])[0].data
    assert done["complete"] is True and done["expected"] == 4


def test_air_without_a_key_sends_no_request() -> None:
    connector = airnow.AirNowConnector(env={airnow.KEY_FILE_ENV: "/nonexistent/key"})
    http = Http([Response(200, [])])
    with pytest.raises(common.KeyMissing):
        asyncio.run(connector.fetch(Ctx(http), connector.plan(None, {})[0]))  # type: ignore[arg-type]
    assert http.calls == []


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (Response(503), TransientError),
        (Response(401), airnow.AirNowError),
        (Response(200, bad_json=True), airnow.AirNowError),
        (Response(200, {"WebServiceError": [{"Message": "Invalid API key"}]}), airnow.AirNowError),
        (Response(200, ["row"]), airnow.AirNowError),
    ],
)
def test_air_bad_responses(response: Response, error: type[Exception]) -> None:
    connector = air_connector()
    with pytest.raises(error) as info:
        asyncio.run(connector.fetch(Ctx(Http([response])), connector.plan(None, {})[0]))  # type: ignore[arg-type]
    assert TEST_KEY not in str(info.value)


def test_air_normalize_rejects_bad_records() -> None:
    connector = air_connector()
    for payload in (
        {"lat": 40.7, "lon": -111.9, "readings": {}},
        {"lat": None, "lon": -111.9, "readings": {"PM2.5": {"aqi": 5, "utc": "2026-11-15T14:00Z"}}},
        {"lat": 40.7, "lon": -111.9, "readings": {"PM2.5": {"aqi": -999, "utc": "2026-11-15T14:00Z"}}},
    ):
        with pytest.raises(RejectRecord):
            connector.normalize(airnow.RawItem("air_quality:x1", payload))
    with pytest.raises(RejectRecord):
        connector.normalize(airnow.RawItem("other:x1", {"readings": {}}))


# -- weather ----------------------------------------------------------------------------------------------


def test_weather_trim_periods() -> None:
    updated, periods = weather.trim_periods(fixture("nws_forecast_slc.json"), 6)
    assert updated == "2026-11-15T06:31:25+00:00"
    assert len(periods) == 6
    assert periods[0] == {
        "name": "Today",
        "start": "2026-11-15T06:00:00-07:00",
        "is_daytime": True,
        "temperature": 56,
        "unit": "F",
        "wind": "5 mph SE",
        "short": "Partly Sunny",
        "precipitation": 0,
    }
    assert "icon" not in json.dumps(periods)
    with pytest.raises(weather.WeatherError):
        weather.trim_periods({"properties": {}}, 6)


def test_weather_run_skips_a_failed_point_and_is_then_not_complete() -> None:
    connector = weather.NwsWeatherConnector()
    good = Response(200, fixture("nws_forecast_slc.json"))
    http = Http([good, Response(503), good, good, good, good])
    ctx = Ctx(http)
    items = []
    for request in connector.plan(None, {}):
        items.extend(asyncio.run(connector.fetch(ctx, request)))  # type: ignore[arg-type]
    assert [u for _, u, _ in http.calls][:2] == [
        "https://api.weather.gov/gridpoints/SLC/100,175/forecast",
        "https://api.weather.gov/gridpoints/SLC/96,173/forecast",
    ]
    assert len(http.calls) == 6 and not ctx.complete
    assert [i.external_id for i in items] == [
        "weather_forecast:slc-downtown",
        "weather_forecast:sandy",
        "weather_forecast:lehi",
        "weather_forecast:boise-downtown",
        "weather_forecast:boise-southeast",
        "weather_forecast#done",
    ]
    feature = connector.normalize(items[0])[0].data
    assert feature["name"] == "Salt Lake City"
    assert feature["geometry"] == {"type": "Point", "coordinates": [-111.891, 40.7608]}
    assert feature["properties"]["label"] == "56°F" and len(feature["properties"]["periods"]) == 6
    done = connector.normalize(items[-1])[0].data
    assert done["complete"] is False and (done["expected"], done["fetched"]) == (6, 5)


def test_weather_complete_run_and_bad_status() -> None:
    connector = weather.NwsWeatherConnector()
    ctx = Ctx(Http([Response(200, fixture("nws_forecast_slc.json"))]))
    for request in connector.plan(None, {}):
        asyncio.run(connector.fetch(ctx, request))  # type: ignore[arg-type]
    assert ctx.complete
    with pytest.raises(weather.WeatherError):
        asyncio.run(connector.fetch(Ctx(Http([Response(400)])), connector.plan(None, {})[0]))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "change",
    [
        lambda p: p.update(office="slc"),
        lambda p: p.update(grid_x="100"),
        lambda p: p.update(lat=140),
        lambda p: p.update(key="Bad Key"),
        lambda p: p.update(name=" "),
    ],
)
def test_weather_seed_refuses_bad_points(change: Any) -> None:
    seed = common.load_seed()
    change(seed["weather"]["points"][0])
    with pytest.raises(common.SeedError):
        weather.parse_config(seed)


# -- Utah DABS --------------------------------------------------------------------------------------------


def place(id_: int, name: str, address: str | None, city: str, zip_: str | None = None) -> utah_dabs.PlaceRef:
    return utah_dabs.PlaceRef(
        id_, (name,), utah_dabs.address_key(address), utah_dabs.norm_city(city), utah_dabs.zip5(zip_)
    )


def test_dabs_text_rules() -> None:
    assert utah_dabs.norm_name("The Copper Onion, LLC") == "copper onion"
    assert utah_dabs.address_key("254 South 200 West, Suite 5") == ("254", "s 200 w")
    assert utah_dabs.address_key("111 E Broadway Ste 170") == ("111", "e broadway")
    assert utah_dabs.address_key("Main Street") is None
    assert utah_dabs.same_street(("50", "w main"), ("50", "w main st"))
    assert not utah_dabs.same_street(("50", "w main"), ("52", "w main"))
    assert not utah_dabs.same_street(("50", "w main"), ("50", "e main"))
    assert utah_dabs.name_score("Red Rock Tavern, LLC", "Red Rock Tavern") == 1.0
    assert utah_dabs.name_score("Red Iguana", "Red Iguana 2 Restaurant") >= 0.8
    assert utah_dabs.name_score("Copper Onion", "Blue Plate Diner") < 0.3
    assert utah_dabs.name_score("", "X") == 0.0
    assert utah_dabs.name_score("Zed Liquor Mart", "Red Rock Tavern") == 0.0
    assert utah_dabs.name_score("Squatters Pub", "Squaters Pub") >= 0.8


def test_dabs_parse_export_keeps_only_the_mapped_columns() -> None:
    rows = utah_dabs.read_export(FIXTURES / "dabs_export.csv")
    assert len(rows) == 7
    assert set(rows[0]) == {
        "number",
        "type",
        "category",
        "name",
        "address",
        "city",
        "county",
        "zip",
        "status",
    }
    text = json.dumps(rows)
    assert "Example" not in text and "555" not in text, "A contact name or a phone number reached the rows."
    assert utah_dabs.row_id(rows[0]) == "lic:BAR-0101"
    assert utah_dabs.row_id({"name": "A", "type": "Bar"}).startswith("row:")


def test_dabs_file_errors(tmp_path: Path) -> None:
    for text in ("", "Name,City\nA,B\n", "DBA,License Type\n"):
        with pytest.raises(utah_dabs.DabsFileError):
            utah_dabs.parse_export(text)
    binary = tmp_path / "x.xlsx"
    binary.write_bytes(b"PK\x03\x04\xff\xfe\x00")
    with pytest.raises(utah_dabs.DabsFileError, match="UTF-8"):
        utah_dabs.read_export(binary)
    with pytest.raises(utah_dabs.DabsFileError):
        utah_dabs.read_export(tmp_path / "missing.csv")
    tabs = utah_dabs.parse_export("Business Name\tLicense Type\tCity\nA Bar\tBar\tLehi\n")
    assert tabs == [{"name": "A Bar", "type": "Bar", "city": "Lehi"}]


def test_dabs_match_rules() -> None:
    places = [
        place(1, "Red Rock Tavern", "254 S 200 W", "Salt Lake City", "84101"),
        place(2, "The Copper Onion", "111 E Broadway", "Salt Lake City", "84111"),
        place(3, "Broadway Centre Cinemas", "111 E Broadway", "Salt Lake City", "84111"),
        place(4, "Lehi Bistro", None, "Lehi"),
        place(5, "Red Rock Tavern", "254 S 200 W", "Boise"),
    ]
    row = {"name": "Red Rock Tavern, LLC", "address": "254 South 200 West", "city": "Salt Lake City"}
    assert utah_dabs.match_place(row, places) == 1
    # Two places share the address. The name decides.
    shared = {"name": "Copper Onion", "address": "111 East Broadway, Suite 170", "city": "Salt Lake City"}
    assert utah_dabs.match_place(shared, places) == 2
    # The place has no address. An equal name in the same city is a match.
    assert (
        utah_dabs.match_place({"name": "Lehi Bistro", "address": "50 W Main St", "city": "Lehi"}, places) == 4
    )
    # Same address, but a name with no agreement: no match.
    other = {"name": "Zed Liquor Mart", "address": "254 S 200 W", "city": "Salt Lake City"}
    assert utah_dabs.match_place(other, places) is None
    # No city and no ZIP code: no match.
    assert utah_dabs.match_place({"name": "Red Rock Tavern", "address": "254 S 200 W"}, places) is None
    # The ZIP code alone finds the place.
    assert (
        utah_dabs.match_place(
            {"name": "Red Rock Tavern", "address": "254 S 200 W", "zip": "84101-1234"}, places
        )
        == 1
    )
    # Two places with the same name in one city and no address agreement: no match.
    twins = [place(8, "Twin Cafe", None, "Sandy"), place(9, "Twin Cafe", None, "Sandy")]
    assert utah_dabs.match_place({"name": "Twin Cafe", "city": "Sandy"}, twins) is None


def test_dabs_normalize_skips_and_rejects() -> None:
    connector = utah_dabs.UtahDabsImport()
    connector._places = [place(1, "Red Rock Tavern", "254 S 200 W", "Salt Lake City", "84101")]
    rows = {utah_dabs.row_id(r): r for r in utah_dabs.read_export(FIXTURES / "dabs_export.csv")}

    def run(number: str) -> Any:
        return connector.normalize(utah_dabs.RawItem(f"lic:{number}", rows[f"lic:{number}"]))

    assert run("BAR-0101")[0].data == {"place_id": 1, "licence_type": "Bar"}
    for number, reason in (
        ("RE-0404", "not_active"),
        ("RE-0505", "outside_area"),
        ("RE-0606", "no_place_match"),
    ):
        with pytest.raises(SkipRecord) as info:
            run(number)
        assert info.value.reason == reason
    with pytest.raises(RejectRecord):
        connector.normalize(utah_dabs.RawItem("row:x", {"name": "A"}))
    with pytest.raises(RejectRecord):
        connector.normalize(utah_dabs.RawItem("row:x", {"name": "A", "type": 5}))


def test_dabs_scope() -> None:
    assert utah_dabs.in_scope({"county": "Salt Lake County", "city": "Sandy"})
    assert utah_dabs.in_scope({"county": "Utah", "city": "LEHI"})
    assert not utah_dabs.in_scope({"county": "Utah", "city": "Provo"})
    assert utah_dabs.in_scope({"city": "Provo"}), "With no county column the match decides."
    assert utah_dabs.is_active({"status": "Active"}) and utah_dabs.is_active({})
    assert not utah_dabs.is_active({"status": "Expired - not renewed"})


def test_dabs_import_command_starts() -> None:
    """The command of the runbook must start. It registers nothing, so runpy can load it as __main__."""
    done = subprocess.run(  # noqa: S603 - a fixed command of this package
        [sys.executable, "-m", "scout.connectors.optional.utah_dabs_import", "--help"],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert "--allow-shrink" in done.stdout
    assert not hasattr(utah_dabs, "main"), "The command lives in utah_dabs_import only."
    runbook = Path(__file__).resolve().parents[2] / "ops" / "runbooks" / "optional-layers.md"
    text = runbook.read_text(encoding="utf-8")
    assert "scout.connectors.optional.utah_dabs_import" in text
    assert "-m scout.connectors.optional.utah_dabs " not in text

"""Unit tests of the Census ACS connector (work package OPT-HEAT).

The fixtures in fixtures/census_acs_*.json have the form of Census Data API responses.
Their values are synthetic test values, not real Census data. No test sends a request.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest

from scout.api import area_demographics
from scout.connectors import census_acs as acs
from scout.egress.deny import is_egress_denied_host
from scout.egress.http import ProviderRule, check_rule, check_url
from scout.ingest.area_metric_sink import BadAreaCandidate, check_candidate
from scout.ingest.connector import RejectRecord, TransientError
from scout.ingest.registry import get_connector
from scout.ingest.sinks import get_sink
from scout.jobs.kinds import get_schedule_kind

FIXTURES = Path(__file__).parent / "fixtures"
ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / "db" / "migrations" / "1050_opt_heat_census.sql"
AREAS_DIR = ROOT / "data" / "areas"
TEST_KEY = "censustestkey" + "0" * 27  # Not a real key. Low entropy for the secret scan.


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def small_config(*slugs: str) -> acs.GeographyConfig:
    full = acs.load_geographies()
    keep = tuple(g for g in full.areas if g.area_slug in slugs)
    return acs.GeographyConfig(dataset=full.dataset, year=full.year, areas=keep)


# -- registration and seed file ---------------------------------------------------------------------------


def test_connector_sink_and_schedule_kind_are_registered() -> None:
    connector = get_connector("census-acs")
    assert isinstance(connector, acs.CensusAcsConnector)
    assert connector.provider_key == "census-acs"
    assert connector.source_slug == "census-acs"
    assert get_sink("area") is not None
    kind = get_schedule_kind("census.acs")
    assert kind is not None and kind.connector == "census-acs" and not kind.reprocess


def test_runtime_imports_the_connector_module() -> None:
    from scout.jobs.runtime import CONNECTOR_MODULES

    assert "scout.connectors.census_acs" in CONNECTOR_MODULES


def test_seed_file_loads_and_each_slug_is_a_seed_area() -> None:
    config = acs.load_geographies()
    assert config.dataset == "acs/acs5"
    assert config.year >= 2024
    assert config.period_start == date(config.year - 4, 1, 1)
    seed_slugs: dict[str, Any] = {}
    for path in AREAS_DIR.glob("*.geojson"):
        for feature in json.loads(path.read_text(encoding="utf-8"))["features"]:
            seed_slugs[feature["properties"]["slug"]] = feature["properties"]
    slugs = [g.area_slug for g in config.areas]
    assert len(slugs) == len(set(slugs))
    for slug in slugs:
        assert slug in seed_slugs, f"The slug {slug} is not in scout/data/areas."
    # The three collection areas of PLAN.md section 12.5 have a geography.
    for slug in ("ut-salt-lake-county", "ut-lehi", "id-ada-county"):
        assert slug in slugs


def test_utah_codes_match_the_seed_external_ids() -> None:
    """The Utah county and place codes must equal the Census codes in the UGRC seed files."""
    external: dict[str, str] = {}
    for name in ("utah-counties.geojson", "utah-municipalities.geojson"):
        for feature in json.loads((AREAS_DIR / name).read_text(encoding="utf-8"))["features"]:
            p = feature["properties"]
            external[p["slug"]] = p.get("external_id")
    for geo in acs.load_geographies().areas:
        if geo.state != "49":
            continue
        ext = external[geo.area_slug]
        if geo.level == "county":
            assert ext == "49" + geo.codes[0]
        else:
            assert ext == geo.codes[0]


def test_migration_metric_keys_equal_the_connector_measures() -> None:
    text = MIGRATION.read_text(encoding="utf-8").split("-- migrate:down", 1)[0]
    keys = set(re.findall(r"\('(acs_[a-z_]+)'", text))
    assert keys == acs.METRIC_KEYS
    assert set(area_demographics.METRIC_ORDER) == acs.METRIC_KEYS
    assert list(area_demographics.METRIC_ORDER) == [m.key for m in acs.MEASURES]


def test_migration_installs_the_provider_off_with_one_host_and_one_prefix() -> None:
    text = MIGRATION.read_text(encoding="utf-8")
    up = text.split("-- migrate:down", 1)[0]
    assert "ARRAY['api.census.gov'], ARRAY['/data/']" in up
    assert "'open_data'" in up
    # The insert does not name the column enabled. The column default is false.
    provider_insert = up.split("INSERT INTO jobs.provider", 1)[1].split(";", 1)[0]
    assert "enabled" not in provider_insert
    assert "interval '30 days', false)" in up
    assert "('optional.price_heat', 'false'::jsonb" in up
    assert "CREATE TABLE" not in up


@pytest.mark.parametrize(
    ("data", "error"),
    [
        (
            {"dataset": "acs/acs1", "year": 2024, "areas": {"ut-lehi": {"state": "49", "place": "44320"}}},
            "dataset",
        ),
        (
            {"dataset": "acs/acs5", "year": "2024", "areas": {"ut-lehi": {"state": "49", "place": "44320"}}},
            "year",
        ),
        ({"dataset": "acs/acs5", "year": 2024, "areas": {}}, "areas"),
        ({"dataset": "acs/acs5", "year": 2024, "areas": {"ut-lehi": {"state": "49"}}}, "exactly one"),
        (
            {"dataset": "acs/acs5", "year": 2024, "areas": {"ut-lehi": {"state": "49", "place": "4432"}}},
            "5-digit",
        ),
        (
            {"dataset": "acs/acs5", "year": 2024, "areas": {"Bad Slug": {"state": "49", "place": "44320"}}},
            "slug",
        ),
        (
            {
                "dataset": "acs/acs5",
                "year": 2024,
                "areas": {"x-se": {"state": "16", "tracts": {"county": "001", "ids": ["000101", "000101"]}}},
            },
            "two times",
        ),
    ],
)
def test_bad_seed_values_are_refused(data: dict, error: str) -> None:
    with pytest.raises(acs.GeographyFileError, match=error):
        acs.parse_geographies(data)


# -- requests ---------------------------------------------------------------------------------------------


def test_plan_groups_by_state_and_level() -> None:
    requests = acs.plan_requests(acs.load_geographies())
    groups = [(r.state, r.level) for r in requests]
    assert groups == [("16", "county"), ("16", "place"), ("49", "county"), ("49", "place")]
    assert len(groups) <= 6  # The provider budget is 40 requests each day.


def test_plan_for_one_area_has_one_request() -> None:
    connector = acs.CensusAcsConnector(config=acs.load_geographies())
    area = acs.AreaRef(id=1, slug="ut-lehi", name="Lehi", region="utah")
    requests = connector.plan(area, {})
    assert len(requests) == 1
    assert [g.area_slug for g in requests[0].geographies] == ["ut-lehi"]
    other = acs.AreaRef(id=2, slug="id-boise-southeast", name="Southeast Boise", region="boise")
    assert connector.plan(other, {}) == []


def test_request_query_and_public_url_hold_no_key() -> None:
    config = acs.parse_geographies(
        {
            "dataset": "acs/acs5",
            "year": 2024,
            "areas": {"id-boise-southeast": {"state": "16", "tracts": {"county": "001", "ids": ["000101"]}}},
        }
    )
    (request,) = acs.plan_requests(config)
    query = request.query()
    assert "key" not in query
    assert query["for"] == "tract:*"
    assert query["in"] == "state:16 county:001"
    assert query["get"].split(",")[0] == "NAME"
    assert set(query["get"].split(",")[1:]) == set(acs.VARIABLES)
    assert len(query["get"].split(",")) <= 50  # Census limit of variables in one request.
    url = request.public_url()
    assert url.startswith("https://api.census.gov/data/2024/acs/acs5?")
    assert "key=" not in url


def test_egress_rules_accept_the_census_url_and_refuse_other_paths() -> None:
    """The provider row of the migration lets the URL pass checks 1 to 9 of scout.egress.http."""
    rule = ProviderRule(
        key="census-acs",
        enabled=True,
        egress_class="open_data",
        hosts=("api.census.gov",),
        path_prefixes=("/data/",),
        min_gap_ms=2000,
        paused_until=None,
        pause_reason=None,
        paused=False,
    )
    (request,) = acs.plan_requests(small_config("ut-lehi"))
    url = httpx.URL(f"https://{acs.API_HOST}{request.path}", params={**request.query(), "key": TEST_KEY})
    host = check_url(url, container="worker")
    assert host == "api.census.gov"
    assert not is_egress_denied_host(host)
    check_rule(rule, url, host)
    for bad in ("https://api.census.gov/data/../admin", "https://api.census.gov/other"):
        with pytest.raises(Exception, match="path"):
            check_rule(rule, httpx.URL(bad), "api.census.gov")
    with pytest.raises(Exception, match="app container"):
        check_url(url, container="app")


# -- parse and measures -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("123", 123.0),
        ("31.5", 31.5),
        ("0", 0.0),
        ("-666666666", None),
        ("-999999999", None),
        ("-222222222", None),
        (None, None),
        ("", None),
        ("N", None),
        (True, None),
    ],
)
def test_to_number(text: Any, value: float | None) -> None:
    assert acs.to_number(text) == value


def test_one_row_gives_each_measure() -> None:
    rows = acs.parse_table(fixture("census_acs_ut_place.json"))
    lehi = next(r for r in rows if r["place"] == "44320")
    metrics = acs.compute_metrics([lehi])
    assert set(metrics) == acs.METRIC_KEYS
    assert metrics["acs_population"] == 95000
    assert metrics["acs_median_home_value"] == 560000
    assert metrics["acs_owner_occupied_share"] == 70.0
    # (15000 + 6000 + 1500 + 900) * 0.95 / (60000 * 0.95) * 100
    assert metrics["acs_bachelors_share"] == 39.0
    assert metrics["acs_households_with_children_share"] == 50.0
    assert metrics["acs_mean_commute_minutes"] == 25.0


def test_annotation_value_gives_no_measure() -> None:
    rows = acs.parse_table(fixture("census_acs_ut_place.json"))
    slc = next(r for r in rows if r["place"] == "67000")
    metrics = acs.compute_metrics([slc])
    assert "acs_median_home_value" not in metrics
    assert "acs_population" in metrics


def test_tract_rows_give_sums_and_shares_but_no_median() -> None:
    rows = acs.parse_table(fixture("census_acs_id_tract.json"))
    two = [r for r in rows if r["tract"] in ("000101", "000102")]
    metrics = acs.compute_metrics(two)
    assert metrics["acs_population"] == 5000 + 4000
    assert metrics["acs_owner_occupied_share"] == 70.0
    assert not any(m.key in metrics for m in acs.MEASURES if m.kind == "median")


def test_zero_denominator_gives_no_share() -> None:
    row = {v: "0" for v in acs.VARIABLES}
    metrics = acs.compute_metrics([row])
    assert "acs_owner_occupied_share" not in metrics
    assert metrics["acs_population"] == 0


@pytest.mark.parametrize(
    ("body", "error"),
    [
        ({"error": "x"}, "header row"),
        ([], "header row"),
        ([["NAME", "NAME"]], "header row"),
        ([["NAME", "state"]], "no column"),
        ([["NAME", *acs.VARIABLES], ["only one"]], "wrong length"),
    ],
)
def test_bad_tables_are_refused(body: Any, error: str) -> None:
    with pytest.raises(acs.CensusResponseError, match=error):
        acs.parse_table(body)


# -- key --------------------------------------------------------------------------------------------------


def test_key_from_env_and_from_file(tmp_path: Path) -> None:
    assert acs.read_api_key({acs.KEY_ENV: TEST_KEY}) == TEST_KEY
    path = tmp_path / "census_key"
    path.write_text(TEST_KEY + "\n", encoding="utf-8")
    assert acs.read_api_key({acs.KEY_FILE_ENV: str(path)}) == TEST_KEY
    assert acs.read_api_key({acs.KEY_FILE_ENV: str(tmp_path / "missing")}) is None
    path.write_text("", encoding="utf-8")
    assert acs.read_api_key({acs.KEY_FILE_ENV: str(path)}) is None


def test_key_with_bad_characters_is_refused_and_not_shown() -> None:
    bad = "abc&for=state:*" + "x" * 20
    with pytest.raises(acs.CensusKeyMissing) as info:
        acs.read_api_key({acs.KEY_ENV: bad})
    assert bad not in str(info.value)


# -- fetch and normalize with a fake ctx.http ----------------------------------------------------------------


@dataclass
class FakeResponse:
    status_code: int
    body: Any = None
    headers: Mapping[str, str] = field(default_factory=dict)
    not_json: bool = False

    def json(self) -> Any:
        if self.not_json:
            raise ValueError("not JSON")
        return self.body


class FakeHttp:
    def __init__(self, response: FakeResponse) -> None:
        self.response = response
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.requests_made = 0

    async def get(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append((url, kwargs))
        self.requests_made += 1
        return self.response


@dataclass
class FakeCtx:
    http: FakeHttp


def _fetch(connector: acs.CensusAcsConnector, request: acs.AcsRequest, response: FakeResponse):
    ctx = FakeCtx(FakeHttp(response))
    items = asyncio.run(connector.fetch(ctx, request))  # type: ignore[arg-type]
    return ctx.http, list(items)


def test_fetch_sends_the_key_only_as_a_query_value_and_stores_no_key() -> None:
    config = small_config("ut-lehi", "ut-salt-lake-city")
    connector = acs.CensusAcsConnector(config=config, env={acs.KEY_ENV: TEST_KEY})
    (request,) = connector.plan(None, {})
    http, items = _fetch(connector, request, FakeResponse(200, fixture("census_acs_ut_place.json")))
    assert len(http.calls) == 1
    url, kwargs = http.calls[0]
    assert url == "https://api.census.gov/data/2024/acs/acs5"
    assert kwargs["params"]["key"] == TEST_KEY
    assert sorted(i.external_id for i in items) == ["acs5:2024:ut-lehi", "acs5:2024:ut-salt-lake-city"]
    for item in items:
        stored = json.dumps(item.payload) + (item.source_url or "")
        assert TEST_KEY not in stored
        assert item.source_url and item.source_url.startswith("https://api.census.gov/data/2024/acs/acs5?")
        assert len(item.payload["rows"]) == 1


def test_fetch_without_key_sends_no_request(tmp_path: Path) -> None:
    connector = acs.CensusAcsConnector(
        config=small_config("ut-lehi"), env={acs.KEY_FILE_ENV: str(tmp_path / "none")}
    )
    (request,) = connector.plan(None, {})
    ctx = FakeCtx(FakeHttp(FakeResponse(200, [])))
    with pytest.raises(acs.CensusKeyMissing, match="No Census API key"):
        asyncio.run(connector.fetch(ctx, request))  # type: ignore[arg-type]
    assert ctx.http.calls == []


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (FakeResponse(302), acs.CensusResponseError),
        (FakeResponse(400, "error: unknown variable"), acs.CensusResponseError),
        (FakeResponse(503), TransientError),
        (FakeResponse(200, not_json=True), acs.CensusResponseError),
        (FakeResponse(200, {"bad": 1}), acs.CensusResponseError),
    ],
)
def test_fetch_errors(response: FakeResponse, error: type[Exception]) -> None:
    connector = acs.CensusAcsConnector(config=small_config("ut-lehi"), env={acs.KEY_ENV: TEST_KEY})
    (request,) = connector.plan(None, {})
    with pytest.raises(error) as info:
        _fetch(connector, request, response)
    assert TEST_KEY not in str(info.value)


def test_fetch_204_and_missing_rows_give_no_item() -> None:
    connector = acs.CensusAcsConnector(config=small_config("id-meridian"), env={acs.KEY_ENV: TEST_KEY})
    (request,) = connector.plan(None, {})
    assert _fetch(connector, request, FakeResponse(204))[1] == []
    # The Idaho fixture has no Meridian row.
    assert _fetch(connector, request, FakeResponse(200, fixture("census_acs_id_place.json")))[1] == []


def test_tract_area_needs_each_tract() -> None:
    config = acs.parse_geographies(
        {
            "dataset": "acs/acs5",
            "year": 2024,
            "areas": {
                "id-boise-southeast": {
                    "state": "16",
                    "tracts": {"county": "001", "ids": ["000101", "000102"]},
                },
                "id-boise-barber-valley": {
                    "state": "16",
                    "tracts": {"county": "001", "ids": ["000200", "999999"]},
                },
            },
        }
    )
    connector = acs.CensusAcsConnector(config=config, env={acs.KEY_ENV: TEST_KEY})
    (request,) = connector.plan(None, {})
    _, items = _fetch(connector, request, FakeResponse(200, fixture("census_acs_id_tract.json")))
    assert [i.external_id for i in items] == ["acs5:2024:id-boise-southeast"]
    (candidate,) = connector.normalize(items[0])
    assert candidate.data["metrics"]["acs_population"] == 9000
    assert "acs_median_home_value" not in candidate.data["metrics"]


def test_normalize_gives_one_area_candidate() -> None:
    connector = acs.CensusAcsConnector(config=small_config("id-boise"), env={acs.KEY_ENV: TEST_KEY})
    (request,) = connector.plan(None, {})
    _, (item,) = _fetch(connector, request, FakeResponse(200, fixture("census_acs_id_place.json")))
    (candidate,) = connector.normalize(item)
    assert candidate.entity_type == "area"
    slug, period, metrics = check_candidate(dict(candidate.data))
    assert slug == "id-boise"
    assert period == date(2020, 1, 1)
    assert metrics["acs_median_household_income"] == 81000
    assert set(metrics) <= acs.METRIC_KEYS


@pytest.mark.parametrize(
    "payload",
    [
        {"year": 2024, "area_slug": "ut-lehi", "rows": []},
        {"year": "2024", "area_slug": "ut-lehi", "rows": [{"B01003_001E": "1"}]},
        {"year": 2024, "area_slug": "Bad", "rows": [{"B01003_001E": "1"}]},
        {"year": 2024, "area_slug": "ut-lehi", "rows": [{"B01003_001E": "-666666666"}]},
    ],
)
def test_normalize_rejects_bad_records(payload: dict) -> None:
    connector = acs.CensusAcsConnector(config=small_config("ut-lehi"))
    with pytest.raises(RejectRecord):
        connector.normalize(acs.RawItem(external_id="acs5:2024:x", payload=payload))


@pytest.mark.parametrize(
    "data",
    [
        {"period_start": "2020-01-01", "metrics": {"acs_population": 1}},
        {"area_slug": "ut-lehi", "period_start": "2020-13-01", "metrics": {"acs_population": 1}},
        {"area_slug": "ut-lehi", "period_start": "2020-01-01", "metrics": {}},
        {"area_slug": "ut-lehi", "period_start": "2020-01-01", "metrics": {"acs_population": float("nan")}},
        {"area_slug": "ut-lehi", "period_start": "2020-01-01", "metrics": {"acs_population": True}},
    ],
)
def test_sink_check_refuses_bad_candidates(data: dict) -> None:
    with pytest.raises(BadAreaCandidate):
        check_candidate(data)

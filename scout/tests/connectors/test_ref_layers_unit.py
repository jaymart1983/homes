"""Unit tests of the reference layer import (work package REF-01). No database and no network.

The database tests are in tests/records/test_ref_layers_db.py.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml

from scout.connectors import ref_layers as rl
from scout.connectors import ref_layers_utah as ut
from scout.egress.http import EgressResponseTooLarge, EgressTimeout
from scout.ingest.connector import RawItem, RejectRecord, TransientError
from scout.ingest.registry import get_connector
from scout.ingest.sinks import get_sink
from scout.jobs.kinds import get_schedule_kind

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "ref_layers"
CATALOG = rl.load_catalog()


def raw_catalog() -> dict[str, Any]:
    with rl.find_data_file(rl.CATALOG_FILE_NAME).open(encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def fixture(key: str) -> dict[str, Any]:
    return json.loads((FIXTURES / f"{key}.geojson").read_text(encoding="utf-8"))


# ---------------------------------------------------------------- catalog


def test_catalog_has_the_layers_of_the_work_package() -> None:
    keys = {layer.key for layer in CATALOG.layers}
    assert keys == {
        "fema_flood_zones",
        "ugs_faults",
        "ugs_fault_rupture_zones",
        "sgid_liquefaction",
        "ffsl_wildfire_wui",
        "uta_trax_lines",
        "uta_trax_stations",
        "uta_frontrunner_lines",
        "uta_frontrunner_stations",
    }
    assert set(ut.POINT_LAYERS) <= keys
    assert {layer.group for layer in CATALOG.layers} == {"hazard", "transit"}
    for layer in CATALOG.layers:
        assert layer.attribution
        assert layer.extent == CATALOG.extent
        assert layer.url.startswith("https://")
        if layer.group == "hazard":
            assert layer.note and "Not a site study" in layer.note


def test_catalog_extent_covers_salt_lake_county_and_lehi_only() -> None:
    west, south, east, north = CATALOG.extent
    # Box of Salt Lake County and Lehi from scout/data/areas (P0-04 seeds), with a small margin.
    assert (west, south, east, north) == (-112.27, 40.35, -111.55, 40.93)
    # Layton (Davis County) and Ogden are outside.
    assert not (south <= 41.06 <= north)


def test_each_layer_has_a_connector_and_a_schedule_kind() -> None:
    sources = {layer.source for layer in CATALOG.layers}
    assert sources == {"ref-fema", "ref-ugs", "ref-ugrc", "ref-ffsl", "ref-uta"}
    for slug in sources:
        connector = get_connector(slug)
        assert connector.source_slug == slug and connector.provider_key == slug
        assert connector.run_kind == "import"
    assert {get_schedule_kind(k).connector for k in ut.SCHEDULE_KINDS} == sources  # type: ignore[union-attr]
    assert isinstance(get_sink("ref_feature"), rl.RefFeatureSink)


def test_catalog_rejects_a_personal_data_field() -> None:
    data = raw_catalog()
    data["layers"][0]["out_fields"].append("OWNER_NAME")
    with pytest.raises(rl.CatalogError, match="personal data"):
        rl.parse_catalog(data)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda e: e.update(url="http://hazards.fema.gov/x/MapServer/28"), "https ArcGIS"),
        (lambda e: e.update(url="https://hazards.fema.gov/x/MapServer"), "https ArcGIS"),
        (lambda e: e.update(id_field="NOPE"), "id_field"),
        (lambda e: e.update(name_field="NOPE"), "name_field"),
        (lambda e: e.update(chunk_size=0), "chunk_size"),
        (lambda e: e.update(chunk_size=5000), "chunk_size"),
        (lambda e: e.update(group="danger"), "group"),
        (lambda e: e.update(geometry="raster"), "geometry"),
        (lambda e: e.update(key="Bad-Key"), "key"),
        (lambda e: e.pop("attribution"), "attribution"),
        (lambda e: e["out_fields"].append("FLD_ZONE"), "two times"),
        (lambda e: e.update(max_offset_deg=0), "max_offset_deg"),
        (lambda e: e.update(max_offset_deg=0.01), "max_offset_deg"),
        (lambda e: e.update(max_offset_deg="small"), "max_offset_deg"),
    ],
)
def test_catalog_rejects_a_bad_layer(change: Any, message: str) -> None:
    data = raw_catalog()
    change(data["layers"][0])
    with pytest.raises(rl.CatalogError, match=message):
        rl.parse_catalog(data)


def test_catalog_rejects_a_duplicate_key_and_a_bad_extent() -> None:
    data = raw_catalog()
    data["layers"].append(copy.deepcopy(data["layers"][0]))
    with pytest.raises(rl.CatalogError, match="two times"):
        rl.parse_catalog(data)
    data = raw_catalog()
    data["extent"] = [-111.0, 40.0, -112.0, 41.0]
    with pytest.raises(rl.CatalogError, match="extent"):
        rl.parse_catalog(data)


def test_seed_file_is_found_through_the_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / rl.CATALOG_FILE_NAME).write_text(yaml.safe_dump(raw_catalog()), encoding="utf-8")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    assert rl.find_data_file(rl.CATALOG_FILE_NAME) == tmp_path / rl.CATALOG_FILE_NAME


# ---------------------------------------------------------------- plan and fetch with a fake ctx.http


class FakeResponse:
    def __init__(self, status_code: int = 200, body: Any = None, text_error: bool = False) -> None:
        self.status_code = status_code
        self.headers: Mapping[str, str] = {}
        self._body = body
        self._text_error = text_error

    def json(self) -> Any:
        if self._text_error:
            raise ValueError("not json")
        return self._body


class FakeHttp:
    """ctx.http double. It serves the fixture files like the ArcGIS query endpoint."""

    def __init__(self, override: Mapping[str, Any] | None = None) -> None:
        self.calls: list[tuple[str, dict[str, str]]] = []
        self.override = dict(override or {})

    async def get(self, url: str, **kwargs: Any) -> Any:
        params = kwargs["params"]
        self.calls.append((url, params))
        layer = next(layer for layer in CATALOG.layers if layer.query_url == url)
        if layer.key in self.override:
            value = self.override[layer.key]
            if isinstance(value, Exception):
                raise value
            return value
        data = fixture(layer.key)
        if params.get("returnIdsOnly") == "true":
            return FakeResponse(
                body={"objectIdFieldName": "OBJECTID", "objectIds": [f["id"] for f in data["features"]]}
            )
        wanted = {int(i) for i in params["objectIds"].split(",")}
        return FakeResponse(
            body={"type": "FeatureCollection", "features": [f for f in data["features"] if f["id"] in wanted]}
        )


class FakeCtx:
    def __init__(self, http: FakeHttp) -> None:
        self.http = http
        self.complete_pull = False
        self.log = logging.getLogger("test.ref_layers")

    def mark_complete(self) -> None:
        self.complete_pull = True


def run_fetch(connector: rl.ArcGISRefLayerConnector, http: FakeHttp, params: Mapping[str, Any] | None = None):
    ctx = FakeCtx(http)

    async def go() -> list[RawItem]:
        items: list[RawItem] = []
        for request in connector.plan(None, params or {}):
            items.extend(await connector.fetch(ctx, request))  # type: ignore[arg-type]
        return items

    return asyncio.run(go()), ctx


def test_fetch_pages_by_object_id_and_ends_each_layer() -> None:
    http = FakeHttp()
    items, ctx = run_fetch(ut.UtaRail(CATALOG), http)
    stations = [i for i in items if i.external_id.startswith("uta_trax_stations:")]
    assert len(stations) == 58
    done = [i for i in items if i.external_id.endswith(rl.DONE_SUFFIX)]
    assert [d.external_id for d in done] == [
        "uta_trax_lines#done",
        "uta_trax_stations#done",
        "uta_frontrunner_lines#done",
        "uta_frontrunner_stations#done",
    ]
    assert all(d.payload["complete"] for d in done)
    assert ctx.complete_pull
    # One id request and one chunk request for each layer (each layer fits in one chunk).
    assert len(http.calls) == 8
    ids_params = http.calls[0][1]
    assert ids_params["returnIdsOnly"] == "true"
    assert ids_params["geometry"] == "-112.27,40.35,-111.55,40.93"
    assert ids_params["inSR"] == "4326" and ids_params["geometryType"] == "esriGeometryEnvelope"
    chunk_params = http.calls[1][1]
    assert chunk_params["f"] == "geojson" and chunk_params["outSR"] == "4326"
    assert chunk_params["outFields"] == "objectid,lineabbr,linename,frequency,routetype"
    # The connector requests only the catalog URLs.
    assert {u for u, _ in http.calls} <= {layer.query_url for layer in CATALOG.layers}


def test_fetch_splits_the_ids_into_chunks() -> None:
    layer = CATALOG.get("uta_trax_stations")
    assert layer is not None
    small = rl.LayerCatalog(
        extent=CATALOG.extent,
        layers=tuple(
            rl.LayerSpec(**{**layer.__dict__, "chunk_size": 10}) if lyr.key == layer.key else lyr
            for lyr in CATALOG.layers
        ),
    )
    http = FakeHttp()
    items, ctx = run_fetch(ut.UtaRail(small), http, {"layers": ["uta_trax_stations"]})
    assert len(http.calls) == 1 + 6
    assert len([i for i in items if ":" in i.external_id]) == 58
    assert ctx.complete_pull


def test_missing_features_give_an_incomplete_layer() -> None:
    data = fixture("uta_frontrunner_stations")

    class Dropping(FakeHttp):
        async def get(self, url: str, **kwargs: Any) -> Any:
            response = await super().get(url, **kwargs)
            body = response._body
            if "features" in body:
                body = {**body, "features": body["features"][:-1]}
            return FakeResponse(body=body)

    items, ctx = run_fetch(ut.UtaRail(CATALOG), Dropping(), {"layers": ["uta_frontrunner_stations"]})
    done = items[-1]
    assert done.payload == {
        "layer": "uta_frontrunner_stations",
        "expected": len(data["features"]),
        "fetched": len(data["features"]) - 1,
        "complete": False,
    }
    assert not ctx.complete_pull


def test_empty_id_list_gives_a_complete_empty_layer() -> None:
    http = FakeHttp({"ffsl_wildfire_wui": FakeResponse(body={"objectIdFieldName": "FID", "objectIds": None})})
    items, ctx = run_fetch(ut.FfslWildfire(CATALOG), http)
    assert [i.payload for i in items] == [
        {"layer": "ffsl_wildfire_wui", "expected": 0, "fetched": 0, "complete": True}
    ]
    assert ctx.complete_pull and len(http.calls) == 1


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (FakeResponse(503, {}), TransientError),
        (FakeResponse(404, {}), rl.ArcGISError),
        (FakeResponse(200, {"error": {"code": 500, "message": "busy"}}), TransientError),
        (FakeResponse(200, {"error": {"code": 400, "message": "bad query"}}), rl.ArcGISError),
        (FakeResponse(200, None, text_error=True), rl.ArcGISError),
        (FakeResponse(200, ["not", "an", "object"]), rl.ArcGISError),
        (FakeResponse(200, {"objectIdFieldName": "FID", "objectIds": ["a"]}), rl.ArcGISError),
        # A 200 response with another shape is not an empty layer.
        (FakeResponse(200, {}), rl.ArcGISError),
        (FakeResponse(200, {"objectIds": []}), rl.ArcGISError),
        (FakeResponse(200, {"objectIds": None}), rl.ArcGISError),
        (FakeResponse(200, {"objectIdFieldName": "FID"}), rl.ArcGISError),
        (FakeResponse(200, {"type": "FeatureCollection", "features": []}), rl.ArcGISError),
        # The id answer itself is larger than the response limit.
        (EgressResponseTooLarge("large"), rl.ArcGISError),
        (EgressTimeout("slow"), TransientError),
    ],
)
def test_fetch_errors(response: Any, error: type[Exception]) -> None:
    http = FakeHttp({"ffsl_wildfire_wui": response})
    with pytest.raises(error):
        run_fetch(ut.FfslWildfire(CATALOG), http)


def test_feature_with_no_usable_geometry_gives_an_incomplete_layer() -> None:
    data = fixture("uta_frontrunner_stations")

    class NoGeometry(FakeHttp):
        async def get(self, url: str, **kwargs: Any) -> Any:
            response = await super().get(url, **kwargs)
            body = response._body
            if "features" in body:
                body = {**body, "features": [{**f, "geometry": None} for f in body["features"]]}
            return FakeResponse(body=body)

    items, ctx = run_fetch(ut.UtaRail(CATALOG), NoGeometry(), {"layers": ["uta_frontrunner_stations"]})
    # The raw items stay, so that the run records each reject.
    assert len(items) == len(data["features"]) + 1
    assert items[-1].payload == {
        "layer": "uta_frontrunner_stations",
        "expected": len(data["features"]),
        "fetched": 0,
        "complete": False,
    }
    assert not ctx.complete_pull


def test_wrong_geometry_type_gives_an_incomplete_layer() -> None:
    class Lines(FakeHttp):
        async def get(self, url: str, **kwargs: Any) -> Any:
            response = await super().get(url, **kwargs)
            body = copy.deepcopy(response._body)
            if "features" in body:
                body["features"][0]["geometry"] = {"type": "LineString", "coordinates": [[0, 0], [1, 1]]}
            return FakeResponse(body=body)

    items, ctx = run_fetch(ut.UtaRail(CATALOG), Lines(), {"layers": ["uta_frontrunner_stations"]})
    assert items[-1].payload["fetched"] == items[-1].payload["expected"] - 1
    assert items[-1].payload["complete"] is False and not ctx.complete_pull


class TooLargeHttp(FakeHttp):
    """ctx.http double. A chunk request with more than max_ids object ids is too large."""

    def __init__(self, max_ids: int) -> None:
        super().__init__()
        self.max_ids = max_ids

    async def get(self, url: str, **kwargs: Any) -> Any:
        ids = kwargs["params"].get("objectIds")
        if ids is not None and len(ids.split(",")) > self.max_ids:
            self.calls.append((url, kwargs["params"]))
            raise EgressResponseTooLarge("The response is larger than the limit.")
        return await super().get(url, **kwargs)


def test_too_large_chunk_is_split_in_two() -> None:
    http = TooLargeHttp(max_ids=2)
    items, ctx = run_fetch(ut.UtaRail(CATALOG), http, {"layers": ["uta_frontrunner_stations"]})
    # 8 stations: one request of 8 and two requests of 4 are too large. Four requests of 2 pass.
    sizes = [len(p["objectIds"].split(",")) for _, p in http.calls if "objectIds" in p]
    assert sizes == [8, 4, 2, 2, 4, 2, 2]
    features = [i for i in items if ":" in i.external_id]
    assert len(features) == 8 and len({i.external_id for i in features}) == 8
    assert items[-1].payload["complete"] is True and ctx.complete_pull


def test_one_feature_that_is_too_large_is_a_permanent_error() -> None:
    http = TooLargeHttp(max_ids=0)
    with pytest.raises(rl.ArcGISError, match="larger than the response limit") as err:
        run_fetch(ut.UtaRail(CATALOG), http, {"layers": ["uta_frontrunner_stations"]})
    # The queue must not repeat the same request.
    assert not isinstance(err.value, TransientError)
    sizes = [len(p["objectIds"].split(",")) for _, p in http.calls if "objectIds" in p]
    assert sizes == [8, 4, 2, 1]


def test_fema_layer_asks_for_small_answers() -> None:
    layer = CATALOG.get("fema_flood_zones")
    assert layer is not None
    assert layer.chunk_size <= 5 and layer.max_offset_deg == 0.00001
    http = FakeHttp()
    run_fetch(ut.FemaFloodZones(CATALOG), http)
    chunk_params = http.calls[1][1]
    assert chunk_params["maxAllowableOffset"] == "0.00001"
    # A layer with no max_offset_deg sends no such parameter.
    http = FakeHttp()
    run_fetch(ut.UtaRail(CATALOG), http, {"layers": ["uta_trax_lines"]})
    assert "maxAllowableOffset" not in http.calls[1][1]


def test_plan_must_be_lazy() -> None:
    connector = ut.UtaRail(CATALOG)
    with pytest.raises(RuntimeError, match="lazily"):
        list(connector.plan(None, {}))


def test_plan_rejects_an_unknown_or_foreign_layer() -> None:
    with pytest.raises(ValueError, match="no layer"):
        ut.UtaRail(CATALOG).plan(None, {"layers": ["fema_flood_zones"]})
    with pytest.raises(ValueError, match="list"):
        ut.UtaRail(CATALOG).plan(None, {"layers": "uta_trax_lines"})


def test_duplicate_id_values_get_the_object_id() -> None:
    connector = ut.FemaFloodZones(CATALOG)
    layer = CATALOG.get("fema_flood_zones")
    assert layer is not None
    a = {"id": 1, "properties": {"FLD_AR_ID": "49035C_1"}}
    b = {"id": 2, "properties": {"FLD_AR_ID": "49035C_1"}}
    c = {"id": 3, "properties": {"FLD_AR_ID": None}}
    assert connector._feature_id(layer, a) == "49035C_1"
    assert connector._feature_id(layer, b) == "49035C_1#2"
    assert connector._feature_id(layer, c) == "oid-3"


# ---------------------------------------------------------------- normalize


def test_normalize_keeps_only_the_catalog_fields() -> None:
    connector = ut.UgrcLiquefaction(CATALOG)
    feature = copy.deepcopy(fixture("sgid_liquefaction")["features"][0])
    feature["properties"]["Owner_Name"] = "a person"
    feature["properties"]["Shape__Area"] = 5.0
    [cand] = connector.normalize(RawItem(external_id="sgid_liquefaction:92", payload=feature))
    assert cand.entity_type == "ref_feature"
    data = cand.data
    assert data["kind"] == "feature" and data["external_id"] == "92"
    assert data["name"] == "H"
    assert data["properties"] == {
        "OBJECTID": 92,
        "County": "Salt Lake",
        "RelativeHazard": "H",
        "MapType": "potential",
        "Status": "adopted",
    }
    assert data["layer"]["attribution"] == "Data Sources: UGRC SGID (data modified)"
    assert data["layer"]["source"] == "ref-ugrc"
    assert data["geometry"]["type"] in {"Polygon", "MultiPolygon"}


def test_normalize_rejects_a_bad_record() -> None:
    connector = ut.UgrcLiquefaction(CATALOG)
    point = {"type": "Feature", "id": 1, "geometry": {"type": "Point", "coordinates": [-111.9, 40.7]}}
    with pytest.raises(RejectRecord, match="polygon"):
        connector.normalize(RawItem(external_id="sgid_liquefaction:1", payload=point))
    no_geom = {"type": "Feature", "id": 1, "geometry": None, "properties": {}}
    with pytest.raises(RejectRecord):
        connector.normalize(RawItem(external_id="sgid_liquefaction:1", payload=no_geom))
    # A layer of another source.
    with pytest.raises(RejectRecord, match="not in the catalog"):
        connector.normalize(RawItem(external_id="uta_trax_lines:1", payload=point))
    with pytest.raises(RejectRecord, match="layer key"):
        connector.normalize(RawItem(external_id="no-key", payload=point))


def test_normalize_layer_end_record() -> None:
    connector = ut.UtaRail(CATALOG)
    [cand] = connector.normalize(
        RawItem(
            external_id="uta_trax_lines#done",
            payload={"layer": "uta_trax_lines", "expected": 4, "fetched": 4, "complete": True},
        )
    )
    assert cand.data["kind"] == "layer_done" and cand.data["complete"] is True
    [cand] = connector.normalize(
        RawItem(
            external_id="uta_trax_lines#done",
            payload={"layer": "uta_trax_lines", "expected": 4, "fetched": 3, "complete": True},
        )
    )
    assert cand.data["complete"] is False


# ---------------------------------------------------------------- point rules


def test_flood_zone_rule() -> None:
    assert ut.pick_flood_zone([]) == ("unknown", None, None)
    x = {"FLD_ZONE": "X", "ZONE_SUBTY": "AREA OF MINIMAL FLOOD HAZARD", "SFHA_TF": "F"}
    ae = {"FLD_ZONE": "AE", "ZONE_SUBTY": None, "SFHA_TF": "T"}
    assert ut.pick_flood_zone([x]) == ("X", "AREA OF MINIMAL FLOOD HAZARD", False)
    assert ut.pick_flood_zone([x, ae]) == ("AE", None, True)
    assert ut.pick_flood_zone([{"FLD_ZONE": None}]) == ("unknown", None, None)


def test_liquefaction_rule() -> None:
    assert ut.pick_liquefaction([]) is None
    assert ut.pick_liquefaction([{"RelativeHazard": "VL"}, {"RelativeHazard": "M"}]) == "M"
    assert ut.pick_liquefaction([{"RelativeHazard": "?"}]) is None
    facts = ut.PointFacts("X", None, False, "H", False, 10.0, False, None, None)
    assert facts.liquefaction_label == "High"


def test_worker_imports_the_connector_module() -> None:
    from scout.jobs.runtime import CONNECTOR_MODULES

    assert "scout.connectors.ref_layers_utah" in CONNECTOR_MODULES

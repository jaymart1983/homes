"""Unit tests of the ArcGIS query client (work package AI-3, subsystem-area-intel.md row AI-3).

Acceptance checks in this file:
- Modes radius, point, apn and envelope build the parameters of design section 3.3.
- Line layers send maxAllowableOffset.
- An HTTP 200 body with an error object gives the outcome "error".
- A fixture with exceededTransferLimit true makes the client page with resultOffset.
- After 3 pages the outcome is "truncated" with the count.
- A distance query to apps.saltlakecounty.gov is refused by a client rule. No request leaves.
- strip_fields are removed before the function returns (fixture with OWN_NAME).
The egress refusal of a path outside the provider path prefixes is in tests/records/test_arcgis_db.py.

The tests use recorded fixtures (tests/connectors/fixtures/arcgis/README.md) and a fake ArcgisHttp.
No test sends a request.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl

import pytest

from scout.connectors import arcgis
from scout.connectors.arcgis import (
    ArcgisClient,
    ArcgisLayer,
    ArcgisResult,
    ArcgisRuleError,
    RequestCap,
    apn_query,
    build_params,
    envelope_around,
    envelope_query,
    filter_attributes,
    parse_page,
    point_query,
    radius_query,
    to_geojson,
)
from scout.egress.allowlist import EgressDenied
from scout.egress.budget import BudgetExceeded
from scout.egress.http import EgressBusy, EgressTimeout
from scout.ingest.provider_state import GlobalPauseOn, ProviderBlocked, ProviderDisabled, ProviderPaused
from scout.records.gis_layers_seed import load_catalog

FIXTURES = Path(__file__).parent / "fixtures" / "arcgis"
LON, LAT = -111.8931668, 40.7319291
NOW = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)
CATALOG = load_catalog()


def _fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def _layer(key: str) -> ArcgisLayer:
    row = CATALOG.layer(key)
    return ArcgisLayer.from_row(
        {
            "key": row.key,
            "provider_key": row.provider,
            "url": row.url,
            "out_fields": list(row.out_fields),
            "strip_fields": list(row.strip_fields),
            "geometry_type": row.geometry,
            "where_filter": row.where_filter,
            "field_map": row.field_map,
        }
    )


class FakeHttp:
    """ArcgisHttp that answers from a list of (status, body) items or a function of the parameters."""

    def __init__(self, answers: Sequence[Any] | Callable[[dict[str, str]], Any]) -> None:
        self._answers = answers
        self.calls: list[tuple[str, dict[str, str]]] = []

    async def get(self, layer: ArcgisLayer, params: Sequence[tuple[str, str]]) -> tuple[int, bytes]:
        found = dict(params)
        assert len(found) == len(params), "A parameter name repeats."
        self.calls.append((layer.query_url, found))
        if callable(self._answers):
            answer = self._answers(found)
        else:
            answer = self._answers[len(self.calls) - 1]
        if isinstance(answer, BaseException):
            raise answer
        return answer


def _run(http: FakeHttp, layer: ArcgisLayer, query: Any, **kwargs: Any) -> ArcgisResult:
    client = ArcgisClient(http, clock=lambda: NOW, **kwargs)
    return asyncio.run(client.query(layer, query))


# Parameters of the four modes -----------------------------------------------------------------------------


def test_radius_parameters_of_a_line_layer() -> None:
    params = dict(build_params(_layer("udot_projects"), radius_query(LON, LAT, 1609)))
    assert params == {
        "geometry": "-111.8931668,40.7319291",
        "geometryType": "esriGeometryPoint",
        "inSR": "4326",
        "spatialRel": "esriSpatialRelIntersects",
        "distance": "1",
        "units": "esriSRUnit_StatuteMile",
        "where": "pin_stat_nm IN ('Under Construction', 'Advertised', 'Awarded', 'Active', 'STIP')",
        "outFields": ",".join(CATALOG.layer("udot_projects").out_fields),
        "returnGeometry": "true",
        "outSR": "4326",
        "maxAllowableOffset": "0.0001",
        "geometryPrecision": "5",
        "f": "json",
    }


@pytest.mark.parametrize(("radius_m", "miles"), [(402, "0.25"), (805, "0.5"), (1609, "1"), (1609.344, "1")])
def test_radius_is_sent_in_statute_miles(radius_m: float, miles: str) -> None:
    params = dict(build_params(_layer("slc_closures"), radius_query(LON, LAT, radius_m)))
    assert params["distance"] == miles
    assert params["units"] == "esriSRUnit_StatuteMile"


def test_line_and_polygon_layers_send_max_allowable_offset_in_a_radius() -> None:
    # Acceptance check: line layers send maxAllowableOffset. Point layers do not generalize.
    line = dict(build_params(_layer("udot_projects"), radius_query(LON, LAT, 1609)))
    polygon = dict(build_params(_layer("compass_entitlements"), radius_query(-116.2, 43.6, 1609)))
    point = dict(build_params(_layer("slc_bldg_permits"), radius_query(LON, LAT, 1609)))
    assert CATALOG.layer("udot_projects").geometry == "line"
    assert CATALOG.layer("compass_entitlements").geometry == "polygon"
    assert CATALOG.layer("slc_bldg_permits").geometry == "point"
    assert line["maxAllowableOffset"] == "0.0001" and line["geometryPrecision"] == "5"
    assert polygon["maxAllowableOffset"] == "0.0001" and polygon["geometryPrecision"] == "5"
    assert "maxAllowableOffset" not in point
    assert point["geometryPrecision"] == "7"


def test_point_parameters() -> None:
    params = dict(build_params(_layer("slco_zones"), point_query(LON, LAT)))
    assert params == {
        "geometry": "-111.8931668,40.7319291",
        "geometryType": "esriGeometryPoint",
        "inSR": "4326",
        "spatialRel": "esriSpatialRelIntersects",
        "where": "1=1",
        "outFields": ",".join(CATALOG.layer("slco_zones").out_fields),
        "returnGeometry": "true",
        "outSR": "4326",
        "geometryPrecision": "7",
        "f": "json",
    }
    # A point query never generalizes the parcel polygon and never sends a distance.
    no_geometry = dict(build_params(_layer("slco_zones"), point_query(LON, LAT, return_geometry=False)))
    assert no_geometry["returnGeometry"] == "false"
    assert "outSR" not in no_geometry and "distance" not in no_geometry


def test_apn_parameters_use_the_id_field_of_the_field_map() -> None:
    layer = _layer("slco_parcels")
    assert layer.id_field == "parcel_id"
    params = dict(build_params(layer, apn_query("15134280190000")))
    assert params["where"] == "parcel_id='15134280190000'"
    assert "geometry" not in params and "distance" not in params
    assert params["returnGeometry"] == "true" and params["geometryPrecision"] == "7"
    # The caller can name the other id field (lehi_parcels: PARCELID or PARCEL_NO).
    lehi = dict(build_params(_layer("lehi_parcels"), apn_query("580360001", id_field="PARCEL_NO")))
    assert lehi["where"] == "PARCEL_NO='580360001'"


def test_apn_query_joins_the_layer_filter() -> None:
    layer = ArcgisLayer(
        key="t_filter",
        provider_key="arcgis-services1",
        url="https://services1.arcgis.com/WHM6qC35aMtyAAlN/ArcGIS/rest/services/X/FeatureServer/0",
        out_fields=("ParcelNumber", "Status"),
        where_filter="Status <> 'Void'",
        id_field="ParcelNumber",
    )
    params = dict(build_params(layer, apn_query("15-13-428-019-0000")))
    assert params["where"] == "(Status <> 'Void') AND (ParcelNumber='15-13-428-019-0000')"


@pytest.mark.parametrize("bad", ["", "1' OR '1'='1", "15134280190000;", "a b", "x" * 41, "-123"])
def test_apn_query_refuses_text_that_is_not_a_parcel_number(bad: str) -> None:
    with pytest.raises(ValueError):
        apn_query(bad)


def test_apn_query_on_a_layer_with_no_id_field_is_refused() -> None:
    layer = _layer("slco_zones")
    assert layer.id_field is None
    with pytest.raises(ArcgisRuleError):
        build_params(layer, apn_query("15134280190000"))


def test_envelope_parameters() -> None:
    box = envelope_around(LON, LAT, 100)
    params = dict(build_params(_layer("slco_parcels"), envelope_query(box, where="num_housing_units > 0")))
    xmin, ymin, xmax, ymax = (float(v) for v in params["geometry"].split(","))
    assert xmin < LON < xmax and ymin < LAT < ymax
    assert round((ymax - ymin) * 110_574.0) == 200
    assert params["geometryType"] == "esriGeometryEnvelope"
    assert params["inSR"] == "4326" and params["spatialRel"] == "esriSpatialRelIntersects"
    assert params["where"] == "num_housing_units > 0"
    # A polygon layer in a box sends the generalization too (the yearly B3 import of AI-9).
    assert params["maxAllowableOffset"] == "0.0001"
    assert "distance" not in params


def test_envelope_with_centroid_and_page_size() -> None:
    query = envelope_query(
        envelope_around(LON, LAT, 500), return_geometry=False, return_centroid=True, page_size=2000
    )
    params = dict(build_params(_layer("ugrc_lir_slco"), query, offset=4000))
    assert params["returnGeometry"] == "false"
    assert params["returnCentroid"] == "true"
    assert params["outSR"] == "4326"
    assert "maxAllowableOffset" not in params
    assert params["resultRecordCount"] == "2000"
    assert params["resultOffset"] == "4000"


@pytest.mark.parametrize(
    "make",
    [
        lambda: radius_query(LON, LAT, 0),
        lambda: radius_query(LON, LAT, 1700),
        lambda: radius_query(float("nan"), LAT, 100),
        lambda: point_query(LON, 95.0),
        lambda: envelope_query((LON, LAT, LON - 0.1, LAT + 0.1)),
        lambda: envelope_query((-113.0, 40.0, -110.0, 41.0)),
    ],
)
def test_bad_query_values_are_refused(make: Callable[[], Any]) -> None:
    with pytest.raises(ValueError):
        make()


def test_each_catalog_layer_builds_valid_parameters_for_its_mode() -> None:
    for row in CATALOG.layers:
        layer = _layer(row.key)
        if row.query_mode == "radius":
            query = radius_query(LON, LAT, 1609)
        elif row.query_mode == "point":
            query = point_query(LON, LAT)
        else:
            query = apn_query("15134280190000", id_field=layer.id_field or "PARCEL_ID")
        params = build_params(layer, query)
        assert dict(params)["f"] == "json", row.key


# Client rule: no distance query to apps.saltlakecounty.gov ----------------------------------------------


def test_distance_query_to_apps_saltlakecounty_gov_is_refused() -> None:
    layer = _layer("slco_parcels")
    assert layer.host == "apps.saltlakecounty.gov"
    with pytest.raises(ArcgisRuleError):
        build_params(layer, radius_query(LON, LAT, 400))
    http = FakeHttp([])
    result = _run(http, layer, radius_query(LON, LAT, 400))
    assert result.outcome == "denied"
    assert result.requests_made == 0
    assert http.calls == []
    assert "distance" in (result.error_text or "")
    # The point, the APN and the envelope stay possible on that host.
    build_params(layer, point_query(LON, LAT))
    build_params(layer, apn_query("15134280190000"))
    build_params(layer, envelope_query(envelope_around(LON, LAT, 5)))


# Responses -------------------------------------------------------------------------------------------------


def test_recorded_radius_query_gives_ok() -> None:
    http = FakeHttp([(200, _fixture("slc_closures.json"))])
    result = _run(http, _layer("slc_closures"), radius_query(LON, LAT, 1609))
    assert result.outcome == "ok"
    assert result.item_count == 1 and result.pages == 1 and result.requests_made == 1
    assert result.features[0].attributes == {
        "PermitNumber": "TRN2025-02242",
        "fullClosure": "no",
        "StartDate": "2025-08-20",
        "EndDate": "2027-08-20",
        "ClosureType": "Street",
        "StAddr": "262 W 1300 S",
    }
    assert result.features[0].geometry is None
    assert result.fetched_at == NOW
    url, params = http.calls[0]
    assert url == CATALOG.layer("slc_closures").url + "/query"
    assert "resultOffset" not in params


def test_recorded_point_query_gives_the_parcel_polygon() -> None:
    http = FakeHttp([(200, _fixture("slco_point.json"))])
    result = _run(http, _layer("slco_parcels"), point_query(LON, LAT))
    assert result.outcome == "ok"
    feature = result.features[0]
    assert feature.attributes["parcel_id"] == "15134280190000"
    assert feature.attributes["total_full_mkt"] == 351800
    assert feature.attributes["taxable_value"] == 193490
    assert feature.attributes["tax_rate"] == 0.009611
    geometry = feature.geometry
    assert geometry is not None and geometry["type"] == "Polygon"
    ring = geometry["coordinates"][0]
    assert len(ring) == 7 and ring[0] == ring[-1]
    # GeoJSON outer rings are counterclockwise (positive signed area).
    area = sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(ring, ring[1:], strict=False))
    assert area > 0


def test_http_200_with_an_error_object_gives_error() -> None:
    http = FakeHttp([(200, _fixture("udot_error.json"))])
    result = _run(http, _layer("udot_projects"), radius_query(LON, LAT, 1609))
    assert result.outcome == "error"
    assert result.http_status == 200
    assert result.error_text is not None and result.error_text.startswith("ArcGIS error 400:")
    assert "outFields" in result.error_text
    assert result.features == ()


def test_empty_feature_list_gives_empty() -> None:
    body = json.dumps({"features": [], "exceededTransferLimit": False}).encode()
    result = _run(FakeHttp([(200, body)]), _layer("slc_closures"), radius_query(LON, LAT, 805))
    assert result.outcome == "empty" and result.item_count == 0


@pytest.mark.parametrize(
    ("status", "body", "outcome"),
    [
        (500, b"<html>Server error</html>", "error"),
        (400, b"{}", "error"),
        (200, b"<html>login</html>", "error"),
        (200, b"[]", "error"),
        (200, b'{"fields": []}', "error"),
        (403, b"", "blocked"),
        (429, b"", "blocked"),
    ],
)
def test_bad_responses(status: int, body: bytes, outcome: str) -> None:
    result = _run(FakeHttp([(status, body)]), _layer("slc_closures"), radius_query(LON, LAT, 805))
    assert result.outcome == outcome
    assert result.http_status == status
    assert result.requests_made == 1


# Paging ----------------------------------------------------------------------------------------------------


def _paged(last_exceeded: bool = True) -> Callable[[dict[str, str]], tuple[int, bytes]]:
    pages = {"0": "udot_p0.json", "2": "udot_p2.json", "4": "udot_p4.json"}

    def answer(params: dict[str, str]) -> tuple[int, bytes]:
        data = json.loads(_fixture(pages[params.get("resultOffset", "0")]))
        if params.get("resultOffset") == "4" and not last_exceeded:
            data.pop("exceededTransferLimit")
        return 200, json.dumps(data).encode()

    return answer


def test_exceeded_transfer_limit_pages_with_result_offset_and_truncates_after_3_pages() -> None:
    http = FakeHttp(_paged())
    result = _run(http, _layer("udot_projects"), radius_query(LON, LAT, 1609))
    offsets = [params.get("resultOffset") for _, params in http.calls]
    assert offsets == [None, "2", "4"]
    # The client sends no resultRecordCount: some maps.slc.gov layers refuse it.
    assert all("resultRecordCount" not in params for _, params in http.calls)
    assert result.outcome == "truncated"
    assert result.pages == 3 and result.requests_made == 3
    assert result.item_count == 6
    assert "6 features" in (result.error_text or "")
    assert all(f.geometry and f.geometry["type"] == "LineString" for f in result.features)
    assert {f.attributes["pin"] for f in result.features} == {17344, 17375}


def test_paging_ends_ok_when_the_last_page_has_no_more_records() -> None:
    result = _run(
        FakeHttp(_paged(last_exceeded=False)), _layer("udot_projects"), radius_query(LON, LAT, 1609)
    )
    assert result.outcome == "ok"
    assert result.pages == 3 and result.item_count == 6


def test_a_page_that_the_server_refuses_gives_truncated_with_the_earlier_pages() -> None:
    def answer(params: dict[str, str]) -> tuple[int, bytes]:
        if "resultOffset" in params:
            return 200, _fixture("udot_error.json")
        return 200, _fixture("udot_p0.json")

    result = _run(FakeHttp(answer), _layer("udot_projects"), radius_query(LON, LAT, 1609))
    assert result.outcome == "truncated"
    assert result.item_count == 2 and result.requests_made == 2
    assert (result.error_text or "").startswith("Page 2 failed: ArcGIS error 400")


def test_exceeded_with_no_features_stops() -> None:
    body = json.dumps({"features": [], "exceededTransferLimit": True}).encode()
    http = FakeHttp(lambda _params: (200, body))
    result = _run(http, _layer("udot_projects"), radius_query(LON, LAT, 1609))
    assert result.outcome == "truncated"
    assert len(http.calls) == 1


def _features_body(ids: Sequence[int], *, exceeded: bool, with_oid: bool) -> bytes:
    features = []
    for i in ids:
        attributes: dict[str, Any] = {"pin": 17000 + i, "project_name": f"Project {i}"}
        if with_oid:
            attributes["OBJECTID"] = i
        features.append({"attributes": attributes, "geometry": {"paths": [[[i, 0], [i, 1]]]}})
    data: dict[str, Any] = {"features": features}
    if with_oid:
        data["objectIdFieldName"] = "OBJECTID"
    if exceeded:
        data["exceededTransferLimit"] = True
    return json.dumps(data).encode()


@pytest.mark.parametrize("with_oid", [True, False])
def test_a_server_that_ignores_result_offset_gives_truncated_with_no_repeated_feature(
    with_oid: bool,
) -> None:
    # The server sends the same 2 features for each offset. OBJECTID is not in the allowlist, so the
    # second case has no object id and the client compares a hash of the full feature.
    body = _features_body([1, 2], exceeded=True, with_oid=with_oid)
    http = FakeHttp(lambda _params: (200, body))
    result = _run(http, _layer("udot_projects"), radius_query(LON, LAT, 1609))
    assert result.outcome == "truncated"
    # The client stops after the first repeated page. It does not send page 3.
    assert len(http.calls) == 2 and result.requests_made == 2 and result.pages == 2
    assert result.item_count == 2
    assert [f.attributes["pin"] for f in result.features] == [17001, 17002]
    assert "does not page" in (result.error_text or "")
    assert "2 features" in (result.error_text or "")


@pytest.mark.parametrize("with_oid", [True, False])
def test_pages_that_overlap_drop_the_repeated_features_and_keep_the_raw_offset(with_oid: bool) -> None:
    # The server order is not stable: page 2 repeats feature 2 and adds feature 3.
    pages = {
        None: _features_body([1, 2], exceeded=True, with_oid=with_oid),
        "2": _features_body([2, 3], exceeded=True, with_oid=with_oid),
        "4": _features_body([4], exceeded=False, with_oid=with_oid),
    }
    http = FakeHttp(lambda params: (200, pages[params.get("resultOffset")]))
    result = _run(http, _layer("udot_projects"), radius_query(LON, LAT, 1609))
    # The offset is the count of the received rows, not the count of the kept features.
    assert [params.get("resultOffset") for _, params in http.calls] == [None, "2", "4"]
    assert result.outcome == "ok"
    assert [f.attributes["pin"] for f in result.features] == [17001, 17002, 17003, 17004]


def test_equal_rows_in_one_page_stay() -> None:
    # Two rows of one page with equal allowlist values and no object id are two records.
    body = _features_body([1, 1], exceeded=False, with_oid=False)
    result = _run(FakeHttp([(200, body)]), _layer("udot_projects"), radius_query(LON, LAT, 1609))
    assert result.outcome == "ok" and result.item_count == 2


def test_the_identity_of_a_feature_holds_no_raw_value() -> None:
    layer = _layer("slc_parcels")
    body = json.dumps({"features": [SLC_PARCEL_FEATURE]}).encode()
    page = parse_page(layer, 200, body)
    assert len(page.identities) == 1 and page.identities[0].startswith("sha:")
    assert "SYNTHETIC" not in repr(page)


def test_max_pages_is_a_parameter() -> None:
    http = FakeHttp(_paged())
    result = _run(http, _layer("udot_projects"), radius_query(LON, LAT, 1609), max_pages=1)
    assert result.outcome == "truncated" and len(http.calls) == 1


# Field filter ----------------------------------------------------------------------------------------------


SLC_PARCEL_FEATURE: dict[str, Any] = {
    # Synthetic values. The field names are the field names of the Salt Lake City parcel layer.
    "attributes": {
        "OBJECTID": 77,
        "PARCEL_PIN": "15134280190000",
        "ZONING": "R-2 ",
        "OVERLAYS": "",
        "Lot": "1 & 44",
        "FP100YR": "N",
        # Fields that match no strip pattern and no personal pattern. They are not in the keep list.
        "TAXPAYER": "SYNTHETIC TAXPAYER",
        "GRANTEE": "SYNTHETIC GRANTEE",
        "NAME": "SYNTHETIC NAME",
        "MAIL_ADDR": "SYNTHETIC MAIL",
        "BUYER": "SYNTHETIC BUYER",
        "RESIDENT": "SYNTHETIC RESIDENT",
        "NEW_FIELD_2027": "SYNTHETIC NEW",
        "OWN_NAME": "SYNTHETIC OWNER NAME",
        "OWN_ADDR": "SYNTHETIC MAIL ADDRESS",
        "own_city": "SYNTHETIC",
        "CAREOF_NAME": "SYNTHETIC CARE OF",
        "MULTI_NAMES": "SYNTHETIC NAME LIST",
        "OWNER_PHONE": "SYNTHETIC",
        "Inspector": "SYNTHETIC STAFF",
    },
    "geometry": {"rings": [[[0, 0], [0, 1], [1, 1], [1, 0], [0, 0]]]},
}


def test_strip_fields_are_removed_before_the_function_returns() -> None:
    layer = _layer("slc_parcels")
    assert layer.wildcard and layer.strip_fields
    body = json.dumps({"objectIdFieldName": "OBJECTID", "features": [SLC_PARCEL_FEATURE]}).encode()
    result = _run(FakeHttp([(200, body)]), layer, apn_query("15134280190000"))
    assert result.outcome == "ok"
    feature = result.features[0]
    # OBJECTID is not in the keep list. The feature keeps it in object_id.
    assert feature.attributes == {
        "PARCEL_PIN": "15134280190000",
        "ZONING": "R-2",
        "OVERLAYS": None,
        "Lot": "1 & 44",
        "FP100YR": "N",
    }
    assert feature.object_id == "77"
    # No synthetic personal value is anywhere in the result.
    assert "SYNTHETIC" not in repr(result)


def test_wildcard_layer_keeps_only_the_keep_list() -> None:
    layer = _layer("slc_parcels")
    # The keep list is row P6 of design section 5.1. It holds each source field of the field map.
    keep = layer.keep_names
    assert set(keep) == {name.lower() for name in arcgis.WILDCARD_KEEP_FIELDS["slc_parcels"]}
    sources = [v for v in CATALOG.layer("slc_parcels").field_map.values() if isinstance(v, str)]
    assert sources and all(source.lower() in keep for source in sources)
    for name in ("TAXPAYER", "GRANTEE", "NAME", "MAIL_ADDR", "BUYER", "RESIDENT", "SOME_NEW_FIELD"):
        assert filter_attributes(layer, {name: "SYNTHETIC", "ZONING": "R-2"}) == {"ZONING": "R-2"}
    # The compare ignores the case. The result has the field name of the server.
    assert filter_attributes(layer, {"landmark_site": "N", "LOT": "7"}) == {"landmark_site": "N", "LOT": "7"}
    # Each field of the 2026-11-14 metadata that passes is in the keep list.
    metadata = json.loads(
        (Path(__file__).parents[1] / "records/fixtures/gis_layer_metadata_2026-11-14.json").read_text()
    )
    names = [f["name"] for f in metadata["layers"][layer.url]["fields"]]
    passed = filter_attributes(layer, dict.fromkeys(names, "x"))
    assert len(names) > 100 and passed and len(passed) <= len(keep)
    assert all(name.lower() in keep for name in passed)


def test_wildcard_layer_with_no_keep_list_keeps_only_the_id_field() -> None:
    url = "https://services1.arcgis.com/WHM6qC35aMtyAAlN/ArcGIS/rest/services/X/FeatureServer/0"
    bare = ArcgisLayer("t_wild", "arcgis-services1", url, ("*",), strip_fields=("OWN_*",), id_field="PIN")
    assert filter_attributes(bare, {"PIN": "1", "ZONING": "R-2", "TAXPAYER": "SYNTHETIC"}) == {"PIN": "1"}
    given = ArcgisLayer(
        "t_wild", "arcgis-services1", url, ("*",), strip_fields=("OWN_*",), keep_fields=("ZONING",)
    )
    assert filter_attributes(given, {"PIN": "1", "ZONING": "R-2", "OWN_X": "SYNTHETIC"}) == {"ZONING": "R-2"}
    # A row value keep_fields replaces the list of the module.
    row = {
        "key": "slc_parcels",
        "provider_key": "slc-gis",
        "url": url,
        "out_fields": ["*"],
        "strip_fields": ["OWN_*"],
        "keep_fields": ["ZONING"],
    }
    assert set(ArcgisLayer.from_row(row).keep_names) == {"zoning"}
    with pytest.raises(ValueError):
        ArcgisLayer("t_bad", "arcgis-services1", url, ("*",), strip_fields=("OWN_*",), keep_fields=("OWN_X",))
    with pytest.raises(ValueError):
        ArcgisLayer("t_bad", "arcgis-services1", url, ("RecordID",), keep_fields=("RecordID",))


def test_allowlist_layer_keeps_only_the_allowlisted_fields() -> None:
    layer = _layer("slco_parcels")
    kept = filter_attributes(
        layer,
        {"PARCEL_ID": "15134280190000", "own_name": "SYNTHETIC", "extra_field": 1, "TAX_RATE": 0.009611},
    )
    # The compare ignores the case and keeps the allowlist name.
    assert kept == {"parcel_id": "15134280190000", "tax_rate": 0.009611}


def test_layer_refuses_personal_out_fields_and_a_bad_wildcard() -> None:
    url = "https://services1.arcgis.com/WHM6qC35aMtyAAlN/ArcGIS/rest/services/X/FeatureServer/0"
    with pytest.raises(ValueError):
        ArcgisLayer("t1", "arcgis-services1", url, ("RecordID", "ApplicantName"))
    with pytest.raises(ValueError):
        ArcgisLayer("t2", "arcgis-services1", url, ("*",))
    with pytest.raises(ValueError):
        ArcgisLayer("t3", "arcgis-services1", url, ("*", "RecordID"), strip_fields=("OWN_*",))
    with pytest.raises(ValueError):
        ArcgisLayer("t4", "arcgis-services1", url.removesuffix("/0"), ("RecordID",))
    with pytest.raises(ValueError):
        ArcgisLayer("t5", "x", "https://www.redfin.com/rest/services/X/FeatureServer/0", ("a",))
    with pytest.raises(ValueError):
        ArcgisLayer("t6", "arcgis-services1", url.replace("https", "http"), ("RecordID",))


# Geometry --------------------------------------------------------------------------------------------------


def test_geojson_of_each_geometry_type() -> None:
    assert to_geojson({"x": -111.9, "y": 40.7}) == {"type": "Point", "coordinates": [-111.9, 40.7]}
    assert to_geojson({"x": "NaN", "y": "NaN"}) is None
    assert to_geojson({"points": [[1, 2], [3, 4]]}) == {"type": "MultiPoint", "coordinates": [[1, 2], [3, 4]]}
    two = to_geojson({"paths": [[[0, 0], [1, 1]], [[2, 2], [3, 3]]]})
    assert two is not None and two["type"] == "MultiLineString"
    assert to_geojson({"paths": [[[0, 0]]]}) is None
    assert to_geojson(None) is None


def test_polygon_with_a_hole_and_two_outer_rings() -> None:
    outer = [[0, 0], [0, 10], [10, 10], [10, 0], [0, 0]]  # clockwise: an ArcGIS outer ring
    hole = [[2, 2], [4, 2], [4, 4], [2, 4], [2, 2]]  # counterclockwise: an ArcGIS hole
    other = [[20, 0], [20, 5], [25, 5], [25, 0], [20, 0]]
    single = to_geojson({"rings": [outer, hole]})
    assert single is not None and single["type"] == "Polygon"
    assert len(single["coordinates"]) == 2
    multi = to_geojson({"rings": [outer, hole, other]})
    assert multi is not None and multi["type"] == "MultiPolygon"
    assert [len(p) for p in multi["coordinates"]] == [2, 1]


def test_parse_page_keeps_the_centroid() -> None:
    body = json.dumps(
        {"features": [{"attributes": {"PARCEL_ID": "1"}, "centroid": {"x": -111.8, "y": 40.6}}]}
    ).encode()
    page = parse_page(_layer("ugrc_lir_slco"), 200, body)
    assert page.features[0].centroid == (-111.8, 40.6)
    assert page.exceeded is False


# Refusals and the host cap ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "outcome", "left"),
    [
        (EgressDenied("The path is not in the path-prefix list."), "denied", 0),
        (BudgetExceeded("p", "daily_requests", "Budget."), "budget", 0),
        (ProviderDisabled("p", "Disabled."), "off", 0),
        (GlobalPauseOn("p", "Pause."), "off", 0),
        (ProviderPaused("p", "Paused."), "blocked", 0),
        (ProviderBlocked("p", "Blocked after HTTP 403."), "blocked", 1),
        (EgressBusy("p", "Queue."), "error", 0),
        (EgressTimeout("The request timed out."), "error", 1),
    ],
)
def test_egress_refusals_give_an_outcome_and_no_exception(error: Exception, outcome: str, left: int) -> None:
    result = _run(FakeHttp([error]), _layer("slc_closures"), radius_query(LON, LAT, 805))
    assert result.outcome == outcome
    assert result.requests_made == left
    assert result.features == ()


def test_host_cap_stops_the_pages_with_budget() -> None:
    cap = RequestCap(limit=2)
    http = FakeHttp(_paged())
    result = _run(http, _layer("udot_projects"), radius_query(LON, LAT, 1609), cap=cap)
    assert result.outcome == "budget"
    assert len(http.calls) == 2 and result.item_count == 4
    assert cap.used == {"services.arcgis.com": 2}
    # A second layer on the same host gets no request.
    again = _run(http, _layer("udot_projects"), radius_query(LON, LAT, 1609), cap=cap)
    assert again.outcome == "budget" and len(http.calls) == 2


def test_module_imports_no_http_library() -> None:
    source = Path(arcgis.__file__).read_text(encoding="utf-8")
    for name in (
        "import httpx",
        "import requests",
        "import socket",
        "import urllib.request",
        "import aiohttp",
    ):
        assert name not in source


def test_query_strings_in_the_fixture_calls_have_no_portal_host() -> None:
    http = FakeHttp([(200, _fixture("slc_closures.json"))])
    _run(http, _layer("slc_closures"), radius_query(LON, LAT, 1609))
    query = "&".join(f"{k}={v}" for k, v in http.calls[0][1].items())
    assert parse_qsl(query)
    for host in ("redfin", "zillow", "realtor.com", "homes.com", "trulia"):
        assert host not in query

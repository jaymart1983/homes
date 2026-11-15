"""Unit tests of the parcel connectors (work package PC-4, subsystem-property-context.md row PC-4).

Acceptance checks in this file (the database file tests/records/test_parcel_connectors_db.py has the rest):
- A unit test fails if outFields has an owner field.
- An HTTP 200 body with an error object gives an error, not a parcel.
- An attribute query is sent before a point query when an APN exists (mock).
- A point query states inSR=4326.
- Fixture of parcel 15134280190000: market_value 351,800, taxable_value 193,490, tax_rate 0.009611
  from the county layer. The city value 82,700 is never stored as market_value.
- taxable_value x tax_rate = 1,860 USD is within 10 % of the allTaxInfo 2025 value 1,804.11 USD.

The tests use a fake ParcelHttp. They send no request.
"""

from __future__ import annotations

import asyncio
import json
from decimal import Decimal

import pytest

from scout.connectors.parcels import geometry
from scout.connectors.parcels.layers import (
    ADA_PARCELS,
    LAYERS,
    LEHI_LIR,
    SLC_PARCELS,
    SLCO_PARCELS,
    ParcelLayer,
    map_slco,
)
from scout.connectors.parcels.query import (
    OWNER_FIELD_RE,
    ParcelQueryError,
    attribute_params,
    buffer_params,
    check_host_rule,
    check_out_fields,
    keep_attributes,
    parse_response,
    point_params,
)
from scout.connectors.parcels.source import LayerSource, SaltLakeSource, build_source
from scout.egress.budget import BudgetExceeded
from scout.egress.http import EgressNetworkError
from scout.ingest.provider_state import (
    GlobalPauseOn,
    ProviderBlocked,
    ProviderDisabled,
    ProviderPaused,
    SendRefused,
)
from scout.records.match import ListingInput, match_parcel
from tests.connectors.parcels import fixtures as fx
from tests.connectors.parcels.fixtures import FakeHttp, kind

EMPTY = fx.features()


def _run(coro):  # noqa: ANN001, ANN202
    return asyncio.run(coro)


def _listing(county: str = "49035", apn: str | None = fx.TEST_APN, **kw: object) -> ListingInput:
    base: dict[str, object] = {"listing_id": 1, "county_fips": county, "lon": fx.TEST_LON, "lat": fx.TEST_LAT}
    base.update(kw)
    return ListingInput(apn=apn, **base)  # type: ignore[arg-type]


# Owner fields ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("layer", LAYERS, ids=lambda la: la.key)
def test_no_layer_requests_or_keeps_an_owner_field(layer: ParcelLayer) -> None:
    # Acceptance check: a unit test fails if outFields has an owner field.
    for name in (*layer.out_fields, *layer.keep_fields):
        assert not OWNER_FIELD_RE.search(name), f"{layer.key} names the owner field {name}"
    check_out_fields(layer.out_fields, allow_wildcard=layer.out_fields == ("*",))


@pytest.mark.parametrize(
    "bad", ["OWNER_NAME", "own_addr", "OWN_NAME", "CARE_NAME", "care_of", "PHONE", "EMAIL", "e_mail", "MGR"]
)
def test_an_owner_field_in_out_fields_is_refused(bad: str) -> None:
    with pytest.raises(ValueError, match="owner"):
        check_out_fields(["parcel_id", bad])
    with pytest.raises(ValueError, match="owner"):
        ParcelLayer(
            key="bad",
            county_fips="49035",
            url="https://example.invalid/rest/services/x/MapServer/1",
            provider_key="x",
            source_slug="x",
            id_field="parcel_id",
            out_fields=("parcel_id", bad),
            keep_fields=("parcel_id",),
            mapper=map_slco,
        )


def test_wildcard_only_for_the_slc_layer_with_a_strip_rule() -> None:
    assert [la.key for la in LAYERS if "*" in la.out_fields] == ["slc_parcels"]
    assert SLC_PARCELS.strip_note
    with pytest.raises(ValueError, match="wildcard"):
        check_out_fields(["*"])
    with pytest.raises(ValueError, match="wildcard"):
        check_out_fields(["*", "PARCEL"], allow_wildcard=True)


def test_full_mkt_prcl_total_is_never_requested() -> None:
    for layer in LAYERS:
        assert "FULL_MKT_PRCL_TOTAL" not in {f.upper() for f in (*layer.out_fields, *layer.keep_fields)}
    with pytest.raises(ValueError, match="never a market value"):
        ParcelLayer(
            key="bad",
            county_fips="49035",
            url="https://example.invalid/rest/services/x/FeatureServer/0",
            provider_key="x",
            source_slug="x",
            id_field="PARCEL_PIN",
            out_fields=("*",),
            keep_fields=("PARCEL_PIN", "FULL_MKT_PRCL_TOTAL"),
            mapper=map_slco,
            strip_note="test",
        )


def test_slc_response_drops_owner_fields_before_the_source_returns() -> None:
    http = FakeHttp(lambda layer, p: (200, fx.features(fx.SLC_ATTRS)))
    source = LayerSource(SLC_PARCELS, http)
    rows = _run(source.query_apn(fx.TEST_APN))
    assert http.calls[0][1]["outFields"] == "*"
    kept = dict(source.log.features[0][1].attributes)
    assert not [k for k in kept if OWNER_FIELD_RE.search(k)]
    assert "FULL_MKT_PRCL_TOTAL" not in kept and "TOTAL_ASSESSED" not in kept
    assert "SYNTHETIC" not in json.dumps(kept)
    assert not [k for k in rows[0].flags if OWNER_FIELD_RE.search(k)]


def test_keep_attributes_ignores_case_and_trims() -> None:
    got = keep_attributes(
        {"parcel_ID": " 1 ", "OWN_NAME": "x", "other": 1, "ZONING": "  "}, ["Parcel_Id", "zoning"]
    )
    assert got == {"Parcel_Id": "1", "zoning": None}


# Errors ----------------------------------------------------------------------------------------------------


def test_http_200_error_object_gives_an_error_not_a_parcel() -> None:
    # Acceptance check: an HTTP 200 body with an error object gives a stored error, not a parcel.
    with pytest.raises(ParcelQueryError) as info:
        parse_response("ada_parcels", 200, json.dumps(fx.ARCGIS_ERROR).encode(), ADA_PARCELS.keep_fields)
    err = info.value
    assert err.kind == "arcgis_error" and err.code == 400 and err.http_status == 200
    assert err.response_error
    assert "Invalid query" in err.detail
    http = FakeHttp(lambda layer, p: (200, json.dumps(fx.ARCGIS_ERROR).encode()))
    source = build_source("16001", http)
    with pytest.raises(ParcelQueryError):
        _run(match_parcel(_listing("16001", "R9437750042"), source))
    assert [e.kind for e in source.log.errors] == ["arcgis_error"]
    assert source.log.features == []


@pytest.mark.parametrize(
    ("status", "body", "kind_"),
    [
        (500, b"{}", "http_status"),
        (200, b"<html>", "bad_json"),
        (200, b"[]", "bad_response"),
        (200, b'{"fields": []}', "bad_response"),
        (200, json.dumps({"features": [{"attributes": {}}] * 201}).encode(), "bad_response"),
    ],
)
def test_bad_answers_give_errors(status: int, body: bytes, kind_: str) -> None:
    with pytest.raises(ParcelQueryError) as info:
        parse_response("slco_parcels", status, body, SLCO_PARCELS.keep_fields)
    assert info.value.kind == kind_


def test_error_detail_has_no_url() -> None:
    body = json.dumps({"error": {"code": 498, "message": "Bad token at https://example.invalid/x?token=abc"}})
    with pytest.raises(ParcelQueryError) as info:
        parse_response("slco_parcels", 200, body.encode(), SLCO_PARCELS.keep_fields)
    assert "https://" not in info.value.detail and "token=abc" not in str(info.value)


# Query order and parameters --------------------------------------------------------------------------------


def test_attribute_query_is_sent_before_the_point_query() -> None:
    # Acceptance check: an attribute query is sent before a point query when an APN exists (mock).
    http = FakeHttp(lambda layer, p: (200, EMPTY))
    result = _run(match_parcel(_listing("16001", "r0044300030"), build_source("16001", http)))
    assert result.method == "none"
    kinds = [kind(p) for _, p in http.calls]
    assert kinds == ["apn", "point", "buffer"]
    assert http.calls[0][1]["where"] == "PARCEL='R0044300030'"


def test_no_apn_starts_with_the_point_query() -> None:
    http = FakeHttp(lambda layer, p: (200, fx.features(fx.LIR_ATTRS)))
    result = _run(match_parcel(_listing("49049", None), build_source("49049", http)))
    assert [kind(p) for _, p in http.calls] == ["point"]
    assert result.method == "point"


def test_point_query_states_insr_4326() -> None:
    # Acceptance check: a point query states inSR=4326.
    p = dict(point_params(fx.TEST_LON, fx.TEST_LAT, LEHI_LIR.out_fields))
    assert p["inSR"] == "4326"
    assert p["geometryType"] == "esriGeometryPoint"
    assert p["spatialRel"] == "esriSpatialRelIntersects"
    assert p["geometry"] == "-111.8931668,40.7319291"
    assert p["returnGeometry"] == "false" and p["f"] == "json"
    assert "distance" not in p
    for layer in LAYERS:
        b = dict(buffer_params(layer.host, fx.TEST_LON, fx.TEST_LAT, 5.0, layer.out_fields))
        assert b["inSR"] == "4326" and b["outSR"] == "4326" and b["returnGeometry"] == "true"


def test_the_slco_host_gets_an_envelope_not_a_distance() -> None:
    p = dict(buffer_params(SLCO_PARCELS.host, fx.TEST_LON, fx.TEST_LAT, 5.0, SLCO_PARCELS.out_fields))
    assert p["geometryType"] == "esriGeometryEnvelope" and "distance" not in p
    xmin, ymin, xmax, ymax = (float(v) for v in p["geometry"].split(","))
    assert xmin < fx.TEST_LON < xmax and ymin < fx.TEST_LAT < ymax
    a = dict(buffer_params(ADA_PARCELS.host, -116.2, 43.6, 5.0, ADA_PARCELS.out_fields))
    assert a["distance"] == "5" and a["units"] == "esriSRUnit_Meter"
    with pytest.raises(ValueError, match="distance"):
        check_host_rule("apps.saltlakecounty.gov", [("distance", "5")])


@pytest.mark.parametrize("bad", ["1' OR '1'='1", "15-13-428", "abc", "", "A" * 33, "R00443 00030"])
def test_attribute_query_takes_only_a_normalized_apn(bad: str) -> None:
    with pytest.raises(ValueError):
        attribute_params("parcel_id", bad, SLCO_PARCELS.out_fields)


def test_the_query_url_is_the_layer_url_plus_query() -> None:
    assert SLCO_PARCELS.query_url.endswith("/Land/MapServer/1/query")
    assert LEHI_LIR.host == "services1.arcgis.com" and ADA_PARCELS.host == "services2.arcgis.com"


# Field maps ------------------------------------------------------------------------------------------------


def test_slco_fixture_gives_the_county_values() -> None:
    # Acceptance check: fixture of parcel 15134280190000 with the values of section 5.1.
    http = FakeHttp(lambda layer, p: (200, fx.features(fx.SLCO_ATTRS)))
    result = _run(match_parcel(_listing(), build_source("49035", http)))
    assert result.method == "apn"
    row = result.parcel
    assert row is not None
    assert row.apn_norm == fx.TEST_APN and row.county_fips == "49035" and row.tax_year == 2026
    assert row.values["market_value"] == 351_800
    assert row.values["taxable_value"] == 193_490
    assert row.values["tax_rate"] == Decimal("0.009611")
    assert row.values["tax_district"] == "01V"
    assert row.values["year_built"] == 1952 and row.values["building_sqft"] == 1200
    assert "land_value" not in row.values
    assert row.flags["source_layer"] == "slco_parcels"


def test_tax_check_against_all_tax_info() -> None:
    # Acceptance check: taxable_value x tax_rate = 1,860 USD within 10 % of 1,804.11 USD.
    row = map_slco(fx.SLCO_ATTRS, None)
    tax = Decimal(row.values["taxable_value"]) * row.values["tax_rate"]
    assert round(tax) == 1860
    assert abs(tax - Decimal(str(fx.ALL_TAX_INFO_2025))) / Decimal(str(fx.ALL_TAX_INFO_2025)) < Decimal(
        "0.10"
    )
    # The design states a difference of about 3 %.
    assert abs(float(tax) / fx.ALL_TAX_INFO_2025 - 1) == pytest.approx(0.0308, abs=0.001)


def _slc_handler(county_fails: bool):  # noqa: ANN202
    def handler(layer: ParcelLayer, p: dict[str, str]) -> tuple[int, bytes]:
        if layer.key == "slco_parcels":
            if county_fails:
                return 200, json.dumps(fx.ARCGIS_ERROR).encode()
            return 200, fx.features(fx.SLCO_ATTRS)
        return 200, fx.features(fx.SLC_ATTRS)

    return handler


def test_city_layer_adds_zoning_but_never_the_values() -> None:
    # Acceptance check: the city value 82,700 is never stored as market_value (county layer works).
    http = FakeHttp(_slc_handler(county_fails=False))
    result = _run(match_parcel(_listing(), build_source("49035", http, in_slc=True)))
    row = result.parcel
    assert row is not None
    assert [k for k, _ in http.calls] == ["slco_parcels", "slc_parcels"]
    assert row.values["market_value"] == 351_800
    assert row.values["taxable_value"] == 193_490
    assert row.values["tax_rate"] == Decimal("0.009611")
    assert row.values["zoning"] == "R-2"
    assert row.flags["FP100YR"] == "N" and row.flags["context_layer"] == "slc_parcels"
    assert row.flags["source_layer"] == "slco_parcels" and "value_source" not in row.flags
    assert 82_700 not in row.values.values()


def test_city_values_apply_only_when_the_county_layer_fails() -> None:
    # Precedence rule 3. The city value 82,700 is still never a market value.
    http = FakeHttp(_slc_handler(county_fails=True))
    source = build_source("49035", http, in_slc=True)
    assert isinstance(source, SaltLakeSource)
    result = _run(match_parcel(_listing(), source))
    row = result.parcel
    assert row is not None and result.method == "apn"
    assert row.flags["value_source"] == "slc_parcels"
    assert row.values["market_value"] == 355_000  # TOTAL_FULL_MKT, never FULL_MKT_PRCL_TOTAL.
    assert row.values["market_value"] != 82_700
    assert row.values["land_value"] == 82_700 and row.values["building_value"] == 272_300
    assert row.values["taxable_value"] == 195_250
    assert row.values["tax_rate"] == Decimal("0.00924")
    assert [e.layer_key for e in source.log.errors] == ["slco_parcels"]
    # After one county failure the source does not query the county layer again.
    _run(source.query_point(fx.TEST_LON, fx.TEST_LAT, 0.0))
    assert [k for k, _ in http.calls].count("slco_parcels") == 1


def _refusals() -> list[SendRefused]:
    return [
        ProviderDisabled("slco-gis", "The provider slco-gis is disabled."),
        ProviderPaused("slco-gis", "The provider slco-gis is paused."),
        ProviderBlocked("slco-gis", "The provider slco-gis answered with HTTP 429."),
        BudgetExceeded("slco-gis", "daily_requests", "The daily request budget of slco-gis is used."),
        GlobalPauseOn(None, "The global pause is on."),
    ]


@pytest.mark.parametrize("refusal", _refusals(), ids=lambda e: type(e).__name__)
def test_a_refused_county_request_gives_no_city_value(refusal: SendRefused) -> None:
    # Precedence rule 3 applies only when the county layer fails. A local switch is not a layer failure.
    def handler(layer: ParcelLayer, p: dict[str, str]) -> tuple[int, bytes]:
        if layer.key == "slco_parcels":
            raise refusal
        return 200, fx.features(fx.SLC_ATTRS)

    http = FakeHttp(handler)
    source = build_source("49035", http, in_slc=True)
    assert isinstance(source, SaltLakeSource)
    with pytest.raises(ParcelQueryError) as info:
        _run(match_parcel(_listing(), source))
    assert info.value.kind == "refused" and info.value.layer_key == "slco_parcels"
    # The source sent no city query. Thus no city value can become a parcel value.
    assert [k for k, _ in http.calls] == ["slco_parcels"]
    assert source.log.features == []
    assert [(e.layer_key, e.kind) for e in source.log.errors] == [("slco_parcels", "refused")]
    # The county layer did not fail. The next query tries the county layer again.
    assert source.county_failed is False
    with pytest.raises(ParcelQueryError):
        _run(source.query_point(fx.TEST_LON, fx.TEST_LAT, 0.0))
    assert [k for k, _ in http.calls] == ["slco_parcels", "slco_parcels"]


def test_a_county_network_error_uses_the_city_values() -> None:
    # The request left and no answer arrived. This is a layer failure, thus rule 3 applies.
    def handler(layer: ParcelLayer, p: dict[str, str]) -> tuple[int, bytes]:
        if layer.key == "slco_parcels":
            raise EgressNetworkError("The connection closed.")
        return 200, fx.features(fx.SLC_ATTRS)

    source = build_source("49035", FakeHttp(handler), in_slc=True)
    row = _run(match_parcel(_listing(), source)).parcel
    assert row is not None and row.flags["value_source"] == "slc_parcels"
    assert row.values["market_value"] == 355_000


def test_a_refused_city_request_keeps_the_county_values() -> None:
    def handler(layer: ParcelLayer, p: dict[str, str]) -> tuple[int, bytes]:
        if layer.key == "slc_parcels":
            raise ProviderDisabled("slc-gis", "The provider slc-gis is disabled.")
        return 200, fx.features(fx.SLCO_ATTRS)

    row = _run(match_parcel(_listing(), build_source("49035", FakeHttp(handler), in_slc=True))).parcel
    assert row is not None and row.values["market_value"] == 351_800
    assert "value_source" not in row.flags and "zoning" not in row.values


def test_outside_slc_a_county_error_stops_the_match() -> None:
    http = FakeHttp(_slc_handler(county_fails=True))
    with pytest.raises(ParcelQueryError):
        _run(match_parcel(_listing(), build_source("49035", http)))
    assert [k for k, _ in http.calls] == ["slco_parcels"]


def test_lir_field_map() -> None:
    row = LEHI_LIR.to_row(fx.LIR_ATTRS, None)
    assert row.county_fips == "49049" and row.apn_norm == "656210123"
    assert row.tax_year == 2026
    assert row.values == {
        "market_value": 612_400,
        "land_value": 210_000,
        "tax_district": "070",
        "year_built": 2019,
        "building_sqft": 3120,
        "construction": "Frame",
    }
    assert "taxable_value" not in row.values and "tax_rate" not in row.values
    missing = LEHI_LIR.to_row({**fx.LIR_ATTRS, "TOTAL_MKT_VALUE": 0}, None)
    assert "market_value" not in missing.values and missing.flags["market_value_missing"] is True


def test_ada_field_map_trims_and_uses_the_exemption_size() -> None:
    row = ADA_PARCELS.to_row(keep_attributes(fx.ADA_ATTRS, ADA_PARCELS.keep_fields), None)
    assert row.apn_raw == "R9437750042" and row.apn_norm == "R9437750042"
    assert row.unit is None and row.tax_year == 2026
    assert row.values["market_value"] == 400_000
    assert row.values["exemption_amount"] == 125_000
    assert row.values["taxable_value"] == 275_000
    assert row.values["tax_district"] == "01-6"
    assert row.flags["PROPCODE"] == "R"


# Buffer geometry -------------------------------------------------------------------------------------------


def test_buffer_keeps_only_parcels_within_5_m() -> None:
    near = fx.square(fx.TEST_LON, fx.TEST_LAT, 0.00002, dx=0.00006)  # edge about 3.4 m from the point
    far = fx.square(fx.TEST_LON, fx.TEST_LAT, 0.00002, dx=0.0003)  # edge about 24 m from the point
    near_attrs = {**fx.SLCO_ATTRS, "parcel_id": "15134280200000"}

    def handler(layer: ParcelLayer, p: dict[str, str]) -> tuple[int, bytes]:
        if kind(p) == "envelope":
            body = {
                "features": [
                    {"attributes": fx.SLCO_ATTRS, "geometry": {"rings": far}},
                    {"attributes": near_attrs, "geometry": {"rings": near}},
                ]
            }
            return 200, json.dumps(body).encode()
        return 200, EMPTY

    http = FakeHttp(handler)
    result = _run(match_parcel(_listing(apn=None), build_source("49035", http)))
    assert [kind(p) for _, p in http.calls] == ["point", "envelope"]
    assert result.method == "buffer"
    assert result.parcel is not None and result.parcel.apn_norm == "15134280200000"
    assert result.parcel.distance_m is not None and 3.0 < result.parcel.distance_m < 4.0
    assert result.parcel.contains_point is False


def test_geometry_helpers() -> None:
    ring = fx.square(-111.9, 40.7, 0.0001)
    rings = tuple(tuple((x, y) for x, y in r) for r in ring)
    assert geometry.contains(rings, -111.9, 40.7)
    assert geometry.distance_m(rings, -111.9, 40.7) == 0.0
    d = geometry.distance_m(rings, -111.9 + 0.0002, 40.7)
    assert d == pytest.approx(0.0001 * 111_320 * 0.7576, rel=0.01)
    hole = (rings[0], tuple((x, y) for x, y in fx.square(-111.9, 40.7, 0.00005)[0]))
    assert not geometry.contains(hole, -111.9, 40.7)


def test_build_source_rules() -> None:
    http = FakeHttp(lambda layer, p: (200, EMPTY))
    assert isinstance(build_source("49049", http), LayerSource)
    with pytest.raises(ValueError):
        build_source("49049", http, in_slc=True)
    with pytest.raises(ValueError):
        build_source("49011", http)

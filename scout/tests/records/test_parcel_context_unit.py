"""Unit tests of the parcel part of the area report (work package AI-5). No database and no network.

Acceptance checks in this file (subsystem-area-intel.md row AI-5):
- The legal description of parcel 15134280190000 gives the lot "1 & 44", the block "3" and 6 references.
- Lehi: layer 51 first (id field PARCELID, then PARCEL_NO), the LIR layer when layer 51 has no parcel.
- Owner fields of layer 51 do not pass the client.
- Ada: the APN query is first. A buffer result with 101 parcels selects the parcel that contains the
  point, else the nearest parcel. HOMEEXEMPT keeps its sign. Trailing spaces are trimmed.
- No code adds the rates of the taxing entities.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable, Sequence
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

import scout
from scout.connectors.arcgis import (
    ArcgisClient,
    ArcgisFeature,
    ArcgisLayer,
    RequestCap,
    build_params,
    radius_query,
)
from scout.jobs.area_report import FetchContext, ReportJob, handler_for, plan_layers
from scout.records import parcel_context as pc
from scout.records.activity import LayerSpec
from tests.records.area_report_fixtures import (
    BOISE_LAT,
    BOISE_LON,
    LEHI_LAT,
    LEHI_LON,
    SLC_LAT,
    SLC_LON,
    arcgis_json,
)
from tests.records.parcel_fixtures import (
    ADA_APN,
    LEHI_APN,
    OWNER_WORDS,
    SLC_APN,
    SLC_BOOK_PAGES,
    SLC_LEGAL_TEXT,
    TAX_ENTITIES,
    ada_buffer_parcels,
    ada_parcel,
    lehi_parcel,
    lir_utah,
    slc_city_parcel,
    slco_legal,
    slco_parcel,
    tax_entities,
)
from tests.records.test_activity_unit import CATALOG, spec

TODAY = date(2026, 11, 15)
Responder = Callable[[str, dict[str, str]], Any]


class FakeHttp:
    """Answers each query with the body of a responder function. It records each request."""

    def __init__(self, responder: Responder) -> None:
        self.responder = responder
        self.calls: list[tuple[str, dict[str, str]]] = []

    async def get(self, layer: ArcgisLayer, params: Sequence[tuple[str, str]]) -> tuple[int, bytes]:
        values = dict(params)
        self.calls.append((layer.key, values))
        answer = self.responder(layer.key, values)
        if isinstance(answer, int):
            return answer, b"The test server failed."
        return 200, json.dumps(answer if answer is not None else {"features": []}).encode()

    def keys(self) -> list[str]:
        return [key for key, _ in self.calls]


def kind_of(params: dict[str, str]) -> str:
    """Return the query kind of the parameters: apn, point or buffer."""
    if "geometry" not in params:
        return "apn"
    if "distance" in params or params.get("geometryType") == "esriGeometryEnvelope":
        return "buffer"
    return "point"


def catalog_for(area: str) -> dict[str, LayerSpec]:
    areas = {
        "slc": {"ut-salt-lake-city", "ut-salt-lake-county"},
        "lehi": {"ut-lehi"},
        "boise": {"id-ada-county"},
    }
    return {
        layer.key: spec(layer.key, state="active")
        for layer in CATALOG.layers
        if areas[area] & set(layer.areas)
    }


def context(
    area: str, http: FakeHttp, *, apn: str | None, lon: float, lat: float, planned: set[str] | None = None
) -> tuple[FetchContext, pc.ParcelState]:
    catalog = catalog_for(area)
    job = ReportJob(1, 1, frozenset({"parcel"}), 1609, "button", "test:ai-5", lon, lat, 1, TODAY)
    keys = {layer.key for layer in plan_layers(catalog, job.parts)} if planned is None else planned
    ctx = FetchContext(job, ArcgisClient(http, cap=RequestCap()), catalog, planned=frozenset(keys))
    primary = pc.primary_layer(catalog)
    assert primary is not None
    state = pc.ParcelState(primary.key, pc.COUNTY_OF_LAYER[primary.key], listing_apn=apn)
    ctx.scratch[pc.SCRATCH_KEY] = state
    return ctx, state


def fetch(ctx: FetchContext, key: str) -> Any:
    return asyncio.run(pc.HANDLER.fetch(ctx, ctx.catalog[key]))


# Legal description ------------------------------------------------------------------------------------------


def test_legal_description_of_the_fixture_parcel() -> None:
    parts = pc.parse_legal(SLC_LEGAL_TEXT)
    assert parts.lot == "1 & 44"
    assert parts.block == "3"
    assert parts.book_pages == SLC_BOOK_PAGES
    assert len(parts.book_pages) >= 6


@pytest.mark.parametrize(
    ("text", "lot", "block"),
    [
        ("LOT 5 BLK 2 SYNTHETIC SUB NO 2", "5", "2"),
        ("LOTS 3, 4 & 5, BLOCK 12, PLAT A", "3, 4 & 5", "12"),
        ("LOT 12, PLAT A, SYNTHETIC SUBDV.", "12", None),
        ("lot 7a blk b", "7A", "B"),
        ("BEG AT A POINT 10 FT N OF THE SE COR", None, None),
        ("ALLOTMENT 4 OF THE BLOCKHOUSE TRACT", None, None),
        ("", None, None),
        (None, None, None),
    ],
)
def test_legal_description_forms(text: str | None, lot: str | None, block: str | None) -> None:
    parts = pc.parse_legal(text)
    assert (parts.lot, parts.block) == (lot, block)


def test_book_page_rule_ignores_parcel_numbers_and_repeats() -> None:
    text = "PARCEL 15-13-428-019-0000 SEE 3827-0033 AND 3827-0033 AND 12345-6789 NOT 12-3456 OR 123456-7890"
    assert pc.parse_legal(text).book_pages == ("3827-0033", "12345-6789")
    assert pc.parse_legal(text, book_pages=False).book_pages == ()


# Merge ------------------------------------------------------------------------------------------------------


def _part(key: str, **columns: Any) -> pc.Contribution:
    return pc.Contribution(key, pc.layer_rank(spec(key)), columns=columns)


RANKS = {layer.key: pc.layer_rank(spec(layer.key)) for layer in CATALOG.layers}


def test_layer_ranks() -> None:
    assert RANKS["slco_parcels"][0] == pc.RANK_PRIMARY
    assert RANKS["ugrc_lir_utah"][0] == pc.RANK_PRIMARY
    assert RANKS["slco_legal"][0] == pc.RANK_LEGAL
    assert RANKS["slc_parcels"][0] == pc.RANK_APN
    assert RANKS["slco_zones"][0] == pc.RANK_POINT
    assert pc.layer_rank(None)[0] == pc.RANK_UNKNOWN


def test_merge_the_better_layer_wins_in_each_order() -> None:
    legal = _part("slco_legal", legal_desc="RECORDER TEXT", lot="1 & 44")
    city = _part("slc_parcels", legal_desc="CITY TEXT", lot="1", zoning="R-1/5000")
    zones = _part("slco_zones", zoning="R-1-5000", zoning_class="Single Family")
    for order in ([legal, city, zones], [zones, city, legal]):
        values, layers = pc.merge_columns({}, {}, RANKS, frozenset(), order)
        assert values["legal_desc"] == "RECORDER TEXT" and values["lot"] == "1 & 44"
        assert values["zoning"] == "R-1/5000" and values["zoning_class"] == "Single Family"
        assert layers == {
            "legal_desc": "slco_legal",
            "lot": "slco_legal",
            "zoning": "slc_parcels",
            "zoning_class": "slco_zones",
        }


def test_merge_a_worse_layer_alone_does_not_replace_a_stored_value() -> None:
    current = {"zoning": "R-1/5000", "lot": "1 & 44"}
    owners = {"zoning": "slc_parcels", "lot": "slco_legal"}
    values, layers = pc.merge_columns(current, owners, RANKS, frozenset(), [_part("slco_zones", zoning="X")])
    assert values["zoning"] == "R-1/5000" and layers["zoning"] == "slc_parcels"
    # The primary layer has no zoning. It does not clear the value of the city layer.
    values, layers = pc.merge_columns(
        current, owners, RANKS, frozenset(), [_part("slco_parcels", zoning=None, market_value=351800)]
    )
    assert values["zoning"] == "R-1/5000" and values["market_value"] == 351800
    assert layers["market_value"] == "slco_parcels"


def test_merge_a_layer_clears_its_own_column_and_a_lock_stays() -> None:
    current = {"zoning": "OLD", "subdivision": "PERSON TEXT", "lot": "9"}
    owners = {"zoning": "slc_parcels", "lot": "slco_legal"}
    parts = [_part("slc_parcels", zoning=None, subdivision="CITY NAME"), _part("slco_legal", lot="1 & 44")]
    values, layers = pc.merge_columns(current, owners, RANKS, frozenset({"subdivision", "lot"}), parts)
    assert values["zoning"] is None and "zoning" not in layers
    assert values["subdivision"] == "PERSON TEXT" and values["lot"] == "9"


def test_merge_a_value_with_no_layer_and_an_unknown_layer_can_be_replaced() -> None:
    current = {"zoning": "FROM PC-4", "subdivision": "OLD"}
    values, layers = pc.merge_columns(
        current,
        {"subdivision": "removed_layer"},
        RANKS,
        frozenset(),
        [_part("slco_zones", zoning="R-1", subdivision="NEW")],
    )
    assert values["zoning"] == "R-1" and values["subdivision"] == "NEW"
    assert layers == {"zoning": "slco_zones", "subdivision": "slco_zones"}


# Handler registry -------------------------------------------------------------------------------------------


def test_install_registers_the_handler_for_each_parcel_table() -> None:
    parts = frozenset({"parcel", "house_permit", "activity", "plan"})
    pc.uninstall()
    assert handler_for(spec("slco_parcels"), parts) is None
    pc.install()
    try:
        for layer in CATALOG.layers:
            handler = handler_for(spec(layer.key), parts)
            assert (handler is pc.HANDLER) == (layer.item_table in pc.PARCEL_TABLES), layer.key
        # A favorite asks for the part house_permit only. The primary parcel layer still has its handler.
        assert handler_for(spec("ada_parcels"), frozenset({"house_permit"})) is pc.HANDLER
    finally:
        pc.uninstall()


# Salt Lake County -------------------------------------------------------------------------------------------


def test_slco_apn_query_is_first_and_gives_the_fixture_values() -> None:
    def responder(key: str, params: dict[str, str]) -> Any:
        assert key == "slco_parcels"
        return arcgis_json([slco_parcel()])

    http = FakeHttp(responder)
    ctx, state = context("slc", http, apn=SLC_APN, lon=SLC_LON, lat=SLC_LAT)
    result = fetch(ctx, "slco_parcels")
    assert result.outcome == "ok" and result.requests_made == 1 and len(result.features) == 1
    ((key, params),) = http.calls
    assert params["where"] == f"parcel_id='{SLC_APN}'" and "geometry" not in params
    assert "maxAllowableOffset" not in params
    assert state.match is not None and state.match.method == "apn"
    row = state.match.parcel
    assert row is not None and row.apn_norm == SLC_APN and row.tax_year == 2026
    assert row.values["market_value"] == 351800
    assert row.values["taxable_value"] == 193490
    assert row.values["tax_rate"] == Decimal("0.009611")
    assert row.contains_point is True and row.distance_m == 0.0
    geometry = state.candidate.feature.geometry  # type: ignore[union-attr]
    assert len(geometry["coordinates"][0]) == 7  # type: ignore[index]
    # A second call sends no request.
    assert fetch(ctx, "slco_parcels") is result and len(http.calls) == 1


def test_slco_buffer_query_uses_an_envelope_with_no_distance() -> None:
    def responder(key: str, params: dict[str, str]) -> Any:
        return arcgis_json([slco_parcel()]) if kind_of(params) == "buffer" else None

    http = FakeHttp(responder)
    # The point is 12 m east of the west edge... 3 m outside the parcel on the east side.
    lon = SLC_LON + 13.0 / (111_320.0 * 0.7578)
    ctx, state = context("slc", http, apn=None, lon=lon, lat=SLC_LAT)
    result = fetch(ctx, "slco_parcels")
    assert [kind_of(p) for _, p in http.calls] == ["point", "buffer"]
    buffer_params = http.calls[1][1]
    assert buffer_params["geometryType"] == "esriGeometryEnvelope" and "distance" not in buffer_params
    assert "maxAllowableOffset" not in buffer_params and buffer_params["geometryPrecision"] == "7"
    assert result.outcome == "ok" and result.requests_made == 2
    assert state.match is not None and state.match.method == "buffer"
    assert 2.0 < state.match.parcel.distance_m < 4.5  # type: ignore[union-attr]


def test_exact_flag_removes_the_offset_of_a_radius_query() -> None:
    layer = spec("ada_parcels").arcgis
    plain = dict(build_params(layer, radius_query(BOISE_LON, BOISE_LAT, 6.5)))
    exact = dict(build_params(layer, radius_query(BOISE_LON, BOISE_LAT, 6.5, exact=True)))
    assert plain["maxAllowableOffset"] == "0.0001"
    assert "maxAllowableOffset" not in exact and exact["geometryPrecision"] == "7"
    assert exact["distance"] == "0.004"


def test_slco_error_gives_no_match_and_the_attribute_layers_use_the_stored_parcel() -> None:
    def responder(key: str, params: dict[str, str]) -> Any:
        if key == "slco_parcels":
            return {"error": {"code": 500, "message": "Synthetic failure"}}
        return arcgis_json([slco_legal()])

    http = FakeHttp(responder)
    ctx, state = context("slc", http, apn=SLC_APN, lon=SLC_LON, lat=SLC_LAT)
    result = fetch(ctx, "slco_parcels")
    assert result.outcome == "error" and "Synthetic failure" in (result.error_text or "")
    assert state.resolved and state.match is None
    # No stored parcel: the APN layer is not queried.
    legal = fetch(ctx, "slco_legal")
    assert legal.outcome == "empty" and legal.requests_made == 0 and legal.error_text == pc.NO_APN_TEXT
    state.stored_apn = SLC_APN
    legal = fetch(ctx, "slco_legal")
    assert legal.outcome == "ok" and http.calls[-1][1]["where"] == f"parcel_id='{SLC_APN}'"
    assert http.calls[-1][1]["returnGeometry"] == "false"


def test_attribute_layer_starts_the_primary_query_one_time() -> None:
    def responder(key: str, params: dict[str, str]) -> Any:
        return arcgis_json([slco_parcel()] if key == "slco_parcels" else [slco_legal()])

    http = FakeHttp(responder)
    ctx, state = context("slc", http, apn=None, lon=SLC_LON, lat=SLC_LAT)

    async def both() -> Any:
        legal = pc.HANDLER.fetch(ctx, ctx.catalog["slco_legal"])
        city = pc.HANDLER.fetch(ctx, ctx.catalog["slc_parcels"])
        return await asyncio.gather(legal, city, pc.HANDLER.fetch(ctx, ctx.catalog["slco_parcels"]))

    legal, city, primary = asyncio.run(both())
    # The listing has no APN. The point query finds the parcel. Its number goes to the APN layers.
    assert http.keys().count("slco_parcels") == 1 and kind_of(http.calls[0][1]) == "point"
    assert primary.outcome == "ok" and state.match.method == "point"  # type: ignore[union-attr]
    wheres = {key: params["where"] for key, params in http.calls if key != "slco_parcels"}
    assert wheres == {"slco_legal": f"parcel_id='{SLC_APN}'", "slc_parcels": f"PARCEL_PIN='{SLC_APN}'"}


def test_a_cached_primary_layer_is_not_queried_for_the_attribute_layers() -> None:
    http = FakeHttp(lambda key, params: arcgis_json([slco_legal()]))
    ctx, state = context("slc", http, apn=SLC_APN, lon=SLC_LON, lat=SLC_LAT, planned={"slco_legal"})
    state.stored_apn = SLC_APN
    assert fetch(ctx, "slco_legal").outcome == "ok"
    assert http.keys() == ["slco_legal"]


def test_contributions_of_the_salt_lake_layers() -> None:
    legal = pc.attribute_contribution(spec("slco_legal"), [slco_legal()], SLC_APN)
    assert legal.columns["legal_desc"] == SLC_LEGAL_TEXT
    assert (legal.columns["lot"], legal.columns["block"]) == ("1 & 44", "3")
    assert [d[0] for d in legal.documents or []] == list(SLC_BOOK_PAGES)
    assert {d[1:] for d in legal.documents or []} == {("book_page", "legal", None)}

    city_layer = spec("slc_parcels")
    feature = ArcgisFeature(attributes=dict(slc_city_parcel().attributes))
    city = pc.attribute_contribution(city_layer, [feature], SLC_APN)
    assert city.columns["zoning"] == "R-1/5000" and city.columns["lot"] == "1"
    assert city.flags["context_layer"] == "slc_parcels" and city.flags["OVERLAYS"]
    raw = json.dumps(city.raw[0].payload)
    assert "PARCEL_PIN" in raw and "ZONING" in raw
    for word in ("OWN_NAME", "Synthetic", "PO BOX", "TOTAL_FULL_MKT", "PARCEL_ADDRESS", "MULTI_NAMES"):
        assert word not in raw
    # An other parcel number gives no column.
    other = pc.attribute_contribution(city_layer, [feature], "99999999999999")
    assert other.items == 0 and not other.columns and not other.raw


def test_tax_entities_keep_each_rate_and_no_code_adds_them() -> None:
    part = pc.district_contribution(spec("ugrc_tax_entities"), [*tax_entities(), tax_entities()[0]])
    assert part.districts == [
        (name, Decimal(str(rate)).quantize(Decimal("0.000001"))) for name, rate in TAX_ENTITIES
    ]
    assert part.items == len(TAX_ENTITIES) and not part.columns
    # Design section 5.1, row P5: the rates are information only. No source line adds them.
    package = Path(scout.__file__).parent
    pattern = re.compile(
        r"sum\s*\([^)]*(rate_info|ENT_RATE)|(rate_info|ENT_RATE)[^\n]*\+=|\+=[^\n]*rate_info", re.I
    )
    hits = [
        f"{path.relative_to(package)}: {line.strip()}"
        for path in sorted(package.rglob("*"))
        if path.suffix in (".py", ".sql")
        for line in path.read_text(encoding="utf-8").splitlines()
        if pattern.search(line)
    ]
    assert hits == []


# Lehi -------------------------------------------------------------------------------------------------------


def test_lehi_layer_51_is_first_with_parcelid() -> None:
    http = FakeHttp(lambda key, params: arcgis_json([lehi_parcel()]))
    ctx, state = context("lehi", http, apn="13:023:0112", lon=LEHI_LON, lat=LEHI_LAT)
    result = fetch(ctx, "lehi_parcels")
    assert http.keys() == ["lehi_parcels"]
    params = http.calls[0][1]
    assert params["where"] == f"PARCELID='{LEHI_APN}'"
    requested = params["outFields"].upper()
    assert "OWN" not in requested and "CARE" not in requested
    assert result.outcome == "ok" and state.match_layer == "lehi_parcels"
    row = state.match.parcel  # type: ignore[union-attr]
    assert row.apn_raw == LEHI_APN and row.county_fips == "49049" and row.tax_year == 2026
    assert row.values["market_value"] == 612000 and row.values["taxable_value"] == 336600
    assert row.flags["TOT_CUR_TAXES"] == 3101.55
    assert "ugrc_lir_utah" not in ctx.extra
    # Owner fields of layer 51 do not pass the client.
    kept = json.dumps(dict(state.candidate.feature.attributes))  # type: ignore[union-attr]
    for word in OWNER_WORDS:
        assert word not in kept
    part = pc.primary_contribution(ctx.catalog["lehi_parcels"], state.candidate, row)  # type: ignore[arg-type]
    assert part.documents == [("35321-2014", "entry", "vesting", None)]
    assert part.columns["lot"] == "12" and part.columns["subdivision"] == "SYNTHETIC SUBDV"
    for word in OWNER_WORDS:
        assert word not in json.dumps(part.raw[0].payload)


def test_lehi_second_id_field_parcel_no() -> None:
    def responder(key: str, params: dict[str, str]) -> Any:
        feature = lehi_parcel()
        # A layer copy whose PARCELID has an other form. Only PARCEL_NO equals the APN.
        attributes = {**feature.attributes, "PARCELID": "LEHI-0001"}
        if params["where"].startswith("PARCEL_NO="):
            return arcgis_json([ArcgisFeature(attributes=attributes, geometry=feature.geometry)])
        return None

    http = FakeHttp(responder)
    ctx, state = context("lehi", http, apn=LEHI_APN, lon=LEHI_LON, lat=LEHI_LAT)
    result = fetch(ctx, "lehi_parcels")
    assert [p["where"] for _, p in http.calls] == [f"PARCELID='{LEHI_APN}'", f"PARCEL_NO='{LEHI_APN}'"]
    assert result.outcome == "ok" and result.requests_made == 2
    assert state.match.method == "apn" and state.match.parcel.apn_raw == LEHI_APN  # type: ignore[union-attr]


def test_lehi_an_error_of_the_second_id_field_does_not_stop_the_match() -> None:
    def responder(key: str, params: dict[str, str]) -> Any:
        if params.get("where", "").startswith("PARCEL_NO="):
            return {"error": {"code": 400, "message": "Cannot perform query. Invalid query parameters."}}
        return arcgis_json([lehi_parcel()]) if kind_of(params) == "point" else None

    http = FakeHttp(responder)
    ctx, state = context("lehi", http, apn="999999999", lon=LEHI_LON, lat=LEHI_LAT)
    result = fetch(ctx, "lehi_parcels")
    assert [kind_of(p) for _, p in http.calls] == ["apn", "apn", "point"]
    assert result.outcome == "ok" and result.requests_made == 3
    assert state.match.method == "point" and state.match.parcel.apn_norm == LEHI_APN  # type: ignore[union-attr]


def test_lehi_lir_fallback_when_layer_51_has_no_parcel() -> None:
    def responder(key: str, params: dict[str, str]) -> Any:
        return arcgis_json([lir_utah()]) if key == "ugrc_lir_utah" else None

    http = FakeHttp(responder)
    ctx, state = context("lehi", http, apn=LEHI_APN, lon=LEHI_LON, lat=LEHI_LAT)
    result = fetch(ctx, "lehi_parcels")
    # Layer 51: PARCELID, PARCEL_NO, point, buffer. Then the LIR layer with the APN.
    assert http.keys() == ["lehi_parcels"] * 4 + ["ugrc_lir_utah"]
    assert [kind_of(p) for _, p in http.calls] == ["apn", "apn", "point", "buffer", "apn"]
    assert http.calls[3][1]["distance"] == "0.004" and "maxAllowableOffset" not in http.calls[3][1]
    assert http.calls[4][1]["where"] == f"PARCEL_ID='{LEHI_APN}'"
    assert result.outcome == "empty" and result.requests_made == 4
    fallback = ctx.extra["ugrc_lir_utah"]
    assert fallback.outcome == "ok" and fallback.requests_made == 1 and len(fallback.features) == 1
    assert state.match_layer == "ugrc_lir_utah"
    row = state.match.parcel  # type: ignore[union-attr]
    assert row.county_fips == "49049" and row.values["market_value"] == 598000
    assert row.flags["source_layer"] == "ugrc_lir_utah"


def test_lehi_lir_fallback_is_not_queried_when_it_is_off_or_layer_51_has_the_parcel() -> None:
    http = FakeHttp(lambda key, params: None)
    ctx, state = context("lehi", http, apn=LEHI_APN, lon=LEHI_LON, lat=LEHI_LAT)
    catalog = dict(ctx.catalog)
    catalog["ugrc_lir_utah"] = spec("ugrc_lir_utah", state="off")
    ctx.catalog = catalog
    result = fetch(ctx, "lehi_parcels")
    assert "ugrc_lir_utah" not in http.keys() and result.outcome == "empty"
    assert state.match is not None and state.match.method == "none"


def test_lehi_layer_51_failure_uses_the_lir_layer() -> None:
    def responder(key: str, params: dict[str, str]) -> Any:
        return 500 if key == "lehi_parcels" else arcgis_json([lir_utah()])

    http = FakeHttp(responder)
    ctx, state = context("lehi", http, apn=LEHI_APN, lon=LEHI_LON, lat=LEHI_LAT)
    result = fetch(ctx, "lehi_parcels")
    assert result.outcome == "error" and result.http_status == 500 and result.requests_made == 1
    assert state.match_layer == "ugrc_lir_utah" and state.match.parcel is not None  # type: ignore[union-attr]


# Ada County -------------------------------------------------------------------------------------------------


def test_ada_apn_query_is_first_and_values_keep_the_sign_and_lose_the_spaces() -> None:
    http = FakeHttp(lambda key, params: arcgis_json([ada_parcel()]))
    ctx, state = context("boise", http, apn="r1234567890", lon=BOISE_LON, lat=BOISE_LAT)
    result = fetch(ctx, "ada_parcels")
    assert http.keys() == ["ada_parcels"]
    assert http.calls[0][1]["where"] == f"PARCEL='{ADA_APN}'" and "geometry" not in http.calls[0][1]
    assert result.outcome == "ok"
    row = state.match.parcel  # type: ignore[union-attr]
    assert state.match.method == "apn" and row.apn_raw == ADA_APN  # type: ignore[union-attr]
    # HOMEEXEMPT keeps its sign. exemption_amount holds the size (the PC-4 rule).
    assert row.flags["HOMEEXEMPT"] == -125000
    assert row.values["exemption_amount"] == 125000 and row.values["taxable_value"] == 415000
    assert row.values["market_value"] == 540000
    attributes = state.candidate.feature.attributes  # type: ignore[union-attr]
    assert attributes["HOMEEXEMPT"] == -125000
    assert attributes["PARCEL"] == ADA_APN and attributes["SUBNM"] == "SYNTHETIC SUB NO 2"
    assert attributes["LEGAL3"] is None
    part = pc.primary_contribution(ctx.catalog["ada_parcels"], state.candidate, row)  # type: ignore[arg-type]
    assert part.columns["zoning"] == "R-1C" and part.columns["tax_district"] == "01-6"
    assert part.columns["legal_desc"] == "LOT 5 BLK 2 SYNTHETIC SUB NO 2"
    assert (part.columns["lot"], part.columns["block"]) == ("5", "2")
    assert part.columns["land_use_code"] == "R" and part.columns["acres"] == Decimal("0.1800")
    assert json.loads(json.dumps(part.raw[0].payload))["rows"][0]["HOMEEXEMPT"] == -125000


@pytest.mark.parametrize(("containing", "expected"), [(True, "R5550000001"), (False, "R5550000002")])
def test_ada_buffer_result_with_101_parcels(containing: bool, expected: str) -> None:
    parcels = ada_buffer_parcels(containing=containing)
    assert len(parcels) == 101

    def responder(key: str, params: dict[str, str]) -> Any:
        return arcgis_json(parcels) if kind_of(params) == "buffer" else None

    http = FakeHttp(responder)
    ctx, state = context("boise", http, apn=None, lon=BOISE_LON, lat=BOISE_LAT)
    result = fetch(ctx, "ada_parcels")
    assert [kind_of(p) for _, p in http.calls] == ["point", "buffer"]
    assert result.outcome == "ok" and len(result.features) == 1
    match = state.match
    assert match is not None and match.method == "buffer" and match.parcel is not None
    assert match.parcel.apn_norm == expected
    assert match.parcel.contains_point is containing
    if containing:
        assert match.parcel.distance_m == 0.0 and match.candidates == 1
    else:
        assert 2.5 < match.parcel.distance_m < 3.5  # type: ignore[operator]


def test_ada_point_result_with_101_parcels_selects_the_parcel_that_contains_the_point() -> None:
    parcels = ada_buffer_parcels(containing=True)
    http = FakeHttp(lambda key, params: arcgis_json(parcels))
    ctx, state = context("boise", http, apn=None, lon=BOISE_LON, lat=BOISE_LAT)
    fetch(ctx, "ada_parcels")
    assert [kind_of(p) for _, p in http.calls] == ["point"]
    assert state.match.parcel.apn_norm == "R5550000001"  # type: ignore[union-attr]


def test_ada_no_parcel_within_5_m_gives_no_match() -> None:
    far = [p for p in ada_buffer_parcels(containing=False) if "R5550000002" not in p.attributes["PARCEL"]]

    def responder(key: str, params: dict[str, str]) -> Any:
        return arcgis_json(far) if kind_of(params) == "buffer" else None

    http = FakeHttp(responder)
    ctx, state = context("boise", http, apn=None, lon=BOISE_LON, lat=BOISE_LAT)
    result = fetch(ctx, "ada_parcels")
    assert result.outcome == "empty" and state.match is not None and state.match.method == "none"


def test_blocked_primary_layer_gives_the_outcome_blocked() -> None:
    http = FakeHttp(lambda key, params: 403)
    ctx, state = context("boise", http, apn=ADA_APN, lon=BOISE_LON, lat=BOISE_LAT)
    result = fetch(ctx, "ada_parcels")
    assert result.outcome == "blocked" and result.requests_made == 1 and state.match is None

"""Database tests of the parcel part of the area report (work package AI-5).

Each test runs the full report job as scout_worker with the real migrations, the area seed, the layer
catalog seed and the full egress chain. No test sends a request to the network. Each request goes to an
httpx.MockTransport.

Acceptance checks in this file (subsystem-area-intel.md row AI-5):
- Fixture 15134280190000: market_value 351,800, taxable_value 193,490, tax_rate 0.009611, a polygon with
  7 vertices, the lot "1 & 44", the block "3" and 6 or more book-page numbers.
- Tax entities are stored with rate_info. The tax rate of the parcel does not change.
- Lehi: layer 51 first, the LIR layer when layer 51 has no parcel. Owner fields of layer 51 never reach
  raw.record.
- Ada: the APN query is first. A buffer result with 101 parcels selects the parcel that contains the
  point, else the nearest parcel. HOMEEXEMPT keeps its sign in storage. Trailing spaces are trimmed.

The tests run only when SCOUT_TEST_PG_URL is set. scout/ops/ci/records.sh sets the variable.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from decimal import Decimal
from typing import Any
from urllib.parse import unquote

import httpx
import pytest

from scout.records import parcel_context as pc

# The session database, the seeds and the report helpers of the AI-4 tests.
from tests.jobs.conftest import database  # noqa: F401
from tests.records.area_report_fixtures import (
    BOISE_LAT,
    BOISE_LON,
    SLC_LAT,
    SLC_LON,
    arcgis_json,
    feature,
    square,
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
    ada_district,
    ada_parcel,
    ada_plat,
    ada_school,
    lehi_parcel,
    lir_slco,
    lir_utah,
    slc_city_parcel,
    slco_legal,
    slco_parcel,
    slco_zone,
    tax_entities,
)
from tests.records.test_area_report_db import (  # noqa: F401
    ACTOR,
    URL_TO_KEY,
    Server,
    _sql,
    db,
    layer_rows,
    new_report,
    report_row,
    run,
    seeded,
)

SLC_PARCEL_LAYERS = {
    "slco_parcels",
    "slco_legal",
    "slco_zones",
    "ugrc_lir_slco",
    "ugrc_tax_entities",
    "slc_parcels",
}
OTHER_SLC_APN = "15134280200000"
TEST_APNS = [SLC_APN, OTHER_SLC_APN, LEHI_APN, ADA_APN, "R5550000001", "R5550000002"]
Rule = Callable[[dict[str, str]], Any]


def kind_of(params: dict[str, str]) -> str:
    if "geometry" not in params:
        return "apn"
    if "distance" in params or params.get("geometryType") == "esriGeometryEnvelope":
        return "buffer"
    return "point"


class ParcelServer(Server):
    """The mock server of the AI-4 tests, plus one rule function for each layer that needs it.

    A rule gets the query parameters. It returns a body, a status code, or None for an empty result.
    """

    def __init__(self) -> None:
        super().__init__()
        self.rules: dict[str, Rule] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = unquote(str(request.url.copy_with(query=None)))
        key = URL_TO_KEY[url.removesuffix("/query")]
        params = dict(request.url.params)
        self.calls.append((key, request.url.host, time.monotonic(), params))
        answer = self.rules[key](params) if key in self.rules else self.bodies.get(key)
        if isinstance(answer, int):
            return httpx.Response(answer, text="The test server failed.")
        return httpx.Response(200, json=answer if answer is not None else {"features": []})

    def params_of(self, key: str) -> list[dict[str, str]]:
        return [call[3] for call in self.calls if call[0] == key]


def _clean_parcels(dsn: str) -> None:
    _sql(
        dsn,
        "DELETE FROM core.parcel WHERE apn_norm = ANY (%s) OR created_by = %s",
        TEST_APNS,
        "connector:area_report",
    )


@pytest.fixture
def pdb(db: dict[str, Any]) -> Iterator[dict[str, Any]]:  # noqa: F811
    """The report database of the AI-4 tests with the parcel handler installed and no test parcel."""
    _clean_parcels(db["dsn"])
    # The worker also installs the handler of AI-6. These tests run without it.
    from scout.records import house_permits

    house_permits.uninstall()
    pc.install()
    try:
        yield db
    finally:
        pc.uninstall()
        _clean_parcels(db["dsn"])


def set_apn(pdb: dict[str, Any], listing: str, apn: str | None) -> None:
    _sql(
        pdb["dsn"],
        "INSERT INTO core.listing_detail (listing_id, parcel_apn, fetched_at, source_id, created_by, "
        "updated_by) "
        "VALUES (%s, %s, now(), (SELECT id FROM core.source WHERE slug = 'ai4-test'), 'test:ai-5', "
        "'test:ai-5') "
        "ON CONFLICT (listing_id) DO UPDATE SET parcel_apn = EXCLUDED.parcel_apn",
        pdb["listings"][listing],
        apn,
    )


def slc_server() -> ParcelServer:
    server = ParcelServer()
    server.bodies.update(
        slco_parcels=arcgis_json([slco_parcel()]),
        slco_legal=arcgis_json([slco_legal()]),
        slco_zones=arcgis_json([slco_zone()]),
        ugrc_lir_slco=arcgis_json([lir_slco()]),
        ugrc_tax_entities=arcgis_json(tax_entities()),
        slc_parcels=arcgis_json([slc_city_parcel()]),
        wfrc_flu=arcgis_json(
            [
                feature(
                    {"OBJECTID": 77, "CityLUType": "Low Density Residential", "GenLUType": "Residential SF"},
                    square(SLC_LON, SLC_LAT, 200.0),
                )
            ]
        ),
    )
    return server


def parcel_of(pdb: dict[str, Any], listing: str) -> dict[str, Any]:
    rows = _sql(
        pdb["dsn"],
        """
        SELECT row_to_json(x) FROM (
          SELECT p.id, p.county_fips, p.apn_raw, p.apn_norm, p.unit, p.tax_year, p.market_value, p.land_value,
                 p.building_value, p.taxable_value, p.exemption_amount, p.tax_district, p.tax_rate::text,
                 p.year_built, p.building_sqft, p.construction, p.zoning, p.flags, p.acres::text,
                 p.land_use_code, p.housing_units, p.subdivision, p.lot, p.block, p.legal_desc,
                 p.zoning_class, p.zoning_code_url, p.future_land_use, p.last_vesting_entry,
                 p.match_distance_m, p.layer_key,
                 ST_NPoints(p.geom::geometry) AS points, ST_NumGeometries(p.geom::geometry) AS polygons,
                 GeometryType(p.geom::geometry) AS geom_type, c.parcel_match, p.created_by
            FROM core.listing_context c JOIN core.parcel p ON p.id = c.parcel_id
           WHERE c.listing_id = %s) x
        """,
        pdb["listings"][listing],
    )
    assert len(rows) == 1, rows
    return rows[0][0]


def raw_text(pdb: dict[str, Any], run_id: int) -> str:
    rows = _sql(
        pdb["dsn"],
        "SELECT external_id, payload::text, parse_status, entity_type FROM raw.record WHERE last_run_id = %s",
        run_id,
    )
    return json.dumps([list(r) for r in rows])


# Salt Lake City ---------------------------------------------------------------------------------------------


def test_slc_fixture_parcel_through_the_full_job(pdb: dict[str, Any]) -> None:
    set_apn(pdb, "slc", SLC_APN)
    server = slc_server()
    report_id = new_report(pdb, "slc", ["parcel"])
    (result,) = run(pdb, server, report_id)
    rows = layer_rows(pdb, report_id)
    assert set(rows) == SLC_PARCEL_LAYERS | {"wfrc_flu"}
    assert {k: r[0] for k, r in rows.items()} == dict.fromkeys(rows, "ok")
    # One request for each layer (design section 8.3: 6 parcel requests in Salt Lake City).
    assert sorted(server.keys()) == sorted(rows)
    first = server.params_of("slco_parcels")[0]
    assert first["where"] == f"parcel_id='{SLC_APN}'" and "geometry" not in first
    assert server.params_of("slco_legal")[0]["where"] == f"parcel_id='{SLC_APN}'"
    assert server.params_of("slc_parcels")[0]["where"] == f"PARCEL_PIN='{SLC_APN}'"
    assert server.params_of("slc_parcels")[0]["outFields"] == "*"
    assert kind_of(server.params_of("slco_zones")[0]) == "point"
    assert all("distance" not in p for p in server.params_of("slco_zones"))

    p = parcel_of(pdb, "slc")
    assert (p["county_fips"], p["apn_norm"], p["apn_raw"], p["tax_year"]) == ("49035", SLC_APN, SLC_APN, 2026)
    assert p["market_value"] == 351800
    assert p["taxable_value"] == 193490
    assert Decimal(p["tax_rate"]) == Decimal("0.009611")
    assert (p["land_value"], p["building_value"]) == (85400, 266400)
    assert (p["year_built"], p["building_sqft"], p["tax_district"]) == (1952, 1200, "01V")
    # The polygon has 1 ring with 7 vertices.
    assert (p["geom_type"], p["polygons"], p["points"]) == ("MULTIPOLYGON", 1, 7)
    assert p["match_distance_m"] == 0 and p["parcel_match"] == "apn" and p["layer_key"] == "slco_parcels"
    assert Decimal(p["acres"]) == Decimal("0.07") and p["land_use_code"] == "111" and p["housing_units"] == 1
    assert p["last_vesting_entry"] == "13313531"
    # The Recorder text wins over the city text. Its lot and block are parsed.
    assert p["legal_desc"] == SLC_LEGAL_TEXT
    assert (p["lot"], p["block"]) == ("1 & 44", "3")
    # The city layer gives the zoning. The county zone layer gives the class and the code link.
    assert p["zoning"] == "R-1/5000" and p["zoning_class"] == "Single Family Residential"
    assert p["zoning_code_url"] == "https://example.org/ordinance/r-1-5000"
    assert p["subdivision"] == "QUAYLES ADDITION" and p["construction"] == "Frame"
    assert p["future_land_use"] == "Residential SF"
    flags = p["flags"]
    assert flags["source_layer"] == "slco_parcels" and flags["context_layer"] == "slc_parcels"
    assert flags["OVERLAYS"] == "Groundwater Source Protection" and flags["lot_use"] == "R"
    assert flags["field_layers"]["legal_desc"] == "slco_legal"
    assert flags["field_layers"]["zoning"] == "slc_parcels"
    assert flags["field_layers"]["future_land_use"] == "wfrc_flu"
    # The city value 355,000 is never a market value.
    assert "355000" not in json.dumps(p)

    documents = _sql(
        pdb["dsn"],
        "SELECT doc_ref, ref_kind, doc_type, layer_key FROM core.parcel_document WHERE parcel_id = %s",
        p["id"],
    )
    book_pages = sorted(d[0] for d in documents if d[1] == "book_page")
    assert book_pages == sorted(SLC_BOOK_PAGES) and len(book_pages) >= 6
    assert ("13313531", "entry", "vesting", "slco_parcels") in documents
    assert {d[3] for d in documents if d[1] == "book_page"} == {"slco_legal"}

    districts = _sql(
        pdb["dsn"],
        "SELECT name, kind, rate_info, layer_key FROM core.parcel_district WHERE parcel_id = %s "
        "ORDER BY name",
        p["id"],
    )
    assert districts == sorted(
        (name, "tax_entity", Decimal(str(rate)).quantize(Decimal("0.000001")), "ugrc_tax_entities")
        for name, rate in TAX_ENTITIES
    )
    # Information only: the rates do not add up to the county rate, and the parcel keeps the county rate.
    assert Decimal(p["tax_rate"]) not in {d[2] for d in districts}

    state, requests, summary, run_id, _, _ = report_row(pdb, report_id)
    assert (state, requests, result.requests_made) == ("done", 7, 7)
    assert summary["parcel"] == {
        "parcel_id": p["id"],
        "apn": SLC_APN,
        "county_fips": "49035",
        "tax_year": 2026,
        "match": "apn",
        "layer_key": "slco_parcels",
        "match_distance_m": 0.0,
        "districts": len(TAX_ENTITIES),
        "documents": 7,
    }
    assert rows["ugrc_tax_entities"][3] == len(TAX_ENTITIES) and rows["slco_parcels"][3] == 1

    # Raw records: one for each parcel layer feature. No owner field of the city layer.
    raw = _sql(
        pdb["dsn"],
        "SELECT external_id, parse_status, entity_type, entity_id, payload::text FROM raw.record "
        "WHERE last_run_id = %s AND external_id NOT LIKE %s",
        run_id,
        "wfrc_flu:%",
    )
    ids = {r[0] for r in raw}
    assert {
        f"{key}:{SLC_APN}" for key in ("slco_parcels", "slco_legal", "ugrc_lir_slco", "slc_parcels")
    } <= ids
    assert f"slco_zones:{SLC_APN}" in ids and "ugrc_tax_entities:SALT LAKE CITY" in ids
    assert {r[1:4] for r in raw} == {("ok", "parcel", p["id"])}
    text = raw_text(pdb, run_id)
    for word in (*OWNER_WORDS, "TOTAL_FULL_MKT", "PARCEL_ADDRESS", "MULTI_NAMES"):
        assert word not in text
    run_row = _sql(pdb["dsn"], "SELECT outcome, rows_created, rejects FROM jobs.run WHERE id = %s", run_id)
    assert run_row[0][0] == "ok" and run_row[0][1] >= 1 and run_row[0][2] == 0


def test_house_permit_part_runs_the_primary_parcel_query_only(pdb: dict[str, Any]) -> None:
    set_apn(pdb, "slc", SLC_APN)
    server = slc_server()
    report_id = new_report(pdb, "slc", ["house_permit"], trigger="favorite")
    run(pdb, server, report_id)
    rows = layer_rows(pdb, report_id)
    # slc_bldg_permits waits for the handler of AI-6.
    assert set(rows) == {"slco_parcels", "slc_bldg_permits"}
    assert server.keys() == ["slco_parcels"]
    p = parcel_of(pdb, "slc")
    assert (
        p["points"] == 7 and p["market_value"] == 351800 and p["zoning"] is None and p["legal_desc"] is None
    )


def test_listing_with_no_apn_uses_the_point_query(pdb: dict[str, Any]) -> None:
    server = slc_server()
    report_id = new_report(pdb, "slc", ["parcel"])
    run(pdb, server, report_id)
    assert [kind_of(q) for q in server.params_of("slco_parcels")] == ["point"]
    p = parcel_of(pdb, "slc")
    assert p["parcel_match"] == "point" and p["apn_norm"] == SLC_APN and p["lot"] == "1 & 44"


def test_cached_layers_send_0_requests_and_a_later_primary_query_keeps_the_other_values(
    pdb: dict[str, Any],
) -> None:
    set_apn(pdb, "slc", SLC_APN)
    server = slc_server()
    run(pdb, server, new_report(pdb, "slc", ["parcel"]))
    sent = len(server.calls)
    before = parcel_of(pdb, "slc")

    second = new_report(pdb, "slc", ["parcel"])
    (result,) = run(pdb, server, second)
    assert len(server.calls) == sent and result.requests_made == 0
    assert {r[0] for r in layer_rows(pdb, second).values()} == {"cached"}
    assert report_row(pdb, second)[2]["parcel"]["apn"] == SLC_APN
    assert parcel_of(pdb, "slc") == before

    # A favorite queries only the primary layer again. The zoning, the legal text, the districts and the
    # documents of the cached layers stay.
    server.bodies["slco_parcels"] = arcgis_json(
        [feature({**slco_parcel().attributes, "total_full_mkt": 360000}, slco_parcel().geometry)]
    )
    third = new_report(pdb, "slc", ["house_permit"], trigger="favorite")
    run(pdb, server, third)
    assert server.keys()[sent:] == ["slco_parcels"]
    after = parcel_of(pdb, "slc")
    assert after["id"] == before["id"] and after["market_value"] == 360000
    for column in ("zoning", "zoning_class", "legal_desc", "lot", "block", "subdivision", "construction"):
        assert after[column] == before[column], column
    assert after["flags"]["OVERLAYS"] == before["flags"]["OVERLAYS"]
    assert after["flags"]["field_layers"] == before["flags"]["field_layers"]
    counts = _sql(
        pdb["dsn"],
        "SELECT (SELECT count(*) FROM core.parcel_district WHERE parcel_id = %s), "
        "(SELECT count(*) FROM core.parcel_document WHERE parcel_id = %s)",
        before["id"],
        before["id"],
    )
    assert counts == [(len(TAX_ENTITIES), 7)]


def test_new_tax_year_row_keeps_the_values_of_the_cached_layers(pdb: dict[str, Any]) -> None:
    set_apn(pdb, "slc", SLC_APN)
    server = slc_server()
    run(pdb, server, new_report(pdb, "slc", ["parcel"]))
    old = parcel_of(pdb, "slc")
    server.bodies["slco_parcels"] = arcgis_json(
        [
            feature(
                {**slco_parcel().attributes, "tax_year": 2027, "total_full_mkt": 370000},
                slco_parcel().geometry,
            )
        ]
    )
    run(pdb, server, new_report(pdb, "slc", ["house_permit"], trigger="favorite"))
    new = parcel_of(pdb, "slc")
    assert new["id"] != old["id"] and (new["tax_year"], new["market_value"]) == (2027, 370000)
    assert (new["zoning"], new["lot"], new["legal_desc"]) == (old["zoning"], old["lot"], old["legal_desc"])
    counts = _sql(
        pdb["dsn"],
        "SELECT (SELECT count(*) FROM core.parcel_district WHERE parcel_id = %s), "
        "(SELECT count(*) FROM core.parcel_document WHERE parcel_id = %s)",
        new["id"],
        new["id"],
    )
    assert counts == [(len(TAX_ENTITIES), 7)]


def test_a_locked_column_keeps_its_value(pdb: dict[str, Any]) -> None:
    set_apn(pdb, "slc", SLC_APN)
    server = slc_server()
    run(pdb, server, new_report(pdb, "slc", ["parcel"]))
    p = parcel_of(pdb, "slc")
    _sql(
        pdb["dsn"],
        "UPDATE core.parcel SET lot = 'PERSON LOT', zoning = 'PERSON ZONE', locked_fields = %s WHERE id = %s",
        ["lot", "zoning"],
        p["id"],
    )
    run(pdb, server, new_report(pdb, "slc", ["parcel"], trigger="refresh"))
    after = parcel_of(pdb, "slc")
    assert (after["lot"], after["zoning"], after["block"]) == ("PERSON LOT", "PERSON ZONE", "3")


def test_primary_http_500_gives_an_error_row_and_stores_no_parcel(pdb: dict[str, Any]) -> None:
    set_apn(pdb, "slc", SLC_APN)
    server = slc_server()
    server.rules["slco_parcels"] = lambda params: 500
    report_id = new_report(pdb, "slc", ["parcel"])
    run(pdb, server, report_id)
    rows = layer_rows(pdb, report_id)
    assert rows["slco_parcels"][0] == "error" and rows["slco_parcels"][1] == 500
    # The APN layers have no parcel number. No request leaves for them.
    for key in ("slco_legal", "ugrc_lir_slco", "slc_parcels"):
        assert rows[key][0] == "empty" and rows[key][2] == pc.NO_APN_TEXT
        assert key not in server.keys()
    # The point layers gave a result. The report has no parcel, so the rows say that nothing was stored.
    for key in ("slco_zones", "ugrc_tax_entities"):
        assert (rows[key][0], rows[key][2], rows[key][3]) == ("empty", pc.NO_PARCEL_TEXT, 0)
    state, _, summary, _, _, _ = report_row(pdb, report_id)
    assert state == "partial" and summary["parcel"] is None and summary["failed_layers"] == ["slco_parcels"]
    assert _sql(pdb["dsn"], "SELECT count(*) FROM core.parcel WHERE apn_norm = %s", SLC_APN) == [(0,)]
    assert _sql(pdb["dsn"], "SELECT count(*) FROM core.parcel_district") == [(0,)]


def test_a_point_layer_result_that_was_not_stored_is_not_a_cache_source(pdb: dict[str, Any]) -> None:
    set_apn(pdb, "slc", SLC_APN)
    server = slc_server()
    server.rules["slco_parcels"] = lambda params: 500
    first = new_report(pdb, "slc", ["parcel"])
    run(pdb, server, first)
    stored = _sql(
        pdb["dsn"],
        "SELECT layer_key, fetched_at FROM core.listing_report_layer WHERE report_id = %s "
        "AND layer_key = ANY (%s)",
        first,
        ["slco_zones", "ugrc_tax_entities"],
    )
    # The cache query needs fetched_at. A result that the report did not store has no time.
    assert sorted(stored) == [("slco_zones", None), ("ugrc_tax_entities", None)]

    del server.rules["slco_parcels"]
    second = new_report(pdb, "slc", ["parcel"])
    run(pdb, server, second)
    rows = layer_rows(pdb, second)
    for key in ("slco_parcels", "slco_zones", "ugrc_tax_entities"):
        assert rows[key][0] == "ok", key
    assert rows["ugrc_tax_entities"][3] == len(TAX_ENTITIES)
    p = parcel_of(pdb, "slc")
    assert (p["apn_norm"], p["zoning_class"]) == (SLC_APN, "Single Family Residential")
    count = _sql(pdb["dsn"], "SELECT count(*) FROM core.parcel_district WHERE parcel_id = %s", p["id"])
    assert count == [(len(TAX_ENTITIES),)]

    # The stored results are cache sources now.
    third = new_report(pdb, "slc", ["parcel"])
    (result,) = run(pdb, server, third)
    assert result.requests_made == 0
    assert {r[0] for r in layer_rows(pdb, third).values()} == {"cached"}


def test_a_new_parcel_gets_the_values_of_the_cached_point_layers(pdb: dict[str, Any]) -> None:
    set_apn(pdb, "slc", SLC_APN)
    server = slc_server()
    run(pdb, server, new_report(pdb, "slc", ["parcel"]))
    old = parcel_of(pdb, "slc")
    assert old["zoning_class"] == "Single Family Residential"

    # The county gives an other parcel number at the point. Only the primary layer gets a query.
    set_apn(pdb, "slc", None)
    server.bodies["slco_parcels"] = arcgis_json(
        [feature({**slco_parcel().attributes, "parcel_id": OTHER_SLC_APN}, slco_parcel().geometry)]
    )
    sent = len(server.calls)
    run(pdb, server, new_report(pdb, "slc", ["house_permit"], trigger="favorite"))
    assert set(server.keys()[sent:]) == {"slco_parcels"}
    new = parcel_of(pdb, "slc")
    assert new["id"] != old["id"] and new["apn_norm"] == OTHER_SLC_APN
    # The point layers are of the listing point. Their values go to the new parcel.
    assert new["zoning_class"] == old["zoning_class"]
    assert new["zoning_code_url"] == old["zoning_code_url"]
    # The zoning code of the old parcel came from the APN layer slc_parcels. It does not go.
    assert old["flags"]["field_layers"]["zoning"] == "slc_parcels" and new["zoning"] is None
    owners = new["flags"]["field_layers"]
    assert owners["zoning_class"] == "slco_zones"
    # The values of the APN layers are of the old parcel number. They do not go to the new parcel.
    assert new["legal_desc"] is None and new["subdivision"] is None
    assert "slco_legal" not in owners.values() and "ugrc_lir_slco" not in owners.values()
    districts = _sql(
        pdb["dsn"],
        "SELECT layer_key, count(*) FROM core.parcel_district WHERE parcel_id = %s GROUP BY 1",
        new["id"],
    )
    assert districts == [("ugrc_tax_entities", len(TAX_ENTITIES))]
    # The book-page documents come from the legal text of the old parcel number.
    assert _sql(pdb["dsn"], "SELECT count(*) FROM core.parcel_document WHERE parcel_id = %s", new["id"]) == [
        (1,)
    ]

    # A later report gets the point layers from the cache. The values stay.
    sent = len(server.calls)
    third = new_report(pdb, "slc", ["parcel"])
    run(pdb, server, third)
    rows = layer_rows(pdb, third)
    assert rows["slco_zones"][0] == "cached" and rows["ugrc_tax_entities"][0] == "cached"
    assert parcel_of(pdb, "slc")["zoning_class"] == old["zoning_class"]


def test_no_parcel_at_the_point_removes_the_parcel_link(pdb: dict[str, Any]) -> None:
    set_apn(pdb, "slc", SLC_APN)
    server = slc_server()
    run(pdb, server, new_report(pdb, "slc", ["house_permit"], trigger="favorite"))
    assert parcel_of(pdb, "slc")["apn_norm"] == SLC_APN
    server.bodies["slco_parcels"] = {"features": []}
    report_id = new_report(pdb, "slc", ["house_permit"], trigger="refresh")
    run(pdb, server, report_id)
    assert [kind_of(q) for q in server.params_of("slco_parcels")[1:]] == ["apn", "point", "buffer"]
    assert layer_rows(pdb, report_id)["slco_parcels"][0] == "empty"
    link = _sql(
        pdb["dsn"],
        "SELECT parcel_id, parcel_match FROM core.listing_context WHERE listing_id = %s",
        pdb["listings"]["slc"],
    )
    assert link == [(None, "none")]
    assert report_row(pdb, report_id)[2]["parcel"] is None


# Lehi -------------------------------------------------------------------------------------------------------


def test_lehi_layer_51_first_and_no_owner_field_in_raw_record(pdb: dict[str, Any]) -> None:
    set_apn(pdb, "lehi", "13:023:0112")
    server = ParcelServer()
    server.bodies["lehi_parcels"] = arcgis_json([lehi_parcel(owner_fields=True)])
    server.bodies["ugrc_tax_entities"] = arcgis_json(tax_entities()[:2])
    report_id = new_report(pdb, "lehi", ["parcel"])
    run(pdb, server, report_id)
    rows = layer_rows(pdb, report_id)
    assert "ugrc_lir_utah" not in rows and "ugrc_lir_utah" not in server.keys()
    first = server.params_of("lehi_parcels")[0]
    assert first["where"] == f"PARCELID='{LEHI_APN}'"
    for name in first["outFields"].split(","):
        assert not name.upper().startswith(("OWN", "CARE")), name
    p = parcel_of(pdb, "lehi")
    assert (p["county_fips"], p["apn_raw"], p["layer_key"], p["parcel_match"]) == (
        "49049",
        LEHI_APN,
        "lehi_parcels",
        "apn",
    )
    assert (p["market_value"], p["taxable_value"], p["tax_district"]) == (612000, 336600, "010")
    assert (p["year_built"], p["building_sqft"], p["subdivision"]) == (2004, 2450, "SYNTHETIC SUBDV")
    assert p["lot"] == "12" and p["last_vesting_entry"] == "35321-2014" and p["points"] == 5
    assert p["flags"]["TOT_CUR_TAXES"] == 3101.55
    documents = _sql(
        pdb["dsn"],
        "SELECT doc_ref, ref_kind, doc_type FROM core.parcel_document WHERE parcel_id = %s",
        p["id"],
    )
    assert documents == [("35321-2014", "entry", "vesting")]
    run_id = report_row(pdb, report_id)[3]
    text = raw_text(pdb, run_id)
    assert f"lehi_parcels:{LEHI_APN}" in text and "TXBL_CUR_VALUE" in text
    for word in OWNER_WORDS:
        assert word not in text
    stored = _sql(pdb["dsn"], "SELECT row_to_json(p)::text FROM core.parcel p WHERE id = %s", p["id"])[0][0]
    for word in OWNER_WORDS:
        assert word not in stored


def test_lehi_lir_layer_when_layer_51_has_no_parcel(pdb: dict[str, Any]) -> None:
    set_apn(pdb, "lehi", LEHI_APN)
    server = ParcelServer()
    server.bodies["ugrc_lir_utah"] = arcgis_json([lir_utah()])
    report_id = new_report(pdb, "lehi", ["house_permit"], trigger="favorite")
    (result,) = run(pdb, server, report_id)
    assert server.keys() == ["lehi_parcels"] * 4 + ["ugrc_lir_utah"]
    rows = layer_rows(pdb, report_id)
    assert rows["lehi_parcels"][0] == "empty" and rows["ugrc_lir_utah"][0] == "ok"
    assert rows["ugrc_lir_utah"][3] == 1
    assert report_row(pdb, report_id)[:2] == ("done", 5) and result.requests_made == 5
    p = parcel_of(pdb, "lehi")
    assert (p["layer_key"], p["market_value"], p["land_value"]) == ("ugrc_lir_utah", 598000, 210000)
    assert p["taxable_value"] is None and p["points"] == 5 and p["parcel_match"] == "apn"
    assert p["flags"]["source_layer"] == "ugrc_lir_utah"


def test_failed_fallback_query_keeps_the_parcel_link(pdb: dict[str, Any]) -> None:
    set_apn(pdb, "lehi", LEHI_APN)
    server = ParcelServer()
    server.bodies["ugrc_lir_utah"] = arcgis_json([lir_utah()])
    run(pdb, server, new_report(pdb, "lehi", ["house_permit"], trigger="favorite"))
    before = parcel_of(pdb, "lehi")
    assert (before["layer_key"], before["parcel_match"]) == ("ugrc_lir_utah", "apn")

    # Layer 51 has no parcel and the LIR layer fails. The app does not know that the parcel is gone.
    server.rules["ugrc_lir_utah"] = lambda params: 500
    report_id = new_report(pdb, "lehi", ["house_permit"], trigger="refresh")
    run(pdb, server, report_id)
    rows = layer_rows(pdb, report_id)
    assert rows["lehi_parcels"][0] == "empty"
    assert rows["ugrc_lir_utah"][0] == "error" and rows["ugrc_lir_utah"][1] == 500
    link = _sql(
        pdb["dsn"],
        "SELECT parcel_id, parcel_match FROM core.listing_context WHERE listing_id = %s",
        pdb["listings"]["lehi"],
    )
    assert link == [(before["id"], "apn")]
    after = parcel_of(pdb, "lehi")
    assert (after["market_value"], after["layer_key"]) == (before["market_value"], "ugrc_lir_utah")
    assert report_row(pdb, report_id)[2]["parcel"]["apn"] == LEHI_APN


# Ada County -------------------------------------------------------------------------------------------------


def ada_server() -> ParcelServer:
    server = ParcelServer()
    server.bodies.update(
        ada_parcels=arcgis_json([ada_parcel()]),
        ada_subdivisions=arcgis_json([ada_plat()]),
        ada_school_zones=arcgis_json([ada_school()]),
        ada_districts_fire=arcgis_json([ada_district("Boise Fire", DISTCAT="City")]),
        ada_districts_sewer_water=arcgis_json([ada_district("Boise Sewer"), ada_district("Suez Water")]),
        boise_flu=arcgis_json(
            [
                feature(
                    {"OBJECTID": 5, "LandUse": "Compact", "Acres": 4.0}, square(BOISE_LON, BOISE_LAT, 150.0)
                )
            ]
        ),
    )
    return server


def test_ada_apn_first_sign_and_spaces(pdb: dict[str, Any]) -> None:
    set_apn(pdb, "boise", ADA_APN.lower())
    server = ada_server()
    report_id = new_report(pdb, "boise", ["parcel"])
    run(pdb, server, report_id)
    rows = layer_rows(pdb, report_id)
    served = {"ada_parcels", "ada_subdivisions", "ada_school_zones", "ada_districts_fire", "boise_flu"}
    assert {k: r[0] for k, r in rows.items() if k in served} == dict.fromkeys(served, "ok")
    assert {r[0] for r in rows.values()} <= {"ok", "empty"}
    first = server.params_of("ada_parcels")[0]
    assert first["where"] == f"PARCEL='{ADA_APN}'" and "geometry" not in first
    assert len(server.params_of("ada_parcels")) == 1

    p = parcel_of(pdb, "boise")
    assert (p["county_fips"], p["apn_raw"], p["apn_norm"], p["parcel_match"]) == (
        "16001",
        ADA_APN,
        ADA_APN,
        "apn",
    )
    # HOMEEXEMPT keeps its sign in storage. exemption_amount is the size (PC-1 column rule).
    assert p["flags"]["HOMEEXEMPT"] == -125000
    assert (p["market_value"], p["exemption_amount"], p["taxable_value"]) == (540000, 125000, 415000)
    # Trailing spaces are trimmed.
    assert (p["zoning"], p["tax_district"], p["land_use_code"]) == ("R-1C", "01-6", "R")
    assert p["subdivision"] == "SYNTHETIC SUB NO 2" and p["legal_desc"] == "LOT 5 BLK 2 SYNTHETIC SUB NO 2"
    assert (p["lot"], p["block"], p["future_land_use"]) == ("5", "2", "Compact")
    assert p["flags"]["PROPCODE"] == "R" and p["flags"]["SECTION"] == "10"
    run_id = report_row(pdb, report_id)[3]
    payload = _sql(
        pdb["dsn"],
        "SELECT payload FROM raw.record WHERE last_run_id = %s AND external_id = %s",
        run_id,
        f"ada_parcels:{ADA_APN}",
    )[0][0]
    row = payload["rows"][0]
    assert row["HOMEEXEMPT"] == -125000 and row["PARCEL"] == ADA_APN and row["ZONING"] == "R-1C"
    assert not any(isinstance(v, str) and v != v.strip() for v in row.values())

    districts = _sql(
        pdb["dsn"],
        "SELECT kind, name, rate_info FROM core.parcel_district WHERE parcel_id = %s ORDER BY kind, name",
        p["id"],
    )
    assert districts == [
        ("fire", "Boise Fire", None),
        ("school", "Boise School District", None),
        ("sewer_water", "Boise Sewer", None),
        ("sewer_water", "Suez Water", None),
    ]
    documents = _sql(
        pdb["dsn"],
        "SELECT doc_ref, ref_kind, doc_type, recorded_on::text, layer_key FROM core.parcel_document "
        "WHERE parcel_id = %s",
        p["id"],
    )
    assert documents == [("2004123456", "instrument", "plat", "2004-07-01", "ada_subdivisions")]


@pytest.mark.parametrize(("containing", "expected"), [(True, "R5550000001"), (False, "R5550000002")])
def test_ada_buffer_result_with_101_parcels(pdb: dict[str, Any], containing: bool, expected: str) -> None:
    server = ada_server()
    parcels = arcgis_json(ada_buffer_parcels(containing=containing))
    server.rules["ada_parcels"] = lambda params: parcels if kind_of(params) == "buffer" else None
    report_id = new_report(pdb, "boise", ["house_permit"], trigger="favorite")
    run(pdb, server, report_id)
    queries = server.params_of("ada_parcels")
    assert [kind_of(q) for q in queries] == ["point", "buffer"]
    assert queries[1]["distance"] == "0.004" and "maxAllowableOffset" not in queries[1]
    p = parcel_of(pdb, "boise")
    assert p["apn_norm"] == expected and p["parcel_match"] == "buffer"
    if containing:
        assert p["match_distance_m"] == 0
    else:
        assert 2.5 < p["match_distance_m"] < 3.5
    # Only the selected parcel is stored. The 100 other parcels of the result are not.
    assert _sql(pdb["dsn"], "SELECT count(*) FROM core.parcel WHERE apn_norm LIKE %s", "R90000%") == [(0,)]
    run_id = report_row(pdb, report_id)[3]
    raw = _sql(pdb["dsn"], "SELECT external_id FROM raw.record WHERE last_run_id = %s", run_id)
    assert raw == [(f"ada_parcels:{expected}",)]


def test_boise_point_is_the_fixture_point() -> None:
    assert (round(BOISE_LAT, 3), round(SLC_LAT, 3)) == (43.615, 40.732)

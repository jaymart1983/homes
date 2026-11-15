"""Database tests of the house permit part of the area report (work package AI-6).

Each test runs the full report job as scout_worker with the real migrations, the area seed, the layer
catalog seed, the city link seed and the full egress chain. No test sends a request to the network.
Each request goes to an httpx.MockTransport. The Shovels source is a mock object.

Acceptance checks in this file (subsystem-area-intel.md row AI-6):
- An SLC permit with ParcelNumber 15-13-428-019-0000 links to parcel 15134280190000 with the relation
  on_parcel and source_stale true. The dashed form was confirmed with one query on 2026-11-15.
- A Boise permit links by APN or by polygon.
- A house_permit request without the parcel part runs the primary parcel query only.
- A listing with parcel_apn NULL uses the point query.
- The job sends 0 RealtyAPI requests (ledger).
- An empty result gives the design text and the city link.
- A listing in a city with no layer gives the portal link and the APN.
- The Shovels call runs only when the area has a T2 pass. It stops at 400 credits each month.

The tests run only when SCOUT_TEST_PG_URL is set. scout/ops/ci/records.sh sets the variable.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from typing import Any

import psycopg
import pytest

from scout.core.city_links_seed import SEED_FILE as LINKS_SEED
from scout.records import house_permits as hp
from scout.records import parcel_context as pc

# The session database, the seeds and the report helpers of the AI-4 and AI-5 tests.
from tests.jobs.conftest import database  # noqa: F401
from tests.records.area_report_fixtures import (
    BOISE_LAT,
    BOISE_LON,
    SLC_LAT,
    SLC_LON,
    arcgis_json,
    epoch_ms,
    feature,
    point,
)
from tests.records.parcel_fixtures import (
    ADA_APN,
    LEHI_APN,
    SLC_APN,
    ada_parcel,
    lehi_parcel,
    offset,
    slco_parcel,
)
from tests.records.test_area_report_db import (  # noqa: F401
    ALL_PARTS,
    _sql,
    db,
    layer_rows,
    new_report,
    report_row,
    run,
    seeded,
)
from tests.records.test_parcel_context_db import ParcelServer, _clean_parcels, kind_of, set_apn

SLC_DASHED = "15-13-428-019-0000"
PASS_SETTING = "permits.shovels_pass_areas"


@pytest.fixture(scope="module")
def links(seeded: dict[str, str]) -> None:  # noqa: F811
    """Load the city link seed one time. The seed is idempotent."""
    with psycopg.connect(seeded["dsn"], autocommit=True) as conn:
        conn.execute(LINKS_SEED.read_text(encoding="utf-8"))  # type: ignore[arg-type]


def _reset(dsn: str) -> None:
    _clean_parcels(dsn)
    _sql(dsn, "DELETE FROM jobs.shovels_usage")
    _sql(
        dsn,
        "UPDATE ops.setting SET value = '[]'::jsonb, updated_by = 'test:ai-6' WHERE key = %s",
        PASS_SETTING,
    )


@pytest.fixture
def hdb(db: dict[str, Any], links: None) -> Iterator[dict[str, Any]]:  # noqa: F811
    """The report database of the AI-4 tests with the handlers of AI-5 and AI-6 installed."""
    _reset(db["dsn"])
    hp.install()
    try:
        yield db
    finally:
        hp.set_shovels_source(None)
        hp.uninstall()
        pc.uninstall()
        _reset(db["dsn"])


def slc_permit(number: str, apn: str | None, east_m: float, north_m: float, **more: Any) -> Any:
    lon, lat = offset(SLC_LON, SLC_LAT, east_m, north_m)
    attributes = {
        "PermitNumber": number,
        "PermitType": "Building",
        "RecordType": "Residential Building Permit",
        "ParcelNumber": apn,
        "FULL_": "1760 S SYNTHETIC St ",
        "ProjectName": None,
        "WorkDescription": "Synthetic roof repair",
        "TypeOfWork": "Remodel",
        "JobValue": 12500.0,
        "TotalSqFt": 0,
        "NumberOfResidentialUnits": 1,
        "OpenedDate": epoch_ms(date(2024, 5, 1)),
        "AppliedDate": epoch_ms(date(2024, 5, 1)),
        "PermitIssuance": epoch_ms(date(2024, 6, 3)),
        "CertificateIssuance": None,
        "ApplicationStatus": "Inspections",
        **more,
    }
    return feature(attributes, point(lon, lat))


def boise_permit(number: str, apn: str | None, east_m: float, north_m: float) -> Any:
    lon, lat = offset(BOISE_LON, BOISE_LAT, east_m, north_m)
    attributes = {
        "RecordID": number,
        "ParcelNumber": apn,
        "PropertyAddress": "100 W SYNTHETIC ST",
        "RecordTypeAlias": "Building Permit",
        "TypeOfPermit": "Residential New",
        "TypeOfWork": "New",
        "Description": "Synthetic new house",
        "JobValue": 410000,
        "ReceiveDate": epoch_ms(date(2026, 2, 2)),
        "IssuedDate": epoch_ms(date(2026, 3, 9)),
        "FinaledDate": None,
        "Units": 1,
        "ZoningDistrict": "R-1C",
        "PermitStatus": "Issued",
    }
    return feature(attributes, point(lon, lat))


def slc_server(*permits: Any) -> ParcelServer:
    server = ParcelServer()
    server.bodies.update(
        slco_parcels=arcgis_json([slco_parcel()]),
        slc_bldg_permits=arcgis_json(list(permits)),
    )
    return server


def permit_links(hdb: dict[str, Any], report_id: int) -> list[tuple[Any, ...]]:
    return _sql(
        hdb["dsn"],
        "SELECT q.external_id, k.relation, q.apn_norm, q.source_stale, k.band_mi "
        "FROM core.listing_item_link k JOIN core.permit q ON q.id = k.permit_id "
        "WHERE k.report_id = %s ORDER BY q.external_id",
        report_id,
    )


def house(hdb: dict[str, Any], report_id: int) -> dict[str, Any]:
    return report_row(hdb, report_id)[2]["house_permit"]


ON_PARCEL = slc_permit("BLD2024-00001", SLC_DASHED, 2, 3)
NEIGHBOR = slc_permit("BLD2024-00002", "15-13-428-020-0000", 25, 0)
NO_APN_INSIDE = slc_permit("BLD2024-00003", None, -3, -5)


# Salt Lake City ---------------------------------------------------------------------------------------------


def test_slc_permit_with_the_dashed_parcel_number_links_on_parcel(hdb: dict[str, Any]) -> None:
    set_apn(hdb, "slc", SLC_APN)
    server = slc_server(ON_PARCEL, NEIGHBOR, NO_APN_INSIDE)
    report_id = new_report(hdb, "slc", ["house_permit"], trigger="favorite")
    (result,) = run(hdb, server, report_id)

    # The primary parcel query and the permit query only. No other parcel layer.
    rows = layer_rows(hdb, report_id)
    assert set(rows) == {"slco_parcels", "slc_bldg_permits"}
    assert sorted(server.keys()) == ["slc_bldg_permits", "slco_parcels"]
    assert server.params_of("slco_parcels")[0]["where"] == f"parcel_id='{SLC_APN}'"
    query = server.params_of("slc_bldg_permits")[0]
    assert query["geometryType"] == "esriGeometryEnvelope" and "distance" not in query
    xmin, ymin, xmax, ymax = (float(v) for v in query["geometry"].split(","))
    assert xmin < SLC_LON < xmax and ymin < SLC_LAT < ymax
    # The box is the parcel (30 m high) plus the margin on each side.
    assert 75 < (ymax - ymin) * 110_574.0 < 85

    assert permit_links(hdb, report_id) == [
        ("BLD2024-00001", "on_parcel", SLC_APN, True, Decimal("0.25")),
        ("BLD2024-00003", "on_parcel", None, True, Decimal("0.25")),
    ]
    # The permit of the neighbor is stored. This report does not link it.
    stored = _sql(hdb["dsn"], "SELECT external_id, apn_raw FROM core.permit ORDER BY 1")
    assert [r[0] for r in stored] == ["BLD2024-00001", "BLD2024-00002", "BLD2024-00003"]
    assert stored[0][1] == SLC_DASHED
    assert rows["slc_bldg_permits"][0] == "ok" and rows["slc_bldg_permits"][3] == 2

    state, requests, summary, run_id, _, _ = report_row(hdb, report_id)
    assert (state, requests, result.requests_made) == ("done", 2, 2)
    part = summary["house_permit"]
    assert (part["status"], part["count"], part["stale"]) == ("found", 2, True)
    # A stale source shows the text, also with a result.
    assert part["text"] == hp.EMPTY_TEXT
    assert [(p["external_id"], p["matched_by"]) for p in part["permits"]] == [
        ("BLD2024-00001", "apn"),
        ("BLD2024-00003", "polygon"),
    ]
    assert part["apn"] == SLC_APN and part["parcel_known"] is True
    assert part["sources"] == [
        {
            "layer_key": "slc_bldg_permits",
            "outcome": "ok",
            "stale": True,
            "count": 2,
        }
    ]
    portal = part["links"][0]
    assert (portal["area"], portal["kind"]) == ("ut-salt-lake-city", "permit_portal")
    assert portal["url"] == "https://aca-prod.accela.com/SLCREF/Default.aspx"
    assert part["shovels"] == {"state": "no_pass"}
    assert summary["counts"]["house_permit"] == {"building": {"0.25": 2}}

    # The ledger: 2 requests, both to government hosts. No RealtyAPI request.
    ledger = _sql(hdb["dsn"], "SELECT provider_key, host FROM jobs.request_log WHERE run_id = %s", run_id)
    assert sorted(ledger) == [("slc-gis", "maps.slc.gov"), ("slco-gis", "apps.saltlakecounty.gov")]
    assert not any("realtyapi" in f"{r[0]} {r[1]}" for r in ledger)
    realty = _sql(
        hdb["dsn"],
        "SELECT count(*) FROM jobs.request_log WHERE at >= (SELECT started_at FROM core.listing_report "
        "WHERE id = %s) AND (provider_key LIKE %s OR host LIKE %s)",
        report_id,
        "realtyapi%",
        "%realtyapi%",
    )
    assert realty == [(0,)]


def test_empty_result_gives_the_text_and_the_city_link(hdb: dict[str, Any]) -> None:
    set_apn(hdb, "slc", SLC_APN)
    server = slc_server(NEIGHBOR)
    report_id = new_report(hdb, "slc", ["house_permit"], trigger="favorite")
    run(hdb, server, report_id)
    assert permit_links(hdb, report_id) == []
    rows = layer_rows(hdb, report_id)
    assert rows["slc_bldg_permits"][0] == "empty" and rows["slc_bldg_permits"][3] == 0
    assert report_row(hdb, report_id)[0] == "done"
    part = house(hdb, report_id)
    assert (part["status"], part["count"], part["permits"]) == ("empty", 0, [])
    assert part["text"] == (
        "No record in this source. This does not prove that no permit exists. Check the city permit search."
    )
    assert part["links"][0]["url"] == "https://aca-prod.accela.com/SLCREF/Default.aspx"
    assert part["apn"] == SLC_APN

    # The server gives no feature at all: the same result.
    second = new_report(hdb, "slc", ["house_permit"], trigger="refresh")
    run(hdb, slc_server(), second)
    assert layer_rows(hdb, second)["slc_bldg_permits"][0] == "empty"
    assert house(hdb, second)["status"] == "empty" and house(hdb, second)["text"] == hp.EMPTY_TEXT


def test_listing_with_no_parcel_number_uses_the_point_query(hdb: dict[str, Any]) -> None:
    set_apn(hdb, "slc", None)
    server = slc_server(ON_PARCEL, NEIGHBOR)
    report_id = new_report(hdb, "slc", ["house_permit"], trigger="favorite")
    run(hdb, server, report_id)
    queries = server.params_of("slco_parcels")
    assert [kind_of(q) for q in queries] == ["point"]
    # The parcel of the point query gives the parcel number for the link.
    assert permit_links(hdb, report_id) == [("BLD2024-00001", "on_parcel", SLC_APN, True, Decimal("0.25"))]
    part = house(hdb, report_id)
    assert part["apn"] == SLC_APN and part["permits"][0]["matched_by"] == "apn"


def test_no_parcel_links_by_the_parcel_number_of_the_listing(hdb: dict[str, Any]) -> None:
    set_apn(hdb, "slc", SLC_DASHED)
    server = slc_server(ON_PARCEL, NO_APN_INSIDE)
    server.bodies["slco_parcels"] = {"features": []}
    report_id = new_report(hdb, "slc", ["house_permit"], trigger="favorite")
    run(hdb, server, report_id)
    # With no parcel, the box is around the listing point. The polygon rule cannot run.
    query = server.params_of("slc_bldg_permits")[0]
    _, ymin, _, ymax = (float(v) for v in query["geometry"].split(","))
    assert 2 * hp.NO_PARCEL_HALF_M - 2 < (ymax - ymin) * 110_574.0 < 2 * hp.NO_PARCEL_HALF_M + 2
    assert permit_links(hdb, report_id) == [("BLD2024-00001", "on_parcel", SLC_APN, True, Decimal("0.25"))]
    part = house(hdb, report_id)
    assert (part["status"], part["parcel_known"], part["apn"]) == ("found", False, SLC_DASHED)


def _unknown_parcel_server() -> ParcelServer:
    """A server with the permit on the parcel. Its primary parcel layer answers HTTP 500."""
    server = slc_server(ON_PARCEL)
    server.rules["slco_parcels"] = lambda params: 500
    return server


def test_unknown_parcel_sends_no_permit_query_and_is_no_cache_source(hdb: dict[str, Any]) -> None:
    # Review finding of AI-6: a house-only report with an unknown parcel must not fill the 30-day cache.
    set_apn(hdb, "slc", None)
    server = _unknown_parcel_server()
    first = new_report(hdb, "slc", ["house_permit"], trigger="favorite")
    run(hdb, server, first)
    # No parcel and no parcel number: the permit query does not leave.
    assert server.params_of("slc_bldg_permits") == []
    row = layer_rows(hdb, first)["slc_bldg_permits"]
    assert row[0] == "error" and row[3] == 0
    part = house(hdb, first)
    assert (part["status"], part["text"], part["count"]) == ("not_checked", None, 0)

    # The parcel layer works again. The second report must send the permit query and find the permit.
    second = new_report(hdb, "slc", ["house_permit"], trigger="button")
    server = slc_server(ON_PARCEL)
    run(hdb, server, second)
    assert len(server.params_of("slc_bldg_permits")) == 1
    assert layer_rows(hdb, second)["slc_bldg_permits"][0] == "ok"
    assert permit_links(hdb, second) == [("BLD2024-00001", "on_parcel", SLC_APN, True, Decimal("0.25"))]
    part = house(hdb, second)
    assert (part["status"], part["count"]) == ("found", 1)


def test_answer_for_an_unknown_parcel_is_no_cache_source(
    hdb: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The second guard, in the post step. The fetch step lets the query leave, then the parcel is not known.
    monkeypatch.setattr(hp, "fetch_target_known", lambda ctx, matched: True)
    set_apn(hdb, "slc", None)
    server = _unknown_parcel_server()
    first = new_report(hdb, "slc", ["house_permit"], trigger="favorite")
    run(hdb, server, first)
    assert len(server.params_of("slc_bldg_permits")) == 1
    row = layer_rows(hdb, first)["slc_bldg_permits"]
    assert row[0] == "error" and row[3] == 0
    part = house(hdb, first)
    assert (part["status"], part["text"], part["count"]) == ("not_checked", None, 0)
    assert part["sources"][0]["outcome"] == "error"
    monkeypatch.undo()

    second = new_report(hdb, "slc", ["house_permit"], trigger="button")
    server = slc_server(ON_PARCEL)
    run(hdb, server, second)
    assert len(server.params_of("slc_bldg_permits")) == 1
    assert permit_links(hdb, second) == [("BLD2024-00001", "on_parcel", SLC_APN, True, Decimal("0.25"))]
    assert house(hdb, second)["status"] == "found"


def test_failed_permit_layer_gives_not_checked_and_no_false_text(hdb: dict[str, Any]) -> None:
    set_apn(hdb, "slc", SLC_APN)
    server = slc_server(ON_PARCEL)
    server.rules["slc_bldg_permits"] = lambda params: 500
    report_id = new_report(hdb, "slc", ["house_permit"], trigger="favorite")
    run(hdb, server, report_id)
    assert layer_rows(hdb, report_id)["slc_bldg_permits"][0] == "error"
    assert report_row(hdb, report_id)[0] == "partial"
    part = house(hdb, report_id)
    assert (part["status"], part["text"], part["count"]) == ("not_checked", None, 0)
    assert part["links"] and part["apn"] == SLC_APN


def test_full_report_sends_one_permit_query_and_marks_the_house(hdb: dict[str, Any]) -> None:
    set_apn(hdb, "slc", SLC_APN)
    far = slc_permit("BLD2024-00009", "15-13-430-001-0000", 0, 300)
    server = slc_server(ON_PARCEL, NEIGHBOR, far)
    report_id = new_report(hdb, "slc", list(ALL_PARTS))
    run(hdb, server, report_id)
    queries = server.params_of("slc_bldg_permits")
    assert len(queries) == 1 and queries[0]["distance"] == "1"
    assert permit_links(hdb, report_id) == [
        ("BLD2024-00001", "on_parcel", SLC_APN, True, Decimal("0.25")),
        ("BLD2024-00002", "nearby", "15134280200000", True, Decimal("0.25")),
        ("BLD2024-00009", "nearby", "15134300010000", True, Decimal("0.25")),
    ]
    summary = report_row(hdb, report_id)[2]
    assert summary["counts"]["house_permit"] == {"building": {"0.25": 1}}
    assert summary["counts"]["activity"]["building"] == {"0.25": 2}
    assert summary["house_permit"]["count"] == 1
    # The layer row counts each permit in the radius.
    assert layer_rows(hdb, report_id)["slc_bldg_permits"][3] == 3

    # A house report after the full report uses the cache. It keeps only the permit on the parcel.
    second = new_report(hdb, "slc", ["house_permit"], trigger="favorite")
    before = len(server.calls)
    run(hdb, server, second)
    assert len(server.calls) == before
    rows = layer_rows(hdb, second)
    assert rows["slc_bldg_permits"][0] == "cached" and rows["slc_bldg_permits"][3] == 1
    assert permit_links(hdb, second) == [("BLD2024-00001", "on_parcel", SLC_APN, True, Decimal("0.25"))]
    part = house(hdb, second)
    assert (part["status"], part["count"]) == ("found", 1)
    assert part["sources"][0]["outcome"] == "cached"


def test_hidden_permit_gets_no_link(hdb: dict[str, Any]) -> None:
    set_apn(hdb, "slc", SLC_APN)
    server = slc_server(ON_PARCEL)
    run(hdb, server, new_report(hdb, "slc", ["house_permit"], trigger="favorite"))
    _sql(hdb["dsn"], "UPDATE core.permit SET hidden_at = now() WHERE external_id = 'BLD2024-00001'")
    second = new_report(hdb, "slc", ["house_permit"], trigger="refresh")
    run(hdb, server, second)
    assert permit_links(hdb, second) == []
    assert house(hdb, second)["status"] == "empty"


# Boise ------------------------------------------------------------------------------------------------------


def test_boise_permit_links_by_apn_or_by_polygon(hdb: dict[str, Any]) -> None:
    set_apn(hdb, "boise", ADA_APN)
    server = ParcelServer()
    server.bodies.update(
        ada_parcels=arcgis_json([ada_parcel()]),
        boise_hi_permits=arcgis_json(
            [
                # The same parcel number in lower case with spaces. The point is 15 m outside the parcel.
                boise_permit("BLD26-00011", f" {ADA_APN.lower()} ", 25, 0),
                # No parcel number. The point is inside the parcel polygon.
                boise_permit("BLD26-00012", None, -4, 6),
                # The parcel of a neighbor. The point is outside the polygon.
                boise_permit("BLD26-00013", "R9999999999", -30, 0),
            ]
        ),
    )
    report_id = new_report(hdb, "boise", ["house_permit"], trigger="favorite")
    run(hdb, server, report_id)
    assert sorted(server.keys()) == ["ada_parcels", "boise_hi_permits"]
    assert set(layer_rows(hdb, report_id)) == {"ada_parcels", "boise_hi_permits"}
    assert permit_links(hdb, report_id) == [
        ("BLD26-00011", "on_parcel", ADA_APN, False, Decimal("0.25")),
        ("BLD26-00012", "on_parcel", None, False, Decimal("0.25")),
    ]
    part = house(hdb, report_id)
    assert {p["external_id"]: p["matched_by"] for p in part["permits"]} == {
        "BLD26-00011": "apn",
        "BLD26-00012": "polygon",
    }
    # The Boise layer is active. A result needs no text.
    assert (part["status"], part["stale"], part["text"]) == ("found", False, None)
    assert part["links"][0]["area"] == "id-boise" and part["links"][0]["kind"] == "permit_portal"


# A city with no layer ---------------------------------------------------------------------------------------


def test_city_with_no_layer_gives_the_portal_link_and_the_apn(hdb: dict[str, Any]) -> None:
    set_apn(hdb, "lehi", LEHI_APN)
    server = ParcelServer()
    server.bodies["lehi_parcels"] = arcgis_json([lehi_parcel()])
    report_id = new_report(hdb, "lehi", ["house_permit"], trigger="favorite")
    run(hdb, server, report_id)
    assert set(layer_rows(hdb, report_id)) == {"lehi_parcels"}
    assert server.keys() == ["lehi_parcels"]
    assert report_row(hdb, report_id)[0] == "done"
    part = house(hdb, report_id)
    assert (part["status"], part["count"], part["text"], part["sources"]) == ("no_layer", 0, None, [])
    assert part["apn"] == LEHI_APN
    portal = part["links"][0]
    assert (portal["area"], portal["kind"]) == ("ut-lehi", "permit_portal")
    assert portal["url"].startswith("https://lehibuilding.portal.iworq.net/")
    assert part["shovels"] == {"state": "no_pass"}


def test_report_with_no_house_permit_part_has_no_house_summary(hdb: dict[str, Any]) -> None:
    set_apn(hdb, "lehi", LEHI_APN)
    server = ParcelServer()
    server.bodies["lehi_parcels"] = arcgis_json([lehi_parcel()])
    hp.set_shovels_source(FakeShovels())
    _sql(hdb["dsn"], "UPDATE ops.setting SET value = %s::jsonb WHERE key = %s", '["ut-lehi"]', PASS_SETTING)
    report_id = new_report(hdb, "lehi", ["parcel"])
    run(hdb, server, report_id)
    assert "house_permit" not in report_row(hdb, report_id)[2]
    assert _sql(hdb["dsn"], "SELECT count(*) FROM jobs.shovels_usage") == [(0,)]


# Shovels ----------------------------------------------------------------------------------------------------


class FakeShovels:
    """A Shovels source that sends nothing. It records each call."""

    max_credits = 10

    def __init__(self, used: int = 3, fail: bool = False) -> None:
        self.used = used
        self.fail = fail
        self.calls: list[hp.ShovelsQuery] = []

    async def permits(self, query: hp.ShovelsQuery) -> hp.ShovelsAnswer:
        self.calls.append(query)
        if self.fail:
            raise RuntimeError("The synthetic source failed.")
        permit = hp.ShovelsPermit(
            number="SH-0001",
            permit_type="Roof",
            description="Synthetic roof work",
            status="final",
            job_value=Decimal("9000"),
            issued_on=date(2026, 3, 1),
        )
        return hp.ShovelsAnswer(credits_used=self.used, permits=(permit,))


def lehi_report(hdb: dict[str, Any], trigger: str = "favorite") -> int:
    set_apn(hdb, "lehi", LEHI_APN)
    server = ParcelServer()
    server.bodies["lehi_parcels"] = arcgis_json([lehi_parcel()])
    report_id = new_report(hdb, "lehi", ["house_permit"], trigger=trigger)
    run(hdb, server, report_id)
    return report_id


def set_pass(hdb: dict[str, Any], value: str) -> None:
    _sql(hdb["dsn"], "UPDATE ops.setting SET value = %s::jsonb WHERE key = %s", value, PASS_SETTING)


def usage(hdb: dict[str, Any]) -> list[tuple[Any, ...]]:
    return _sql(hdb["dsn"], "SELECT month, credits, requests, refused FROM jobs.shovels_usage ORDER BY month")


def test_shovels_call_does_not_run_without_a_t2_pass(hdb: dict[str, Any]) -> None:
    source = FakeShovels()
    hp.set_shovels_source(source)
    # The install value: no area has a pass.
    assert house(hdb, lehi_report(hdb))["shovels"] == {"state": "no_pass"}
    # A pass of an other area does not count for a Lehi listing.
    set_pass(hdb, '["ut-salt-lake-county", "id-ada-county"]')
    assert house(hdb, lehi_report(hdb, "refresh"))["shovels"] == {"state": "no_pass"}
    # A setting value that is not a list of slugs never enables the call.
    set_pass(hdb, '"ut-lehi"')
    assert house(hdb, lehi_report(hdb, "refresh"))["shovels"] == {"state": "no_pass"}
    _sql(hdb["dsn"], "DELETE FROM ops.setting WHERE key = %s", PASS_SETTING)
    try:
        assert house(hdb, lehi_report(hdb, "refresh"))["shovels"] == {"state": "no_pass"}
    finally:
        _sql(
            hdb["dsn"],
            "INSERT INTO ops.setting (key, value, updated_by) VALUES (%s, '[]'::jsonb, 'test:ai-6')",
            PASS_SETTING,
        )
    assert source.calls == [] and usage(hdb) == []


def test_shovels_call_runs_with_a_t2_pass_and_counts_the_credits(hdb: dict[str, Any]) -> None:
    source = FakeShovels(used=3)
    hp.set_shovels_source(source)
    set_pass(hdb, '["ut-lehi"]')
    report_id = lehi_report(hdb)
    assert len(source.calls) == 1
    query = source.calls[0]
    assert (query.listing_id, query.apn) == (hdb["listings"]["lehi"], LEHI_APN)
    assert query.address_line == "AI-4 test lehi" and round(query.lat, 3) == 40.388
    part = house(hdb, report_id)
    shovels = part["shovels"]
    assert (shovels["state"], shovels["area"], shovels["credits_used"]) == ("ok", "ut-lehi", 3)
    assert shovels["permits"][0]["number"] == "SH-0001" and shovels["permits"][0]["issued_on"] == "2026-03-01"
    # Lehi has no layer. The Shovels permit makes the result.
    assert (part["status"], part["count"], part["text"]) == ("found", 1, None)
    # The counter holds the real use, not the reservation of 10 credits.
    assert usage(hdb) == [(date(2026, 11, 1), 3, 1, 0)]

    # A second report in the cache time sends no call and uses no credit.
    second = lehi_report(hdb)
    assert len(source.calls) == 1
    shovels = house(hdb, second)["shovels"]
    assert (shovels["state"], shovels["from_report"]) == ("cached", report_id)
    assert shovels["permits"][0]["number"] == "SH-0001"
    assert house(hdb, second)["status"] == "found"
    assert usage(hdb) == [(date(2026, 11, 1), 3, 1, 0)]


def test_shovels_with_a_pass_and_no_connector_sends_nothing(hdb: dict[str, Any]) -> None:
    set_pass(hdb, '["ut-lehi"]')
    part = house(hdb, lehi_report(hdb))
    assert part["shovels"] == {"state": "no_connector", "area": "ut-lehi"}
    assert part["status"] == "no_layer" and usage(hdb) == []


def test_shovels_stops_at_400_credits_each_month(hdb: dict[str, Any]) -> None:
    source = FakeShovels(used=10)
    hp.set_shovels_source(source)
    set_pass(hdb, '["ut-lehi"]')
    month = date(2026, 11, 1)
    # 390 used. One call can use 10 credits. 400 is permitted.
    _sql(hdb["dsn"], "INSERT INTO jobs.shovels_usage (month, credits, requests) VALUES (%s, 390, 39)", month)
    assert house(hdb, lehi_report(hdb, "refresh"))["shovels"]["state"] == "ok"
    assert len(source.calls) == 1 and usage(hdb) == [(month, 400, 40, 0)]
    # 400 used. The next call does not leave.
    report_id = lehi_report(hdb, "refresh")
    part = house(hdb, report_id)
    assert part["shovels"] == {"state": "cap", "area": "ut-lehi", "cap": 400}
    assert len(source.calls) == 1 and usage(hdb) == [(month, 400, 40, 1)]
    # The report itself is complete.
    assert report_row(hdb, report_id)[0] == "done" and part["status"] == "no_layer"
    # 391 used: a call that can use 10 credits is refused, also when the real use is smaller.
    _sql(hdb["dsn"], "UPDATE jobs.shovels_usage SET credits = 391")
    assert house(hdb, lehi_report(hdb, "refresh"))["shovels"]["state"] == "cap"
    assert len(source.calls) == 1
    # A new month starts at 0. The old month keeps its count.
    _sql(hdb["dsn"], "UPDATE jobs.shovels_usage SET month = %s", date(2026, 10, 1))
    assert house(hdb, lehi_report(hdb, "refresh"))["shovels"]["state"] == "ok"
    assert len(source.calls) == 2
    assert [(r[0], r[1]) for r in usage(hdb)] == [(date(2026, 10, 1), 391), (month, 10)]


def test_database_refuses_more_than_400_credits(hdb: dict[str, Any]) -> None:
    month = date(2026, 11, 1)
    _sql(hdb["dsn"], "INSERT INTO jobs.shovels_usage (month, credits) VALUES (%s, 400)", month)
    with pytest.raises(psycopg.errors.CheckViolation):
        _sql(hdb["dsn"], "UPDATE jobs.shovels_usage SET credits = 401")
    with pytest.raises(psycopg.errors.CheckViolation):
        _sql(hdb["dsn"], "INSERT INTO jobs.shovels_usage (month, credits) VALUES (%s, 5)", date(2026, 11, 2))
    # The worker cannot delete a counter row.
    with (
        psycopg.connect(hdb["worker"], autocommit=True) as conn,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        conn.execute("DELETE FROM jobs.shovels_usage")


def test_failed_shovels_call_keeps_its_reservation(hdb: dict[str, Any]) -> None:
    source = FakeShovels(fail=True)
    hp.set_shovels_source(source)
    set_pass(hdb, '["ut-lehi"]')
    report_id = lehi_report(hdb)
    part = house(hdb, report_id)
    assert part["shovels"]["state"] == "error" and "RuntimeError" in part["shovels"]["text"]
    # The call possibly left. The counter keeps the 10 credits.
    assert usage(hdb) == [(date(2026, 11, 1), 10, 1, 0)]
    assert report_row(hdb, report_id)[0] == "done" and part["status"] == "no_layer"


def test_source_that_reports_more_than_its_maximum_never_passes_the_cap(hdb: dict[str, Any]) -> None:
    source = FakeShovels(used=50)
    hp.set_shovels_source(source)
    set_pass(hdb, '["ut-lehi"]')
    _sql(hdb["dsn"], "INSERT INTO jobs.shovels_usage (month, credits) VALUES (%s, 380)", date(2026, 11, 1))
    assert house(hdb, lehi_report(hdb))["shovels"]["credits_used"] == 50
    assert usage(hdb)[0][1] == 400
    assert house(hdb, lehi_report(hdb, "refresh"))["shovels"]["state"] == "cap"
    assert len(source.calls) == 1

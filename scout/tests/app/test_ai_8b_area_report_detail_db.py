"""AI-8b: the detail route of the area report (parcel data, official attributes and links).

Set SCOUT_TEST_PG_URL to run the tests (see conftest.py). The module uses the database of the AI-8a tests.

Checks (subsystem-area-intel.md section 3.2, rows "Parcel GIS" and "Links", and row AI-8b):
- The route returns the parcel columns, the taxing entities and the recorded documents of the report.
- The drawer data has each stored attribute of each layer, with its source.
- An attribute with a personal field name never leaves the server.
- The links are the city links of the listing: city first, then the county. The server fetches none.
- A report of another listing, a hidden listing and a request with no session get no data.
- Review finding of AI-8b: an older wide report covers a request after a narrow refresh. The GET with
  ?stored={rid} returns that report as the stored report.
"""

from __future__ import annotations

from typing import Any

import psycopg
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from scout.core import area_report_detail as detail
from tests.app import test_ai_8a_area_report_db as base

# The fixtures and helpers of the AI-8a tests. This module gets its own database from the fixture world.
world = base.world
su = base.su
member = base.member
one = base.one
stored_report = base.stored_report
post = base.post
SEEDS = base.SEEDS

APN = "15134280190000"


def add_parcel(su: psycopg.Connection, listing_id: int, report_id: int) -> int:
    """Write one parcel with a polygon, two taxing entities, two documents and two raw records."""
    su.execute("DELETE FROM raw.record WHERE external_id LIKE %s", (f"%:{APN}",))
    su.execute("DELETE FROM core.listing_context WHERE listing_id = %s", (listing_id,))
    su.execute("DELETE FROM core.parcel WHERE apn_norm = %s", (APN,))
    pid = int(
        one(
            su,
            """
            INSERT INTO core.parcel (county_fips, apn_raw, apn_norm, tax_year, market_value, land_value,
                                     building_value, taxable_value, tax_district, tax_rate, year_built,
                                     building_sqft, zoning, zoning_class, future_land_use, subdivision, lot,
                                     block, legal_desc, acres, land_use_code, layer_key, fetched_at, geom,
                                     source_id, created_by, updated_by)
            VALUES ('49035', '15-13-428-019-0000', %s, 2026, 351800, 120000, 231800, 193490, '13', 0.009611,
                    1925, 1432, 'R-1-5000', 'Single-family residential', 'Low density residential',
                    'Liberty Park Addition', '1 & 44', '3', 'LOT 1 & 44 BLK 3 LIBERTY PARK ADD', 0.14, '111',
                    'slco_parcels', now(),
                    ST_Multi(ST_GeomFromText('POLYGON((-111.8933 40.7318,-111.8930 40.7318,-111.8930 40.7321,'
                                             '-111.8933 40.7321,-111.8933 40.7318))', 4326))::geography,
                    (SELECT id FROM core.source WHERE slug = 'slco-gis'), 'test:ai-8b', 'test:ai-8b')
            RETURNING id
            """,
            APN,
        )
    )
    su.execute(
        "INSERT INTO core.listing_context (listing_id, parcel_id, parcel_match) VALUES (%s, %s, 'apn')",
        (listing_id, pid),
    )
    su.execute(
        """
        INSERT INTO core.parcel_district (parcel_id, layer_key, name, kind, rate_info)
        VALUES (%s, 'slco_parcels', 'Salt Lake City School District', 'tax_entity', 0.004321),
               (%s, 'slco_parcels', 'Salt Lake County', 'tax_entity', 0.001394)
        """,
        (pid, pid),
    )
    su.execute(
        """
        INSERT INTO core.parcel_document (parcel_id, doc_ref, ref_kind, doc_type, recorded_on, link_url,
                                          layer_key)
        VALUES (%s, '10432-1234', 'book_page', 'Warranty deed', DATE '2016-05-02',
                'https://example.org/recorder?book=10432&page=1234', 'slco_parcels'),
               (%s, '9871-0456', 'book_page', NULL, NULL, NULL, 'slco_parcels')
        """,
        (pid, pid),
    )
    for key, rows in (
        ("slco_parcels", [{"parcel_id": APN, "total_mkt_value": 351800, "OWN_NAME": "A PERSON", "x": None}]),
        ("slco_zones", [{"ZONE": "R-1-5000"}, {"ZONE": "H", "contact_phone": "801 555 0100"}]),
    ):
        su.execute(
            """
            INSERT INTO raw.record (source_id, external_id, content_hash, payload, source_url, entity_type,
                                    entity_id)
            SELECT s.id, %s, decode(md5(%s), 'hex'), %s, g.url, 'parcel', %s
              FROM core.gis_layer g JOIN core.source s ON s.slug = g.source_slug
             WHERE g.key = %s
            """,
            (f"{key}:{APN}", key, Jsonb({"layer": key, "rows": rows}), pid, key),
        )
    assert one(
        su, "SELECT count(*) FROM raw.record WHERE entity_type = 'parcel' AND entity_id = %s", pid
    ) == (2)
    su.execute(
        "UPDATE core.listing_report SET summary = summary || %s WHERE id = %s",
        (Jsonb({"parcel": {"parcel_id": pid, "apn": APN, "match": "apn"}}), report_id),
    )
    return pid


def get_detail(c: TestClient, listing_id: int, report_id: int) -> Any:
    return c.get(f"/api/listings/{listing_id}/area-report/{report_id}/detail")


def test_detail_returns_the_parcel_the_tax_entities_and_the_documents(
    world: dict[str, Any], su: psycopg.Connection, member: tuple[TestClient, int, str]
) -> None:
    c, _, _ = member
    lid = world["listings"]["main"]
    rid = stored_report(su, lid)
    add_parcel(su, lid, rid)
    r = get_detail(c, lid, rid)
    assert r.status_code == 200, r.text
    data = r.json()
    parcel = data["parcel"]
    assert parcel["apn"] == "15-13-428-019-0000" and parcel["tax_year"] == 2026
    assert parcel["market_value"] == 351800 and parcel["taxable_value"] == 193490
    assert parcel["tax_rate"] == 0.009611 and parcel["acres"] == 0.14
    assert parcel["lot"] == "1 & 44" and parcel["block"] == "3"
    assert parcel["zoning"] == "R-1-5000" and parcel["future_land_use"] == "Low density residential"
    assert parcel["match"] == "apn" and parcel["layer_key"] == "slco_parcels"
    assert "geom" not in parcel and "id" not in parcel
    # The taxing entities are information only. The server gives no sum.
    assert [d["name"] for d in data["districts"]] == ["Salt Lake City School District", "Salt Lake County"]
    assert data["districts"][0]["rate_info"] == 0.004321
    assert not any("total" in key or "sum" in key for key in data)
    docs = {d["doc_ref"]: d for d in data["documents"]}
    assert docs["10432-1234"]["recorded_on"] == "2016-05-02" and docs["10432-1234"]["link_url"]
    assert docs["9871-0456"]["link_url"] is None


def test_detail_has_each_stored_attribute_of_each_layer_with_its_source(
    world: dict[str, Any], su: psycopg.Connection, member: tuple[TestClient, int, str]
) -> None:
    c, _, _ = member
    lid = world["listings"]["main"]
    rid = stored_report(su, lid)
    add_parcel(su, lid, rid)
    layers = {a["layer_key"]: a for a in get_detail(c, lid, rid).json()["attributes"]}
    assert sorted(layers) == ["slco_parcels", "slco_zones"]
    parcels = layers["slco_parcels"]
    assert parcels["source"] and parcels["seen_at"]
    assert parcels["source_url"].startswith("https://")
    # A value of NULL stays in the list. The drawer shows every stored attribute.
    assert parcels["rows"] == [{"parcel_id": APN, "total_mkt_value": 351800, "x": None}]
    assert layers["slco_zones"]["rows"] == [{"ZONE": "R-1-5000"}, {"ZONE": "H"}]


def test_detail_never_returns_a_personal_field(
    world: dict[str, Any], su: psycopg.Connection, member: tuple[TestClient, int, str]
) -> None:
    c, _, _ = member
    lid = world["listings"]["main"]
    rid = stored_report(su, lid)
    add_parcel(su, lid, rid)
    text = get_detail(c, lid, rid).text
    assert "A PERSON" not in text and "OWN_NAME" not in text and "555 0100" not in text


def test_personal_field_rule_of_the_drawer() -> None:
    rows = detail.safe_rows(
        [
            {"OwnerName": "x", "CARE_OF": "x", "Applicant": "x", "ContactName": "x", "PHONE1": "x", "ok": 1},
            {"E_MAIL": "x", "email": "x", "PROP_MGR": "x", "own_addr": "x", "ZONE": "R-1"},
            "not a row",
        ]
    )
    assert rows == [{"ok": 1}, {"ZONE": "R-1"}]
    assert detail.safe_rows(None) == [] and detail.safe_rows({"a": 1}) == []


def test_detail_links_are_the_city_links_then_the_county_links(
    world: dict[str, Any], su: psycopg.Connection, member: tuple[TestClient, int, str]
) -> None:
    c, _, _ = member
    lid = world["listings"]["main"]
    rid = stored_report(su, lid)
    su.execute((SEEDS / "city_links.sql").read_text(encoding="utf-8"))  # type: ignore[arg-type]
    ledger = one(su, "SELECT count(*) FROM jobs.request_log")
    links = get_detail(c, lid, rid).json()["links"]
    kinds = [(link["area"], link["kind"]) for link in links]
    assert ("ut-salt-lake-city", "permit_portal") in kinds and ("ut-salt-lake-city", "agendas") in kinds
    assert all(kind != "open_houses" for _, kind in kinds)
    city = [i for i, (area, _) in enumerate(kinds) if area == "ut-salt-lake-city"]
    other = [i for i, (area, _) in enumerate(kinds) if area != "ut-salt-lake-city"]
    assert not other or max(city) < min(other)
    portal = next(link for link in links if link["kind"] == "permit_portal")
    assert portal["url"].startswith("https://") and portal["verified"] is False
    assert portal["search_url"].startswith("https://")
    # The route sends no outbound request.
    assert one(su, "SELECT count(*) FROM jobs.request_log") == ledger
    su.execute("DELETE FROM core.city_link")


def test_detail_of_a_report_with_no_parcel_is_empty(
    world: dict[str, Any], su: psycopg.Connection, member: tuple[TestClient, int, str]
) -> None:
    c, _, _ = member
    lid = world["listings"]["other"]
    rid = stored_report(su, lid)
    data = get_detail(c, lid, rid).json()
    assert data["parcel"] is None and data["districts"] == [] and data["documents"] == []
    assert data["attributes"] == []


def test_detail_refuses_another_listing_a_hidden_listing_and_no_session(
    world: dict[str, Any], su: psycopg.Connection, member: tuple[TestClient, int, str]
) -> None:
    c, _, _ = member
    lid = world["listings"]["main"]
    rid = stored_report(su, lid)
    add_parcel(su, lid, rid)
    assert get_detail(c, world["listings"]["other"], rid).status_code == 404
    assert get_detail(c, lid, 987654321).status_code == 404
    anonymous = TestClient(c.app, base_url=str(c.base_url))
    assert get_detail(anonymous, lid, rid).status_code == 401
    su.execute("UPDATE core.listing SET hidden_at = now() WHERE id = %s", (lid,))
    try:
        assert get_detail(c, lid, rid).status_code == 404
    finally:
        su.execute("UPDATE core.listing SET hidden_at = NULL WHERE id = %s", (lid,))


def test_older_wide_report_shows_after_a_narrow_refresh(
    world: dict[str, Any], su: psycopg.Connection, member: tuple[TestClient, int, str]
) -> None:
    """Sequence: full report with 1 mile, refresh with 0.25 mile, request with 1 mile."""
    c, _, _ = member
    lid = world["listings"]["main"]
    done = "UPDATE core.listing_report SET state = 'done', started_at = now(), finished_at = now()"
    r = post(c, lid, radius_mi=1.0)
    assert r.status_code == 202, r.text
    wide = r.json()["report"]["report_id"]
    su.execute(done)
    r = post(c, lid, radius_mi=0.25, refresh=True)
    assert r.status_code == 202, r.text
    narrow = r.json()["report"]["report_id"]
    su.execute(done)
    # The newest finished report is the narrow report.
    data = c.get(f"/api/listings/{lid}/area-report").json()
    assert data["stored"]["report_id"] == narrow and data["stored"]["radius_mi"] == 0.25
    # The request with 1 mile creates no row. The older wide report covers it.
    r = post(c, lid, radius_mi=1.0)
    assert r.status_code == 200, r.text
    assert r.json()["created"] is False and r.json()["report"]["report_id"] == wide
    assert r.json()["report"]["state"] == "done"
    assert one(su, "SELECT count(*) FROM core.listing_report WHERE listing_id = %s", lid) == 2
    # The panel asks for the report of the POST answer. It gets the wide report with its lists.
    data = c.get(f"/api/listings/{lid}/area-report", params={"stored": wide}).json()
    assert data["stored"]["report_id"] == wide and data["stored"]["radius_mi"] == 1.0
    assert data["stored"]["items"] == [] and "sources" in data["stored"]
    assert data["current"]["report_id"] == narrow and data["current"]["items"] == []
    assert data["limits"]["refresh_available_at"] is not None


def test_stored_parameter_accepts_only_a_finished_report_of_the_listing(
    world: dict[str, Any], su: psycopg.Connection, member: tuple[TestClient, int, str]
) -> None:
    c, _, _ = member
    lid, other = world["listings"]["main"], world["listings"]["other"]
    rid = stored_report(su, lid)
    foreign = int(
        one(
            su,
            "INSERT INTO core.listing_report (listing_id, parts, trigger, requested_by, state, finished_at)"
            " VALUES (%s, ARRAY['parcel'], 'button', 'user:1', 'done', now()) RETURNING id",
            other,
        )
    )
    waiting = int(
        one(
            su,
            "INSERT INTO core.listing_report (listing_id, parts, trigger, requested_by, state)"
            " VALUES (%s, ARRAY['parcel'], 'button', 'user:1', 'queued_next_day') RETURNING id",
            lid,
        )
    )
    url = f"/api/listings/{lid}/area-report"
    # A report of another listing, an open report and an unknown report give the newest finished report.
    for value in (foreign, waiting, 987654321):
        data = c.get(url, params={"stored": value}).json()
        assert data["stored"]["report_id"] == rid, value
        assert data["current"]["report_id"] == waiting
    same = c.get(url, params={"stored": rid}).json()
    assert same["stored"]["report_id"] == rid and len(same["stored"]["items"]) == 3
    assert c.get(url, params={"stored": 0}).status_code == 422
    assert c.get(url, params={"stored": "x"}).status_code == 422

"""Unit tests of the layer catalog seed (work package AI-2, subsystem-area-intel.md section 11 row AI-2).

Acceptance checks of the row:
- Each layer of section 5 has a row. Each url ends with a numeric layer id.
- One metadata request for each row confirms each out_fields entry before the row becomes active.
  These unit tests compare each row with the metadata that the AI-2 research read on 2026-11-14.
  test_gis_layer_check_db.py runs the full check through scout.egress against that metadata.
- No out_fields entry matches (?i)owner|own_|care_|applicant|contact|phone|e_?mail|mgr.
- Only slc_parcels has {*}, and it has a non-empty strip_fields.
- slc_petitions, slc_bldg_permits and mag_roadway have state stale.
- No row uses accela_Transportation, the SLC CIP layers or TIP_2026_2031_gdb.
- udot_projects has the 5 statuses of section 3.4 and the deny pins 18818 and 18819.
- itd_itip has 4 rows (layers 3 to 6).
- The parts of each row follow section 5.

These tests open no network connection.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from scout.egress.http import path_allowed
from scout.records import gis_layers_seed as seed
from scout.records.gis_layer_check import FAILED, NOT_CHECKED, PASSED, LayerSpec, compare_metadata

SCOUT_DIR = Path(__file__).resolve().parents[2]
MIGRATIONS = SCOUT_DIR / "db" / "migrations"
AREAS_SEED = SCOUT_DIR / "db" / "seeds" / "areas.sql"
METADATA = Path(__file__).parent / "fixtures" / "gis_layer_metadata_2026-11-14.json"

# The exact pattern of the acceptance check.
OWNER_RE = re.compile(r"(?i)owner|own_|care_|applicant|contact|phone|e_?mail|mgr")

# Section 5 rows with a layer in the catalog. A2 and A3 are the statewide JSON feeds of AI-7.
DESIGN_REFS = {f"P{i}" for i in range(1, 16)} | {f"A{i}" for i in range(1, 26)} - {"A2", "A3"}
# The keys of section 5. A row with more than one layer uses the key as a prefix.
DESIGN_KEYS = {
    "P1": "slco_parcels", "P2": "slco_legal", "P3": "slco_zones", "P4": "ugrc_lir_slco",
    "P5": "ugrc_tax_entities", "P6": "slc_parcels", "P7": "lehi_parcels", "P8": "ugrc_lir_utah",
    "P9": "lehi_zoning", "P10": "lehi_general_plan", "P11": "lehi_subdivisions", "P12": "ada_parcels",
    "P13": "ada_subdivisions", "P14": "ada_school_zones", "P15": "ada_districts",
    "A1": "udot_projects", "A4": "slc_closures", "A5": "lehi_closures", "A6": "lehi_encroachments",
    "A7": "achd_rita", "A8": "achd_fyp", "A9": "itd_itip", "A10": "compass_entitlements",
    "A11": "compass_tip", "A12": "boise_tracker", "A13": "boise_hi_permits", "A14": "boise_flu",
    "A15": "slc_petitions",
    "A16": "slc_bldg_permits", "A17": "wfrc_rtp_roads", "A18": "wfrc_rtp_transit", "A19": "wfrc_tip",
    "A20": "wfrc_flu", "A21": "mag_roadway", "A22": "draper_dev", "A23": "southjordan_cip",
    "A24": "millcreek_cip", "A25": "ada_city_flu",
}  # fmt: skip


@pytest.fixture(scope="module")
def catalog() -> seed.Catalog:
    return seed.load_catalog()


@pytest.fixture(scope="module")
def raw_doc() -> dict[str, Any]:
    return yaml.safe_load(seed.DATA_FILE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def metadata() -> dict[str, Any]:
    return json.loads(METADATA.read_text(encoding="utf-8"))["layers"]


def _spec(layer: seed.Layer) -> LayerSpec:
    return LayerSpec(
        key=layer.key,
        provider_key=layer.provider,
        url=layer.url,
        geometry_type=layer.geometry,
        out_fields=layer.out_fields,
        strip_fields=layer.strip_fields,
        field_map=layer.field_map,
        group_field=layer.group_field,
        planned_state=layer.state,
    )


# The seed file ----------------------------------------------------------------------------------------------


def test_seed_file_is_up_to_date(catalog: seed.Catalog) -> None:
    assert seed.SEED_FILE.read_text(encoding="utf-8") == seed.build_seed_sql(catalog), (
        "Run: cd scout && uv run python -m scout.records.gis_layers_seed"
    )


def test_seed_check_option() -> None:
    assert seed.main(["--check"]) == 0


def test_seed_inserts_each_layer_off(catalog: seed.Catalog) -> None:
    text = seed.build_seed_sql(catalog)
    assert text.count(f"'{seed.WAITING_NOTE}')") == len(catalog.layers)
    assert "ON CONFLICT (key) DO UPDATE SET" in text
    # The seed never sets fields_checked_at. Only the metadata check sets it.
    assert "fields_checked_at =" not in text.replace("t.fields_checked_at IS NOT NULL", "")
    assert "DELETE" not in text


# Rows of section 5 ------------------------------------------------------------------------------------------


def test_each_layer_of_section_5_has_a_row(catalog: seed.Catalog) -> None:
    refs = {layer.design_ref for layer in catalog.layers}
    assert refs == DESIGN_REFS
    for layer in catalog.layers:
        key = DESIGN_KEYS[layer.design_ref]
        assert layer.key == key or layer.key.startswith(key + "_"), (layer.key, layer.design_ref)
    assert len(catalog.layers) == 51


def test_each_url_ends_with_a_numeric_layer_id(catalog: seed.Catalog) -> None:
    for layer in catalog.layers:
        assert re.search(r"/(MapServer|FeatureServer)/[0-9]+$", layer.url), layer.url
        assert layer.url.startswith("https://")


def test_no_out_fields_entry_is_a_personal_field(catalog: seed.Catalog, raw_doc: dict[str, Any]) -> None:
    for entry in raw_doc["layers"]:
        for name in entry["out_fields"]:
            assert not OWNER_RE.search(name), (entry["key"], name)
    for layer in catalog.layers:
        for name in seed.field_map_sources(layer.field_map):
            assert not OWNER_RE.search(name), (layer.key, name)


def test_staff_fields_found_by_the_research_are_not_requested(catalog: seed.Catalog) -> None:
    # Field names of person data that the acceptance pattern does not catch.
    staff = {"PrjMjr", "INSPECTOR", "Inspector", "Project_Manager", "Project_Inspector", "Project_Engineer",
             "project_manager", "design_engineer", "cnslt_resident_engineer", "udot_resident_engineer",
             "Creator", "Editor", "created_user", "last_edited_user", "author", "Applicant", "Owner",
             "DeveloperID", "EngineerID", "mailto", "sponsor_name", "Project_Owner"}  # fmt: skip
    for layer in catalog.layers:
        assert not staff & set(layer.out_fields), layer.key


def test_only_slc_parcels_has_the_wildcard(catalog: seed.Catalog) -> None:
    wildcard = [layer for layer in catalog.layers if "*" in layer.out_fields]
    assert [layer.key for layer in wildcard] == ["slc_parcels"]
    assert wildcard[0].out_fields == ("*",)
    assert wildcard[0].strip_fields
    assert all(not layer.strip_fields for layer in catalog.layers if layer.key != "slc_parcels")


def test_stale_layers(catalog: seed.Catalog) -> None:
    stale = {layer.key for layer in catalog.layers if layer.state == "stale"}
    assert stale == {"slc_petitions", "slc_bldg_permits", "mag_roadway"}
    assert all(layer.state == "active" for layer in catalog.layers if layer.key not in stale)
    for key in stale:
        assert catalog.layer(key).state_note


def test_no_row_uses_the_off_layers(catalog: seed.Catalog) -> None:
    for layer in catalog.layers:
        for name in (
            "accela_Transportation",
            "dot_cip_source",
            "CIP_Projects_2020_2022",
            "TIP_2026_2031_gdb",
        ):
            assert name.lower() not in layer.url.lower(), (layer.key, name)


def test_udot_statuses_and_deny_pins(catalog: seed.Catalog) -> None:
    udot = catalog.layer("udot_projects")
    assert udot.where_filter is not None
    statuses = set(re.findall(r"'([^']+)'", udot.where_filter))
    assert statuses == {"Under Construction", "Advertised", "Awarded", "Active", "STIP"}
    assert udot.where_filter.startswith("pin_stat_nm IN (")
    assert {"18818", "18819"} <= set(udot.deny_ids)
    assert udot.group_field == "pin"


def test_itd_itip_has_4_rows_for_layers_3_to_6(catalog: seed.Catalog) -> None:
    itip = [layer for layer in catalog.layers if layer.key.startswith("itd_itip")]
    assert len(itip) == 4
    assert sorted(layer.layer_id for layer in itip) == [3, 4, 5, 6]
    assert {layer.url.rsplit("/", 1)[0] for layer in itip} == {
        "https://gisp.itd.idaho.gov/server/rest/services/GDWarehouse/Capital_Projects/FeatureServer"
    }


def test_parts_follow_section_5(catalog: seed.Catalog) -> None:
    for layer in catalog.layers:
        parts, ref = set(layer.parts), layer.design_ref
        if ref in ("P10", "A14", "A20", "A25"):
            assert parts == {"parcel", "plan"}, layer.key
        elif ref in ("P1", "P7", "P12"):
            assert parts == {"parcel", "house_permit"}, layer.key
        elif ref == "P8":
            # The Lehi fallback serves the parts of lehi_parcels.
            assert parts == {"parcel", "house_permit"} and layer.fallback_for == "lehi_parcels"
        elif ref.startswith("P"):
            assert parts == {"parcel"}, layer.key
        elif ref in ("A13", "A16"):
            assert parts == {"house_permit", "activity"}, layer.key
        else:
            assert parts in ({"activity"}, {"plan"}), layer.key
    assert [layer.key for layer in catalog.layers if layer.fallback_for] == ["ugrc_lir_utah"]


def test_point_layers_query_the_point(catalog: seed.Catalog) -> None:
    # Design section 3.3: future land use, zoning, parcel and district layers query the exact point only.
    for layer in catalog.layers:
        if layer.item_kind in ("future_land_use", "zoning", "subdivision") or layer.item_table in (
            "parcel_district",
            "parcel_document",
        ):
            assert layer.query_mode == "point", layer.key
        if layer.item_table == "parcel" and layer.item_kind == "parcel":
            assert layer.query_mode == "apn", layer.key


def test_area_slugs_exist_in_the_area_seed(catalog: seed.Catalog) -> None:
    areas = AREAS_SEED.read_text(encoding="utf-8")
    for layer in catalog.layers:
        for slug in layer.areas:
            assert f"'{slug}'" in areas, (layer.key, slug)


def test_salt_lake_city_and_lehi_layer_sets(catalog: seed.Catalog) -> None:
    """The area slugs give the layer lists of design section 8.3 (A2 is the optional key of AI-7)."""
    slc_areas = {"ut-salt-lake-county", "ut-salt-lake-city"}
    slc = {
        layer.design_ref
        for layer in catalog.layers
        if set(layer.areas) & slc_areas and layer.fallback_for is None
    }
    assert slc == {"P1", "P2", "P3", "P4", "P5", "P6", "A1", "A4", "A15", "A16", "A17", "A18", "A19", "A20"}
    slc_layers = [
        layer for layer in catalog.layers if set(layer.areas) & slc_areas and layer.fallback_for is None
    ]
    assert len(slc_layers) == 16
    lehi = [layer for layer in catalog.layers if "ut-lehi" in layer.areas and layer.fallback_for is None]
    assert sorted(layer.design_ref for layer in lehi) == sorted(
        ["P7", "P9", "P10", "P11", "P5", "A1", "A5", "A6", "A21"]
    )


# Providers and sources ------------------------------------------------------------------------------------

_PROVIDER_ROW_RE = re.compile(
    r"\('(?P<key>[a-z0-9-]+)',\s*'[^']*',\s*'open_data',\s*ARRAY\[(?P<hosts>[^\]]*)\],\s*ARRAY\[(?P<prefixes>[^\]]*)\]"
)


def _migration_providers() -> dict[str, tuple[list[str], list[str]]]:
    providers: dict[str, tuple[list[str], list[str]]] = {}
    for path in sorted(MIGRATIONS.glob("*.sql")):
        up = path.read_text(encoding="utf-8").split("-- migrate:down")[0]
        for m in _PROVIDER_ROW_RE.finditer(up):
            providers[m.group("key")] = (
                re.findall(r"'([^']+)'", m.group("hosts")),
                re.findall(r"'([^']+)'", m.group("prefixes")),
            )
    return providers


def test_each_url_passes_the_provider_allowlist(catalog: seed.Catalog) -> None:
    providers = _migration_providers()
    for layer in catalog.layers:
        assert layer.provider in providers, (layer.key, layer.provider)
        hosts, prefixes = providers[layer.provider]
        assert layer.host in hosts, layer.key
        path = layer.url.split(layer.host, 1)[1]
        assert path_allowed(prefixes, layer.host, path), layer.key
    for source in catalog.sources:
        assert source.provider in providers, source.slug


def test_each_source_exists(catalog: seed.Catalog) -> None:
    migrations = "\n".join(p.read_text(encoding="utf-8") for p in sorted(MIGRATIONS.glob("*.sql")))
    for slug in seed.EXTERNAL_SOURCES:
        assert f"('{slug}'," in migrations, slug
    slugs = {s.slug for s in catalog.sources} | seed.EXTERNAL_SOURCES
    assert {layer.source for layer in catalog.layers} <= slugs


# Metadata of the research check -----------------------------------------------------------------------------


def test_each_row_matches_the_research_metadata(catalog: seed.Catalog, metadata: dict[str, Any]) -> None:
    assert set(metadata) == {layer.url for layer in catalog.layers}
    for layer in catalog.layers:
        outcome = compare_metadata(_spec(layer), metadata[layer.url])
        assert outcome.result == PASSED, (layer.key, outcome.note)


def test_wildcard_layer_strips_each_personal_field(catalog: seed.Catalog, metadata: dict[str, Any]) -> None:
    layer = catalog.layer("slc_parcels")
    names = [f["name"] for f in metadata[layer.url]["fields"]]
    personal = [n for n in names if seed.PERSONAL_FIELD_RE.search(n)]
    assert {"OWN_NAME", "OWN_ADDR", "CAREOF_ATTN_NAME", "MULTI_NAMES"} <= set(personal)
    spec = _spec(layer)
    assert compare_metadata(spec, metadata[layer.url]).result == PASSED
    narrow = LayerSpec(**{**spec.__dict__, "strip_fields": ("OWN_*",)})
    outcome = compare_metadata(narrow, metadata[layer.url])
    assert outcome.result == FAILED and "CAREOF_ATTN_NAME" in outcome.note


def _meta(fields: list[str], **extra: Any) -> dict[str, Any]:
    return {"id": 1, "geometryType": "esriGeometryPolygon", "fields": [{"name": f} for f in fields], **extra}


SPEC = LayerSpec(
    key="t_layer",
    provider_key="t",
    url="https://gis.example.org/arcgis/rest/services/T/FeatureServer/1",
    geometry_type="polygon",
    out_fields=("A", "B"),
    strip_fields=(),
    field_map={"external_id": "A", "title": {"join": ["B", "C"], "sep": " "}},
    group_field="G",
    planned_state="active",
)


def test_compare_metadata_cases() -> None:
    assert compare_metadata(SPEC, _meta(["A", "B", "C", "G"])).result == PASSED
    missing = compare_metadata(SPEC, _meta(["A", "b", "C"]))
    assert (
        missing.result == FAILED
        and "B" in missing.note
        and "G" in missing.note
        and "the layer has b" in missing.note
    )
    assert compare_metadata(SPEC, _meta(["A", "B", "C", "G"], id=2)).result == FAILED
    assert (
        compare_metadata(SPEC, _meta(["A", "B", "C", "G"], geometryType="esriGeometryPoint")).result == FAILED
    )
    assert compare_metadata(SPEC, {"error": {"code": 400, "message": "Invalid URL"}}).result == FAILED
    assert compare_metadata(SPEC, {"error": {"code": 500, "message": "Busy"}}).result == NOT_CHECKED
    assert compare_metadata(SPEC, {"currentVersion": 11.3, "services": []}).result == FAILED
    assert compare_metadata(SPEC, ["not", "an", "object"]).result == FAILED


# Validator ------------------------------------------------------------------------------------------------


def _bad(raw_doc: dict[str, Any], key: str, **changes: Any) -> str:
    doc = copy.deepcopy(raw_doc)
    entry = next(e for e in doc["layers"] if e["key"] == key)
    for name, value in changes.items():
        if value is None:
            entry.pop(name, None)
        else:
            entry[name] = value
    with pytest.raises(seed.SeedError) as info:
        seed.parse_catalog(doc)
    return str(info.value)


def test_validator_refuses_bad_rows(raw_doc: dict[str, Any]) -> None:
    assert "personal" in _bad(raw_doc, "lehi_parcels", out_fields=["PARCELID", "OWNER_NAME"])
    assert "personal" in _bad(raw_doc, "achd_fyp_intersections", out_fields=["ProjectID", "PrjMjr"])
    assert "strip_fields" in _bad(raw_doc, "slc_parcels", strip_fields=None)
    assert "wildcard" in _bad(raw_doc, "slc_closures", out_fields=["*", "PermitNumber"])
    assert "layer id" in _bad(
        raw_doc, "slc_closures", url="https://maps.slc.gov/server/rest/services/X/MapServer"
    )
    assert "deny list" in _bad(
        raw_doc, "slc_closures", url="https://www.zillow.com/arcgis/rest/services/X/MapServer/1"
    )
    assert "https" in _bad(
        raw_doc, "slc_closures", url="http://maps.slc.gov/server/rest/services/X/MapServer/1"
    )
    assert "not in out_fields" in _bad(
        raw_doc, "slc_closures", field_map={"external_id": "X", "title": "StAddr"}
    )
    assert "does not have" in _bad(
        raw_doc, "slc_closures", field_map={"external_id": "PermitNumber", "foo": "StAddr"}
    )
    assert "must fill" in _bad(raw_doc, "slc_closures", field_map={"external_id": "PermitNumber"})
    assert "AI-7" in _bad(raw_doc, "slc_closures", query_mode="statewide_cache")
    assert "item kind" in _bad(raw_doc, "slc_closures", item_kind="weather")
    assert "one short expression" in _bad(raw_doc, "udot_projects", where_filter="1=1; DROP TABLE x")
    assert "fallback_for" in _bad(raw_doc, "ugrc_lir_utah", fallback_for="ugrc_lir_utah")
    doc = copy.deepcopy(raw_doc)
    doc["layers"].append(copy.deepcopy(doc["layers"][0]))
    with pytest.raises(seed.SeedError, match="two times"):
        seed.parse_catalog(doc)

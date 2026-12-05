"""Unit tests of the hazard flags and the Idaho hazard catalog (work package PC-5). No database, no network.

The database tests are in tests/records/test_hazards_db.py.
Acceptance checks of subsystem-property-context.md section 10, row PC-5, that these tests cover:
- The Idaho import step has the Ada County and Boise WUI layers, the FEMA National Risk Index tract table
  (v1.20) and the USGS Quaternary faults. The seed records each service URL.
- An empty NFHL result gives "unknown", not "X".
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from scout.connectors import ref_layers as rl
from scout.connectors import ref_layers_idaho as idh
from scout.connectors import ref_layers_utah as ut
from scout.ingest.registry import get_connector
from scout.jobs.kinds import get_schedule_kind
from scout.records import hazards as hz

IDAHO = idh.load_idaho_catalog()
UTAH = rl.load_catalog()
MIGRATION = Path(__file__).resolve().parents[2] / "db" / "migrations" / "0430_pc_5_hazards.sql"

# Source ids for the fact fixtures.
FEMA, FEMA_ADA, UGS, UGRC, FFSL, ADA, BOISE, NRI, USGS, PARCEL = range(1, 11)


def facts(
    *,
    covered: dict[str, int] | None = None,
    inside: list[hz.InsideFeature] | None = None,
    fault: hz.FaultDistance | None = None,
    parcel_wui: str | None = None,
    parcel_source: int | None = None,
) -> hz.HazardFacts:
    return hz.HazardFacts(
        listing_id=7,
        covered=covered or {},
        inside=tuple(inside or ()),
        nearest_fault=fault,
        parcel_wui=parcel_wui,
        parcel_source_id=parcel_source,
    )


def flood(
    zone: str, sfha: str = "F", subtype: str | None = None, layer: str = ut.FLOOD_LAYER
) -> hz.InsideFeature:
    source = FEMA if layer == ut.FLOOD_LAYER else FEMA_ADA
    return hz.InsideFeature(layer, source, {"FLD_ZONE": zone, "SFHA_TF": sfha, "ZONE_SUBTY": subtype})


UTAH_COVERED = {
    ut.FLOOD_LAYER: FEMA,
    ut.FAULT_LAYER: UGS,
    ut.RUPTURE_LAYER: UGS,
    ut.LIQUEFACTION_LAYER: UGRC,
    ut.WUI_LAYER: FFSL,
}
IDAHO_COVERED = {
    idh.FLOOD_LAYER: FEMA_ADA,
    idh.ADA_WUI_LAYER: ADA,
    idh.BOISE_WUI_LAYER: BOISE,
    idh.NRI_TRACT_LAYER: NRI,
    idh.FAULT_LAYER: USGS,
}
NRI_ROW = {
    "TRACTFIPS": "16001000202",
    "NRI_VER": "December 2025",
    "RISK_RATNG": "Relatively Moderate",
    "WFIR_RISKR": "Relatively High",
}


# ---------------------------------------------------------------- Idaho catalog


def test_idaho_catalog_has_the_layers_of_the_design_row() -> None:
    keys = {layer.key: layer for layer in IDAHO.layers}
    assert set(keys) == {
        idh.FLOOD_LAYER,
        idh.ADA_WUI_LAYER,
        idh.BOISE_WUI_LAYER,
        idh.NRI_TRACT_LAYER,
        idh.FAULT_LAYER,
    }
    assert keys[idh.ADA_WUI_LAYER].url.endswith("/Wildland_Urban_Fire_Interface/FeatureServer/0")
    assert keys[idh.BOISE_WUI_LAYER].url.endswith("/WildlandUrbanInterface/FeatureServer/0")
    assert keys[idh.NRI_TRACT_LAYER].url.endswith("/National_Risk_Index_Census_Tracts/FeatureServer/0")
    assert (
        keys[idh.FAULT_LAYER].url
        == "https://earthquake.usgs.gov/arcgis/rest/services/haz/Qfaults/MapServer/8"
    )
    assert (
        keys[idh.FLOOD_LAYER].url == "https://hazards.fema.gov/arcgis/rest/services/public/NFHL/MapServer/28"
    )
    assert {layer.group for layer in IDAHO.layers} == {"hazard"}
    # The NRI layer keeps the tract id and the ratings that the hazard flags and PC-7 read.
    nri = keys[idh.NRI_TRACT_LAYER]
    assert nri.id_field == "TRACTFIPS"
    assert {"TRACTFIPS", "NRI_VER", "WFIR_RISKR", "RISK_RATNG"} <= set(nri.out_fields)
    assert "1.20" in nri.attribution and "Not endorsed by FEMA" in nri.attribution


def test_idaho_catalog_records_each_service_url_and_data_set_page() -> None:
    pages = idh.info_urls()
    assert set(pages) == {layer.key for layer in IDAHO.layers}
    assert (
        pages[idh.NRI_TRACT_LAYER] == "https://www.fema.gov/about/openfema/data-sets/national-risk-index-data"
    )
    assert pages[idh.FAULT_LAYER] == "https://www.usgs.gov/programs/earthquake-hazards/faults"
    for layer in IDAHO.layers:
        assert layer.url.startswith("https://")


def test_idaho_extent_covers_ada_county_only() -> None:
    west, south, east, north = IDAHO.extent
    # Ada County box from scout/data/areas/idaho-ada-county.geojson: -116.514 43.112 -115.975 43.807.
    assert west <= -116.514 and south <= 43.112 and east >= -115.975 and north >= 43.807
    assert east - west < 1.0 and north - south < 1.0
    # Nampa (Canyon County) is outside the box (OWNER-DECISIONS.md: Boise area only).
    assert not (west <= -116.563 <= east and south <= 43.540 <= north)
    for layer in IDAHO.layers:
        lw, ls, le, ln = layer.extent
        assert lw <= west and ls <= south and le >= east and ln >= north, layer.key
    # The Utah and Idaho boxes do not overlap. Thus one point has one flood layer at most.
    uw, us, ue, un = UTAH.extent
    assert ue < west or uw > east or un < south or us > north


def test_idaho_connectors_and_schedule_kinds_are_registered() -> None:
    sources = {layer.source for layer in IDAHO.layers}
    assert sources == {c.key for c in idh.IDAHO_CONNECTORS}
    for cls in idh.IDAHO_CONNECTORS:
        connector = get_connector(cls.key)
        assert connector.source_slug == connector.provider_key == cls.key
        assert [layer.key for layer in connector.layers_for_run({})] == [
            layer.key for layer in IDAHO.for_source(cls.key)
        ]
        # A connector of Idaho never imports a Utah layer.
        assert not ({layer.key for layer in connector.layers_for_run({})} & {u.key for u in UTAH.layers})
    for kind, connector_key in idh.SCHEDULE_KINDS.items():
        entry = get_schedule_kind(kind)
        assert entry is not None and entry.connector == connector_key
        # The REF-01 tests count the kinds with the prefix "ref_layers.". The Idaho kinds use another prefix.
        assert kind.startswith("ref_layers_idaho.")


def test_migration_allows_each_idaho_layer_path() -> None:
    text = MIGRATION.read_text(encoding="utf-8")
    for layer in IDAHO.layers:
        url = httpx.URL(layer.query_url)
        prefix = f"{url.host}{url.path.removesuffix('query')}"
        assert f"'{prefix}'" in text, layer.key
        assert f"'{layer.source}'" in text
    for kind in idh.SCHEDULE_KINDS:
        assert f"'{kind}'" in text


# ---------------------------------------------------------------- layer groups


def test_hazard_layer_groups_name_catalog_hazard_layers() -> None:
    by_key = {layer.key: layer for layer in (*UTAH.layers, *IDAHO.layers)}
    for key in hz.ALL_LAYERS:
        assert key in by_key, key
        assert by_key[key].group == "hazard", key
    for key in hz.POLYGON_LAYERS:
        assert by_key[key].geometry == "polygon", key
    for key in hz.FAULT_LAYERS:
        assert by_key[key].geometry == "line", key
    assert set(hz.FLOOD_LAYERS) == {ut.FLOOD_LAYER, idh.FLOOD_LAYER}
    assert set(hz.WUI_LAYERS) == {ut.WUI_LAYER, idh.ADA_WUI_LAYER, idh.BOISE_WUI_LAYER}


def test_sql_file_has_the_named_statements() -> None:
    statements = hz.load_statements()
    assert set(statements) == {"facts", "write", "stale"}
    assert "imported_at > c.hazards_at" in statements["stale"]
    assert "%(listing_ids)s" in statements["facts"]
    assert "hazards_at" in statements["write"]
    for column in hz.HAZARD_COLUMNS:
        assert column in statements["write"], column


# ---------------------------------------------------------------- flood


def test_nfhl_zone_x_point_gets_x() -> None:
    got = hz.decide(facts(covered=UTAH_COVERED, inside=[flood("X", "F", "AREA OF MINIMAL FLOOD HAZARD")]))
    assert (got.flood_zone, got.flood_sfha, got.flood_zone_subtype) == (
        "X",
        False,
        "AREA OF MINIMAL FLOOD HAZARD",
    )
    assert got.value_sources["flood_zone"] == FEMA


def test_empty_nfhl_result_gives_unknown_not_x() -> None:
    got = hz.decide(facts(covered=UTAH_COVERED, inside=[]))
    assert got.flood_zone == "unknown"
    assert got.flood_zone != "X"
    assert got.flood_sfha is None and got.flood_zone_subtype is None
    # The layer covers the point. The source of the "unknown" value is that layer.
    assert got.value_sources["flood_zone"] == FEMA


def test_point_outside_each_flood_layer_gives_unknown_with_no_source() -> None:
    got = hz.decide(facts(covered={}, inside=[]))
    assert got.flood_zone == "unknown"
    assert "flood_zone" not in got.value_sources


def test_special_flood_hazard_area_wins() -> None:
    got = hz.decide(
        facts(
            covered=UTAH_COVERED,
            inside=[flood("X", "F"), flood("AE", "T"), flood("0.2 PCT ANNUAL CHANCE", "F")],
        )
    )
    assert (got.flood_zone, got.flood_sfha) == ("AE", True)
    assert got.flood_zone == ut.pick_flood_zone([f.properties for f in [flood("X"), flood("AE", "T")]])[0]


def test_blank_flood_zone_is_ignored() -> None:
    got = hz.decide(facts(covered=UTAH_COVERED, inside=[flood("  ")]))
    assert got.flood_zone == "unknown"


def test_idaho_flood_layer_gives_the_idaho_source() -> None:
    got = hz.decide(facts(covered=IDAHO_COVERED, inside=[flood("X", layer=idh.FLOOD_LAYER)]))
    assert got.flood_zone == "X" and got.value_sources["flood_zone"] == FEMA_ADA


# ---------------------------------------------------------------- wildfire


def test_utah_point_inside_ffsl_boundary_gets_wui_true() -> None:
    got = hz.decide(facts(covered=UTAH_COVERED, inside=[hz.InsideFeature(ut.WUI_LAYER, FFSL, {"FID": 239})]))
    assert got.wui_flag is True and got.value_sources["wui_flag"] == FFSL


def test_covered_point_outside_each_wui_polygon_gets_false() -> None:
    assert hz.decide(facts(covered=UTAH_COVERED)).wui_flag is False
    assert hz.decide(facts(covered=IDAHO_COVERED)).wui_flag is False


def test_point_outside_each_wui_layer_gets_none() -> None:
    got = hz.decide(facts(covered={}))
    assert got.wui_flag is None and "wui_flag" not in got.value_sources


@pytest.mark.parametrize("only", [idh.BOISE_WUI_LAYER, idh.ADA_WUI_LAYER])
def test_one_idaho_wui_layer_with_no_polygon_gives_none_not_false(only: str) -> None:
    # Review finding: Ada County has two WUI layers with the same box. One layer alone cannot say "false".
    covered = {k: v for k, v in IDAHO_COVERED.items() if k not in hz.IDAHO_WUI_LAYERS or k == only}
    got = hz.decide(facts(covered=covered))
    assert got.wui_flag is None and "wui_flag" not in got.value_sources
    assert got.idaho is True and got.idaho_wildfire is None


def test_one_idaho_wui_layer_with_a_polygon_gives_true() -> None:
    covered = {k: v for k, v in IDAHO_COVERED.items() if k != idh.ADA_WUI_LAYER}
    inside = [hz.InsideFeature(idh.BOISE_WUI_LAYER, BOISE, {"AREA_NAME": "IR1"})]
    got = hz.decide(facts(covered=covered, inside=inside))
    assert got.wui_flag is True and got.value_sources["wui_flag"] == BOISE


def test_both_idaho_wui_layers_with_no_polygon_give_false_with_a_source() -> None:
    got = hz.decide(facts(covered=IDAHO_COVERED))
    assert got.wui_flag is False and got.value_sources["wui_flag"] in (ADA, BOISE)


def test_parcel_no_flag_does_not_set_false_when_one_idaho_wui_layer_covers_the_point() -> None:
    covered = {idh.BOISE_WUI_LAYER: BOISE}
    got = hz.decide(facts(covered=covered, parcel_wui="N", parcel_source=PARCEL))
    assert got.wui_flag is None and "wui_flag" not in got.value_sources


def test_wui_groups_hold_each_wui_layer_one_time() -> None:
    flat = [key for group in hz.WUI_GROUPS for key in group]
    assert sorted(flat) == sorted(hz.WUI_LAYERS) and len(set(flat)) == len(flat)
    assert set(hz.IDAHO_WUI_LAYERS) == {idh.ADA_WUI_LAYER, idh.BOISE_WUI_LAYER}


def test_boise_point_inside_the_city_wui_gets_true() -> None:
    got = hz.decide(
        facts(
            covered=IDAHO_COVERED, inside=[hz.InsideFeature(idh.BOISE_WUI_LAYER, BOISE, {"AREA_NAME": "IR1"})]
        )
    )
    assert got.wui_flag is True and got.value_sources["wui_flag"] == BOISE


def test_ada_county_wui_counts() -> None:
    got = hz.decide(
        facts(covered=IDAHO_COVERED, inside=[hz.InsideFeature(idh.ADA_WUI_LAYER, ADA, {"FID": 1})])
    )
    assert got.wui_flag is True and got.value_sources["wui_flag"] == ADA


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("Y", True),
        ("yes", True),
        (" TRUE ", True),
        ("1", True),
        ("N", False),
        ("No", False),
        ("false", False),
        ("0", False),
        ("", None),
        (None, None),
        ("maybe", None),
    ],
)
def test_parcel_wui_text(text: str | None, value: bool | None) -> None:
    assert hz.parcel_wui_value(text) is value


def test_slc_parcel_wui_flag_sets_true_outside_the_ffsl_boundary() -> None:
    got = hz.decide(facts(covered=UTAH_COVERED, parcel_wui="Y", parcel_source=PARCEL))
    assert got.wui_flag is True and got.value_sources["wui_flag"] == PARCEL


def test_slc_parcel_no_flag_does_not_clear_the_ffsl_boundary() -> None:
    inside = [hz.InsideFeature(ut.WUI_LAYER, FFSL, {"FID": 239})]
    got = hz.decide(facts(covered=UTAH_COVERED, inside=inside, parcel_wui="N", parcel_source=PARCEL))
    assert got.wui_flag is True and got.value_sources["wui_flag"] == FFSL


def test_slc_parcel_no_flag_gives_false_when_no_layer_covers_the_point() -> None:
    got = hz.decide(facts(covered={}, parcel_wui="N", parcel_source=PARCEL))
    assert got.wui_flag is False and got.value_sources["wui_flag"] == PARCEL


# ---------------------------------------------------------------- earthquake


def test_liquefaction_class_is_the_highest_class() -> None:
    inside = [
        hz.InsideFeature(ut.LIQUEFACTION_LAYER, UGRC, {"RelativeHazard": "M"}),
        hz.InsideFeature(ut.LIQUEFACTION_LAYER, UGRC, {"RelativeHazard": "H"}),
    ]
    got = hz.decide(facts(covered=UTAH_COVERED, inside=inside))
    assert got.liquefaction_class == "H" and got.value_sources["liquefaction_class"] == UGRC


def test_no_liquefaction_polygon_gives_none() -> None:
    got = hz.decide(facts(covered=UTAH_COVERED))
    assert got.liquefaction_class is None and "liquefaction_class" not in got.value_sources


def test_rupture_zone_flag() -> None:
    inside = [hz.InsideFeature(ut.RUPTURE_LAYER, UGS, {"OBJECTID": 121})]
    assert hz.decide(facts(covered=UTAH_COVERED, inside=inside)).fault_rupture_zone is True
    assert hz.decide(facts(covered=UTAH_COVERED)).fault_rupture_zone is False


def test_idaho_point_has_no_liquefaction_and_no_rupture_value() -> None:
    got = hz.decide(facts(covered=IDAHO_COVERED, fault=hz.FaultDistance(idh.FAULT_LAYER, USGS, 5321.4)))
    assert got.liquefaction_class is None and got.fault_rupture_zone is None
    assert got.fault_distance_m == pytest.approx(5321.4)
    assert got.value_sources["fault_distance_m"] == USGS


def test_negative_fault_distance_is_refused() -> None:
    with pytest.raises(ValueError):
        hz.decide(facts(covered=UTAH_COVERED, fault=hz.FaultDistance(ut.FAULT_LAYER, UGS, -1.0)))


# ---------------------------------------------------------------- National Risk Index


def test_boise_point_gets_the_tract_rating() -> None:
    inside = [hz.InsideFeature(idh.NRI_TRACT_LAYER, NRI, NRI_ROW)]
    got = hz.decide(facts(covered=IDAHO_COVERED, inside=inside))
    assert (got.nri_tract, got.nri_wildfire_rating, got.nri_risk_rating, got.nri_version) == (
        "16001000202",
        "Relatively High",
        "Relatively Moderate",
        "December 2025",
    )
    for column in ("nri_tract", "nri_wildfire_rating", "nri_risk_rating", "nri_version"):
        assert got.value_sources[column] == NRI


def test_unknown_rating_text_is_not_stored() -> None:
    row = {**NRI_ROW, "WFIR_RISKR": "Extreme", "TRACTFIPS": "16001-202"}
    got = hz.decide(facts(covered=IDAHO_COVERED, inside=[hz.InsideFeature(idh.NRI_TRACT_LAYER, NRI, row)]))
    assert got.nri_wildfire_rating is None and got.nri_tract is None
    assert got.nri_risk_rating == "Relatively Moderate"


def test_utah_point_has_no_tract_rating() -> None:
    got = hz.decide(facts(covered=UTAH_COVERED))
    assert got.nri_tract is None and got.nri_wildfire_rating is None


@pytest.mark.parametrize(
    ("rating", "high"),
    [
        ("Very High", True),
        ("Relatively High", True),
        ("Relatively Moderate", False),
        ("Relatively Low", False),
        ("Very Low", False),
        ("No Rating", None),
        ("Not Applicable", None),
        ("Insufficient Data", None),
        (None, None),
    ],
)
def test_nri_wildfire_high(rating: str | None, high: bool | None) -> None:
    # home-insurance.md 9.3: the Idaho factor applies at "Relatively High" or higher.
    assert hz.nri_wildfire_high(rating) is high


def test_idaho_wildfire_rule_for_pc_7() -> None:
    boise = hz.decide(
        facts(covered=IDAHO_COVERED, inside=[hz.InsideFeature(idh.NRI_TRACT_LAYER, NRI, NRI_ROW)])
    )
    assert boise.wui_flag is False and boise.idaho_wildfire is True
    low = hz.decide(
        facts(
            covered=IDAHO_COVERED,
            inside=[hz.InsideFeature(idh.NRI_TRACT_LAYER, NRI, {**NRI_ROW, "WFIR_RISKR": "Very Low"})],
        )
    )
    assert low.idaho_wildfire is False
    assert hz.decide(facts(covered=UTAH_COVERED)).idaho_wildfire is None


def test_value_sources_hold_only_hazard_columns() -> None:
    inside = [flood("X"), hz.InsideFeature(ut.WUI_LAYER, FFSL, {})]
    got = hz.decide(
        facts(covered=UTAH_COVERED, inside=inside, fault=hz.FaultDistance(ut.FAULT_LAYER, UGS, 10))
    )
    assert set(got.value_sources) <= set(hz.HAZARD_COLUMNS)
    assert all(isinstance(v, int) for v in got.value_sources.values())


def test_worker_imports_the_idaho_connectors() -> None:
    from scout.jobs.runtime import CONNECTOR_MODULES

    assert "scout.connectors.ref_layers_idaho" in CONNECTOR_MODULES


def test_worker_imports_the_hazard_job_and_its_schedule_kind() -> None:
    from scout.jobs import hazard_flags as job
    from scout.jobs.runtime import CONNECTOR_MODULES

    assert "scout.jobs.hazard_flags" in CONNECTOR_MODULES
    connector = get_connector(job.CONNECTOR_KEY)
    # No provider: the job sends no request, and the global pause does not stop it.
    assert connector.provider_key is None and connector.source_slug == "scout-hazards"
    entry = get_schedule_kind(job.SCHEDULE_KIND)
    assert entry is not None and entry.connector == job.CONNECTOR_KEY and not entry.reprocess
    up = MIGRATION.with_name("0431_pc_5_hazard_job.sql").read_text(encoding="utf-8")
    assert "('hazards.compute', NULL, NULL, '{}', interval '15 minutes', true)" in up

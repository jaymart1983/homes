"""Tests of the area seed (PLAN.md section 13.2, work package P0-04).

These tests need no database and no network. The database checks are in
scout/db/tests/p0_04_areas.sql. scout/ops/ci/migrations.sh runs them after it loads the seed.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from scout.core import areas_seed
from scout.core.areas_seed import RULE_AREAS, AreaSeedError, build_sql, load

SOURCES, AREAS = load()
BY_SLUG = {a.slug: a for a in AREAS}

SLCO_CITIES = {
    "ut-alta", "ut-bluffdale", "ut-brighton", "ut-cottonwood-heights", "ut-draper", "ut-herriman",
    "ut-holladay", "ut-magna", "ut-midvale", "ut-millcreek", "ut-murray", "ut-riverton",
    "ut-salt-lake-city", "ut-sandy", "ut-south-jordan", "ut-south-salt-lake", "ut-taylorsville",
    "ut-west-jordan", "ut-west-valley-city",
}  # fmt: skip
SLCO_TOWNSHIPS = {"ut-copperton", "ut-emigration-canyon", "ut-kearns", "ut-white-city"}
ADA_CITIES = {"id-boise", "id-eagle", "id-garden-city", "id-kuna", "id-meridian", "id-star"}


# Point-in-polygon on the GeoJSON coordinates (even-odd rule). The test points are far from each edge.
def _in_ring(lon: float, lat: float, ring: list[list[float]]) -> bool:
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def _contains(geometry: dict, lon: float, lat: float) -> bool:
    polys = geometry["coordinates"] if geometry["type"] == "MultiPolygon" else [geometry["coordinates"]]
    for rings in polys:
        if _in_ring(lon, lat, rings[0]) and not any(_in_ring(lon, lat, hole) for hole in rings[1:]):
            return True
    return False


def _areas_at(lon: float, lat: float, *, collect_only: bool = False) -> set[str]:
    return {a.slug for a in AREAS if (a.collect or not collect_only) and _contains(a.geometry, lon, lat)}


def test_seed_file_is_up_to_date():
    assert areas_seed.main(["--check"]) == 0


def test_required_areas_exist():
    assert {"ut-salt-lake-county", "ut-lehi", "id-ada-county"} <= BY_SLUG.keys()
    assert {"id-boise-southeast", "id-boise-barber-valley"} <= BY_SLUG.keys()
    for slug in SLCO_CITIES:
        assert (BY_SLUG[slug].kind, BY_SLUG[slug].parent) == ("city", "ut-salt-lake-county"), slug
    for slug in SLCO_TOWNSHIPS:
        assert (BY_SLUG[slug].kind, BY_SLUG[slug].parent) == ("township", "ut-salt-lake-county"), slug
    for slug in ADA_CITIES:
        a = BY_SLUG[slug]
        assert (a.kind, a.parent, a.region) == ("city", "id-ada-county", "boise"), slug
    # The planning areas include unincorporated land outside the Boise city limits.
    # Thus their parent is Ada County, not Boise.
    assert BY_SLUG["id-boise-southeast"].parent == "id-ada-county"
    assert BY_SLUG["id-boise-barber-valley"].parent == "id-ada-county"
    assert len(AREAS) == 34


def test_collect_only_on_two_areas():
    # Owner, 2026-11-20: Salt Lake County and Lehi only. Ada County is no collection area.
    assert {a.slug for a in AREAS if a.collect} == {"ut-salt-lake-county", "ut-lehi"}


def test_no_davis_or_weber_county():
    for a in AREAS:
        assert not re.search(r"davis|weber", f"{a.slug} {a.name}", re.IGNORECASE), a.slug
    for r in RULE_AREAS:
        assert not re.search(r"davis|weber", f"{r.slug} {r.name}", re.IGNORECASE), r.slug


def test_four_rule_areas():
    got = {r.slug: r.block_m for r in RULE_AREAS}
    assert got == {
        "ut-rule-salt-lake-city": 240,
        "ut-rule-salt-lake-county-other": 150,
        "ut-rule-lehi": 150,
        "id-rule-ada-county": 120,
    }
    sql = build_sql(SOURCES, AREAS)
    assert sql.count("'group'") == 4


@pytest.mark.parametrize(
    ("label", "lon", "lat", "want"),
    [
        ("slco-unincorporated-canyon", -111.7100, 40.6250, "ut-salt-lake-county"),
        ("slco-unincorporated-mine", -112.1500, 40.5200, "ut-salt-lake-county"),
        ("meridian", -116.3915, 43.6121, None),
        ("eagle", -116.3540, 43.6955, None),
        ("kuna", -116.4201, 43.4918, None),
        ("lehi", -111.8508, 40.3916, "ut-lehi"),
        ("saratoga-springs", -111.9047, 40.3491, None),
    ],
)
def test_points_in_collection_areas(label, lon, lat, want):
    got = _areas_at(lon, lat, collect_only=True)
    assert got == ({want} if want else set()), label


def test_unincorporated_points_are_in_no_city():
    for lon, lat in [(-111.7100, 40.6250), (-112.1500, 40.5200)]:
        assert _areas_at(lon, lat) == {"ut-salt-lake-county"}


def test_city_points():
    assert "id-meridian" in _areas_at(-116.3915, 43.6121)
    assert "id-eagle" in _areas_at(-116.3540, 43.6955)
    assert "id-kuna" in _areas_at(-116.4201, 43.4918)
    assert "id-boise-southeast" in _areas_at(-116.1500, 43.5650)
    assert "id-boise-barber-valley" in _areas_at(-116.1044, 43.5607)


def test_seed_sql_needs_no_network():
    sql = areas_seed.SEED_FILE.read_text(encoding="utf-8")
    code = "\n".join(line for line in sql.splitlines() if not line.startswith("--"))
    banned_patterns = (
        r"\bCOPY\b",
        r"\bPROGRAM\b",
        r"\bdblink",
        r"\bhttp",
        r"lo_import",
        r"pg_read_file",
        r"^\\",
    )
    for banned in banned_patterns:
        assert not re.search(banned, code, re.IGNORECASE | re.MULTILINE), banned
    assert code.lstrip().startswith("BEGIN;")
    assert code.rstrip().endswith("COMMIT;")


def _write(tmp: Path, name: str, features: list[dict], source_slug: str = "ugrc") -> None:
    doc = {
        "type": "FeatureCollection",
        "source": {"slug": source_slug, "name": "Test", "kind": "file", "licence": None, "attribution": None},
        "features": features,
    }
    (tmp / name).write_text(json.dumps(doc), encoding="utf-8")


def _feature(slug: str, parent: str | None = None, **extra) -> dict:
    props = {"slug": slug, "name": slug, "kind": "city", "region": "utah", "parent": parent, "collect": False}
    props["external_id"] = None
    props.update(extra)
    square = [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]
    return {"type": "Feature", "properties": props, "geometry": {"type": "Polygon", "coordinates": square}}


def _base(tmp: Path) -> list[dict]:
    return [_feature(s) for s in ("ut-salt-lake-county", "ut-salt-lake-city", "ut-lehi", "id-ada-county")]


def test_loader_refuses_a_duplicate_slug(tmp_path):
    _write(tmp_path, "a.geojson", _base(tmp_path))
    _write(tmp_path, "b.geojson", [_feature("ut-lehi")])
    with pytest.raises(AreaSeedError, match="two times"):
        load(tmp_path)


def test_loader_refuses_a_missing_parent(tmp_path):
    _write(tmp_path, "a.geojson", [*_base(tmp_path), _feature("ut-x", parent="ut-nowhere")])
    with pytest.raises(AreaSeedError, match="does not exist"):
        load(tmp_path)


def test_loader_refuses_a_bad_slug_and_kind(tmp_path):
    _write(tmp_path, "a.geojson", [*_base(tmp_path), _feature("Bad Slug")])
    with pytest.raises(AreaSeedError, match="not valid"):
        load(tmp_path)
    _write(tmp_path, "a.geojson", [*_base(tmp_path), _feature("ut-x", kind="group")])
    with pytest.raises(AreaSeedError, match="group"):
        load(tmp_path)


def test_loader_needs_the_rule_area_bases(tmp_path):
    _write(tmp_path, "a.geojson", [_feature("ut-salt-lake-county")])
    with pytest.raises(AreaSeedError, match="rule area"):
        load(tmp_path)


def test_sql_quotes_text(tmp_path):
    _write(tmp_path, "a.geojson", [*_base(tmp_path), _feature("ut-x", name="O'Brien")])
    sql = build_sql(*load(tmp_path))
    assert "'O''Brien'" in sql

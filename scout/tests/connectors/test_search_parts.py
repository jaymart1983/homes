"""Tests of the search parts (subsystem-listings.md section 5.1, work package L1c).

These tests need no database and no network. The database checks (exact gap and overlap checks with
PostGIS) are in scout/db/tests/l1c_search_parts.sql. scout/ops/ci/migrations.sh runs them.
The database tests of the seed rules (switches, old tiles, cover and overlap check) are in
scout/tests/egress/test_l1c_search_parts_db.py. scout/ops/ci/egress.sh runs them.

The test with the real test coordinates runs only when the gitignored folder .realtyapi-samples/
exists. CI does not have it. The other tests use synthetic points.
"""

from __future__ import annotations

import json
import random
import re
from pathlib import Path

import pytest

from scout.connectors import search_parts as sp
from scout.connectors.search_parts import (
    BBox,
    PlannedPart,
    SearchPart,
    SearchPartError,
    box_touches_rings,
    is_full,
    load_plan,
    load_sample_points,
    make_plan,
    search_request,
    split_box,
    tile_box,
)

SAMPLES = Path(__file__).resolve().parents[3] / ".realtyapi-samples"
PLAN = load_plan()
AREAS = sp.area_geometries()


def _grid_points(box: BBox, n: int) -> list[tuple[float, float]]:
    out = []
    for i in range(n + 1):
        for j in range(n + 1):
            out.append(
                (
                    box.west + (box.east - box.west) * i / n,
                    box.south + (box.north - box.south) * j / n,
                )
            )
    return out


def _in_area(rings, p) -> bool:
    return any(sp.ring_contains(r, p) for r in rings)


# ------------------------------------------------------------------------------- plan file and seed


def test_seed_file_is_up_to_date():
    assert sp.main(["seed", "--check"]) == 0


def test_plan_has_parts_for_each_collection_area():
    # Owner, 2026-11-20: Salt Lake County and Lehi only. No Ada County part.
    assert set(sp.COLLECTION_AREAS) == {"ut-salt-lake-county", "ut-lehi"}
    assert not [p for p in PLAN.parts if p.area == "id-ada-county"]
    for area in sp.COLLECTION_AREAS:
        assert PLAN.polygon_parts(area), area
        locations = [p for p in PLAN.parts if p.area == area and p.kind == "location"]
        assert len(locations) == 1, area
        # The fallback parts are off until test T4 selects them.
        assert locations[0].enabled is False
        assert locations[0].location_name == sp.COLLECTION_AREAS[area]
    assert all(p.enabled for p in PLAN.polygon_parts())


def test_plan_part_count_fits_the_run_limit():
    # Design estimate: about 15 requests for one refresh (section 5.2). Each part is one request.
    assert 10 <= len(PLAN.polygon_parts()) <= 20


def test_each_tile_holds_fewer_than_800_test_rows():
    for p in PLAN.polygon_parts():
        assert p.test_rows is not None and p.test_rows < sp.ROW_LIMIT, p.label


def test_tiles_do_not_overlap():
    for area in sp.COLLECTION_AREAS:
        boxes = [p.bbox for p in PLAN.polygon_parts(area)]
        for i, a in enumerate(boxes):
            for b in boxes[i + 1 :]:
                assert not a.overlaps(b), area


def test_tiles_cover_each_area_polygon():
    # A sampled check. scout/db/tests/l1c_search_parts.sql makes the exact check with PostGIS.
    for area, geometry in AREAS.items():
        rings = sp.outer_rings(geometry)
        boxes = [p.bbox for p in PLAN.polygon_parts(area)]
        for ring in rings:
            for v in ring:
                assert any(b.contains(v) for b in boxes), (area, v)
        inside = [p for p in _grid_points(sp.rings_bbox(rings), 120) if _in_area(rings, p)]
        assert len(inside) > 500, area
        for p in inside:
            assert any(b.contains(p) for b in boxes), (area, p)


def test_plan_file_holds_no_listing_value():
    doc = json.loads(sp.PLAN_FILE.read_text(encoding="utf-8"))
    assert set(doc) == {"about", "provider_key", "basis", "settings", "parts"}
    allowed = {"label", "area", "kind", "bbox", "location_name", "test_rows", "enabled"}
    for part in doc["parts"]:
        assert set(part) <= allowed, part["label"]
    assert set(doc["basis"]) == {"sample", "unique_points"}
    text = sp.PLAN_FILE.read_text(encoding="utf-8")
    for banned in ("propertyId", "listingId", "mlsId", "http", "redfin.com", "photo", "address"):
        assert banned not in text, banned


def test_seed_sql_needs_no_network():
    sql = sp.SEED_FILE.read_text(encoding="utf-8")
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
    # One upsert writes each plan part. Each plan part is one row of the VALUES list.
    assert code.count("INSERT INTO jobs.search_part") == 1
    for part in PLAN.parts:
        assert len(re.findall(rf"^\s+\('{re.escape(part.label)}'(::text)?, ", code, re.M)) == 1, part.label
    assert f"v_count    constant int  := {len(PLAN.parts)};" in code
    # The seed keeps each switch, except for a new plan. The owner or the job owns the switch.
    assert "enabled = CASE WHEN v_new_plan THEN EXCLUDED.enabled ELSE p.enabled END" in code
    assert "last_rows" not in code


def test_seed_sql_turns_off_old_tiles_and_checks_the_cover():
    sql = sp.SEED_FILE.read_text(encoding="utf-8")
    code = "\n".join(line for line in sql.splitlines() if not line.startswith("--"))
    # Finding L1c-2: a new plan turns off each polygon part that is not in the plan.
    assert re.search(r"IF v_new_plan THEN\s+UPDATE jobs\.search_part s\s+SET enabled = false", code)
    assert "s.kind = 'polygon'" in code
    assert "s.label NOT IN (SELECT n.label FROM jsonb_to_recordset(v_plan)" in code
    # The seed checks the enabled polygon parts of each area: cover and overlap.
    assert "ST_Covers(ST_Union(p.g), a.geom::geometry)" in code
    assert f"IF r.overlap_m2 > {sp.OVERLAP_LIMIT_M2} THEN" in code
    assert code.count("RAISE EXCEPTION") == 3


@pytest.mark.skipif(not SAMPLES.is_dir(), reason="The local folder .realtyapi-samples/ is not present.")
def test_test_coordinates_give_fewer_than_800_rows_per_tile():
    points = load_sample_points(SAMPLES)
    assert len(points) == PLAN.basis["unique_points"]
    assert sp.verify_counts(PLAN, points) == []
    for p in PLAN.polygon_parts():
        assert sp.count_in(p.bbox, points) == p.test_rows, p.label


# ------------------------------------------------------------------------------- tiling


def _random_points(n: int, box: BBox, seed: int = 7) -> list[tuple[float, float]]:
    rnd = random.Random(seed)
    return [
        (round(rnd.uniform(box.west, box.east), 6), round(rnd.uniform(box.south, box.north), 6))
        for _ in range(n)
    ]


def test_tile_box_splits_until_each_tile_is_below_target():
    box = BBox(-112.2, 40.4, -111.6, 40.9)
    pts = _random_points(5000, box)
    # A dense cluster with equal coordinates, like the units of one condo building.
    pts += [(-111.9, 40.76)] * 150
    tiles = tile_box(box, pts, 700)
    assert all(sp.count_in(t, pts) < 700 for t in tiles)
    assert len(tiles) <= len(pts) // 700 + 3
    # The tiles do not overlap, and their areas add up to the box: the tiles are the box.
    for i, a in enumerate(tiles):
        for b in tiles[i + 1 :]:
            assert not a.overlaps(b)
    total = sum((t.east - t.west) * (t.north - t.south) for t in tiles)
    assert total == pytest.approx((box.east - box.west) * (box.north - box.south), rel=1e-9)
    # Each point is in a tile.
    assert all(any(t.contains(p) for t in tiles) for p in pts)


def test_tile_box_is_deterministic():
    box = BBox(-116.6, 43.2, -115.9, 43.9)
    pts = _random_points(3000, box, seed=3)
    assert tile_box(box, pts, 700) == tile_box(box, list(reversed(pts)), 700)


def test_tile_box_keeps_a_small_box():
    box = BBox(0.0, 0.0, 1.0, 1.0)
    assert tile_box(box, [(0.5, 0.5)] * 10, 700) == [box]


def test_split_box_cuts_between_points_on_the_longer_side():
    box = BBox(0.0, 0.0, 2.0, 1.0)  # wider than high
    pts = [(0.1, 0.5), (0.2, 0.5), (1.5, 0.5), (1.6, 0.5)]
    left, right = split_box(box, pts)
    assert left.east == right.west and 0.2 < left.east < 1.5
    assert (left.west, left.south, left.north) == (0.0, 0.0, 1.0)
    assert (right.east, right.south, right.north) == (2.0, 0.0, 1.0)


def test_split_box_moves_the_cut_past_equal_coordinates():
    box = BBox(0.0, 0.0, 1.0, 1.0)
    pts = [(0.1, 0.1), (0.5, 0.2), (0.5, 0.3), (0.5, 0.4), (0.9, 0.5)]
    left, right = split_box(box, pts)
    cut = left.east
    assert not any(p[0] == cut for p in pts)
    assert sp.count_in(left, pts) + sp.count_in(right, pts) == len(pts)


def test_split_box_refuses_points_with_one_coordinate():
    box = BBox(0.0, 0.0, 1.0, 1.0)
    with pytest.raises(SearchPartError, match="cannot be split"):
        split_box(box, [(0.5, 0.5)] * 5)
    with pytest.raises(SearchPartError, match="two points"):
        split_box(box, [(0.5, 0.5)])


def test_box_touches_rings():
    square = [[(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0), (0.0, 0.0)]]
    assert box_touches_rings(BBox(0.2, 0.2, 0.3, 0.3), square)  # inside the ring
    assert box_touches_rings(BBox(-1.0, -1.0, 2.0, 2.0), square)  # around the ring
    assert box_touches_rings(BBox(0.5, -1.0, 0.6, 2.0), square)  # crosses the ring, no vertex inside
    assert not box_touches_rings(BBox(1.5, 1.5, 2.0, 2.0), square)


def test_make_plan_drops_tiles_outside_the_area():
    # An L-shaped area. The top right corner of its box is outside the area.
    ell = {
        "type": "Polygon",
        "coordinates": [[[0, 0], [2, 0], [2, 1], [1, 1], [1, 2], [0, 2], [0, 0]]],
    }
    areas = {slug: ell for slug in sp.COLLECTION_AREAS}
    pts = _random_points(3000, BBox(0.0, 0.0, 2.0, 2.0), seed=11)
    plan = make_plan(areas, pts, target=200)
    tiles = [p.bbox for p in plan.polygon_parts("ut-lehi")]
    rings = sp.outer_rings(ell)
    assert all(box_touches_rings(t, rings) for t in tiles)
    # Some tiles lie fully in the empty corner (1, 1) to (2, 2), so the plan dropped them.
    assert any(t.west >= 1.0 and t.south >= 1.0 for t in tile_box(sp.rings_bbox(rings), pts, 200))
    assert not any(t.west > 1.0 and t.south > 1.0 for t in tiles)
    labels = [p.label for p in plan.parts]
    assert len(labels) == len(set(labels))
    assert "ut-lehi-t01" in labels and "ut-lehi-location" in labels


# ------------------------------------------------------------------------------- samples


def test_load_sample_points_reads_ids_and_coordinates_only(tmp_path):
    def row(pid, lat, lon):
        centroid = {"centroid": {"latitude": lat, "longitude": lon}}
        return {"homeData": {"propertyId": pid, "addressInfo": {"centroid": centroid}}}

    page1 = {"nextPage": True, "searchResults": [row("1", 40.5, -111.9), row("2", 40.6, -111.8)]}
    page2 = {
        "nextPage": False,
        "searchResults": [row("2", 40.6, -111.8), row("3", None, -111.7), {"homeData": {}}],
    }
    (tmp_path / "slco_p1.json").write_text(json.dumps(page1))
    (tmp_path / "slco_p2.json").write_text(json.dumps(page2))
    # Not a search page: the loader does not read it.
    (tmp_path / "r2.json").write_text(json.dumps({"searchResults": [row("9", 1.0, 1.0)]}))
    assert sorted(load_sample_points(tmp_path)) == [(-111.9, 40.5), (-111.8, 40.6)]


def test_load_sample_points_needs_search_pages(tmp_path):
    with pytest.raises(SearchPartError, match="No search page"):
        load_sample_points(tmp_path)


# ------------------------------------------------------------------------------- requests


def _ring():
    return [[-111.9, 40.4], [-111.8, 40.4], [-111.8, 40.5], [-111.9, 40.5], [-111.9, 40.4]]


def test_location_request_uses_the_measured_parameters():
    part = SearchPart(1, "realtyapi-redfin", 7, "location", {"locationName": "Lehi, UT"})
    req = search_request(part)
    assert req.path == "/search/bylocation"
    assert dict(req.params) == {
        "locationName": "Lehi, UT",
        "status": "Active_ComingSoon_UnderContract",
        "resultCount": 1000,
        "page": 1,
    }
    assert req.ring is None
    assert search_request(part, page=2).params["page"] == 2
    with pytest.raises(SearchPartError):
        search_request(part, page=0)


def test_polygon_request_carries_the_ring_longitude_first():
    part = SearchPart(2, "realtyapi-redfin", 7, "polygon", {"polygon": _ring()})
    req = search_request(part)
    assert req.path == "/search/bypolygon"
    assert req.params["resultCount"] == 1000 and req.params["status"] == "Active_ComingSoon_UnderContract"
    assert req.ring is not None and req.ring[0] == (-111.9, 40.4) and req.ring[0] == req.ring[-1]


def test_search_part_refuses_a_bad_query():
    with pytest.raises(SearchPartError, match="not closed"):
        SearchPart(3, "realtyapi-redfin", 7, "polygon", {"polygon": _ring()[:-1] + [[-111.7, 40.4]]})
    swapped = [[lat, lon] for lon, lat in _ring()]
    with pytest.raises(SearchPartError, match="longitude, latitude"):
        SearchPart(3, "realtyapi-redfin", 7, "polygon", {"polygon": swapped})
    with pytest.raises(SearchPartError, match="no polygon ring"):
        SearchPart(3, "realtyapi-redfin", 7, "polygon", {"locationName": "Lehi, UT"})
    with pytest.raises(SearchPartError, match="no locationName"):
        SearchPart(3, "realtyapi-redfin", 7, "location", {"locationName": " "})
    with pytest.raises(SearchPartError, match="unknown kind"):
        SearchPart(3, "realtyapi-redfin", 7, "circle", {})


def test_search_part_from_row():
    row = {
        "id": 5,
        "provider_key": "realtyapi-redfin",
        "area_id": 9,
        "kind": "polygon",
        "query": {"polygon": _ring()},
        "last_rows": 640,
        "enabled": True,
        "label": "ut-lehi-t01",
    }
    part = SearchPart.from_row(row)
    assert (part.id, part.area_id, part.last_rows, part.label) == (5, 9, 640, "ut-lehi-t01")
    assert part.ring()[1] == (-111.8, 40.4)


@pytest.mark.parametrize(
    ("rows", "next_page", "full"),
    [(0, False, False), (899, False, False), (900, False, True), (120, True, True), (1000, False, True)],
)
def test_is_full(rows, next_page, full):
    assert is_full(rows, next_page) is full


# ------------------------------------------------------------------------------- plan file checks


def test_planned_part_refuses_bad_values():
    box = BBox(0.0, 0.0, 1.0, 1.0)
    with pytest.raises(SearchPartError, match="label"):
        PlannedPart("Bad Label", "ut-lehi", "polygon", True, bbox=box)
    with pytest.raises(SearchPartError, match="unknown area"):
        PlannedPart("x-t01", "ut-davis-county", "polygon", True, bbox=box)
    with pytest.raises(SearchPartError, match="needs a bbox"):
        PlannedPart("x-t01", "ut-lehi", "polygon", True)
    with pytest.raises(SearchPartError, match="location name"):
        PlannedPart("x-location", "ut-lehi", "location", False)
    with pytest.raises(SearchPartError, match="not valid"):
        BBox(1.0, 0.0, 0.0, 1.0)


def test_load_plan_refuses_overlapping_tiles(tmp_path):
    doc = json.loads(sp.PLAN_FILE.read_text(encoding="utf-8"))
    first = next(p for p in doc["parts"] if p["area"] == "ut-lehi" and p["kind"] == "polygon")
    doc["parts"].append({**first, "label": "ut-lehi-t99"})
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(doc))
    with pytest.raises(SearchPartError, match="overlap"):
        load_plan(path)


def test_load_plan_refuses_a_small_margin(tmp_path):
    doc = json.loads(sp.PLAN_FILE.read_text(encoding="utf-8"))
    doc["settings"]["margin_m"] = 10.0
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(doc))
    with pytest.raises(SearchPartError, match="margin_m"):
        load_plan(path)


def test_margin_is_larger_than_the_tolerance():
    # jobs.search_part_ring needs this. Else the query polygon can miss a strip of the area.
    assert sp.MARGIN_M > sp.TOLERANCE_DEG * 111_320

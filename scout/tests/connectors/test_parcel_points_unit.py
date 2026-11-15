"""Unit tests of the parcel point import (work package AI-9). No database and no network."""

from __future__ import annotations

import io
import math
from datetime import date

import pytest

from scout.connectors import parcel_points as pp
from scout.connectors import parcel_points_geo as geo
from scout.ingest.connector import RawItem, RejectRecord
from tests.connectors import parcel_points_fixture as fx

# ---------------------------------------------------------------- point on surface


def _inside(point: tuple[float, float], rings: list[list[list[float]]]) -> bool:
    """Even-odd test of a point against all rings."""
    x, y = point
    inside = False
    for ring in rings:
        for i in range(len(ring)):
            x1, y1 = ring[i]
            x2, y2 = ring[(i + 1) % len(ring)]
            if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
                inside = not inside
    return inside


def test_point_on_surface_square() -> None:
    rings = [[[0, 0], [10, 0], [10, 10], [0, 10], [0, 0]]]
    assert geo.point_on_surface(rings) == (5.0, 5.0)


def test_point_on_surface_is_inside_a_concave_polygon() -> None:
    # A "U" shape. The centroid (5, about 4) is in the gap. The point must be in an arm or in the base.
    rings = [[[0, 0], [10, 0], [10, 10], [8, 10], [8, 2], [2, 2], [2, 10], [0, 10], [0, 0]]]
    point = geo.point_on_surface(rings)
    assert point is not None and _inside(point, rings)
    assert not _inside((5.0, 6.0), rings)


def test_point_on_surface_avoids_a_hole_and_handles_two_parts() -> None:
    hole = [[[0, 0], [10, 0], [10, 10], [0, 10], [0, 0]], [[1, 1], [1, 9], [9, 9], [9, 1], [1, 1]]]
    point = geo.point_on_surface(hole)
    assert point is not None and _inside(point, hole)
    parts = [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]], [[5, 0], [9, 0], [9, 1], [5, 1], [5, 0]]]
    point = geo.point_on_surface(parts)
    assert point is not None and 5 < point[0] < 9 and _inside(point, parts)


def test_point_on_surface_degenerate_input() -> None:
    assert geo.point_on_surface([[[1, 1], [3, 1], [5, 1]]]) == (3.0, 1.0)
    assert geo.point_on_surface([[[2, 2]]]) == (2.0, 2.0)
    assert geo.point_on_surface([]) is None
    assert geo.point_on_surface(None) is None
    assert geo.point_on_surface([[["a", 1], [float("nan"), 2]]]) is None


def test_point_on_surface_of_each_fixture_parcel_is_inside() -> None:
    features = fx.load_features("slco_sugar_house.json")
    assert len(features) == 156
    for feature in features:
        rings = feature["geometry"]["rings"]
        point = geo.point_on_surface(rings)
        assert point is not None and _inside(point, rings), feature["attributes"]["parcel_id"]


# ---------------------------------------------------------------- projection


def test_parse_tm_prj_reads_the_ada_projection() -> None:
    tm = geo.parse_tm_prj(fx.ADA_PRJ)
    assert tm.central_meridian_deg == -115.75
    assert tm.scale_factor == 1.00011328
    assert tm.unit_m == 0.3048006096012192
    lon, lat = tm.inverse(tm.false_easting, tm.false_northing)
    assert abs(lon + 115.75) < 1e-9 and abs(lat - 41.66666666666666) < 1e-8
    # The first point of the Ada County file (read on 2026-11-15). The point is in Boise.
    lon, lat = tm.inverse(2485309.2288714647, 725734.9471355975)
    assert abs(lon + 116.278284) < 1e-5 and abs(lat - 43.656508) < 1e-5


def test_tm_inverse_moves_100_feet_north() -> None:
    tm = geo.parse_tm_prj(fx.ADA_PRJ)
    lon1, lat1 = tm.inverse(2485309.0, 725734.0)
    lon2, lat2 = tm.inverse(2485309.0, 725834.0)
    meters = (lat2 - lat1) * 111_130.0
    assert abs(meters - 100 * 0.3048006 / 1.00011328) < 0.05
    assert abs(lon2 - lon1) < 1e-5


@pytest.mark.parametrize(
    "text",
    [
        fx.ADA_PRJ.replace("Transverse_Mercator", "Lambert_Conformal_Conic"),
        fx.ADA_PRJ.replace("North_American_1983", "WGS_1984"),
        fx.ADA_PRJ.replace('PARAMETER["Scale_Factor",1.00011328],', ""),
        fx.ADA_PRJ.replace("1.00011328", "3.5"),
        "",
    ],
)
def test_parse_tm_prj_refuses_an_other_projection(text: str) -> None:
    with pytest.raises(geo.GeoFileError):
        geo.parse_tm_prj(text)


# ---------------------------------------------------------------- files


def test_read_dbf_returns_only_the_named_fields() -> None:
    data = fx.build_dbf(
        fx.POINT_FIELDS,
        [
            ("R1", "2026", "R", "1 SECRET ST", "R-1"),
            ("R2", "2026", "C", "2 SECRET ST", "C2"),
            ("R3", "", "", "", ""),
        ],
        updated=date(2026, 11, 12),
        deleted=[1],
    )
    info, rows = geo.read_dbf(io.BytesIO(data), ["PROPCODE", "PARCEL"])
    assert info.record_count == 3 and info.updated == date(2026, 11, 12)
    assert info.field_names == ("PARCEL", "PROPYEAR", "PROPCODE", "ADDRESS", "ZONING")
    assert list(rows) == [("R", "R1"), ("", "R3")]


def test_read_dbf_errors() -> None:
    data = fx.build_dbf(fx.RESI_FIELDS, [("R1", "", "1", "1999")])
    with pytest.raises(geo.GeoFileError):
        geo.read_dbf(io.BytesIO(data), ["OWNER"])
    with pytest.raises(geo.GeoFileError):
        geo.read_dbf(io.BytesIO(data[:20]), ["PARCEL"])
    _, rows = geo.read_dbf(io.BytesIO(data[:-10]), ["PARCEL"])
    with pytest.raises(geo.GeoFileError):
        list(rows)


def test_read_shp_points() -> None:
    data = fx.build_point_shp([(1.5, 2.5), None, (3.0, 4.0)])
    assert list(geo.read_shp_points(io.BytesIO(data))) == [(1.5, 2.5), None, (3.0, 4.0)]
    plain = fx.build_point_shp([(7.0, 8.0)], shape_type=1)
    assert list(geo.read_shp_points(io.BytesIO(plain))) == [(7.0, 8.0)]
    with pytest.raises(geo.GeoFileError):
        list(geo.read_shp_points(io.BytesIO(b"\0" * 100)))
    with pytest.raises(geo.GeoFileError):
        list(geo.read_shp_points(io.BytesIO(data[:-5])))


def test_read_ada_files() -> None:
    points = fx.ada_points_zip(
        [
            ("R0000000001", "R", (2485309.2288714647, 725734.9471355975)),
            ("R0000000001", "R", (2485409.0, 725734.0)),
            ("R0000000002", "C", (2474806.1880775504, 727649.0561451465)),
            ("R0000000003", "R", None),
        ]
    )
    found = pp.read_ada_points(points)
    assert sorted(found) == ["R0000000001", "R0000000002"]
    code, lon, lat = found["R0000000001"]
    assert code == "R" and abs(lon + 116.278284) < 1e-5 and abs(lat - 43.656508) < 1e-5
    chars = fx.ada_chars_zip(
        [
            ("R0000000001", "1"),
            ("R0000000003", "4"),
            ("R0000000003", "2"),
            ("R0000000004", ""),
            ("R0000000004", "0"),
        ],
        updated=date(2026, 11, 11),
    )
    units, updated = pp.read_ada_units(chars)
    assert units == {"R0000000001": 1, "R0000000003": 6, "R0000000004": 2}
    assert updated == date(2026, 11, 11)
    rows = pp.ada_rows(found, units)
    assert [row[:3] for row in rows] == [["R0000000001", 1, "R"], ["R0000000002", None, "C"]]


def test_read_ada_points_needs_the_three_files() -> None:
    with pytest.raises(geo.GeoFileError):
        pp.read_ada_points(fx.build_zip({"a.dbf": b"", "a.shp": b""}))
    with pytest.raises(geo.GeoFileError):
        pp.read_ada_points(fx.ada_points_zip([], prj="PROJCS[]"))


def test_ada_fill_where_accepts_only_letters_and_digits() -> None:
    assert pp.ada_fill_where(["R1", "S2"]) == "PARCEL IN ('R1','S2')"
    for bad in ("R1' OR '1'='1", "r1", "", "R 1"):
        with pytest.raises(ValueError):
            pp.ada_fill_where([bad])


# ---------------------------------------------------------------- rows


def test_normalize_row_slco() -> None:
    row = pp.normalize_row(pp.SLCO, ["16-20-208-004-0000", 686.0, "713", None, -111.855, 40.724])
    assert row == pp.PointRow("16202080040000", True, 686.0, "713", -111.855, 40.724)
    assert pp.normalize_row(pp.SLCO, ["1620208004", 0, "100", None, -111.855, 40.724]).is_res is False  # type: ignore[union-attr]
    for bad in (
        [None, 1, "1", None, -111.855, 40.724],
        ["1620208004", None, "1", None, -111.855, 40.724],
        ["1620208004", -1, "1", None, -111.855, 40.724],
        ["1620208004", 1e9, "1", None, -111.855, 40.724],
        ["1620208004", 1, "1", None, None, None],
        ["1620208004", 1, "1", None, -116.2, 43.6],
        ["1620208004", 1, "1", None, float("nan"), 40.7],
        ["A" * 40, 1, "1", None, -111.855, 40.724],
        ["1620208004", 1, "1", None, -111.855],
        "text",
    ):
        assert pp.normalize_row(pp.SLCO, bad) is None, bad


def test_normalize_row_lehi_needs_a_housing_type() -> None:
    apartment = pp.normalize_row(pp.LEHI, ["664110005", 440, 120, "APARTMENTS", -111.8669, 40.4397])
    assert apartment == pp.PointRow("664110005", True, 440.0, "APARTMENTS", -111.8669, 40.4397)
    hotel = pp.normalize_row(pp.LEHI, ["456090001", 132, 590, "COMMERCIAL - LODGING", -111.8807, 40.427])
    assert hotel is not None and hotel.is_res is False and hotel.units == 0.0
    storage = pp.normalize_row(
        pp.LEHI, ["666660001", 989, 540, "COMMERCIAL - INDUSTRIAL", -111.8224, 40.4376]
    )
    assert storage is not None and storage.is_res is False and storage.units == 0.0
    no_type = pp.normalize_row(pp.LEHI, ["1", 3, None, None, -111.85, 40.4])
    assert no_type is not None and no_type.is_res is False and no_type.land_use is None
    mixed = pp.normalize_row(pp.LEHI, ["669100001", 527, 400, "MIXED USE Com/Apt/Res/HD", -111.8763, 40.4231])
    assert mixed is not None and mixed.is_res and mixed.units == 527.0


def test_normalize_row_ada() -> None:
    home = pp.normalize_row(pp.ADA, ["R0475920460", 1, "R", None, -116.37, 43.54])
    assert home == pp.PointRow("R0475920460", True, 1.0, "R", -116.37, 43.54)
    shop = pp.normalize_row(pp.ADA, ["O0525110200", None, "C", None, -116.27, 43.65])
    assert shop is not None and shop.is_res is False and shop.units == 0.0
    # A point in Nampa (Canyon County) is outside the Ada box.
    assert pp.normalize_row(pp.ADA, ["R1", 1, "R", None, -116.9, 43.54]) is None


def test_dedupe_rows_keeps_the_row_with_the_most_units() -> None:
    rows = [
        pp.PointRow("A", True, 1.0, None, 1.0, 1.0),
        pp.PointRow("B", True, 2.0, None, 2.0, 2.0),
        pp.PointRow("A", True, 5.0, None, 3.0, 3.0),
        pp.PointRow("A", True, 5.0, None, 4.0, 4.0),
    ]
    assert pp.dedupe_rows(rows) == [rows[2], rows[1]]


# ---------------------------------------------------------------- pages


def _feature(oid: object, units: float = 1.0) -> dict[str, object]:
    return {
        "attributes": {
            "OBJECTID": oid,
            "parcel_id": f"P{oid}",
            "num_housing_units": units,
            "property_type": "111",
        },
        "geometry": {"rings": [[[-111.86, 40.72], [-111.85, 40.72], [-111.85, 40.73], [-111.86, 40.73]]]},
    }


def test_parse_page_gives_rows_and_the_next_position() -> None:
    page = pp.parse_page(
        {"features": [_feature(5), _feature(9)], "exceededTransferLimit": True}, 4, pp._slco_row
    )
    assert page.next_cursor == 9 and page.last is False
    assert page.rows[0] == ["P5", 1.0, "111", None, -111.855, 40.725]
    page = pp.parse_page({"features": [_feature(12)]}, 9, pp._slco_row)
    assert page.next_cursor == 12 and page.last is True
    empty = pp.parse_page({"features": []}, 12, pp._slco_row)
    assert empty.rows == [] and empty.next_cursor == 12 and empty.last is True


def test_parse_page_full_page_is_not_the_last_page() -> None:
    features = [_feature(i) for i in range(1, pp.PAGE_SIZE + 1)]
    assert pp.parse_page({"features": features}, 0, pp._slco_row).last is False


def test_parse_page_keeps_a_row_with_no_geometry_for_the_skip_count() -> None:
    feature = _feature(3)
    del feature["geometry"]
    page = pp.parse_page({"features": [feature]}, 0, pp._slco_row)
    assert page.rows == [["P3", 1.0, "111", None, None, None]]


@pytest.mark.parametrize(
    "body",
    [
        [],
        {"error": {"code": 400}},
        {"nothing": 1},
        {"features": [_feature(4)]},
        {"features": [_feature(7), _feature(6)]},
        {"features": [_feature(True)]},
        {"features": [_feature("8")]},
        {"features": ["x"]},
        {"features": [], "exceededTransferLimit": True},
        {"features": [_feature(i) for i in range(5, pp.PAGE_SIZE + 6)]},
    ],
)
def test_parse_page_refuses_a_bad_answer(body: object) -> None:
    with pytest.raises(pp.PageError):
        pp.parse_page(body, 4, pp._slco_row)


def test_lehi_row_reads_the_centroid() -> None:
    feature = fx.load_features("lehi_units.json")[0]
    row = pp._lehi_row(feature)
    assert row[0] == feature["attributes"]["PARCELID"] and row[4] < -111 and row[5] > 40


def test_page_params_have_no_owner_field_and_a_keyset_filter() -> None:
    for spec in (pp.SLCO, pp.LEHI):
        params = pp.page_params(spec, 1234)
        assert "OBJECTID > 1234" in params["where"] and params["orderByFields"] == "OBJECTID"
        assert params["resultRecordCount"] == "2000" and params["outSR"] == "4326"
        assert "*" not in params["outFields"]
        for name in params["outFields"].split(","):
            assert not pp.DENIED_FIELD_RE.search(name), name
    assert pp.page_params(pp.SLCO, 0)["maxAllowableOffset"] == "0.00002"
    assert pp.page_params(pp.LEHI, 0)["returnCentroid"] == "true"
    assert pp.page_params(pp.LEHI, 0)["returnGeometry"] == "false"
    with pytest.raises(ValueError):
        pp.page_params(pp.ADA, 0)


def test_count_params_use_the_filter_of_the_pages() -> None:
    assert pp.count_params(pp.SLCO) == {
        "where": "num_housing_units > 0",
        "returnCountOnly": "true",
        "f": "json",
    }
    assert pp.count_params(pp.LEHI)["where"] == "TOTAL_UNIT_COUNT > 0"
    for spec in (pp.SLCO, pp.LEHI):
        assert pp.page_params(spec, 7)["where"] == f"{pp.count_params(spec)['where']} AND OBJECTID > 7"
    with pytest.raises(ValueError):
        pp.count_params(pp.ADA)


def test_parse_count() -> None:
    assert pp.parse_count({"count": 329628}) == 329628
    assert pp.parse_count({"count": 0}) == 0
    for bad in (
        [],
        {},
        {"count": "5"},
        {"count": True},
        {"count": -1},
        {"count": 2.5},
        {"error": {"code": 400}},
    ):
        with pytest.raises(pp.PageError):
            pp.parse_count(bad)


def test_count_problem() -> None:
    # Values of 2026-11-15: 329,628 rows in the county layer. Lehi: 26,998 rows for 26,191 parcels.
    assert pp.count_problem(329628, 329628, 329628, 0) is None
    assert pp.count_problem(26998, 26998, 26191, 0) is None
    assert pp.count_problem(26998, 26998, 26100, 91) is None
    # A layer change of less than 1 % between the days of one import is permitted.
    assert pp.count_problem(329628, 329628 - 3000, 329628 - 3000, 0) is None
    assert pp.count_problem(329628, 329628 + 3000, 329628, 0) is None
    # A short answer of the server: the import read fewer rows than the layer has.
    short = pp.count_problem(329628, 200000, 200000, 0)
    assert short is not None and "200000 rows" in short and "329628 rows" in short
    assert pp.count_problem(329628, 329628 - 3400, 329628 - 3400, 0) is not None
    # New object ids: the import read some rows two times (more rows, or the same count with fewer parcels).
    assert pp.count_problem(329628, 400000, 329628, 0) is not None
    again = pp.count_problem(329628, 329628, 250000, 10)
    assert again is not None and "79618" in again
    # Skipped rows count as read rows.
    assert pp.count_problem(1000, 1000, 900, 100) is None
    # Small sources: 5 rows are always permitted.
    assert pp.count_problem(3, 3, 2, 0) is None
    assert pp.count_problem(20, 14, 14, 0) is not None
    assert pp.count_problem(0, 0, 0, 0) is None


# ---------------------------------------------------------------- limits and params


def test_one_import_of_all_sources_sends_230_requests_or_fewer() -> None:
    assert sum(spec.cycle_limit for spec in pp.SPECS.values()) <= 230
    assert pp.SLCO.daily_limit == 80
    assert 2 + pp.ADA_FILL_MAX_BATCHES <= pp.ADA.cycle_limit <= pp.ADA.daily_limit
    assert pp.ADA_FILE_DAILY_LIMIT <= 5
    # B3 on 2026-11-15: 165 pages and 1 count request. The cycle limit has room for one lost run.
    assert 165 + 1 + pp.SLCO.run_pages <= pp.SLCO.cycle_limit == 200
    # Two B3 runs each day stay below the daily limit.
    assert 2 * pp.SLCO.run_pages <= pp.SLCO.daily_limit
    # B4: 14 pages and 1 count request.
    assert 14 + 1 <= pp.LEHI.cycle_limit == 20


def test_plan_checks_the_params() -> None:
    connector = pp.SlcoParcelPointConnector()
    for bad in (
        {"max_pages": 0},
        {"max_pages": "3"},
        {"refresh_days": 5},
        {"restart": "yes"},
        {"allow_shrink": 1},
    ):
        with pytest.raises(ValueError):
            connector.plan(None, bad)
    assert connector.plan(None, {"max_pages": 3, "restart": True}) is not None
    assert connector._max_pages == 3
    connector.plan(None, {})
    assert connector._max_pages == 30
    lehi = pp.LehiParcelPointConnector()
    lehi.plan(None, {})
    assert lehi._max_pages == 1000


def test_connectors_are_registered() -> None:
    from scout.ingest.registry import get_connector
    from scout.ingest.sinks import get_sink
    from scout.jobs.kinds import get_schedule_kind

    for spec in pp.SPECS.values():
        connector = get_connector(spec.connector_key)
        assert connector.provider_key == spec.provider_key and connector.source_slug == spec.source_slug
        assert connector.run_kind == "import"
        assert get_sink(pp.ENTITY_TYPE, spec.connector_key) is pp.SINK
        kind = get_schedule_kind(spec.schedule_kind)
        assert kind is not None and kind.connector == spec.connector_key


# ---------------------------------------------------------------- normalize


def _page_item(rows: list[list[object]], **extra: object) -> RawItem:
    payload = {
        "kind": "page",
        "source": "slco",
        "cursor": 0,
        "next": 9,
        "last": True,
        "as_of": "2026-11-15",
        "rows": rows,
    }
    payload.update(extra)
    return RawItem(external_id="slco:page:000000000000", payload=payload)


def test_normalize_page_counts_skipped_rows() -> None:
    connector = pp.SlcoParcelPointConnector()
    rows: list[list[object]] = [
        ["16202080040000", 686.0, "713", None, -111.855, 40.724],
        ["16202080040000", 2.0, "713", None, -111.856, 40.724],
        ["16202080030000", 211.0, "699", None, None, None],
    ]
    (candidate,) = connector.normalize(_page_item(rows))
    assert candidate.entity_type == "ref_feature"
    assert candidate.data["kind"] == "page" and candidate.data["as_of"] == date(2026, 11, 15)
    assert [r.units for r in candidate.data["rows"]] == [686.0]
    assert candidate.data["skipped"] == 2


def test_normalize_done_and_rejects() -> None:
    connector = pp.SlcoParcelPointConnector()
    done = RawItem(
        external_id="slco#done", payload={"kind": "done", "source": "slco", "cursor": 77, "release": False}
    )
    (candidate,) = connector.normalize(done)
    assert candidate.data == {"kind": "done", "cursor": 77, "release": False, "count": None}
    counted = RawItem(
        external_id="slco#done",
        payload={"kind": "done", "source": "slco", "cursor": 77, "release": False, "count": 156},
    )
    assert connector.normalize(counted)[0].data["count"] == 156
    for item in (
        RawItem(
            external_id="slco#done", payload={"kind": "done", "source": "slco", "cursor": 7, "count": "9"}
        ),
        RawItem(
            external_id="slco#done", payload={"kind": "done", "source": "slco", "cursor": 7, "count": -1}
        ),
        _page_item([], source="lehi"),
        _page_item([], cursor=-1),
        _page_item([], next=None),
        _page_item([], as_of="soon"),
        _page_item([], kind="other"),
        RawItem(external_id="x", payload_text="text"),
    ):
        with pytest.raises(RejectRecord):
            connector.normalize(item)


def test_fixture_unit_sum_is_the_design_value() -> None:
    """The Sugar House box of design section 6.5 had 2,669 units. The check allows 5 %."""
    connector = pp.SlcoParcelPointConnector()
    features = fx.load_features("slco_sugar_house.json")
    page = pp.parse_page({"features": features}, 0, pp._slco_row)
    (candidate,) = connector.normalize(_page_item(page.rows, next=page.next_cursor))
    rows = candidate.data["rows"]
    assert candidate.data["skipped"] == 0 and len(rows) == 156
    assert math.isclose(sum(r.units for r in rows), 2669, rel_tol=0.05)

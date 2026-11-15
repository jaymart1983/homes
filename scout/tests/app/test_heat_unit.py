"""Unit tests of the price heat layer (work package OPT-HEAT). No database, no network."""

from __future__ import annotations

import math

import pytest

from scout.api import heat


@pytest.mark.parametrize(
    ("value", "on"),
    [(True, True), (False, False), ("true", False), (1, False), (None, False), ({"enabled": True}, False)],
)
def test_only_json_true_turns_the_layer_on(value: object, on: bool) -> None:
    assert heat.setting_enabled(value) is on


def test_mercator_round_trip() -> None:
    for lon, lat in ((-111.9, 40.7), (-116.2, 43.6), (0.0, 0.0)):
        assert math.isclose(heat.lon_of(heat.mercator_x(lon)), lon, abs_tol=1e-9)
        assert math.isclose(heat.lat_of(heat.mercator_y(lat)), lat, abs_tol=1e-9)


def test_cell_size_follows_the_zoom_and_the_cell_limit() -> None:
    small = (-111.95, 40.70, -111.85, 40.78)
    z12 = heat.cell_size_m(12, small)
    z13 = heat.cell_size_m(13, small)
    assert math.isclose(z12, 2 * z13)
    # 40 pixels at zoom 12 is about 1.5 km at the equator in Web Mercator meters.
    assert 1400 < z12 < 1600
    # Zoom values outside the range use the limits.
    assert heat.cell_size_m(30, small) == heat.cell_size_m(heat.MAX_ZOOM, small)
    # A large view with a high zoom gets larger cells, so the view has MAX_CELLS or fewer.
    large = (-117.0, 40.0, -111.0, 44.0)
    cell = heat.cell_size_m(17, large)
    w = heat.mercator_x(large[2]) - heat.mercator_x(large[0])
    h = heat.mercator_y(large[3]) - heat.mercator_y(large[1])
    assert (w / cell) * (h / cell) <= heat.MAX_CELLS + 1


def test_percentile() -> None:
    assert heat.percentile([5.0], 0.95) == 5.0
    assert heat.percentile([0.0, 10.0], 0.5) == 5.0
    assert heat.percentile([float(i) for i in range(101)], 0.05) == 5.0


def test_collection_has_cells_t_and_legend() -> None:
    cell = 1000.0
    rows = [(0, 4000, 3, 300000.0), (1, 4000, 5, 500000.0), (2, 4000, 4, 900000.0)]
    fc = heat.build_collection(rows, cell, "price")
    assert fc["type"] == "FeatureCollection"
    assert [f["properties"]["count"] for f in fc["features"]] == [3, 5, 4]
    ts = [f["properties"]["t"] for f in fc["features"]]
    assert ts[0] == 0.0 and ts[2] == 1.0 and 0 < ts[1] < 1
    legend = fc["legend"]
    assert legend["measure"] == "price" and legend["unit"] == "USD"
    assert legend["low"] < legend["high"]
    ring = fc["features"][0]["geometry"]["coordinates"][0]
    assert ring[0] == ring[-1] and len(ring) == 5
    assert math.isclose(ring[0][0], 0.0, abs_tol=1e-6)
    assert math.isclose(ring[1][0], heat.lon_of(cell), abs_tol=1e-5)


def test_collection_with_one_value_or_no_cell() -> None:
    one = heat.build_collection([(0, 0, 3, 400.0)], 500.0, "ppsf")
    assert one["features"][0]["properties"]["t"] == 0.5
    assert one["legend"]["unit"] == "USD per square foot"
    empty = heat.build_collection([], 500.0, "price")
    assert empty["features"] == [] and empty["legend"]["low"] == 0.0

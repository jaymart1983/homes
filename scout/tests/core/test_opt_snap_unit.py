"""OPT-SNAP unit tests: the PMTiles reader, the vector tile decoder and the snapshot renderer.

No test uses a database or the network. Each archive comes from tests/core/snap_fixture.py.

Rules under test:
- The reader finds each tile of an archive (gzip or no compression, root or leaf directories).
- The reader refuses a raster archive. Thus a snapshot never holds an image from a file.
- The reader refuses bad data with PmtilesError. It does not read outside the file.
- The renderer draws land, water, parks, roads and markers at the correct pixels.
- The snapshot code imports no network module and opens no image.
"""

from __future__ import annotations

import ast
import gzip
import io
import struct
from pathlib import Path

import pytest
from PIL import Image

from scout.core.snapshot import mvt, pmtiles, render
from tests.core import snap_fixture as fx

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PACKAGE = Path(render.__file__).resolve().parent


def write(tmp_path: Path, data: bytes, name: str = "t.pmtiles") -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


# Tile IDs --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("zxy", "expected"),
    [
        ((0, 0, 0), 0),
        ((1, 0, 0), 1),
        ((1, 0, 1), 2),
        ((1, 1, 1), 3),
        ((1, 1, 0), 4),
        ((2, 0, 0), 5),
        ((2, 1, 0), 6),
        ((2, 0, 3), 10),
        ((2, 3, 0), 20),
        # Checked against the reference library pmtiles (Python) on 2026-11-15.
        ((12, 775, 1541), 8934779),
    ],
)
def test_tile_id_known_values(zxy: tuple[int, int, int], expected: int) -> None:
    assert pmtiles.tile_id(*zxy) == expected


def test_tile_id_equals_the_second_implementation() -> None:
    for z in range(0, 16):
        n = 1 << z
        for x in range(0, n, max(1, n // 7)):
            for y in range(0, n, max(1, n // 5)):
                assert pmtiles.tile_id(z, x, y) == fx.tile_id(z, x, y)


@pytest.mark.parametrize("zxy", [(-1, 0, 0), (27, 0, 0), (2, 4, 0), (2, 0, -1)])
def test_tile_id_refuses_a_tile_outside_the_grid(zxy: tuple[int, int, int]) -> None:
    with pytest.raises(pmtiles.PmtilesError):
        pmtiles.tile_id(*zxy)


# Reader ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs",
    [{}, {"compression": "none"}, {"leaves": True}, {"leaves": True, "compression": "none"}],
)
def test_reader_finds_each_tile(tmp_path: Path, kwargs: dict) -> None:
    path = write(tmp_path, fx.sample_archive(**kwargs))
    with pmtiles.Archive(path) as archive:
        assert archive.header.min_zoom == 10
        assert archive.header.max_zoom == 14
        for z in (10, 11, 12, 13, 14):
            x, y = fx.tile_of(*fx.CENTER, z)
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    assert archive.tile(z, x + dx, y + dy) == fx.sample_tile()
            # A tile that the archive does not hold.
            assert archive.tile(z, x + 2, y) is None
            assert archive.tile(z, x, y - 2) is None
        assert archive.tile(9, 0, 0) is None
        assert archive.tile(0, 0, 0) is None


def test_reader_uses_run_lengths(tmp_path: Path) -> None:
    # Tile IDs 1, 2 and 3 hold the same bytes. The writer makes one entry with the run length 3.
    tile = fx.sample_tile()
    data = fx.archive({(1, 0, 0): tile, (1, 0, 1): tile, (1, 1, 1): tile})
    with pmtiles.Archive(write(tmp_path, data)) as archive:
        assert archive.header.tile_entries == 1
        assert archive.tile(1, 0, 0) == tile
        assert archive.tile(1, 1, 1) == tile
        assert archive.tile(1, 1, 0) is None
        assert archive.tile(0, 0, 0) is None


def test_reader_reads_the_browser_test_archive(tmp_path: Path) -> None:
    # The P0-07 browser tests use this writer (web/e2e/fixture.py). It is a third implementation.
    import importlib.util

    source = Path(__file__).resolve().parents[2] / "web" / "e2e" / "fixture.py"
    spec = importlib.util.spec_from_file_location("e2e_fixture", source)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.write(tmp_path)
    with pmtiles.Archive(tmp_path / "ut_id.pmtiles") as archive:
        tile = archive.tile(0, 0, 0)
        assert tile is not None
        layers = mvt.decode(tile, {"earth", "water", "roads", "places"})
        assert {"earth", "water", "roads", "places"} <= set(layers)


@pytest.mark.parametrize("tile_type", [0, 2, 3, 4, 5])
def test_reader_refuses_an_archive_that_is_not_vector(tmp_path: Path, tile_type: int) -> None:
    # Types 2, 3, 4 and 5 are PNG, JPEG, WebP and AVIF. A snapshot must never draw a raster tile.
    path = write(tmp_path, fx.sample_archive(tile_type=tile_type))
    with pytest.raises(pmtiles.PmtilesError, match="vector"):
        pmtiles.Archive(path)


def test_reader_refuses_a_file_that_is_not_pmtiles(tmp_path: Path) -> None:
    good = fx.sample_archive()
    for bad in (b"", b"PMTiles", PNG_MAGIC + bytes(200), b"PMTiles\x02" + good[8:], good[:100]):
        with pytest.raises(pmtiles.PmtilesError):
            pmtiles.Archive(write(tmp_path, bad))


def test_reader_refuses_a_missing_file(tmp_path: Path) -> None:
    with pytest.raises(pmtiles.PmtilesError):
        pmtiles.Archive(tmp_path / "none.pmtiles")


def test_reader_refuses_a_compression_that_it_does_not_know(tmp_path: Path) -> None:
    data = bytearray(fx.sample_archive())
    data[98] = 3  # Brotli tiles.
    with pytest.raises(pmtiles.PmtilesError, match="compression"):
        pmtiles.Archive(write(tmp_path, bytes(data)))


def test_reader_refuses_a_directory_outside_the_file(tmp_path: Path) -> None:
    data = bytearray(fx.sample_archive())
    data[16:24] = struct.pack("<Q", len(data) * 4)  # The root directory length.
    with pytest.raises(pmtiles.PmtilesError):
        pmtiles.Archive(write(tmp_path, bytes(data)))


def test_reader_refuses_a_tile_outside_the_file(tmp_path: Path) -> None:
    good = fx.sample_archive(compression="none")
    x, y = fx.tile_of(*fx.CENTER, 14)
    # Cut the tile data. The header then names a tile section that ends outside the file.
    with pytest.raises(pmtiles.PmtilesError):
        pmtiles.Archive(write(tmp_path, good[: len(good) - 50]))
    # Make the tile section shorter in the header too. The directory then points outside the section.
    data = bytearray(good[: len(good) - 50])
    (length,) = struct.unpack_from("<Q", data, 64)
    data[64:72] = struct.pack("<Q", length - 50)
    with pmtiles.Archive(write(tmp_path, bytes(data))) as archive, pytest.raises(pmtiles.PmtilesError):
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                archive.tile(14, x + dx, y + dy)


def test_reader_refuses_a_tile_that_grows_too_large(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A small gzip tile can hold a very large tile. The reader stops at the limit.
    monkeypatch.setattr(pmtiles, "MAX_TILE_BYTES", 10_000)
    path = write(tmp_path, fx.archive({(0, 0, 0): bytes(200_000)}))
    with pmtiles.Archive(path) as archive, pytest.raises(pmtiles.PmtilesError, match="large"):
        archive.tile(0, 0, 0)


def test_reader_refuses_a_bad_gzip_tile(tmp_path: Path) -> None:
    data = bytearray(fx.archive({(0, 0, 0): fx.sample_tile()}))
    data[-20:] = bytes(20)
    with pmtiles.Archive(write(tmp_path, bytes(data))) as archive, pytest.raises(pmtiles.PmtilesError):
        archive.tile(0, 0, 0)


def test_reader_refuses_a_leaf_loop(tmp_path: Path) -> None:
    # The root directory has one leaf entry. The leaf is a copy of the root, so it points to itself.
    root = gzip.compress(fx._directory([(0, 0, 0, 0)]), mtime=0)
    # The entry length must be the length of the packed directory. Pack again until the value is stable.
    for _ in range(4):
        root = gzip.compress(fx._directory([(0, 0, len(root), 0)]), mtime=0)
    header = bytearray(fx.archive({(0, 0, 0): b"x"})[:127])
    header[8:24] = struct.pack("<QQ", 127, len(root))
    header[24:40] = struct.pack("<QQ", 127 + len(root), 0)
    header[40:56] = struct.pack("<QQ", 127, len(root))  # The leaf section is the root directory.
    header[56:72] = struct.pack("<QQ", 127 + len(root), 0)
    path = write(tmp_path, bytes(header) + root)
    with pmtiles.Archive(path) as archive, pytest.raises(pmtiles.PmtilesError, match="depth"):
        archive.tile(0, 0, 0)


# Vector tile decoder ---------------------------------------------------------------------------------


def test_decode_reads_layers_geometry_and_properties() -> None:
    layers = mvt.decode(fx.sample_tile(), {"earth", "water", "roads", "places"})
    assert set(layers) == {"earth", "water", "roads", "places"}
    water = layers["water"]
    assert water.extent == 4096
    (lake,) = water.features
    assert lake.geom_type == mvt.POLYGON
    assert lake.props == {"kind": "lake"}
    assert lake.parts == [
        [(512, 512), (1536, 512), (1536, 1536), (512, 1536)],
        [(896, 896), (896, 1152), (1152, 1152), (1152, 896)],
    ]
    highway, minor = layers["roads"].features
    assert highway.geom_type == mvt.LINE
    assert highway.parts == [[(0, 2048), (2048, 2048), (4096, 2048)]]
    assert highway.props == {"kind": "highway", "name": "I-80"}
    assert minor.props == {"kind": "minor_road"}
    (town,) = layers["places"].features
    assert town.geom_type == mvt.POINT
    assert town.parts == [[(2048, 3072)]]
    assert town.props == {"kind": "locality", "name": "Testville", "population_rank": 9}


def test_decode_skips_layers_that_the_caller_does_not_want() -> None:
    assert set(mvt.decode(fx.sample_tile(), {"water"})) == {"water"}
    assert mvt.decode(fx.sample_tile(), {"none"}) == {}
    assert mvt.decode(b"", {"water"}) == {}


def test_decode_reads_each_value_type() -> None:
    tile = fx.layer("t", [(1, [[(1, 2)]], {"s": "a", "f": 1.5, "i": 7, "n": -3, "b": True})])
    (feature,) = mvt.decode(tile, {"t"})["t"].features
    assert feature.props == {"s": "a", "f": 1.5, "i": 7, "n": -3, "b": True}


def test_ring_area_sign() -> None:
    assert mvt.ring_area(fx.square(0, 0, 10, 10)) > 0
    assert mvt.ring_area(fx.hole(0, 0, 10, 10)) < 0


@pytest.mark.parametrize(
    "bad",
    [
        b"\x1a\xff\xff\xff\xff\x0f",  # A layer length that is longer than the data.
        b"\x1a\x05\x0a\x10abc",  # A name length that is longer than the layer.
        b"\x80\x80\x80\x80\x80\x80\x80\x80\x80\x80\x80\x80",  # A varint with no end.
        b"\x1b\x00",  # Wire type 3 (group), which a vector tile does not use.
    ],
)
def test_decode_refuses_bad_data(bad: bytes) -> None:
    with pytest.raises(mvt.MvtError):
        mvt.decode(bad, {"a", "abc", "t"})


def test_decode_refuses_a_bad_geometry() -> None:
    # A LineTo command that says 1000 points and gives none.
    geometry = fx.varint((1 << 3) | 1) + fx.varint(0) + fx.varint(0) + fx.varint((1000 << 3) | 2)
    feature = fx.field(3, 0, fx.varint(2)) + fx.field(4, 2, geometry)
    tile = fx.field(3, 2, fx.field(1, 2, b"t") + fx.field(2, 2, feature))
    with pytest.raises(mvt.MvtError):
        mvt.decode(tile, {"t"})


def test_decode_stops_at_the_point_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mvt, "MAX_POINTS", 5)
    with pytest.raises(mvt.MvtError, match="points"):
        mvt.decode(fx.sample_tile(), {"earth", "water", "roads"})


# View math -------------------------------------------------------------------------------------------


def test_view_for_circle_shows_the_full_circle() -> None:
    view = render.view_for_circle(40.76, -111.89, 2000, 640, 480)
    west, south, east, north = render.bounds(view)
    assert view.lat == 40.76 and view.lon == -111.89
    # 2,000 m is about 0.018 degrees of latitude. The view shows it with a margin, and not 3 times more.
    assert 0.018 < (north - 40.76) < 0.05
    assert west < -111.89 < east and south < 40.76 < north


def test_view_for_bounds_shows_the_full_box() -> None:
    view = render.view_for_bounds(-112.0, 40.6, -111.8, 40.8, 640, 480)
    west, south, east, north = render.bounds(view)
    assert west <= -112.0 and east >= -111.8 and south <= 40.6 and north >= 40.8
    assert abs(view.lon - -111.9) < 1e-6
    # The box fills a good part of the image.
    assert (east - west) < 0.6


def test_view_zoom_stays_in_the_limits() -> None:
    assert render.view_for_circle(40.76, -111.89, 1, 640, 480).zoom == render.MAX_ZOOM
    assert render.view_for_bounds(-180, -80, 180, 80, 640, 480).zoom == render.MIN_ZOOM
    one_point = render.view_for_bounds(-111.9, 40.7, -111.9, 40.7, 640, 480)
    assert one_point.zoom == render.POINT_ZOOM


def test_pixel_of_the_center_is_the_image_center() -> None:
    view = render.View(lat=40.76, lon=-111.89, zoom=13.0, width=640, height=480)
    assert render.pixel(view, 40.76, -111.89) == pytest.approx((320, 240))
    x, y = render.pixel(view, 40.77, -111.88)
    assert x > 320 and y < 240


@pytest.mark.parametrize(
    "view",
    [
        {"lat": 95.0, "lon": 0.0, "zoom": 10.0, "width": 640, "height": 480},
        {"lat": 40.0, "lon": 0.0, "zoom": 30.0, "width": 640, "height": 480},
        {"lat": 40.0, "lon": 0.0, "zoom": 10.0, "width": 5000, "height": 480},
        {"lat": 40.0, "lon": 0.0, "zoom": 10.0, "width": 640, "height": 10},
        {"lat": float("nan"), "lon": 0.0, "zoom": 10.0, "width": 640, "height": 480},
    ],
)
def test_render_refuses_a_bad_view(tmp_path: Path, view: dict) -> None:
    path = write(tmp_path, fx.sample_archive())
    with pmtiles.Archive(path) as archive, pytest.raises(render.RenderError):
        render.render(archive, render.View(**view), [])


# Renderer --------------------------------------------------------------------------------------------


def tile_view(z: int = 13, width: int = 512, height: int = 512) -> tuple[render.View, tuple[float, float]]:
    """Return a view that shows exactly the sample tile of zoom z at 512 pixels, and its top left corner."""
    x, y = fx.tile_of(*fx.CENTER, z)
    lat, lon = render.unproject((x + 0.5) * 512, (y + 0.5) * 512, float(z))
    return render.View(lat=lat, lon=lon, zoom=float(z), width=width, height=height), (x * 512.0, y * 512.0)


def draw(tmp_path: Path, view: render.View, markers: list[render.Marker] | None = None, **kw) -> Image.Image:
    path = write(tmp_path, fx.sample_archive(**kw))
    with pmtiles.Archive(path) as archive:
        png = render.render(archive, view, markers or [])
    assert png[:8] == PNG_MAGIC
    image = Image.open(io.BytesIO(png))
    assert image.format == "PNG"
    assert image.size == (view.width, view.height)
    return image.convert("RGB")


def near(color: tuple[int, int, int], expected: tuple[int, int, int], tolerance: int = 26) -> bool:
    return all(abs(a - b) <= tolerance for a, b in zip(color, expected, strict=True))


def test_render_draws_each_part_at_its_position(tmp_path: Path) -> None:
    view, _ = tile_view()
    image = draw(tmp_path, view)
    # One tile unit is 1/8 pixel. The sample positions are in snap_fixture.sample_tile().
    assert near(image.getpixel((400, 440)), render.LAND)
    assert near(image.getpixel((90, 90)), render.WATER)  # The lake.
    assert near(image.getpixel((128, 128)), render.LAND)  # The island: a hole in the lake.
    assert near(image.getpixel((384, 128)), render.PARK)
    assert near(image.getpixel((200, 256)), render.HIGHWAY)
    assert near(image.getpixel((384, 400)), render.ROAD)
    assert near(image.getpixel((133, 380)), render.BUILDING)


def test_render_is_the_same_for_each_archive_form(tmp_path: Path) -> None:
    view, _ = tile_view()
    first = draw(tmp_path, view).tobytes()
    assert draw(tmp_path, view, compression="none").tobytes() == first
    assert draw(tmp_path, view, leaves=True).tobytes() == first


def test_render_draws_a_marker_at_its_point(tmp_path: Path) -> None:
    view, _ = tile_view()
    # A marker on plain land, away from each other part.
    lat, lon = render.unproject(*_world(view, 440, 60), view.zoom)
    plain = draw(tmp_path, view)
    marked = draw(tmp_path, view, [render.Marker(lat=lat, lon=lon, label="1", kind="listing")])
    assert near(plain.getpixel((440, 60)), render.LAND)
    # The ring of the marker has the listing color. The center holds the number.
    ring = marked.getpixel((440 - render.MARKER_RADIUS + 4, 60))
    assert near(ring, render.MARKER_COLORS["listing"], 40)
    assert not near(marked.getpixel((440, 30)), render.MARKER_COLORS["listing"], 40)
    # Pixels far from the marker do not change.
    assert marked.getpixel((90, 90)) == plain.getpixel((90, 90))


def test_render_skips_a_marker_outside_the_view(tmp_path: Path) -> None:
    view, _ = tile_view()
    plain = draw(tmp_path, view)
    far = draw(tmp_path, view, [render.Marker(lat=43.6, lon=-116.2, label="1", kind="place")])
    assert far.tobytes() == plain.tobytes()


def test_render_uses_a_lower_zoom_tile_above_the_archive_zoom(tmp_path: Path) -> None:
    # The archive ends at zoom 14. A view at zoom 16 uses the zoom 14 tile, 4 times larger.
    x, y = fx.tile_of(*fx.CENTER, 14)
    # The center of the lake of the zoom 14 tile, away from the island: tile units (700, 700).
    lat, lon = render.unproject((x + 700 / 4096) * 512, (y + 700 / 4096) * 512, 14.0)
    image = draw(tmp_path, render.View(lat=lat, lon=lon, zoom=16.0, width=320, height=240))
    assert near(image.getpixel((160, 120)), render.WATER)


def test_render_with_no_tile_gives_a_plain_image(tmp_path: Path) -> None:
    # Boise is outside the sample archive. The image has the background color and the attribution.
    image = draw(tmp_path, render.View(lat=43.6, lon=-116.2, zoom=13.0, width=320, height=240))
    assert near(image.getpixel((20, 20)), render.NO_DATA)


def test_render_refuses_too_many_markers(tmp_path: Path) -> None:
    view, _ = tile_view()
    markers = [render.Marker(lat=view.lat, lon=view.lon, label=str(i), kind="listing") for i in range(200)]
    path = write(tmp_path, fx.sample_archive())
    with pmtiles.Archive(path) as archive, pytest.raises(render.RenderError):
        render.render(archive, view, markers)


def test_render_stops_at_the_time_limit(tmp_path: Path) -> None:
    view, _ = tile_view()
    path = write(tmp_path, fx.sample_archive())
    with pmtiles.Archive(path) as archive, pytest.raises(render.RenderError, match="time"):
        render.render(archive, view, [], time_limit_s=0.0)


def test_render_png_is_small(tmp_path: Path) -> None:
    view, _ = tile_view(width=800, height=600)
    path = write(tmp_path, fx.sample_archive())
    with pmtiles.Archive(path) as archive:
        png = render.render(archive, view, [])
    assert len(png) < render.MAX_PNG_BYTES


def _world(view: render.View, px: float, py: float) -> tuple[float, float]:
    """Return the world position of an image pixel."""
    cx, cy = render.project(view.lat, view.lon, view.zoom)
    return cx - view.width / 2 + px, cy - view.height / 2 + py


# No portal image, no network -------------------------------------------------------------------------

# The only modules that the snapshot package can import. No one of them opens a connection.
ALLOWED_IMPORTS = {
    "__future__",
    "bisect",
    "collections",
    "collections.abc",
    "dataclasses",
    "io",
    "math",
    "os",
    "pathlib",
    "struct",
    "time",
    "typing",
    "zlib",
    "PIL",
    "scout.core.snapshot",
}
# Names that read an image, a file by URL or a font from outside the package.
BANNED_NAMES = {"open", "frombytes", "frombuffer", "fromarray", "urlopen", "truetype", "alpha_composite"}


def test_snapshot_package_imports_only_local_modules() -> None:
    files = sorted(PACKAGE.glob("*.py"))
    assert {f.name for f in files} >= {"pmtiles.py", "mvt.py", "render.py"}
    for file in files:
        tree = ast.parse(file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            for name in names:
                local = name.startswith("scout.core.snapshot.")
                assert local or name in ALLOWED_IMPORTS, f"{file.name} imports {name}."


def test_renderer_never_opens_an_image() -> None:
    """The renderer makes each pixel from vector data. It has no call that reads an image.

    This is the rule "a snapshot must never contain a portal image": the renderer takes no image input.
    """
    for name in ("render.py", "mvt.py"):
        tree = ast.parse((PACKAGE / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                assert called not in BANNED_NAMES, f"{name} calls {called}()."
            if isinstance(node, ast.Attribute):
                assert node.attr not in {"paste_image", "open"}, f"{name} uses .{node.attr}."


def test_marker_has_no_image_field() -> None:
    import dataclasses

    assert {f.name for f in dataclasses.fields(render.Marker)} == {"lat", "lon", "label", "kind"}
    with pytest.raises(render.RenderError):
        render.check_marker(render.Marker(lat=40.0, lon=-111.0, label="https://x/y.jpg", kind="listing"))
    with pytest.raises(render.RenderError):
        render.check_marker(render.Marker(lat=40.0, lon=-111.0, label="1", kind="photo"))

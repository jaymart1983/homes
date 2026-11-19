"""Unit tests of the Overture places connector (work package PLC-01). No database, no network.

Acceptance checks of PLAN.md section 13.5 row PLC-01 that these tests cover:
- Files download through scout.egress only: fetch() uses only ctx.http. The module imports no HTTP
  client (CI check E-2). Only this connector imports DuckDB.
- DuckDB opens no network connection: the locked connection refuses http, https and s3 paths,
  extension install and load, and a configuration change. A loopback listener gets no connection.
- Filters: confidence 0.7 or more, BrightQuery-only rule (ignore Overture and Overture-signals),
  permanently_closed target rows kept, region polygons.
The duplicate merge and the gone rule need the database: test_overture_places_db.py.
"""

from __future__ import annotations

import ast
import asyncio
import json
import socket
import threading
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any

import duckdb
import httpx
import pytest
import yaml

from scout.connectors import overture_places as op
from scout.ingest.connector import RawItem, RejectRecord
from scout.ingest.raw_store import content_hash
from tests.connectors import overture_fixture as fx

SCOUT_DIR = Path(__file__).resolve().parents[2]
RELEASE = "2026-10-21.0"
TODAY = "2026-11-14"


def _real(name: str, index: int = 0) -> dict[str, Any]:
    return [r for r in fx.real_rows() if r["names"]["primary"] == name][index]


def _payload(row: Mapping[str, Any], region: str = "utah", release: str = RELEASE) -> dict[str, Any]:
    flat = {
        "id": row["id"],
        "name": row["names"]["primary"],
        "tax_primary": row["taxonomy"]["primary"],
        "tax_hierarchy": row["taxonomy"]["hierarchy"],
        "tax_alternates": row["taxonomy"]["alternates"],
        "basic_category": row.get("basic_category"),
        "confidence": row["confidence"],
        "operating_status": row["operating_status"],
        "sources": row["sources"],
        "brand_name": (row.get("brand") or {}).get("names", {}).get("primary"),
        "brand_wikidata": (row.get("brand") or {}).get("wikidata"),
        "website": (row.get("websites") or [None])[0],
        "phone": (row.get("phones") or [None])[0],
        "addr_freeform": None,
        "addr_locality": ((row.get("addresses") or [{}])[0] or {}).get("locality"),
        "addr_postcode": None,
        "addr_region": ((row.get("addresses") or [{}])[0] or {}).get("region"),
        "addr_country": "US",
        "lon": row["bbox"]["xmin"],
        "lat": row["bbox"]["ymin"],
    }
    return op.record_payload(flat, release=release, region=region)


# ---------------------------------------------------------------- categories


def test_category_file_uses_only_seeded_categories() -> None:
    seed = (SCOUT_DIR / "db" / "migrations" / "0006_p0_03_places_events_news.sql").read_text(encoding="utf-8")
    for key in op.KNOWN_CATEGORIES:
        assert f"('{key}'," in seed, key
    config = op.category_config()
    assert set(config.categories) <= op.KNOWN_CATEGORIES
    assert config.min_confidence == 0.7
    assert "food_and_drink" in config.groups


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Taco Bell", "fast_food"),
        ("Canyons Coffee", "coffee"),
        ("U Hungry Cafe", "coffee"),
        ("BTG Wine Bar", "wine_bar"),
        ("Meditrina", "wine_bar"),
        ("Ruth Lewandowski Wines", "winery"),
        ("Desert Edge Brewery", "brewery"),
        ("Tokyo Sushi & Grill", "bar"),
        ("La Casa Del Tamal", "restaurant"),
        ("Subway", "restaurant"),
        ("Cakes By Edith", "other"),
        ("Cafe Phin", "other"),
        ("Chinatown Supermarket", "grocery"),
        ("Joann Fabric And Crafts", "shopping"),
        ("In The Venue", "venue"),
        ("Utah Division of Arts & Museums", "entertainment"),
        ("Valley Regional Park", "park"),
        ("Danny's Auto Sales & Services INC", None),
        ("Warrior Strength", None),
        ("Quest For The Gift Of Life", None),
    ],
)
def test_categorize_real_rows(name: str, expected: str | None) -> None:
    row = _real(name)
    tax = row["taxonomy"]
    assert (
        op.category_config().categorize(tax["primary"], tax["hierarchy"], tax["alternates"], name) == expected
    )


def test_each_food_and_drink_record_gets_a_category() -> None:
    """The food count of the acceptance check counts each food_and_drink record. None may drop."""
    config = op.category_config()
    for row in fx.real_rows():
        tax = row["taxonomy"]
        if tax["hierarchy"] and tax["hierarchy"][0] == "food_and_drink":
            assert config.categorize(
                tax["primary"], tax["hierarchy"], tax["alternates"], row["names"]["primary"]
            )
    # A food record with only the top level, and an unknown primary, still gets "other".
    assert config.categorize("food_and_drink", ["food_and_drink"], None, "X") == "other"
    assert config.categorize("new_kind_of_food", ["food_and_drink", "new_group", "x"], None, "X") == "other"


def test_wine_bar_rules_of_section_7_2() -> None:
    config = op.category_config()
    alc = ["food_and_drink", "alcoholic_beverage_venue", "bar"]
    assert config.categorize("bar", alc, None, "Vino Rosso") == "wine_bar"
    assert config.categorize("bar", alc, None, "Enoteca Lalo") == "wine_bar"
    assert config.categorize("bar", alc, None, "Twisted Fern") == "bar"
    assert (
        config.categorize("italian_restaurant", ["food_and_drink", "restaurant"], ["wine_bar"], "X")
        == "wine_bar"
    )
    # A steakhouse with "Wine Bar" in the name stays a restaurant.
    assert (
        config.categorize(
            "steakhouse", ["food_and_drink", "restaurant", "steakhouse"], None, "Grill & Wine Bar"
        )
        == "restaurant"
    )


def test_merge_groups() -> None:
    config = op.category_config()
    assert config.merge_group("winery") == config.merge_group("wine_bar") == "wine"
    assert config.group_categories("wine_bar") == ["wine_bar", "winery"]
    assert config.merge_group("shopping") == "shopping"
    assert config.group_categories("restaurant") == ["restaurant"]


@pytest.mark.parametrize(
    ("doc", "text"),
    [
        ({"version": 2}, "version"),
        (
            {
                "version": 1,
                "overture": {
                    "groups": ["a"],
                    "min_confidence": 2,
                    "rules": [{"category": "bar", "primary": ["x"]}],
                },
            },
            "min_confidence",
        ),
        (
            {
                "version": 1,
                "overture": {
                    "groups": ["a"],
                    "min_confidence": 0.7,
                    "rules": [{"category": "nope", "primary": ["x"]}],
                },
            },
            "unknown category",
        ),
        (
            {
                "version": 1,
                "overture": {"groups": ["a"], "min_confidence": 0.7, "rules": [{"category": "bar"}]},
            },
            "no match key",
        ),
        (
            {
                "version": 1,
                "overture": {
                    "groups": ["a"],
                    "min_confidence": 0.7,
                    "rules": [{"category": "bar", "exclude": True, "primary": ["x"]}],
                },
            },
            "not both",
        ),
        (
            {
                "version": 1,
                "overture": {
                    "groups": ["a"],
                    "min_confidence": 0.7,
                    "rules": [{"category": "bar", "primary": ["x"], "colour": 1}],
                },
            },
            "unknown keys",
        ),
    ],
)
def test_bad_category_file_is_refused(doc: dict[str, Any], text: str) -> None:
    with pytest.raises(ValueError, match=text):
        op.parse_category_config(doc)


def test_category_file_parses_with_safe_loader() -> None:
    doc = yaml.safe_load((SCOUT_DIR / "data" / "place_categories.yaml").read_text(encoding="utf-8"))
    assert op.parse_category_config(doc).rules


# ---------------------------------------------------------------- regions


@pytest.mark.parametrize(
    ("lon", "lat", "region", "inside"),
    [
        (-111.8910, 40.7608, "utah", True),  # Salt Lake City
        (-111.8508, 40.3916, "utah", True),  # Lehi
        (-111.8806, 40.8894, "utah", False),  # Bountiful, Davis County
        (-111.6585, 40.2338, "utah", False),  # Provo
        (-116.2003, 43.6150, "boise", True),  # Boise
        (-116.4202, 43.4918, "boise", True),  # Kuna
        (-116.5635, 43.5407, "boise", False),  # Nampa, Canyon County
    ],
)
def test_region_polygons(lon: float, lat: float, region: str, inside: bool) -> None:
    assert op.collection_regions()[region].contains(lon, lat) is inside


def test_point_in_polygon_with_hole() -> None:
    outer = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0), (0.0, 0.0)]
    hole = [(4.0, 4.0), (6.0, 4.0), (6.0, 6.0), (4.0, 6.0), (4.0, 4.0)]
    assert op.point_in_polygon(2, 2, [outer, hole])
    assert not op.point_in_polygon(5, 5, [outer, hole])
    assert not op.point_in_polygon(11, 5, [outer, hole])


def test_load_request_parameters() -> None:
    req = op.LoadRequest.parse({})
    assert [r.key for r in req.regions] == ["boise", "utah"]
    req = op.LoadRequest.parse({"boxes": {"slc-valley": [-112.15, 40.45, -111.75, 40.82]}})
    assert req.regions[0].polygons == () and req.regions[0].key == "slc-valley"
    for bad in (
        {"regions": ["davis"]},
        {"release": "latest"},
        {"boxes": {"utah": [-112, 40, -111, 41]}},
        {"boxes": {"world": [-180, -90, 180, 90]}},
        {"min_age_days": -1},
        {"colour": 1},
    ):
        with pytest.raises(ValueError):
            op.LoadRequest.parse(bad)


# ---------------------------------------------------------------- releases, listing, byte ranges


def test_choose_release() -> None:
    names = ["2026-09-23.0", "2026-09-23.1", "2026-10-21.0", "2026-11-18.0", "junk", "2026-1-1.0"]
    assert op.choose_release(names, date(2026, 11, 14)) == "2026-10-21.0"
    assert op.choose_release(names, date(2026, 11, 24)) == "2026-10-21.0"
    assert op.choose_release(names, date(2026, 11, 25)) == "2026-11-18.0"
    assert op.choose_release(["2026-09-23.0", "2026-09-23.1"], date(2026, 11, 1)) == "2026-09-23.1"
    assert op.choose_release(["2026-11-18.0"], date(2026, 11, 20)) is None


def test_parse_list_page() -> None:
    xml = (
        '<?xml version="1.0"?><ListBucketResult><IsTruncated>true</IsTruncated>'
        "<NextContinuationToken>abc&amp;1</NextContinuationToken>"
        "<Contents><Key>release/2026-10-21.0/theme=places/type=place/part-0.zstd.parquet</Key>"
        "<Size>1234</Size><ETag>&quot;e1-2&quot;</ETag></Contents>"
        "<CommonPrefixes><Prefix>release/2026-10-21.0/</Prefix></CommonPrefixes></ListBucketResult>"
    )
    page = op.parse_list_page(xml)
    assert page.objects[0].size == 1234 and page.objects[0].etag == '"e1-2"'
    assert page.prefixes == ["release/2026-10-21.0/"]
    assert page.next_token == "abc&1"
    with pytest.raises(op.OvertureFormatError):
        op.parse_list_page("<Error>Denied</Error>")
    with pytest.raises(op.OvertureFormatError):
        op.parse_list_page("<ListBucketResult><Contents><Key>k</Key></Contents></ListBucketResult>")


def test_footer_length_and_merge_ranges() -> None:
    assert op.footer_length(b"xxxx" + (1000).to_bytes(4, "little") + b"PAR1") == 1000
    with pytest.raises(op.OvertureFormatError):
        op.footer_length(b"xxxxxxxxNOPE")
    with pytest.raises(op.OvertureLimitError):
        op.footer_length((op.MAX_FOOTER_BYTES + 1).to_bytes(4, "little") + b"PAR1")
    assert op.merge_ranges([(100, 200), (10, 50), (205, 300)], gap=10) == [(10, 50), (100, 300)]
    assert op.merge_ranges([(0, 10), (12, 20)], gap=10, max_bytes=15) == [(0, 10), (12, 20)]


# ---------------------------------------------------------------- records


def test_brightquery_rule_ignores_overture_datasets() -> None:
    bq, meta = (s["sources"] for s in [_real("Cakes By Edith", 0), _real("Cakes By Edith", 1)])
    assert {s["dataset"] for s in bq} >= {"BrightQuery", "Overture"}
    assert op.is_brightquery_only(bq)
    assert not op.is_brightquery_only(meta)
    assert op.is_brightquery_only(_real("Joann Fabric And Crafts")["sources"])  # two BrightQuery entries
    assert not op.is_brightquery_only([{"dataset": "Overture"}, {"dataset": "Overture-signals"}])
    assert not op.is_brightquery_only([{"dataset": "BrightQuery"}, {"dataset": "meta"}])


def test_normalize_real_record() -> None:
    (cand,) = op.normalize_payload(_payload(_real("BTG Wine Bar")), op.category_config())
    d = cand.data
    assert cand.entity_type == "place"
    assert d["category"] == "wine_bar" and d["status_overture"] == "open"
    assert d["status_overture_src"] == "Overture-signals"
    assert d["status_overture_at"] and len(d["status_overture_at"]) == 10
    assert d["brightquery_only"] is False
    assert 0.7 <= d["confidence"] <= 1
    assert d["group_categories"] == ["wine_bar", "winery"]


def test_permanently_closed_target_row_is_kept() -> None:
    (cand,) = op.normalize_payload(_payload(_real("Bangkok Terrace")), op.category_config())
    assert cand.data["status_overture"] == "permanently_closed"
    assert cand.data["category"] == "restaurant"


def test_missing_status_gives_no_vote() -> None:
    (cand,) = op.normalize_payload(_payload(_real("Urban Spice")), op.category_config())
    assert cand.data["status_overture"] is None and cand.data["status_overture_src"] is None


def test_non_target_record_gives_no_candidate() -> None:
    assert (
        op.normalize_payload(_payload(_real("Danny's Auto Sales & Services INC")), op.category_config()) == []
    )


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"id": "x"}, "GERS"),
        ({"name": None}, "name"),
        ({"lat": None}, "point"),
        ({"region": "Utah!"}, "region"),
        ({"confidence": 7}, "confidence"),
    ],
)
def test_bad_record_is_rejected(change: dict[str, Any], reason: str) -> None:
    payload = {**_payload(_real("Subway")), **change}
    with pytest.raises(RejectRecord, match=reason):
        op.normalize_payload(payload, op.category_config())


def test_release_is_not_part_of_the_hash() -> None:
    row = _real("Subway")
    a = op.raw_item(_payload(row, release="2026-10-21.0"))
    b = op.raw_item(_payload(row, release="2026-11-18.0"))
    assert content_hash(a) == content_hash(b)
    assert a.payload["release"] != b.payload["release"]


def test_manifest_candidate() -> None:
    region = op.collection_regions()["boise"]
    item = op.manifest_item(region, RELEASE, 12, ["k"])
    assert item.external_id == "release:boise"
    (cand,) = op.normalize_payload(item.payload, op.category_config())
    assert cand.data["kind"] == "release_end" and cand.data["release_seq"] == 0
    assert cand.data["merge_groups"]["winery"] == "wine"


# ---------------------------------------------------------------- DuckDB opens no network connection


def test_locked_duckdb_refuses_each_network_path(tmp_path: Path) -> None:
    con = op.locked_duckdb(tmp_path)
    try:
        assert con.execute("SELECT current_setting('enable_external_access')").fetchone() == (False,)
        assert con.execute("SELECT current_setting('lock_configuration')").fetchone() == (True,)
        for sql in (
            "SELECT * FROM read_parquet('https://overturemaps-us-west-2.s3.us-west-2.amazonaws.com/x.parquet')",
            "SELECT * FROM read_parquet('s3://overturemaps-us-west-2/release/x.parquet')",
            "SELECT * FROM read_parquet('http://example.invalid/x.parquet')",
            "SELECT * FROM read_csv('/etc/hosts')",
            "INSTALL httpfs",
            "LOAD httpfs",
            "SET enable_external_access = true",
            "SET autoload_known_extensions = true",
            "SET allowed_directories = ['/']",
            f"COPY (SELECT 1) TO '{tmp_path.parent / 'outside.csv'}'",
        ):
            with pytest.raises(duckdb.Error):
                con.execute(sql).fetchall()
    finally:
        con.close()


def test_locked_duckdb_reads_only_the_work_folder(tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    free = duckdb.connect(":memory:")
    free.execute(f"COPY (SELECT 1 AS a) TO '{work / 'in.parquet'}' (FORMAT parquet)")
    free.execute(f"COPY (SELECT 1 AS a) TO '{tmp_path / 'out.parquet'}' (FORMAT parquet)")
    free.close()
    con = op.locked_duckdb(work)
    try:
        assert con.execute(f"SELECT count(*) FROM read_parquet('{work / 'in.parquet'}')").fetchone() == (1,)
        with pytest.raises(duckdb.Error):
            con.execute(f"SELECT count(*) FROM read_parquet('{tmp_path / 'out.parquet'}')").fetchall()
    finally:
        con.close()


def test_locked_duckdb_opens_no_connection_to_a_listener(tmp_path: Path) -> None:
    """A loopback listener counts each connection. A DuckDB read of its URL must give none."""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(4)
    server.settimeout(0.2)
    port = server.getsockname()[1]
    hits: list[Any] = []
    stop = threading.Event()

    def accept() -> None:
        while not stop.is_set():
            try:
                conn, _ = server.accept()
            except OSError:
                continue
            hits.append(conn)
            conn.close()

    thread = threading.Thread(target=accept, daemon=True)
    thread.start()
    con = op.locked_duckdb(tmp_path)
    try:
        for sql in (
            f"SELECT * FROM read_parquet('http://127.0.0.1:{port}/x.parquet')",
            f"SELECT * FROM read_csv('http://127.0.0.1:{port}/x.csv')",
            f"ATTACH 'http://127.0.0.1:{port}/x.db'",
        ):
            with pytest.raises(duckdb.Error):
                con.execute(sql).fetchall()
    finally:
        con.close()
        stop.set()
        thread.join(2)
        server.close()
    assert hits == []


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    return names


def test_only_the_overture_connector_imports_duckdb() -> None:
    users = sorted(
        p.relative_to(SCOUT_DIR).as_posix()
        for p in (SCOUT_DIR / "scout").rglob("*.py")
        if "duckdb" in _imports(p)
    )
    assert users == ["scout/connectors/overture_places.py"]


def test_connector_imports_no_http_client() -> None:
    banned = {"httpx", "requests", "urllib3", "aiohttp", "socket", "http", "boto3", "botocore"}
    for name in ("overture_places.py", "overture_places_sink.py"):
        assert not (_imports(SCOUT_DIR / "scout" / "connectors" / name) & banned), name


# ---------------------------------------------------------------- fetch through ctx.http only


class FakeHttp:
    """ctx.http of a run. It gives each request to the fake bucket. It has no other path to a server."""

    def __init__(self, bucket: fx.FakeBucket) -> None:
        self.bucket = bucket
        self.requests_made = 0

    async def get(self, url: str, **kwargs: Any) -> httpx.Response:
        request = httpx.Request("GET", url, params=kwargs.get("params"), headers=kwargs.get("headers"))
        self.requests_made += 1
        response = self.bucket.handler(request)
        response.read()
        return response


class FakeCtx:
    def __init__(self, http: FakeHttp, params: Mapping[str, Any]) -> None:
        self.http = http
        self.params = params
        self.complete_pull = False

    def mark_complete(self) -> None:
        self.complete_pull = True


@pytest.fixture(autouse=True)
def small_footer_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fixture files are small. A 16-byte probe keeps the footer reads out of the data part."""
    monkeypatch.setattr(op, "FOOTER_PROBE_BYTES", 16)


@pytest.fixture(scope="module")
def release_files(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    return fx.write_release(tmp_path_factory.mktemp("rel"), fx.default_regions_rows())


def _fetch(bucket: fx.FakeBucket, params: Mapping[str, Any]) -> tuple[list[RawItem], FakeCtx]:
    ctx = FakeCtx(FakeHttp(bucket), params)
    connector = op.OverturePlacesConnector()
    (request,) = connector.plan(None, params)
    items = asyncio.run(connector.fetch(ctx, request))  # type: ignore[arg-type]
    return list(items), ctx


def test_fetch_reads_only_the_needed_row_groups(release_files: dict[str, Path]) -> None:
    bucket = fx.FakeBucket()
    bucket.add_release(RELEASE, release_files)
    bucket.add_release("2026-11-18.0", release_files)  # Too new on 2026-11-14.
    items, ctx = _fetch(bucket, {"today": TODAY})

    # Each request went to the bucket host through ctx.http.
    assert ctx.http.requests_made == len(bucket.requests)
    assert {r.url.host for r in bucket.requests} == {fx.HOST}
    assert all(r.headers.get("if-match") for r in bucket.requests if r.url.path != "/")
    assert ctx.complete_pull

    # Downloads: the footers of both files and the Utah and Boise row groups only.
    spans = {name: fx.row_group_spans(path) for name, path in release_files.items()}
    a, b = sorted(spans)
    fetched = [(n, s, e) for n, s, e in bucket.ranges]
    paris, utah, boise, newyork = spans[a]
    (tokyo,) = spans[b]

    def touched(name: str, span: tuple[int, int, int]) -> bool:
        return any(n == name and s < span[2] and e > span[1] for n, s, e in fetched)

    assert touched(a, utah) and touched(a, boise)
    assert not touched(a, paris) and not touched(a, newyork) and not touched(b, tokyo)

    by_id = {i.external_id: i for i in items}
    manifests = [i for i in items if i.external_id.startswith("release:")]
    assert [m.external_id for m in manifests] == ["release:boise", "release:utah"]
    assert items[-1].external_id == "release:utah"
    assert manifests[1].payload["release"] == RELEASE

    names = {i.payload.get("name") for i in items}
    assert "Bangkok Terrace" in names  # permanently_closed target row stays
    assert "Current Fish And Oyster" in names  # BrightQuery-only rows stay, the sink hides them
    assert "Nutty Bavarian of Utah" not in names  # confidence 0.38
    assert "Danny's Auto Sales & Services INC" not in names  # excluded category
    assert "Quest For The Gift Of Life" not in names  # health_care is not a target group
    assert "Bountiful Pizza" not in names  # Davis County
    assert "Lehi Roller Mills Cafe" in names
    assert {"Boise Fry Company", "Kuna Coffee"} <= names
    assert not any(str(n).startswith("Filler") for n in names)
    assert by_id[fx.SYN["kuna"]["id"]].payload["region"] == "boise"


def test_fetch_box_measurement_keeps_each_point(release_files: dict[str, Path]) -> None:
    bucket = fx.FakeBucket()
    bucket.add_release(RELEASE, release_files)
    items, _ = _fetch(bucket, {"today": TODAY, "boxes": {"davis-box": [-111.95, 40.85, -111.80, 40.95]}})
    assert [i.payload.get("name") for i in items[:-1]] == ["Bountiful Pizza"]


def test_fetch_refuses_a_full_file_answer(release_files: dict[str, Path]) -> None:
    bucket = fx.FakeBucket(ignore_range=True)
    bucket.add_release(RELEASE, release_files)
    with pytest.raises(op.OvertureFormatError, match="206"):
        _fetch(bucket, {"today": TODAY})


def test_fetch_stops_on_a_changed_file(release_files: dict[str, Path]) -> None:
    bucket = fx.FakeBucket()
    bucket.add_release(RELEASE, release_files)
    real = bucket.handler

    def changed(request: httpx.Request) -> httpx.Response:
        response = real(request)
        if request.url.path == "/" and b"<Contents>" in response.content:
            # The listing names an other version of the files. The If-Match check must refuse the reads.
            return httpx.Response(200, content=response.content.replace(b"&quot;", b"&quot;0"))
        return response

    bucket.handler = changed  # type: ignore[method-assign]
    with pytest.raises(op.OvertureFormatError, match="412"):
        _fetch(bucket, {"today": TODAY})


def test_fetch_with_no_old_release_stops(release_files: dict[str, Path]) -> None:
    bucket = fx.FakeBucket()
    bucket.add_release("2026-11-18.0", release_files)
    with pytest.raises(op.OvertureFormatError, match="no release"):
        _fetch(bucket, {"today": TODAY})


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("https://example.org/a", "https://example.org/a"),
        ("HTTP://Example.org/A", "http://Example.org/A"),
        ("Https://example.org", "https://example.org"),
        ("www.example.org", None),
        (None, None),
    ],
)
def test_clean_website_scheme_is_lower_case(value: str | None, expected: str | None) -> None:
    # core.place.website has the case-sensitive check '^https?://'. Run 47 failed on an upper case scheme.
    assert op.clean_website(value) == expected


def test_saved_area_regions_join_the_load() -> None:
    """Owner, 2026-11-18: each Saved Area collection area is a load region. A run can load it by itself."""
    square = {
        "type": "MultiPolygon",
        "coordinates": [[[[-111.3, 40.9], [-111.1, 40.9], [-111.1, 41.0], [-111.3, 40.9]]]],
    }
    saved = op.saved_regions([(42, json.dumps(square))])
    region = saved["saved-42"]
    assert region.contains(-111.15, 40.92) and not region.contains(-111.29, 40.99)
    assert region.box[0] < -111.3 and region.box[3] > 41.0
    one = op.LoadRequest.parse({"regions": ["saved-42"]}, saved)
    assert [r.key for r in one.regions] == ["saved-42"]
    every = op.LoadRequest.parse({}, saved)
    assert [r.key for r in every.regions] == ["boise", "saved-42", "utah"]
    with pytest.raises(ValueError):
        op.LoadRequest.parse({"regions": ["saved-42"]})

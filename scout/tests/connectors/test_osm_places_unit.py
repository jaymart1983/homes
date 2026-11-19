"""Unit tests of the OSM places connector (work package PLC-02). No database and no network."""

from __future__ import annotations

import asyncio
import json
import math
from pathlib import Path
from typing import Any

import pytest

from scout.connectors import osm_places as osm
from scout.ingest.connector import RawItem, RejectRecord, TransientError
from scout.ingest.context import RunContext

AREAS = Path(__file__).resolve().parents[2] / "data" / "areas"


def element(
    tags: dict[str, str],
    *,
    el_type: str = "node",
    el_id: int = 1,
    lat: float = 40.76,
    lon: float = -111.89,
    timestamp: str = "2026-01-10T10:00:00Z",
) -> RawItem:
    return RawItem(
        external_id=f"osm:{el_type}/{el_id}",
        payload={"type": el_type, "id": el_id, "lat": lat, "lon": lon, "timestamp": timestamp, "tags": tags},
    )


def one(tags: dict[str, str], **kw: Any) -> dict[str, Any]:
    out = osm.normalize_element(element(tags, **kw))
    assert len(out) == 1 and out[0].entity_type == "place"
    return dict(out[0].data)


# ------------------------------------------------------------------ plan and limits


def test_a_run_has_three_queries_and_stays_inside_the_daily_limit() -> None:
    queries = osm.plan_queries()
    assert [q.key for q in queries] == ["utah_places", "ada_places_campgrounds", "utah_campgrounds"]
    assert [q.last for q in queries] == [False, False, True]
    # Each attempt with its retries stays at 10 requests or fewer each day.
    assert len(queries) * osm.MAX_ATTEMPTS <= osm.DAILY_LIMIT == 10
    assert len(osm.RETRY_WAITS_S) == osm.MAX_ATTEMPTS - 1
    assert min(osm.RETRY_WAITS_S) >= 60


def test_daily_limit_setting_can_only_lower_the_code_limit() -> None:
    assert osm.daily_limit(None) == 10
    assert osm.daily_limit(50) == 10
    assert osm.daily_limit(4) == 4
    assert osm.daily_limit(-1) == 0


def test_the_queries_ask_for_the_right_tags() -> None:
    utah, ada, camp = (q.text for q in osm.plan_queries())
    for text in (utah, ada, camp):
        assert text.startswith("[out:json][timeout:180];")
        assert text.rstrip().endswith("out center meta;")
    for text in (utah, ada):
        assert '"amenity"~"^(' in text and "restaurant" in text and "cafe" in text and "fast_food" in text
        assert 'nwr["shop"]' in text
        assert '"craft"~"^(brewery|distillery|winery)$"' in text
        assert 'nwr[~"^(disused|was|closed|abandoned):(amenity|shop|craft)$"~"."]' in text
    assert "camp_site" not in utah
    assert 'nwr["tourism"="camp_site"]["access"!~"^(private|no)$"]' in ada
    assert camp.count("nwr[") == 1 and "camp_site" in camp


def _bbox(path: Path, slug: str) -> tuple[float, float, float, float]:
    data = json.loads(path.read_text(encoding="utf-8"))
    feat = next(f for f in data["features"] if f["properties"]["slug"] == slug)
    xs: list[float] = []
    ys: list[float] = []

    def walk(c: Any) -> None:
        if isinstance(c[0], int | float):
            xs.append(c[0])
            ys.append(c[1])
        else:
            for x in c:
                walk(x)

    walk(feat["geometry"]["coordinates"])
    return min(ys), min(xs), max(ys), max(xs)


def _vertices(path: Path, slug: str) -> list[tuple[float, float]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    feat = next(f for f in data["features"] if f["properties"]["slug"] == slug)
    out: list[tuple[float, float]] = []

    def walk(c: Any) -> None:
        if isinstance(c[0], int | float):
            out.append((c[1], c[0]))
        else:
            for x in c:
                walk(x)

    walk(feat["geometry"]["coordinates"])
    return out


def _inside(box: tuple[float, float, float, float], inner: tuple[float, float, float, float]) -> bool:
    return box[0] <= inner[0] and box[1] <= inner[1] and box[2] >= inner[2] and box[3] >= inner[3]


def test_the_query_boxes_cover_the_collection_areas() -> None:
    slco = _bbox(AREAS / "utah-counties.geojson", "ut-salt-lake-county")
    lehi = _bbox(AREAS / "utah-municipalities.geojson", "ut-lehi")
    ada = _bbox(AREAS / "idaho-ada-county.geojson", "id-ada-county")
    assert _inside(osm.UTAH_PLACES_BOX, slco) and _inside(osm.UTAH_PLACES_BOX, lehi)
    assert _inside(osm.ADA_BOX, ada)


def _destination(lat: float, lon: float, bearing_deg: float, dist_m: float) -> tuple[float, float]:
    r = 6371008.8
    d = dist_m / r
    b = math.radians(bearing_deg)
    p1, l1 = math.radians(lat), math.radians(lon)
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(b))
    l2 = l1 + math.atan2(math.sin(b) * math.sin(d) * math.cos(p1), math.cos(d) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), math.degrees(l2)


def test_the_campground_box_covers_utah_within_100_miles() -> None:
    south, west, north, east = osm.UTAH_CAMPGROUND_BOX
    # The box of the Utah outline (scout/db/migrate_legacy/helpers.sql).
    u_south, u_west, u_north, u_east = 37.0, -114.053, 42.0, -109.041
    points = _vertices(AREAS / "utah-counties.geojson", "ut-salt-lake-county")
    points += _vertices(AREAS / "utah-municipalities.geojson", "ut-lehi")
    for lat, lon in points[::5]:
        for bearing in range(0, 360, 10):
            plat, plon = _destination(lat, lon, bearing, osm.CAMPGROUND_RADIUS_M * 0.999)
            plat = min(max(plat, u_south), u_north)
            plon = min(max(plon, u_west), u_east)
            assert south <= plat <= north and west <= plon <= east, (lat, lon, bearing, plat, plon)


# ------------------------------------------------------------------ categories and status


@pytest.mark.parametrize(
    ("tags", "category"),
    [
        ({"amenity": "restaurant"}, "restaurant"),
        ({"amenity": "fast_food"}, "fast_food"),
        ({"amenity": "cafe"}, "coffee"),
        ({"amenity": "pub"}, "bar"),
        ({"amenity": "bar", "drink:wine": "served"}, "wine_bar"),
        ({"amenity": "bar", "name": "Vino Bar"}, "wine_bar"),
        ({"amenity": "biergarten"}, "brewery"),
        ({"craft": "brewery"}, "brewery"),
        ({"amenity": "restaurant", "microbrewery": "yes"}, "brewery"),
        ({"craft": "winery"}, "winery"),
        ({"craft": "distillery"}, "distillery"),
        ({"shop": "supermarket"}, "grocery"),
        ({"shop": "books"}, "shopping"),
        ({"leisure": "bowling_alley"}, "entertainment"),
        ({"tourism": "museum"}, "entertainment"),
        ({"amenity": "cinema"}, "entertainment"),
        ({"tourism": "camp_site"}, "campground"),
        ({"shop": "vacant"}, None),
        ({"amenity": "bank"}, None),
        ({}, None),
    ],
)
def test_category_for(tags: dict[str, str], category: str | None) -> None:
    assert osm.category_for(tags) == category


def test_a_current_restaurant_votes_open_and_supplies_its_columns() -> None:
    d = one(
        {
            "amenity": "restaurant",
            "name": "Laziz Kitchen",
            "cuisine": "Lebanese; mediterranean;lebanese",
            "opening_hours": "Mo-Su 11:00-21:00",
            "website": "https://www.lazizkitchen.com/",
            "phone": "+1 801 555 0100;+1 801 555 0101",
            "addr:housenumber": "912",
            "addr:street": "South Jefferson Street",
            "addr:city": "Salt Lake City",
            "addr:postcode": "84101",
            "check_date": "2026-03-02",
            "name:ar": "x",
        },
        el_id=7,
    )
    assert d["osm_id"] == "node/7" and d["kind"] == "place" and d["category"] == "restaurant"
    assert d["status_osm"] == "open" and d["lifecycle"] is False
    assert d["status_osm_at"] == "2026-03-02"  # check_date is newer than the edit time.
    assert d["cuisine"] == ["lebanese", "mediterranean"]
    assert d["address_line"] == "912 South Jefferson Street"
    assert d["phone"] == "+1 801 555 0100"
    assert d["website"] == "https://www.lazizkitchen.com/"
    assert d["match_names"] == ["Laziz Kitchen"]
    assert "name:ar" not in d["osm_tags"] and d["osm_tags"]["amenity"] == "restaurant"


def test_a_lifecycle_tag_votes_closed_with_the_former_name() -> None:
    d = one(
        {"was:amenity": "restaurant", "was:name": "Current Fish & Oyster", "opening_hours": "Mo 10:00-12:00"},
        timestamp="2025-11-21T08:00:00Z",
    )
    assert d["status_osm"] == "closed" and d["lifecycle"] is True
    assert d["category"] == "restaurant"
    assert d["name"] == "Current Fish & Oyster"
    assert d["status_osm_at"] == "2025-11-21"
    # The data columns of a closed business stay empty.
    assert d["opening_hours"] is None and d["cuisine"] == [] and d["website"] is None


@pytest.mark.parametrize("prefix", ["disused", "was", "closed", "abandoned"])
def test_each_lifecycle_prefix_votes_closed(prefix: str) -> None:
    d = one({f"{prefix}:amenity": "cafe", "name": "Old Cafe"})
    assert (d["status_osm"], d["category"], d["name"]) == ("closed", "coffee", "Old Cafe")


def test_a_new_business_name_is_not_a_name_of_the_closed_business() -> None:
    d = one(
        {"amenity": "bank", "name": "First Bank", "disused:amenity": "restaurant", "old_name": "Old Diner"}
    )
    assert d["status_osm"] == "closed" and d["category"] == "restaurant"
    assert d["match_names"] == ["Old Diner"]


def test_a_vacant_shop_votes_closed() -> None:
    d = one({"shop": "vacant", "name": "Former Books"})
    assert (d["status_osm"], d["category"], d["match_names"]) == ("closed", "shopping", ["Former Books"])
    d = one({"shop": "vacant", "was:shop": "supermarket", "was:name": "Old Market"})
    assert (d["category"], d["match_names"]) == ("grocery", ["Old Market"])


def test_a_lifecycle_element_with_no_name_gives_a_vote_candidate_with_no_match_name() -> None:
    # The sink gives this vote only to the place that the element has a link to (review finding 2).
    d = one({"disused:amenity": "restaurant"})
    assert (d["status_osm"], d["lifecycle"], d["category"]) == ("closed", True, "restaurant")
    assert d["match_names"] == [] and d["name"] is None
    d = one({"shop": "vacant"})
    assert (d["status_osm"], d["category"], d["match_names"]) == ("closed", "shopping", [])


def test_a_current_tag_wins_over_a_lifecycle_tag() -> None:
    d = one({"amenity": "cafe", "name": "New Cafe", "was:amenity": "bar", "was:name": "Old Bar"})
    assert (d["status_osm"], d["category"], d["match_names"]) == ("open", "coffee", ["New Cafe"])


def test_a_campground_needs_a_name_with_letters() -> None:
    d = one({"tourism": "camp_site", "name": "Spruces Campground", "fee": "yes"}, el_type="way", el_id=30)
    assert (d["kind"], d["category"], d["osm_id"]) == ("campground", "campground", "way/30")
    assert osm.normalize_element(element({"tourism": "camp_site", "name": "1013-001"})) == []
    assert osm.normalize_element(element({"tourism": "camp_site"})) == []


def test_elements_with_no_target_or_no_name_give_no_candidate() -> None:
    assert osm.normalize_element(element({"amenity": "bank", "name": "Bank"})) == []
    assert osm.normalize_element(element({"amenity": "restaurant"})) == []
    assert osm.normalize_element(element({"disused:amenity": "bank"})) == []
    # A brand is a name for a current place.
    assert one({"amenity": "fast_food", "brand": "Cafe Rio"})["name"] == "Cafe Rio"


def test_bad_records_are_rejected() -> None:
    with pytest.raises(RejectRecord):
        osm.normalize_element(RawItem(external_id="osm:node/1", payload_text="x"))
    with pytest.raises(RejectRecord):
        osm.normalize_element(
            RawItem(external_id="osm:node/1", payload={"type": "node", "id": 1, "tags": {}})
        )
    with pytest.raises(RejectRecord):
        osm.normalize_element(
            RawItem(external_id="osm:x", payload={"type": "area", "id": 1, "lat": 1, "lon": 1, "tags": {}})
        )
    with pytest.raises(RejectRecord):
        osm.normalize_element(element({"amenity": "cafe", "name": "x"}, lat=95.0))


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("https://example.org/a", "https://example.org/a"),
        ("http://example.org", "http://example.org"),
        ("HTTP://Example.org/A", "http://Example.org/A"),
        ("Https://example.org", "https://example.org"),
        ("www.example.org", None),
        ("javascript:alert(1)", None),
        ("https://www.zillow.com/homedetails/1", None),
        ("https://photos.zillowstatic.com/x.jpg", None),
        ("https://a.example;https://b.example", "https://a.example"),
        (None, None),
    ],
)
def test_clean_website(value: str | None, expected: str | None) -> None:
    assert osm.clean_website(value) == expected


# ------------------------------------------------------------------ fetch with a fake http


class FakeResponse:
    def __init__(self, status: int, body: Any = None) -> None:
        self.status_code = status
        self.headers: dict[str, str] = {}
        self._body = body

    def json(self) -> Any:
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class FakeHttp:
    def __init__(self, responses: list[Any]) -> None:
        self.responses = responses
        self.calls: list[dict[str, Any]] = []

    async def post(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append({"url": url, **kwargs})
        item = self.responses[min(len(self.calls), len(self.responses)) - 1]
        if isinstance(item, Exception):
            raise item
        return item


def _ctx(http: FakeHttp) -> RunContext:
    return RunContext(
        run_id=1,
        run_kind="pull",
        source_id=1,
        connector_key=osm.CONNECTOR_KEY,
        provider_key=osm.PROVIDER_KEY,
        area=None,
        params={},
        http=http,  # type: ignore[arg-type]
    )


def _connector(monkeypatch: pytest.MonkeyPatch) -> tuple[osm.OsmPlacesConnector, list[float]]:
    waits: list[float] = []

    async def sleep(s: float) -> None:
        waits.append(s)

    async def no_limit(self: Any, ctx: Any) -> None:
        return None

    monkeypatch.setattr(osm.OsmPlacesConnector, "_check_daily_limit", no_limit)
    c = osm.OsmPlacesConnector()
    c.sleep = sleep  # type: ignore[method-assign]
    return c, waits


ELEMENTS = {
    "elements": [
        {
            "type": "node",
            "id": 1,
            "lat": 40.7,
            "lon": -111.9,
            "timestamp": "2026-01-01T00:00:00Z",
            "version": 3,
            "changeset": 99,
            "user": "someone",
            "uid": 42,
            "tags": {"amenity": "cafe", "name": "A"},
        },
        {
            "type": "way",
            "id": 2,
            "center": {"lat": 40.71, "lon": -111.91},
            "tags": {"shop": "books", "name": "B"},
        },
        {"type": "area", "id": 3},
    ]
}


def test_fetch_posts_to_overpass_and_drops_the_user_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    c, _ = _connector(monkeypatch)
    http = FakeHttp([FakeResponse(200, ELEMENTS)])
    ctx = _ctx(http)
    q = osm.plan_queries()[0]
    items = list(asyncio.run(c.fetch(ctx, q)))
    assert http.calls[0]["url"] == "https://overpass-api.de/api/interpreter"
    assert http.calls[0]["data"] == {"data": q.text}
    assert [i.external_id for i in items] == ["osm:node/1", "osm:way/2"]
    assert items[1].payload["lat"] == 40.71 and items[1].payload["lon"] == -111.91
    for item in items:
        assert not {"user", "uid", "changeset"} & set(item.payload)
    assert items[0].source_url == "https://www.openstreetmap.org/node/1"
    assert ctx.complete_pull is False
    asyncio.run(c.fetch(ctx, osm.plan_queries()[-1]))
    assert ctx.complete_pull is True


def test_fetch_retries_after_502_with_a_long_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    c, waits = _connector(monkeypatch)
    http = FakeHttp([FakeResponse(502), FakeResponse(504), FakeResponse(200, ELEMENTS)])
    items = list(asyncio.run(c.fetch(_ctx(http), osm.plan_queries()[0])))
    assert len(items) == 2 and len(http.calls) == 3
    assert waits == list(osm.RETRY_WAITS_S)


def test_fetch_stops_after_three_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    c, waits = _connector(monkeypatch)
    http = FakeHttp([FakeResponse(503)])
    with pytest.raises(TransientError):
        asyncio.run(c.fetch(_ctx(http), osm.plan_queries()[0]))
    assert len(http.calls) == osm.MAX_ATTEMPTS == 3 and len(waits) == 2


def test_fetch_retries_a_network_error(monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.egress.http import EgressTimeout

    c, _ = _connector(monkeypatch)
    http = FakeHttp([EgressTimeout("timeout"), FakeResponse(200, ELEMENTS)])
    assert len(list(asyncio.run(c.fetch(_ctx(http), osm.plan_queries()[0])))) == 2


def test_fetch_does_not_retry_other_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    c, _ = _connector(monkeypatch)
    http = FakeHttp([FakeResponse(400)])
    with pytest.raises(RuntimeError, match="HTTP 400"):
        asyncio.run(c.fetch(_ctx(http), osm.plan_queries()[0]))
    assert len(http.calls) == 1


def test_a_partial_answer_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    c, _ = _connector(monkeypatch)
    body = {
        "elements": [],
        "remark": 'runtime error: Query timed out in "query" at line 3 after 181 seconds.',
    }
    with pytest.raises(TransientError):
        asyncio.run(c.fetch(_ctx(FakeHttp([FakeResponse(200, body)])), osm.plan_queries()[0]))
    with pytest.raises(RuntimeError, match="not JSON"):
        asyncio.run(c.fetch(_ctx(FakeHttp([FakeResponse(200, ValueError("x"))])), osm.plan_queries()[0]))
    with pytest.raises(RuntimeError, match="no element list"):
        asyncio.run(c.fetch(_ctx(FakeHttp([FakeResponse(200, {"x": 1})])), osm.plan_queries()[0]))


def test_the_module_registers_the_connector_the_sink_and_the_schedule_kind() -> None:
    from scout.ingest.registry import get_connector
    from scout.ingest.sinks import get_sink
    from scout.jobs.kinds import get_schedule_kind

    assert isinstance(get_connector("osm-places"), osm.OsmPlacesConnector)
    assert get_sink("place", "osm-places") is osm.SINK
    kind = get_schedule_kind("places.osm")
    assert kind is not None and kind.connector == "osm-places" and not kind.reprocess
    assert "scout.connectors.osm_places" in __import__("scout.jobs.runtime").jobs.runtime.CONNECTOR_MODULES


def test_a_connector_sink_wins_over_the_sink_of_the_type() -> None:
    from scout.ingest import sinks

    generic = object()
    old = sinks._SINKS.get("place")
    sinks._SINKS["place"] = generic  # type: ignore[assignment]
    try:
        assert sinks.get_sink("place") is generic
        assert sinks.get_sink("place", "some-other-connector") is generic
        assert sinks.get_sink("place", osm.CONNECTOR_KEY) is osm.SINK
        with pytest.raises(ValueError, match="exists already"):
            sinks.register_sink("place", object(), connector_key=osm.CONNECTOR_KEY)  # type: ignore[arg-type]
    finally:
        if old is None:
            sinks._SINKS.pop("place", None)
        else:
            sinks._SINKS["place"] = old


def test_saved_area_boxes_add_one_query() -> None:
    """Owner, 2026-11-18: a Saved Area that added a collection area joins the OSM pull (one extra query)."""
    near = [(40.0, -111.7, 40.1, -111.5), (40.05, -111.6, 40.2, -111.45)]
    inside = [(40.5, -112.0, 40.6, -111.9)]  # In the fixed Utah box. It needs no query.
    huge = [(38.0, -113.0, 40.0, -111.0)]
    boxes = osm.saved_boxes(near + inside + huge)
    assert boxes == [(40.0, -111.7, 40.2, -111.45)]
    queries = osm.plan_queries(boxes)
    assert [q.key for q in queries] == [
        "utah_places",
        "ada_places_campgrounds",
        "saved_places_1",
        "utah_campgrounds",
    ]
    assert queries[-1].last and not queries[2].last
    assert "40.00,-111.70,40.20,-111.45" in queries[2].text
    assert osm.saved_boxes([]) == [] and len(osm.plan_queries()) == 3

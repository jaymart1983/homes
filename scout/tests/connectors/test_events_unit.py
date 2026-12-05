"""Unit tests of work package EVT-01: match rules, parsers, plan and key rules. No network, no database."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from scout.connectors import census_geocoder, nowplayingutah, ticketmaster
from scout.connectors.events_common import daily_limit
from scout.ingest import event_match as em
from scout.ingest.connector import RawItem, RejectRecord

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "events"
AREAS = Path(__file__).resolve().parents[2] / "data" / "areas"
DENVER = ZoneInfo("America/Denver")


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2027, 3, day, hour, minute, tzinfo=DENVER)


def key(
    title: str,
    start: datetime,
    *,
    venue: int | None = 1,
    lat: float | None = None,
    lon: float | None = None,
    all_day: bool = False,
) -> em.EventKey:
    return em.EventKey(
        title=title,
        starts_at=start,
        local_date=start.date(),
        all_day=all_day,
        venue_id=venue,
        lat=lat,
        lon=lon,
    )


# ------------------------------------------------------------------ same-event rule (written first)


def test_title_normalization_removes_year_filler_and_versus() -> None:
    assert em.normalize_title("2027 Utah Jazz vs. Denver Nuggets - Tickets") == "utah jazz vs denver nuggets"
    assert em.normalize_title("Live Nation Presents: Tool LIVE") == "nation tool"
    assert em.normalize_title("Mammoth at Avalanche") == "mammoth vs avalanche"


def test_trigram_similarity_follows_pg_trgm() -> None:
    # pg_trgm gives similarity('word', 'words') = 0.571429 (4 shared trigrams of 7).
    assert em.trigram_similarity("word", "words") == pytest.approx(4 / 7)
    assert em.trigram_similarity("abc", "abc") == 1.0
    assert em.trigram_similarity("", "abc") == 0.0


def test_title_match_threshold_and_containment() -> None:
    assert em.title_match("Jonas Brothers", "Jonas Brothers: Greetings from Your Hometown Tour")
    assert em.title_match("Utah Mammoth vs. Colorado Avalanche", "Utah Mammoth vs Colorado Avalanche")
    assert not em.title_match("Indie Night at Kilby", "Jazz Brunch")


def test_same_event_needs_all_four_conditions() -> None:
    a = key("Jonas Brothers", at(12, 19, 30))
    assert em.same_event(a, key("Jonas Brothers: Hometown Tour", at(12, 20, 0)))
    # Other local date.
    assert not em.same_event(a, key("Jonas Brothers", at(13, 19, 30)))
    # Start times more than 90 minutes apart.
    assert not em.same_event(a, key("Jonas Brothers", at(12, 21, 1)))
    assert em.same_event(a, key("Jonas Brothers", at(12, 21, 0)))
    # Other venue and no points.
    assert not em.same_event(a, key("Jonas Brothers", at(12, 19, 30), venue=2))
    # Low title similarity.
    assert not em.same_event(a, key("Monster Jam", at(12, 19, 30)))


def test_same_event_distance_200_m() -> None:
    a = key("Show", at(12, 19), venue=None, lat=40.76829, lon=-111.90106)
    near = key("Show", at(12, 19), venue=None, lat=40.769288566905, lon=-111.899749454832)  # About 160 m.
    far = key("Show", at(12, 19), venue=None, lat=40.7710, lon=-111.8990)  # About 380 m.
    assert em.distance_m(a.lat, a.lon, near.lat, near.lon) < 200  # type: ignore[arg-type]
    assert em.same_event(a, near)
    assert not em.same_event(a, far)


def test_all_day_record_matches_any_time() -> None:
    a = key("Downtown Farmers Market", at(20, 0), all_day=True)
    assert em.same_event(a, key("Downtown Farmers Market", at(20, 8)))


def test_field_priority() -> None:
    def may(
        column: str, current: object, new: object, cur: str | None, new_src: str, locked: tuple = ()
    ) -> bool:
        return em.may_replace(
            column,
            current=current,
            new=new,
            current_slug=cur,
            current_trust=55,
            new_slug=new_src,
            new_trust=55,
            locked=list(locked),
        )

    t1, t2 = at(12, 19), at(12, 19, 30)
    # Start time: Ticketmaster wins over NowPlayingUtah. NowPlayingUtah does not replace Ticketmaster.
    assert may("starts_at", t1, t2, em.NOWPLAYINGUTAH, em.TICKETMASTER)
    assert not may("starts_at", t2, t1, em.TICKETMASTER, em.NOWPLAYINGUTAH)
    # Description: NowPlayingUtah wins.
    assert may("description", "a", "b", em.TICKETMASTER, em.NOWPLAYINGUTAH)
    assert not may("description", "b", "a", em.NOWPLAYINGUTAH, em.TICKETMASTER)
    # An empty value takes each source.
    assert may("description", None, "a", em.NOWPLAYINGUTAH, em.TICKETMASTER)
    # Category "other" never replaces a known category. A known category replaces "other".
    assert not may("category", "music", "other", em.TICKETMASTER, em.NOWPLAYINGUTAH)
    assert may("category", "other", "music", em.NOWPLAYINGUTAH, em.TICKETMASTER)
    # A locked column never changes.
    assert not may("starts_at", t1, t2, em.NOWPLAYINGUTAH, em.TICKETMASTER, ("starts_at",))
    # An AI source comes after the two event sources.
    assert may("starts_at", t1, t2, "ai-claude", em.TICKETMASTER)


def test_merge_keeps_the_end_after_the_start() -> None:
    fix = em._keep_end_after_start
    # 1. A new end time before the old start time stays out. The source of the column does not change.
    changes: dict[str, object] = {"ends_at": at(12, 18, 45), "title": "A"}
    fs: dict[str, object] = {"starts_at": 1, "ends_at": 2, "title": 2}
    fix(changes, fs, {"starts_at": at(12, 19), "ends_at": None}, {"starts_at": 1}, [])
    assert changes == {"title": "A"} and fs == {"starts_at": 1, "title": 2}
    # 2. A new start time after the old end time: the old end time becomes empty.
    changes = {"starts_at": at(12, 19, 30)}
    fs = {"starts_at": 1, "ends_at": 2}
    fix(changes, fs, {"starts_at": at(12, 18), "ends_at": at(12, 19)}, {"starts_at": 2, "ends_at": 2}, [])
    assert changes == {"starts_at": at(12, 19, 30), "ends_at": None} and fs == {"starts_at": 1}
    # 3. The old end time is locked: the new start time stays out.
    changes = {"starts_at": at(12, 19, 30)}
    fs = {"starts_at": 1, "ends_at": 9}
    fix(
        changes,
        fs,
        {"starts_at": at(12, 18), "ends_at": at(12, 19)},
        {"starts_at": 2, "ends_at": 9},
        ["ends_at"],
    )
    assert changes == {} and fs == {"starts_at": 2, "ends_at": 9}
    # 4. A correct pair does not change.
    changes = {"starts_at": at(12, 19), "ends_at": at(12, 21)}
    fix(changes, {}, {"starts_at": at(12, 18), "ends_at": None}, {}, [])
    assert changes == {"starts_at": at(12, 19), "ends_at": at(12, 21)}


def test_review_item_facts_read_the_parser_item_shape() -> None:
    from scout.connectors.events_maintain import item_facts

    # The JSON shape of one item of the old parser (scout.ai.parser is gone, AIR-PLAN D1).
    fields = {
        "action": "add_event",
        "title": "Winter  Market",
        "starts_at": "2027-03-12T18:00:00",
        "ends_at": "2027-03-12T17:00:00",
        "venue": "Gateway Plaza",
        "address": "100 S 300 W, Salt Lake City, UT 84101",
        "category": "market",
        "url": None,
    }
    facts = item_facts(fields, [{"url": "https://example.org/market"}], 0)
    assert facts is not None
    assert facts.title == "Winter Market" and facts.venue_name == "Gateway Plaza"
    assert facts.starts_at == at(12, 18) and facts.tz == "America/Denver" and facts.all_day is False
    assert facts.ends_at is None  # An end time before the start time stays out.
    assert facts.url == "https://example.org/market" and facts.category == "market"
    day = item_facts({**fields, "starts_at": "2027-03-12", "ends_at": None}, None, None)
    assert day is not None and day.all_day is True and day.url is None
    assert item_facts({**fields, "title": None}, None, None) is None


def test_ticket_links_are_a_union() -> None:
    assert em.merge_ticket_urls(["https://a"], ["https://b", "https://a"]) == ["https://a", "https://b"]


def test_address_norm() -> None:
    assert (
        em.address_norm("301 South Temple, Salt Lake City, UT 84101")
        == "301 south temple salt lake city ut 84101"
    )
    assert em.address_norm("  ") is None


# ------------------------------------------------------------------ Ticketmaster


def tm_raw(event: dict) -> RawItem:
    payload = ticketmaster.trim_event(event)
    payload["region"] = "utah"
    return RawItem(external_id=f"tm:{event['id']}", payload=payload)


def tm_events() -> list[dict]:
    return json.loads((FIXTURES / "ticketmaster_page.json").read_text())["_embedded"]["events"]


def test_ticketmaster_normalize() -> None:
    event, game, parking = tm_events()
    [cand] = ticketmaster.normalize_event(tm_raw(event))
    d = cand.data
    assert d["external_id"] == "tm:vvG1fZ9evt01A"
    assert d["title"] == "Jonas Brothers: Greetings From Your Hometown Tour"
    assert d["starts_at"] == "2027-03-13T02:30:00+00:00"
    assert d["local_date"] == "2027-03-12"
    assert d["all_day"] is False
    assert d["category"] == "music"
    assert (d["lat"], d["lon"]) == (40.76829, -111.90106)
    assert d["venue_key"] == "tm:KovZpZAEvt01"
    assert d["venue_name"] == "Delta Center"
    assert d["image_url"].endswith("TABLET_LANDSCAPE_16_9.jpg")
    assert d["ticket_urls"] == [event["url"]]
    # No time: an all-day row. Status postponed.
    [g] = ticketmaster.normalize_event(tm_raw(game))
    assert g.data["all_day"] is True and g.data["status"] == "postponed" and g.data["category"] == "sports"
    # Parking is not an event.
    assert ticketmaster.normalize_event(tm_raw(parking)) == []


def test_ticketmaster_trim_keeps_no_price_and_no_sales() -> None:
    payload = ticketmaster.trim_event(tm_events()[0])
    assert "priceRanges" not in payload and "sales" not in payload and "_links" not in payload


def test_ticketmaster_reject() -> None:
    with pytest.raises(RejectRecord):
        ticketmaster.normalize_event(
            RawItem(external_id="tm:x", payload={"id": "x", "name": "A", "dates": {}})
        )


def test_geohash() -> None:
    # Known value: the geohash of (57.64911, 10.40744) is u4pruydqqvj.
    assert ticketmaster.geohash(57.64911, 10.40744, 11) == "u4pruydqqvj"
    assert ticketmaster.geohash(40.62, -111.92).startswith("9x0")


def test_plan_windows_and_worst_case_calls() -> None:
    now = datetime(2026, 11, 14, 17, 25, tzinfo=UTC)
    plan = ticketmaster.plan_queries(now, 6)
    assert len(plan) == 12
    assert plan[0].start == datetime(2026, 11, 14, 17, tzinfo=UTC)
    assert plan[1].start == datetime(2026, 12, 1, tzinfo=UTC)
    assert plan[5].end == datetime(2027, 5, 1, tzinfo=UTC)
    assert [q.last for q in plan].count(True) == 1 and plan[-1].last
    # Worst case of the research: 12 months, two regions, 5 pages each = 120 calls (the daily limit).
    assert len(ticketmaster.plan_queries(now, 99)) * 5 == ticketmaster.DAILY_LIMIT
    a, b = plan[1].halves()
    assert a.start == plan[1].start and b.end == plan[1].end and a.end == b.start and a.depth == 1


def test_query_params_hold_the_key_only_in_apikey() -> None:
    k = ticketmaster.TicketmasterKey("evt01TestKey123")
    params = dict(ticketmaster.query_params(ticketmaster.plan_queries(datetime.now(UTC))[0], k, 2))
    assert params["apikey"] == "evt01TestKey123"
    assert params["page"] == "2" and params["size"] == "200" and params["unit"] == "miles"
    assert "evt01TestKey123" not in repr(k) and "evt01TestKey123" not in str(k)


def test_key_from_env_and_file(tmp_path: Path) -> None:
    assert (
        ticketmaster.TicketmasterKey.from_env({"SCOUT_TICKETMASTER_KEY": "abcdefgh123"}).value
        == "abcdefgh123"
    )
    f = tmp_path / "k"
    f.write_text("abcdefgh456\n")
    assert (
        ticketmaster.TicketmasterKey.from_env({"SCOUT_TICKETMASTER_KEY_FILE": str(f)}).value == "abcdefgh456"
    )
    with pytest.raises(ticketmaster.TicketmasterKeyError) as exc:
        ticketmaster.TicketmasterKey.from_env({"SCOUT_TICKETMASTER_KEY_FILE": str(tmp_path / "none")})
    assert "none" in str(exc.value)
    with pytest.raises(ticketmaster.TicketmasterKeyError):
        ticketmaster.TicketmasterKey("bad key\nx")


def _polygon_points(slug: str) -> list[tuple[float, float]]:
    for path in AREAS.glob("*.geojson"):
        for feature in json.loads(path.read_text())["features"]:
            if feature["properties"].get("slug") == slug:
                geom = feature["geometry"]
                polys = geom["coordinates"] if geom["type"] == "MultiPolygon" else [geom["coordinates"]]
                return [(lat, lon) for poly in polys for ring in poly for lon, lat in ring]
    raise AssertionError(f"No area {slug}.")


@pytest.mark.parametrize("region", ticketmaster.REGIONS, ids=lambda r: r.key)
def test_query_circle_covers_the_collection_polygons(region: ticketmaster.QueryRegion) -> None:
    radius_m = region.radius_miles * 1609.344
    for slug in region.area_slugs:
        far = max(em.distance_m(region.lat, region.lon, lat, lon) for lat, lon in _polygon_points(slug))
        assert far < radius_m, f"{slug}: {far:.0f} m is outside the {radius_m:.0f} m circle."


# ------------------------------------------------------------------ NowPlayingUtah


def npu_items() -> list[RawItem]:
    text = (FIXTURES / "nowplayingutah_sample.ics").read_text()
    return nowplayingutah.raw_items(text, datetime(2027, 3, 1, tzinfo=UTC))


def test_ical_parse_and_normalize() -> None:
    items = npu_items()
    assert [i.external_id for i in items] == [
        "npu:48213-20270312-1930@nowplayingutah.com",
        "npu:55501-20270313-1900@nowplayingutah.com",
        "npu:60001-20270320-0000@nowplayingutah.com",
        "npu:70001-20270321@nowplayingutah.com",
    ]
    [jonas] = nowplayingutah.normalize_vevent(items[0])
    d = jonas.data
    assert d["title"] == "Jonas Brothers: Greetings from Your Hometown Tour"
    assert d["starts_at"] == "2027-03-12T19:30:00-07:00"
    assert d["ends_at"] == "2027-03-12T22:30:00-07:00"
    assert d["description"] == "The Jonas Brothers come to the Delta Center.\nDoors at 6:30, show at 7:30."
    assert d["address_text"] == "301 South Temple, Salt Lake City, UT 84101"
    assert d["address_line"] == "301 South Temple"
    assert d["series_key"] == "npu:48213"
    assert d["category"] == "music"
    assert d["lat"] is None
    [kilby] = nowplayingutah.normalize_vevent(items[1])
    assert kilby.data["starts_at"] == "2027-03-13T19:00:00-07:00"
    [market] = nowplayingutah.normalize_vevent(items[2])
    # A local start of 00:00 means no start time.
    assert market.data["all_day"] is True and market.data["category"] == "festival"
    [art] = nowplayingutah.normalize_vevent(items[3])
    assert art.data["all_day"] is True and art.data["series_key"] == "npu:70001"


def test_past_events_stay_out() -> None:
    text = (FIXTURES / "nowplayingutah_sample.ics").read_text()
    assert len(nowplayingutah.raw_items(text, datetime(2027, 3, 20, 12, tzinfo=UTC))) == 2


def test_location_of() -> None:
    assert (
        nowplayingutah.location_of(npu_items()[1].payload_text or "")
        == "741 W Kilby Ct, Salt Lake City, UT 84101"
    )


def test_client_name_gate() -> None:
    with pytest.raises(nowplayingutah.NowPlayingUtahNotPermitted):
        nowplayingutah.check_setting(None)
    with pytest.raises(nowplayingutah.NowPlayingUtahNotPermitted):
        nowplayingutah.check_setting({"client_name": "ScoutGuide/2"})
    for browser in ("Mozilla/5.0 (Macintosh)", "Safari/605.1.15", "AppleWebKit/537.36 Chrome/120"):
        with pytest.raises(nowplayingutah.NowPlayingUtahNotPermitted):
            nowplayingutah.check_setting({"permission": "Email of 2026-12-01", "client_name": browser})
    name = nowplayingutah.check_setting({"permission": "Email of 2026-12-01", "client_name": "ScoutGuide/2"})
    assert name == "ScoutGuide/2"


def test_ical_folding_and_escapes() -> None:
    assert nowplayingutah.unfold("A:b\r\n c\r\nD:e") == ["A:bc", "D:e"]
    assert nowplayingutah.unescape(r"a\, b\; c\n d\\") == "a, b; c\n d\\"


# ------------------------------------------------------------------ geocoder and limits


def test_census_response_parse() -> None:
    hit = census_geocoder.parse_response(json.loads((FIXTURES / "census_match.json").read_text()))
    assert (
        hit.found
        and hit.lat == pytest.approx(40.769288566905)
        and hit.lon == pytest.approx(-111.899749454832)
    )
    miss = census_geocoder.parse_response(json.loads((FIXTURES / "census_no_match.json").read_text()))
    assert not miss.found
    with pytest.raises(ValueError):
        census_geocoder.parse_response({"errors": ["bad"]})


def test_daily_limit_setting_can_only_lower() -> None:
    assert daily_limit(120, None) == 120
    assert daily_limit(120, 500) == 120
    assert daily_limit(120, 30) == 30


def test_event_facts_round_trip() -> None:
    facts = em.EventFacts(
        title="A",
        starts_at=at(12, 19),
        tz="America/Denver",
        local_date=date(2027, 3, 12),
        ticket_urls=("https://x",),
        lat=40.0,
        lon=-111.0,
    )
    assert em.EventFacts.from_data(facts.to_data()) == facts
    with pytest.raises(ValueError):
        em.EventFacts(
            title="A",
            starts_at=at(12, 19),
            tz="America/Denver",
            local_date=date(2027, 3, 12),
            ends_at=at(12, 19) - timedelta(hours=1),
        )


def test_saved_area_circles_join_the_ticketmaster_run() -> None:
    """Owner, 2026-11-18: a Saved Area collection area outside the fixed circles gets its own circle."""
    rows = [
        ("zz-saved-1", "utah", -111.3, 40.9, -111.1, 41.0),  # Park City side: outside the Utah circle.
        ("zz-saved-2", "utah", -111.95, 40.6, -111.9, 40.65),  # Inside the Utah circle: no query.
        ("zz-saved-3", "boise", -115.0, 43.0, -114.9, 43.1),
        ("zz-saved-4", "utah", -114.0, 37.0, -110.0, 41.0),  # Too large.
    ]
    circles = ticketmaster.saved_regions(rows)
    assert [c.key for c in circles] == ["saved-utah-1", "saved-boise-2"]
    park, boise = circles
    assert (park.lat, park.lon, park.tz, park.area_slugs) == (
        40.95,
        -111.2,
        "America/Denver",
        ("zz-saved-1",),
    )
    assert 5 <= park.radius_miles <= 8 and boise.tz == "America/Boise"
    now = datetime(2026, 11, 18, tzinfo=UTC)
    queries = ticketmaster.plan_queries(now, 6, circles)
    assert len(queries) == 6 * 4 and queries[-1].last
    assert {q.region.key for q in queries} == {"utah", "boise", "saved-utah-1", "saved-boise-2"}
    # Each circle adds 6 queries. The cap keeps the run far below the daily limit.
    assert 6 * (2 + ticketmaster.MAX_SAVED_CIRCLES) <= ticketmaster.DAILY_LIMIT // 2

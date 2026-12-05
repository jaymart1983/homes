"""Unit tests of the news feed connectors (work package NEWS-01). No database and no network.

Checks of row NEWS-01 in these tests:
- URL scheme check on each link (safe_link, normalize_item).
- Idaho feeds cover the Boise area only (area rule).
- Fewer than 20 requests each day (code limits, remaining_today, migration values).
- Google News provider disabled at install (migration text).
- The parser refuses a DOCTYPE and an ENTITY declaration.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

import pytest

from scout.connectors import news_rss as news
from scout.egress.deny import portal_hosts_in_text
from scout.ingest.connector import RawItem, RejectRecord
from scout.ingest.registry import get_connector
from scout.jobs.kinds import get_schedule_kind

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "news_rss"
MIGRATION = Path(__file__).resolve().parents[2] / "db" / "migrations" / "0400_news_01_news_feeds.sql"
FETCHED = datetime(2026, 11, 14, 0, 0, tzinfo=UTC)


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def run_feed(
    name: str,
    *,
    kind: str = "publisher",
    region: str = "utah",
    area_filter: bool = False,
    category: str = "local",
    terms: tuple[str, ...] = (),
) -> list[tuple[str, object]]:
    """Parse a fixture and normalize each item. Return (title or reject reason, result) pairs."""
    config = news.FeedConfig(
        kind=kind,
        region=region,
        name="Test Publisher",
        category=category,
        area_filter=area_filter,
        match_terms=terms,
        feed_id=1,
    )
    out: list[tuple[str, object]] = []
    for item in news.raw_items(news.parse_feed(fixture(name)), config, FETCHED):
        try:
            cands = news.normalize_item(item)
        except RejectRecord as exc:
            out.append((str(item.payload["title"]), f"reject: {exc.reason}"))
            continue
        out.append((str(item.payload["title"]), cands[0].data if cands else None))
    return out


# ------------------------------------------------------------------ URL scheme check


@pytest.mark.parametrize(
    "link",
    [
        "javascript:alert(1)",
        "JavaScript:alert(1)",
        "data:text/html,hi",
        "vbscript:msgbox",
        "ftp://files.example/a",
        "file:///etc/passwd",
        "//news.example/no-scheme",
        "news.example/no-scheme",
        "https://user:pw@news.example/a",
        "https://news.example@evil.example/a",
        "https://192.168.1.10/a",
        "https://news.example/a b",
        "https://news.example/a\nb",
        "",
        None,
        "https://" + "a" * 2050 + ".example/",
    ],
)
def test_safe_link_refuses_each_unsafe_link(link: object) -> None:
    with pytest.raises(news.UnsafeLink):
        news.safe_link(link)


@pytest.mark.parametrize(
    "link",
    [
        "https://www.zillow.com/homedetails/1",
        "https://redfin.com/x",
        "https://ap.rdcpix.com/a.jpg",
        "https://www.realtor.com/news/trends/",
    ],
)
def test_safe_link_refuses_a_listing_portal(link: str) -> None:
    with pytest.raises(news.UnsafeLink, match="portal"):
        news.safe_link(link)


def test_safe_link_normalizes_the_link() -> None:
    assert (
        news.safe_link("  HTTPS://News.Example:443/a?utm_source=rss&id=7&fbclid=x#top ")
        == "https://news.example/a?id=7"
    )
    assert news.safe_link("http://news.example:80") == "http://news.example/"
    assert news.safe_link("https://news.example:8443/a") == "https://news.example:8443/a"


def test_safe_image_needs_https_and_no_portal_host() -> None:
    assert news.safe_image("https://img.example/a.jpg") == "https://img.example/a.jpg"
    assert news.safe_image("http://img.example/a.jpg") is None
    assert news.safe_image("https://photos.zillowstatic.com/a.jpg") is None
    assert news.safe_image("javascript:alert(1)") is None


# ------------------------------------------------------------------ parser


def test_parser_reads_rss_and_keeps_text_only() -> None:
    result = dict(run_feed("utah_publisher.xml"))
    first = result["Salt Lake City council approves 300-unit apartment project near TRAX"]
    assert isinstance(first, dict)
    assert first["url"] == "https://slnews.example/2026/11/apartments?id=7"
    assert first["summary"] == "The Salt Lake City council voted 5-2 on the rezone."
    assert first["image_url"] == "https://slnews.example/img/apartments.jpg"
    assert first["category"] == "development"
    assert first["region"] == "utah"
    assert first["publisher"] == "Test Publisher"
    assert first["published_at"] == "2026-11-12T15:30:00-07:00"
    cafe = result["Lehi tech campus opens new cafe"]
    assert isinstance(cafe, dict)
    assert cafe["image_url"] is None  # http image: no image.
    assert cafe["category"] == "business"
    assert cafe["published_at"] == "2026-11-13T08:00:00+00:00"


def test_each_unsafe_link_is_a_reject_with_the_reason() -> None:
    result = dict(run_feed("utah_publisher.xml"))
    assert str(result["Click here for a Sandy prize"]).startswith("reject: URL scheme check:")
    assert "javascript" in str(result["Click here for a Sandy prize"])
    assert "portal" in str(result["Salt Lake home of the week"])


def test_an_old_item_gives_no_candidate() -> None:
    assert dict(run_feed("utah_publisher.xml"))["Murray library story time returns"] is None


def test_the_utah_area_filter_applies_only_when_it_is_on() -> None:
    off = dict(run_feed("utah_publisher.xml", area_filter=False))
    on = dict(run_feed("utah_publisher.xml", area_filter=True))
    assert isinstance(off["St. George water rates rise"], dict)
    assert on["St. George water rates rise"] is None
    assert isinstance(on["Lehi tech campus opens new cafe"], dict)


def test_idaho_items_cover_the_boise_area_only() -> None:
    # The area filter of the feed row is off. A boise item still needs a Boise-area term.
    result = dict(run_feed("idaho_statewide.xml", region="boise", area_filter=False))
    barber = result["Boise planning commission backs Barber Valley subdivision"]
    assert isinstance(barber, dict)
    assert barber["url"] == "https://idnews.example/2026/11/barber-valley"  # rel=alternate, not replies.
    assert barber["summary"] == "The plan adds 120 homes in southeast Boise."
    assert barber["category"] == "development"
    meridian = result["Meridian school board sets bond vote"]
    assert isinstance(meridian, dict)
    assert meridian["category"] == "government"
    assert meridian["published_at"] == "2026-11-12T10:00:00+00:00"
    assert result["Nampa adds a new park"] is None
    assert result["Coeur d'Alene lake level drops"] is None


def test_match_terms_of_the_feed_replace_the_default_terms() -> None:
    result = dict(run_feed("idaho_statewide.xml", region="boise", terms=("Nampa",)))
    assert isinstance(result["Nampa adds a new park"], dict)
    assert result["Meridian school board sets bond vote"] is None


def test_area_terms_match_whole_words_only() -> None:
    assert news.area_match("boise", "New homes in Boise")
    assert news.area_match("boise", "eagle road widening")
    assert not news.area_match("boise", "Boiseville is not a city")
    assert not news.area_match("boise", "A rising star in Nampa")
    assert news.area_match("utah", "SLC airport")


def test_google_items_lose_the_publisher_suffix_and_the_link_list() -> None:
    result = run_feed("google_boise.xml", kind="google", region="boise", category="real_estate")
    by_title = dict(result)
    first = by_title["Boise planning commission backs Barber Valley subdivision - Test Idaho Statewide"]
    assert isinstance(first, dict)
    assert first["title"] == "Boise planning commission backs Barber Valley subdivision"
    assert first["publisher"] == "Test Idaho Statewide"
    assert first["summary"] is None
    assert first["url"] == "https://news.google.com/rss/articles/CBMiTESTAAA?oc=5"
    prices = by_title["Ada County home prices hold steady in October - Treasure Valley Test Times"]
    assert isinstance(prices, dict)
    assert prices["category"] == "real_estate"
    assert by_title["Idaho Falls housing report - East Idaho Test News"] is None


def test_the_parser_refuses_a_doctype_and_an_entity() -> None:
    with pytest.raises(news.FeedParseError, match="DOCTYPE"):
        news.parse_feed(fixture("entity_bomb.xml"))


_BOMB_TAIL = (
    b'<!DOCTYPE rss [<!ENTITY a "AAAAAAAAAA"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">'
    b'<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">]>'
    b"<rss><channel><item><title>Boise &c;</title><link>https://bad.example/1</link></item></channel></rss>"
)


@pytest.mark.parametrize(
    "prolog",
    [
        b'<?xml version="1.0"?><!-- <a -->',
        b'<?xml version="1.0"?><?x <a ?>',
        b"<!-- <rss> --><?y <b?>\n",
        b"\xef\xbb\xbf<!--<x>-->",
        b"",
    ],
    ids=["comment", "processing-instruction", "both", "bom-and-comment", "plain"],
)
def test_a_comment_or_an_instruction_in_the_prolog_cannot_hide_a_doctype(prolog: bytes) -> None:
    with pytest.raises(news.FeedParseError, match="DOCTYPE"):
        news.parse_feed(prolog + _BOMB_TAIL)


def test_the_parser_refuses_a_doctype_with_no_entity() -> None:
    with pytest.raises(news.FeedParseError, match="DOCTYPE"):
        news.parse_feed(b"<!-- <a --><!DOCTYPE rss><rss><channel/></rss>")


def test_a_comment_in_the_prolog_is_not_a_refusal() -> None:
    body = (
        b'<?xml version="1.0"?><!-- <a --><?x <b ?><rss><channel><item><title>Boise</title>'
        b"<link>https://a.example/1</link></item></channel></rss>"
    )
    assert len(news.parse_feed(body)) == 1


def test_the_parser_refuses_utf16_and_html() -> None:
    body = fixture("entity_bomb.xml").decode("utf-8").encode("utf-16")
    with pytest.raises(news.FeedParseError):
        news.parse_feed(body)
    with pytest.raises(news.FeedParseError, match="not an RSS or Atom"):
        news.parse_feed(b"<html><body>Not a feed</body></html>")
    with pytest.raises(news.FeedParseError, match="not valid XML"):
        news.parse_feed(b"<rss><channel>")


def test_a_doctype_text_inside_an_item_is_not_a_refusal() -> None:
    body = (
        b"<rss><channel><item><title>Boise</title><link>https://a.example/1</link>"
        b"<description><![CDATA[<!DOCTYPE html> text]]></description></item></channel></rss>"
    )
    assert len(news.parse_feed(body)) == 1


def test_the_parser_stops_at_the_item_limit() -> None:
    items = b"".join(
        b"<item><title>Boise %d</title><link>https://a.example/%d</link></item>" % (i, i) for i in range(80)
    )
    assert len(news.parse_feed(b"<rss><channel>" + items + b"</channel></rss>")) == news.MAX_ITEMS_PER_FEED


def test_the_hash_ignores_the_fetch_time() -> None:
    config = news.FeedConfig(kind="publisher", region="utah", name="P", category="local", area_filter=False)
    entries = news.parse_feed(fixture("utah_publisher.xml"))
    a = news.raw_items(entries, config, FETCHED)
    b = news.raw_items(entries, config, datetime(2026, 11, 15, tzinfo=UTC))
    assert [i.hash_basis for i in a] == [i.hash_basis for i in b]
    assert [i.external_id for i in a] == [i.external_id for i in b]
    assert a[0].payload["fetched_at"] != b[0].payload["fetched_at"]


def test_a_future_time_becomes_the_fetch_time() -> None:
    item = RawItem(
        external_id="news:x",
        payload={
            "kind": "publisher",
            "region": "utah",
            "feed_name": "P",
            "title": "Salt Lake news",
            "link": "https://a.example/1",
            "published": "2027-01-01T00:00:00Z",
            "fetched_at": FETCHED.isoformat(),
        },
    )
    assert news.normalize_item(item)[0].data["published_at"] == FETCHED.isoformat()


# ------------------------------------------------------------------ request limits


def test_the_code_limits_stay_below_20_requests_each_day() -> None:
    assert news.PUBLISHER_DAILY_LIMIT + news.GOOGLE_DAILY_LIMIT < 20
    assert news.NEWS_DAILY_LIMIT < 20
    assert news.MAX_ENABLED_FEEDS <= news.PUBLISHER_DAILY_LIMIT


@pytest.mark.parametrize(
    ("provider", "sent", "budget", "expected"),
    [
        (news.PUBLISHER_PROVIDER, {}, None, 16),
        (news.PUBLISHER_PROVIDER, {news.PUBLISHER_PROVIDER: 16}, None, 0),
        (news.PUBLISHER_PROVIDER, {news.PUBLISHER_PROVIDER: 3}, 5, 2),
        (news.PUBLISHER_PROVIDER, {}, 100, 16),  # A setting cannot raise the code limit.
        (news.GOOGLE_PROVIDER, {}, 50, 2),
        (news.GOOGLE_PROVIDER, {news.GOOGLE_PROVIDER: 2}, None, 0),
        (news.GOOGLE_PROVIDER, {news.PUBLISHER_PROVIDER: 16}, None, 2),
        (news.GOOGLE_PROVIDER, {news.PUBLISHER_PROVIDER: 18}, None, 1),  # The total limit of 19.
        (news.PUBLISHER_PROVIDER, {news.PUBLISHER_PROVIDER: 2, news.GOOGLE_PROVIDER: 17}, None, 0),
        (news.PUBLISHER_PROVIDER, {"other-provider": 500}, None, 16),
    ],
)
def test_remaining_today(provider: str, sent: dict[str, int], budget: int | None, expected: int) -> None:
    assert news.remaining_today(provider, sent, budget) == expected


def test_the_migration_adds_both_providers_off_with_small_budgets() -> None:
    up = MIGRATION.read_text(encoding="utf-8").split("-- migrate:down", 1)[0]
    assert (
        "VALUES ('news-publishers', 'Local publisher RSS feeds (news feed)', false, 'open_data', '{}', '{}', "
        "2000, 16)" in up
    )
    assert "VALUES ('news-google', 'Google News RSS search (news feed)', false, 'open_data', " in up
    assert "ARRAY['/rss/search'], 5000, 2)" in up
    assert "('news.publishers', 'news-publishers', NULL, '{}', interval '1 day', false)" in up
    assert "('news.google', 'news-google', NULL, '{}', interval '1 day', false)" in up
    assert "IF n >= 16 THEN" in up
    # Each seed feed is off: the seed rows do not set the column enabled (default false).
    assert "INSERT INTO core.news_feed (name, feed_url, region, category, area_filter, note) VALUES" in up


def test_the_google_query_names_no_portal_host_and_passes_the_path_prefix() -> None:
    for region in news.REGIONS:
        url = news.google_feed_url(region)
        assert url.startswith("https://news.google.com/rss/search?q=")
        assert portal_hosts_in_text(url) == set()
        assert "when%3A7d" in url


def test_the_connectors_and_schedule_kinds_are_registered() -> None:
    assert get_connector(news.PUBLISHER_CONNECTOR).provider_key == "news-publishers"
    assert get_connector(news.GOOGLE_CONNECTOR).provider_key == "news-google"
    assert get_schedule_kind("news.publishers").connector == news.PUBLISHER_CONNECTOR  # type: ignore[union-attr]
    assert get_schedule_kind("news.google").connector == news.GOOGLE_CONNECTOR  # type: ignore[union-attr]
    assert [r["region"] for r in get_connector(news.GOOGLE_CONNECTOR).plan(None, {})] == ["utah", "boise"]


def test_the_feed_url_check_of_the_table_refuses_unsafe_addresses() -> None:
    # The same regular expression as the CHECK of core.news_feed.feed_url (Python syntax).
    up = MIGRATION.read_text(encoding="utf-8")
    pattern = re.search(r"feed_url ~ '(.*?)'\)", up)
    assert pattern
    rx = re.compile(pattern.group(1).replace("[^[:space:]#\\\\]", r"[^\s#\\]"))
    assert rx.match("https://boisedev.com/feed/")
    assert rx.match("https://www.sltrib.com/arc/outboundfeeds/rss/?outputType=xml")
    for bad in (
        "http://boisedev.com/feed/",
        "https://BoiseDev.com/feed/",
        "https://boisedev.com:8443/feed/",
        "https://user@boisedev.com/feed/",
        "https://boisedev.com/feed/#x",
        "javascript:alert(1)",
    ):
        assert not rx.match(bad), bad

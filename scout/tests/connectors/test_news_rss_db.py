"""Database tests of the news feed connectors (work package NEWS-01).

The tests run only when SCOUT_TEST_PG_URL is set (see tests/jobs/conftest.py).
scout/ops/ci/news.sh starts an empty postgis/postgis:16-3.6 server and sets the variable.

Each run uses the real egress client (scout.egress.http) with an httpx mock transport. The transport
answers with fixture feeds, so no request leaves the computer. The runs connect as scout_worker, so the
tests also prove the grants of the worker role.

Checks of row NEWS-01:
- The publisher feed list is a table. Its enabled rows set the hosts and the paths of the provider row.
- Idaho feeds cover the Boise area only.
- The Google News provider is off after install.
- Fewer than 20 requests each day (code limits from the ledger).
- URL scheme check on each link (rejects in raw.record).
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest

from scout.connectors import news_rss as news
from scout.egress.allowlist import EgressDenied
from scout.egress.http import EgressHttpClient
from scout.ingest.registry import get_connector
from scout.ingest.runner import RunError, RunResult, execute_run
from tests.jobs import fakes
from tests.jobs.conftest import CLEAN_SQL, database, superuser, test_sink  # noqa: F401

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "news_rss"
UTAH_FEED = "https://slnews.example/feed/rss.xml"
IDAHO_FEED = "https://idnews.example/atom/"
GOOGLE_HOST = "news.google.com"

NEWS_CLEAN_SQL = """
DELETE FROM ops.audit_log WHERE table_name IN ('core.news_item', 'core.news_feed');
DELETE FROM core.news_item;
DELETE FROM core.news_feed WHERE created_by = 'test:news-01';
UPDATE core.news_feed SET enabled = false;
DELETE FROM jobs.egress_host;
"""

NEWS_READY_SQL = """
UPDATE ops.setting SET value = 'false', updated_by = 'test' WHERE key = 'egress.global_pause';
UPDATE jobs.provider SET enabled = true, min_gap_ms = 0 WHERE key = 'news-publishers';
UPDATE jobs.provider SET min_gap_ms = 0 WHERE key = 'news-google';
"""


@pytest.fixture
def db(database: dict[str, str]) -> Iterator[dict[str, str]]:  # noqa: F811
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        # The news rows first: they refer to the jobs.run rows that CLEAN_SQL deletes.
        conn.execute(NEWS_CLEAN_SQL)  # type: ignore[arg-type]
        conn.execute(CLEAN_SQL)  # type: ignore[arg-type]
        conn.execute(NEWS_READY_SQL)  # type: ignore[arg-type]
    fakes.reset()
    yield database


@pytest.fixture
def su(db: dict[str, str]) -> Iterator[psycopg.Connection]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        yield conn


def add_feed(
    su: psycopg.Connection,
    url: str,
    region: str,
    *,
    name: str = "Test Publisher",
    enabled: bool = True,
    area_filter: bool = False,
) -> int:
    row = su.execute(
        """
        INSERT INTO core.news_feed (name, feed_url, region, area_filter, enabled, created_by, updated_by)
        VALUES (%s, %s, %s, %s, %s, 'test:news-01', 'test:news-01') RETURNING id
        """,
        (name, url, region, area_filter, enabled),
    ).fetchone()
    assert row is not None
    return int(row[0])


class Server:
    """Mock feed server. Each URL (no query) maps to a status, a body and headers."""

    def __init__(self, routes: dict[str, tuple[int, bytes, dict[str, str]]] | None = None) -> None:
        self.routes = routes or {}
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        key = f"{request.url.scheme}://{request.url.host}{request.url.path}"
        if request.url.host == GOOGLE_HOST and "Lehi" in request.url.params.get("q", ""):
            key += "#utah"
        if key not in self.routes:
            return httpx.Response(404, text="not found")
        code, body, headers = self.routes[key]
        return httpx.Response(code, content=body, headers=headers)


def feed(name: str) -> tuple[int, bytes, dict[str, str]]:
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    d2 = now - timedelta(days=2)
    d1 = now - timedelta(days=1)
    text = (FIXTURES / name).read_text(encoding="utf-8")
    text = (
        text.replace("Thu, 12 Nov 2026", d2.strftime("%a, %d %b %Y"))
        .replace("Fri, 13 Nov 2026", d1.strftime("%a, %d %b %Y"))
        .replace("2026-11-12T", f"{d2.strftime('%Y-%m-%d')}T")
        .replace("2026-11-13T", f"{d1.strftime('%Y-%m-%d')}T")
    )
    return 200, text.encode("utf-8"), {"content-type": "application/rss+xml"}


def google_routes() -> dict[str, Any]:
    # One path for both regions. The handler answers the utah query (it names Lehi) with the Utah fixture.
    return {
        f"https://{GOOGLE_HOST}/rss/search": feed("google_boise.xml"),
        f"https://{GOOGLE_HOST}/rss/search#utah": feed("utah_publisher.xml"),
    }


def run(db: dict[str, str], connector: str, server: Server) -> RunResult:
    async def go() -> RunResult:
        pool = fakes.worker_pool(db["worker"])
        await pool.open(wait=True)
        client = EgressHttpClient(pool, container="worker", transport=httpx.MockTransport(server.handler))
        try:
            return await execute_run(pool, get_connector(connector), egress=client)
        finally:
            await client.aclose()
            await pool.close()

    return asyncio.run(go())


def items(su: psycopg.Connection) -> dict[str, dict[str, Any]]:
    cur = su.cursor(row_factory=psycopg.rows.dict_row)
    rows = cur.execute(
        """
        SELECT n.*, s.slug AS source FROM core.news_item n JOIN core.source s ON s.id = n.source_id
         ORDER BY n.id
        """
    ).fetchall()
    return {r["title"]: r for r in rows}


def ledger(su: psycopg.Connection, provider: str) -> list[tuple[str, str]]:
    return [
        (r[0], r[1])
        for r in su.execute(
            "SELECT host, outcome FROM jobs.request_log WHERE provider_key = %s ORDER BY id", (provider,)
        )
    ]


def fake_ledger(su: psycopg.Connection, provider: str, count: int) -> None:
    su.execute(
        """
        INSERT INTO jobs.request_log (container, provider_key, host, method, outcome, status_code)
        SELECT 'worker', %s, 'old.example', 'GET', 'ok', 200 FROM generate_series(1, %s)
        """,
        (provider, count),
    )


# ------------------------------------------------------------------ install state and the feed table


def test_install_state(su: psycopg.Connection) -> None:
    # A fresh database: the up part of the migration leaves both providers and both schedules off.
    up = (
        Path(__file__).resolve().parents[2] / "db" / "migrations" / "0400_news_01_news_feeds.sql"
    ).read_text()
    assert "'news-google', 'Google News RSS search (news feed)', false" in up
    rows = su.execute(
        "SELECT key, egress_class, daily_request_budget FROM jobs.provider "
        "WHERE key LIKE 'news-%%' ORDER BY key"
    ).fetchall()
    assert rows == [("news-google", "open_data", 2), ("news-publishers", "open_data", 16)]
    google = su.execute("SELECT hosts, path_prefixes FROM jobs.provider WHERE key = 'news-google'").fetchone()
    assert google == (["news.google.com"], ["/rss/search"])
    src = su.execute(
        "SELECT slug, provider_key, storage_rule, retention_days, trust_rank FROM core.source "
        "WHERE slug LIKE 'news-%%' ORDER BY slug"
    ).fetchall()
    assert src == [
        ("news-google", "news-google", "expire", 30, 80),
        ("news-rss", "news-publishers", "store", None, 70),
    ]
    seeds = su.execute("SELECT count(*), count(*) FILTER (WHERE enabled) FROM core.news_feed").fetchone()
    assert seeds is not None and seeds[0] == 6 and seeds[1] == 0
    # No enabled feed: the provider has no host.
    assert su.execute("SELECT hosts FROM jobs.provider WHERE key = 'news-publishers'").fetchone() == ([],)


def test_enabled_feeds_set_the_provider_hosts_and_paths(su: psycopg.Connection) -> None:
    a = add_feed(su, UTAH_FEED, "utah")
    add_feed(su, IDAHO_FEED, "boise", enabled=False)
    row = su.execute(
        "SELECT hosts, path_prefixes FROM jobs.provider WHERE key = 'news-publishers'"
    ).fetchone()
    assert row == (["slnews.example"], ["slnews.example/feed/rss.xml"])
    su.execute("UPDATE core.news_feed SET enabled = true WHERE feed_url = %s", (IDAHO_FEED,))
    row = su.execute(
        "SELECT hosts, path_prefixes FROM jobs.provider WHERE key = 'news-publishers'"
    ).fetchone()
    assert row == (
        ["idnews.example", "slnews.example"],
        ["idnews.example/atom/", "slnews.example/feed/rss.xml"],
    )
    su.execute("DELETE FROM core.news_feed WHERE id = %s", (a,))
    row = su.execute(
        "SELECT hosts, path_prefixes FROM jobs.provider WHERE key = 'news-publishers'"
    ).fetchone()
    assert row == (["idnews.example"], ["idnews.example/atom/"])


def test_the_table_refuses_a_17th_enabled_feed(su: psycopg.Connection) -> None:
    for i in range(16):
        add_feed(su, f"https://p{i}.example/feed/", "utah")
    with pytest.raises(psycopg.errors.CheckViolation, match="16 enabled feeds"):
        add_feed(su, "https://p16.example/feed/", "utah")
    add_feed(su, "https://p16.example/feed/", "utah", enabled=False)
    with pytest.raises(psycopg.errors.CheckViolation):
        su.execute("UPDATE core.news_feed SET enabled = true WHERE feed_url = 'https://p16.example/feed/'")


@pytest.mark.parametrize(
    "url",
    [
        "http://plain.example/feed/",
        "https://www.zillow.com/news/feed/",
        "https://news.realtor.com/feed/",
        "https://news.google.com/rss/search?q=x",
        "https://192.0.2.3/feed/",
        "https://Upper.example/feed/",
        "https://port.example:8443/feed/",
        "https://user@login.example/feed/",
        "javascript:alert(1)",
    ],
)
def test_the_table_refuses_an_unsafe_feed_url(su: psycopg.Connection, url: str) -> None:
    # A URL with no https host fails the NOT NULL rule of the generated column host first.
    with pytest.raises(psycopg.errors.IntegrityError):
        add_feed(su, url, "utah")


def test_the_egress_client_refuses_a_path_outside_the_feed_list(
    db: dict[str, str], su: psycopg.Connection
) -> None:
    add_feed(su, UTAH_FEED, "utah")
    server = Server({UTAH_FEED: feed("utah_publisher.xml")})

    async def go() -> None:
        pool = fakes.worker_pool(db["worker"])
        await pool.open(wait=True)
        client = EgressHttpClient(pool, container="worker", transport=httpx.MockTransport(server.handler))
        try:
            with pytest.raises(EgressDenied):
                await client.get("https://slnews.example/admin/", provider_key=news.PUBLISHER_PROVIDER)
            with pytest.raises(EgressDenied):
                await client.get("https://idnews.example/atom/", provider_key=news.PUBLISHER_PROVIDER)
        finally:
            await client.aclose()
            await pool.close()

    asyncio.run(go())
    assert server.requests == []


# ------------------------------------------------------------------ publisher runs


def test_publisher_run_stores_items_and_applies_the_rules(db: dict[str, str], su: psycopg.Connection) -> None:
    utah = add_feed(su, UTAH_FEED, "utah", name="SL Test News")
    idaho = add_feed(su, IDAHO_FEED, "boise", name="ID Test News")
    server = Server({UTAH_FEED: feed("utah_publisher.xml"), IDAHO_FEED: feed("idaho_statewide.xml")})
    result = run(db, news.PUBLISHER_CONNECTOR, server)
    assert result.outcome == "ok"
    assert result.requests_made == 2
    assert len(server.requests) == 2
    assert all(r.headers.get("cookie") is None for r in server.requests)
    got = items(su)
    # Utah: the area filter of the row is off. The old item is not stored. Unsafe links are rejects.
    assert set(got) == {
        "Salt Lake City council approves 300-unit apartment project near TRAX",
        "Lehi tech campus opens new cafe",
        "St. George water rates rise",
        "Boise planning commission backs Barber Valley subdivision",
        "Meridian school board sets bond vote",
    }
    first = got["Salt Lake City council approves 300-unit apartment project near TRAX"]
    assert first["url"] == "https://slnews.example/2026/11/apartments?id=7"
    assert first["publisher"] == "SL Test News"
    assert first["category"] == "development"
    assert first["source"] == "news-rss"
    assert first["created_by"] == "connector:news-rss"
    # Idaho: Boise area only (Nampa and Coeur d'Alene items give no row).
    assert {r["region"] for r in got.values() if r["publisher"] == "ID Test News"} == {"boise"}
    rejects = su.execute(
        "SELECT parse_error FROM raw.record WHERE parse_status = 'reject' ORDER BY parse_error"
    ).fetchall()
    assert len(rejects) == 2
    assert all(r[0].startswith("URL scheme check:") for r in rejects)
    status = dict(
        (r[0], r[1:])
        for r in su.execute("SELECT id, last_status, last_http_status, last_item_count FROM core.news_feed")
    )
    assert status[utah] == ("ok", 200, 6)
    assert status[idaho] == ("ok", 200, 4)
    assert ledger(su, news.PUBLISHER_PROVIDER) == [("slnews.example", "ok"), ("idnews.example", "ok")]

    # A second run with the same feeds adds no row.
    again = run(db, news.PUBLISHER_CONNECTOR, server)
    assert again.outcome == "ok"
    assert len(items(su)) == 5


def test_a_failing_feed_does_not_stop_the_other_feeds(db: dict[str, str], su: psycopg.Connection) -> None:
    moved = add_feed(su, "https://moved.example/rss", "utah")
    broken = add_feed(su, "https://broken.example/rss", "utah")
    bad_xml = add_feed(su, "https://badxml.example/rss", "utah")
    bomb = add_feed(su, "https://bomb.example/rss", "utah")
    good = add_feed(su, UTAH_FEED, "utah")
    server = Server(
        {
            "https://moved.example/rss": (301, b"", {"location": "https://moved.example/new-feed?token=abc"}),
            "https://broken.example/rss": (500, b"error", {}),
            "https://badxml.example/rss": (200, b"<html>not a feed</html>", {}),
            "https://bomb.example/rss": feed("entity_bomb.xml"),
            UTAH_FEED: feed("utah_publisher.xml"),
        }
    )
    result = run(db, news.PUBLISHER_CONNECTOR, server)
    assert result.outcome == "ok"
    assert result.requests_made == 5
    rows = {
        r[0]: r[1:]
        for r in su.execute("SELECT id, last_status, last_http_status, last_error FROM core.news_feed")
    }
    assert rows[moved][0:2] == ("redirect", 301)
    assert "https://moved.example/new-feed" in rows[moved][2] and "token" not in rows[moved][2]
    assert rows[broken][0:2] == ("http_error", 500)
    assert rows[bad_xml][0] == "parse_error"
    assert rows[bomb][0] == "parse_error" and "DOCTYPE" in rows[bomb][2]
    assert rows[good][0] == "ok"
    assert len(items(su)) == 3
    # The client followed no redirect.
    assert [r.url.host for r in server.requests].count("moved.example") == 1


@pytest.mark.parametrize("code", [403, 429])
def test_a_block_keeps_the_items_of_the_feeds_before_it(
    db: dict[str, str], su: psycopg.Connection, code: int
) -> None:
    first = add_feed(su, UTAH_FEED, "utah")
    blocker = add_feed(su, "https://blocker.example/rss", "utah")
    last = add_feed(su, IDAHO_FEED, "boise", name="Test Idaho Statewide")
    routes = {
        UTAH_FEED: feed("utah_publisher.xml"),
        "https://blocker.example/rss": (code, b"no bots", {}),
        IDAHO_FEED: feed("idaho_statewide.xml"),
    }
    server = Server(routes)
    result = run(db, news.PUBLISHER_CONNECTOR, server)
    # The run stores the items of the feed that it read before the block.
    assert result.outcome == "ok"
    assert [r.url.host for r in server.requests] == ["slnews.example", "blocker.example"]
    stored = items(su)
    assert len(stored) == 3 and {r["region"] for r in stored.values()} == {"utah"}
    rows = {
        r[0]: r[1:]
        for r in su.execute("SELECT id, last_status, last_http_status, last_error FROM core.news_feed")
    }
    assert rows[first][0] == "ok"
    assert rows[blocker][0:2] == ("http_error", code)
    assert "blocked the read" in rows[blocker][2]
    assert rows[last][0] is None
    # The provider pause of the framework stays.
    state = su.execute(
        "SELECT enabled, paused_until > now(), block_count FROM jobs.provider WHERE key = 'news-publishers'"
    ).fetchone()
    assert state == (True, True, 1)

    # The next run (after the pause) reads the feed with the block status last.
    # Each other feed gives its items. A good read ends the block sequence, so the provider stays on.
    for _ in range(3):
        su.execute("UPDATE jobs.provider SET paused_until = NULL WHERE key = 'news-publishers'")
        server = Server(routes)
        result = run(db, news.PUBLISHER_CONNECTOR, server)
        assert result.outcome == "ok"
        assert [r.url.host for r in server.requests] == [
            "slnews.example",
            "idnews.example",
            "blocker.example",
        ]
        assert len(items(su)) > 3
        state = su.execute(
            "SELECT enabled, block_count FROM jobs.provider WHERE key = 'news-publishers'"
        ).fetchone()
        assert state == (True, 1)


def test_a_block_at_the_first_feed_ends_the_run_blocked(db: dict[str, str], su: psycopg.Connection) -> None:
    blocker = add_feed(su, "https://blocker.example/rss", "utah")
    good = add_feed(su, UTAH_FEED, "utah")
    server = Server(
        {"https://blocker.example/rss": (403, b"no bots", {}), UTAH_FEED: feed("utah_publisher.xml")}
    )
    result = run(db, news.PUBLISHER_CONNECTOR, server)
    assert result.outcome == "blocked"
    assert len(server.requests) == 1
    rows = dict(su.execute("SELECT id, last_http_status FROM core.news_feed").fetchall())
    # The admin sees which feed caused the block.
    assert rows[blocker] == 403 and rows[good] is None


def test_the_publisher_run_purges_google_rows_when_google_is_off(
    db: dict[str, str], su: psycopg.Connection
) -> None:
    # The Google News provider is off (install state). One Google row is 31 days old, one is 29 days old.
    assert su.execute("SELECT enabled FROM jobs.provider WHERE key = 'news-google'").fetchone() == (False,)
    su.execute(
        """
        INSERT INTO core.news_item (url, url_hash, title, region, published_at, source_id, created_by,
                                    updated_by)
        SELECT 'https://news.google.com/rss/articles/' || t, sha256(t::bytea), t, 'boise',
               now() - make_interval(days => d), s.id, 'connector:news-google', 'connector:news-google'
          FROM core.source s, (VALUES ('Old Google story', 31), ('New Google story', 29)) v(t, d)
         WHERE s.slug = 'news-google'
        """
    )
    # A publisher row of the same age stays. The purge covers the Google source only.
    su.execute(
        """
        INSERT INTO core.news_item (url, url_hash, title, region, published_at, source_id, created_by,
                                    updated_by)
        SELECT 'https://slnews.example/old', sha256('pub-old'), 'Old publisher story', 'utah',
               now() - interval '31 days', id, 'connector:news-rss', 'connector:news-rss'
          FROM core.source WHERE slug = 'news-rss'
        """
    )
    add_feed(su, UTAH_FEED, "utah")
    result = run(db, news.PUBLISHER_CONNECTOR, Server({UTAH_FEED: feed("utah_publisher.xml")}))
    assert result.outcome == "ok"
    got = items(su)
    assert "Old Google story" not in got
    assert "New Google story" in got
    assert "Old publisher story" in got


def test_the_daily_limit_stops_the_publisher_run(db: dict[str, str], su: psycopg.Connection) -> None:
    a = add_feed(su, UTAH_FEED, "utah")
    b = add_feed(su, IDAHO_FEED, "boise")
    fake_ledger(su, news.PUBLISHER_PROVIDER, 15)
    server = Server({UTAH_FEED: feed("utah_publisher.xml"), IDAHO_FEED: feed("idaho_statewide.xml")})
    result = run(db, news.PUBLISHER_CONNECTOR, server)
    # One request is left today: the first feed. The second feed is skipped.
    assert result.outcome == "ok"
    assert result.requests_made == 1
    status = dict(
        su.execute("SELECT id, last_status FROM core.news_feed WHERE id IN (%s, %s)", (a, b)).fetchall()
    )
    assert status == {a: "ok", b: "skipped_limit"}
    # The next run on the same day sends no request.
    again = run(db, news.PUBLISHER_CONNECTOR, server)
    assert again.outcome == "budget"
    assert again.requests_made == 0
    assert len(server.requests) == 1


def test_the_total_limit_of_both_providers(db: dict[str, str], su: psycopg.Connection) -> None:
    add_feed(su, UTAH_FEED, "utah")
    fake_ledger(su, news.GOOGLE_PROVIDER, 19)
    server = Server({UTAH_FEED: feed("utah_publisher.xml")})
    result = run(db, news.PUBLISHER_CONNECTOR, server)
    assert result.outcome == "budget"
    assert server.requests == []


def test_a_disabled_provider_sends_no_request(db: dict[str, str], su: psycopg.Connection) -> None:
    add_feed(su, UTAH_FEED, "utah")
    su.execute("UPDATE jobs.provider SET enabled = false WHERE key = 'news-publishers'")
    server = Server({UTAH_FEED: feed("utah_publisher.xml")})
    result = run(db, news.PUBLISHER_CONNECTOR, server)
    assert result.outcome == "blocked"
    assert server.requests == []


# ------------------------------------------------------------------ Google News


def test_google_news_is_off_after_install(db: dict[str, str], su: psycopg.Connection) -> None:
    server = Server(google_routes())
    result = run(db, news.GOOGLE_CONNECTOR, server)
    assert result.outcome == "blocked"
    assert result.requests_made == 0
    assert server.requests == []


def enable_google(su: psycopg.Connection) -> None:
    su.execute("UPDATE jobs.provider SET enabled = true WHERE key = 'news-google'")


def test_google_run_and_the_duplicate_rule(db: dict[str, str], su: psycopg.Connection) -> None:
    enable_google(su)
    server = Server(google_routes())
    result = run(db, news.GOOGLE_CONNECTOR, server)
    assert result.outcome == "ok"
    assert result.requests_made == 2
    for req in server.requests:
        assert req.url.host == GOOGLE_HOST and req.url.path == "/rss/search"
    got = items(su)
    # The boise query keeps the Boise-area items only (the Idaho Falls item gives no row).
    assert {r["region"] for r in got.values()} == {"utah", "boise"}
    boise = {t: r for t, r in got.items() if r["region"] == "boise"}
    assert set(boise) == {
        "Boise planning commission backs Barber Valley subdivision",
        "Ada County home prices hold steady in October",
    }
    barber = boise["Boise planning commission backs Barber Valley subdivision"]
    assert barber["source"] == "news-google"
    assert barber["url"].startswith("https://news.google.com/rss/articles/")

    # The publisher feed has the same story. The publisher wins: its link and its source replace Google.
    add_feed(su, IDAHO_FEED, "boise", name="Test Idaho Statewide")
    run(db, news.PUBLISHER_CONNECTOR, Server({IDAHO_FEED: feed("idaho_statewide.xml")}))
    after = su.execute(
        """
        SELECT n.url, s.slug, n.summary FROM core.news_item n JOIN core.source s ON s.id = n.source_id
         WHERE n.region = 'boise' AND n.title = 'Boise planning commission backs Barber Valley subdivision'
        """
    ).fetchall()
    assert after == [
        (
            "https://idnews.example/2026/11/barber-valley",
            "news-rss",
            "The plan adds 120 homes in southeast Boise.",
        )
    ]

    # The next Google run keeps the publisher row and adds no copy.
    run(db, news.GOOGLE_CONNECTOR, Server(google_routes()))
    count = su.execute(
        "SELECT count(*) FROM core.news_item WHERE region = 'boise' AND title LIKE 'Boise planning%%'"
    ).fetchone()
    assert count == (1,)


def test_google_limit_and_purge(db: dict[str, str], su: psycopg.Connection) -> None:
    enable_google(su)
    # An expired Google row (published 40 days ago).
    su.execute(
        """
        INSERT INTO core.news_item (url, url_hash, title, region, published_at, source_id, created_by,
                                    updated_by)
        SELECT 'https://news.google.com/rss/articles/OLD', sha256('old'), 'Old Boise story', 'boise',
               now() - interval '40 days', id, 'connector:news-google', 'connector:news-google'
          FROM core.source WHERE slug = 'news-google'
        """
    )
    # 18 requests today: only one more news request is permitted (total limit 19).
    fake_ledger(su, news.PUBLISHER_PROVIDER, 18)
    server = Server(google_routes())
    result = run(db, news.GOOGLE_CONNECTOR, server)
    assert result.outcome == "budget"
    assert len(server.requests) == 1
    # The purge runs in its own transaction. The run kept no partial data.
    assert "Old Boise story" not in items(su)
    assert items(su) == {}


def test_hidden_and_locked_rows_stay(db: dict[str, str], su: psycopg.Connection) -> None:
    add_feed(su, UTAH_FEED, "utah")
    server = Server({UTAH_FEED: feed("utah_publisher.xml")})
    run(db, news.PUBLISHER_CONNECTOR, server)
    su.execute(
        "UPDATE core.news_item SET hidden_at = now(), hidden_by = 'user:1' WHERE title LIKE 'Lehi tech%%'"
    )
    su.execute(
        "UPDATE core.news_item SET category = 'community', locked_fields = '{category}' "
        "WHERE title LIKE 'Salt Lake City council%%'"
    )
    su.execute("DELETE FROM jobs.egress_host")
    run(db, news.PUBLISHER_CONNECTOR, server)
    got = items(su)
    assert got["Lehi tech campus opens new cafe"]["hidden_at"] is not None
    assert (
        got["Salt Lake City council approves 300-unit apartment project near TRAX"]["category"] == "community"
    )


def test_a_run_error_keeps_no_partial_data(db: dict[str, str], su: psycopg.Connection) -> None:
    enable_google(su)
    server = Server({})  # 404 for each query.
    with pytest.raises(RunError):
        run(db, news.GOOGLE_CONNECTOR, server)
    assert items(su) == {}

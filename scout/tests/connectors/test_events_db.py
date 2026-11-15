"""Database tests of the event connectors (work package EVT-01).

The tests run only when SCOUT_TEST_PG_URL is set (see tests/jobs/conftest.py).
scout/ops/ci/events.sh starts an empty postgis/postgis:16-3.6 server and sets the variable.

Each run uses the real egress client (scout.egress.http) with an httpx mock transport. The mock answers
for app.ticketmaster.com, nowplayingutah.com and geocoding.geo.census.gov. No request leaves the computer.
The tests connect as scout_worker, so they also prove the grants of the worker role.

Checks of row EVT-01:
- Ticketmaster: 120 calls or fewer each day, purge 30 days after the end, terms clause in core.source.
- NowPlayingUtah: the provider is off until the permission and the client name exist.
- A 403 starts the stop rule (24 hours).
- The dedupe rule joins a show in both sources.
- Venue addresses geocode one time through the Census geocoder with a cache.
- Only events with a venue point inside a collection polygon are stored (the Nampa event gives no row).
- add_event items of the review list with an address and no point are geocoded and decided again.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs
from zoneinfo import ZoneInfo

import httpx
import psycopg
import pytest
from psycopg.rows import dict_row

from scout.connectors import census_geocoder, events_maintain, nowplayingutah, ticketmaster
from scout.egress.http import EgressHttpClient
from scout.ingest import event_match as em
from scout.ingest.registry import get_connector
from scout.ingest.runner import RunError, RunResult, execute_run
from tests.jobs import fakes
from tests.jobs.conftest import CLEAN_SQL, database, superuser, test_sink  # noqa: F401

AREA_SEED = Path(__file__).resolve().parents[2] / "db" / "seeds" / "areas.sql"
MIGRATION = Path(__file__).resolve().parents[2] / "db" / "migrations" / "0410_evt_01_events.sql"
KEY = "evt01TestKeyNotReal42"
DENVER = ZoneInfo("America/Denver")
BOISE = ZoneInfo("America/Boise")

EVT_CLEAN_SQL = """
DELETE FROM ops.audit_log;
DELETE FROM core.submission_item;
DELETE FROM ops.change_set;
DELETE FROM core.submission;
DELETE FROM ops.review_item;
DELETE FROM core.event;
DELETE FROM core.place;
DELETE FROM ops.geocode_cache;
DELETE FROM ops.setting WHERE key = 'events.nowplayingutah';
"""

EVT_READY_SQL = """
UPDATE ops.setting SET value = 'false', updated_by = 'test' WHERE key = 'egress.global_pause';
UPDATE jobs.provider SET enabled = true, min_gap_ms = 0 WHERE key IN ('ticketmaster', 'census-geocoder');
UPDATE jobs.provider SET min_gap_ms = 0 WHERE key = 'nowplayingutah';
DELETE FROM jobs.egress_host;
"""

NPU_SETTING = {
    "permission": "Utah Cultural Alliance email of 2026-12-01",
    "client_name": "ScoutGuide/2 (test)",
}


@pytest.fixture(scope="module")
def seeded(database: dict[str, str]) -> dict[str, str]:  # noqa: F811
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        conn.execute(AREA_SEED.read_text(encoding="utf-8"))  # type: ignore[arg-type]
    return database


@pytest.fixture
def db(seeded: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, str]]:
    with psycopg.connect(seeded["dsn"], autocommit=True) as conn:
        conn.execute(EVT_CLEAN_SQL)  # type: ignore[arg-type]
        conn.execute(CLEAN_SQL)  # type: ignore[arg-type]
        conn.execute(EVT_READY_SQL)  # type: ignore[arg-type]
    fakes.reset()
    monkeypatch.setenv(ticketmaster.KEY_ENV, KEY)
    yield seeded


@pytest.fixture
def su(db: dict[str, str]) -> Iterator[psycopg.Connection]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        yield conn


# ------------------------------------------------------------------ fixture data


def local_day(days: int, tz: ZoneInfo = DENVER) -> date:
    return datetime.now(tz).date() + timedelta(days=days)


def when(days: int, hour: int, minute: int = 0, tz: ZoneInfo = DENVER) -> datetime:
    return datetime.combine(local_day(days, tz), time(hour, minute), tz)


def venue(
    vid: str,
    name: str,
    lat: float,
    lon: float,
    line1: str,
    city: str,
    state: str,
    postal: str,
    tz: str = "America/Denver",
) -> dict[str, Any]:
    return {
        "name": name,
        "type": "venue",
        "id": vid,
        "postalCode": postal,
        "timezone": tz,
        "city": {"name": city},
        "state": {"stateCode": state},
        "address": {"line1": line1},
        "location": {"latitude": str(lat), "longitude": str(lon)},
    }


DELTA = venue(
    "KovZpZAEvt01", "Delta Center", 40.76829, -111.90106, "301 South Temple", "Salt Lake City", "UT", "84101"
)
LEHI = venue(
    "KovZpZAEvt02", "Lehi Legacy Center", 40.3916, -111.8508, "123 N Center St", "Lehi", "UT", "84043"
)
DEER_VALLEY = venue(
    "KovZpZAEvt03",
    "Deer Valley Amphitheater",
    40.637,
    -111.478,
    "2250 Deer Valley Dr S",
    "Park City",
    "UT",
    "84060",
)
BOISE_ARENA = venue(
    "KovZpZAEvt04",
    "Idaho Central Arena",
    43.6136,
    -116.2045,
    "233 S Capitol Blvd",
    "Boise",
    "ID",
    "83702",
    "America/Boise",
)
NAMPA = venue(
    "KovZpZAEvt05",
    "Ford Idaho Center",
    43.5807,
    -116.5216,
    "16200 Idaho Center Blvd",
    "Nampa",
    "ID",
    "83687",
    "America/Boise",
)


def tm_event(
    eid: str, name: str, start: datetime, where: dict[str, Any], segment: str = "Music"
) -> dict[str, Any]:
    local = start.astimezone(ZoneInfo(where["timezone"]))
    return {
        "name": name,
        "type": "event",
        "id": eid,
        "test": False,
        "url": f"https://www.ticketmaster.com/event/{eid}",
        "images": [{"ratio": "16_9", "url": f"https://s1.ticketm.net/dam/{eid}_16_9.jpg", "width": 1024}],
        "dates": {
            "start": {
                "localDate": local.date().isoformat(),
                "localTime": local.time().isoformat(),
                "dateTime": start.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
            "timezone": where["timezone"],
            "status": {"code": "onsale"},
        },
        "classifications": [{"primary": True, "segment": {"name": segment}, "genre": {"name": "Rock"}}],
        "priceRanges": [{"min": 10, "max": 20}],
        "_embedded": {"venues": [where]},
    }


def utah_events() -> list[dict[str, Any]]:
    return [
        tm_event("EvtJonas", "Jonas Brothers", when(5, 19, 30), DELTA),
        tm_event("EvtLehi", "Lehi Pops Concert", when(6, 18), LEHI),
        tm_event("EvtDeer", "Summer Sounds at Deer Valley", when(6, 19), DEER_VALLEY),
        tm_event("EvtPark", "Parking: Jonas Brothers", when(5, 17), DELTA),
    ]


def boise_events() -> list[dict[str, Any]]:
    return [
        tm_event("EvtBoise", "Boise Comedy Night", when(7, 20, tz=BOISE), BOISE_ARENA),
        tm_event("EvtNampa", "Nampa Rodeo Finals", when(7, 19, tz=BOISE), NAMPA, segment="Sports"),
    ]


def ical_time(moment: datetime) -> str:
    return moment.astimezone(DENVER).strftime("%Y%m%dT%H%M%S")


def npu_feed() -> str:
    jonas = when(5, 20)  # 30 minutes after the Ticketmaster time: Ticketmaster wins the start time.
    k1, k2 = when(6, 19), when(7, 19)
    market = when(4, 0)
    past = when(-10, 19)
    events = [
        (
            "48213-x-1930",
            jonas,
            "Jonas Brothers: Greetings from Your Hometown Tour",
            "301 South Temple\\, Salt Lake City\\, UT 84101",
            "The brothers play the Delta Center.",
            "Music",
        ),
        (
            "55501-a-1900",
            k1,
            "Indie Night at Kilby",
            "741 W Kilby Ct\\, Salt Lake City\\, UT 84101",
            None,
            None,
        ),
        (
            "55501-b-1900",
            k2,
            "Indie Night at Kilby",
            "741 W Kilby Ct\\, Salt Lake City\\, UT 84101",
            None,
            None,
        ),
        (
            "60001-x-0000",
            market,
            "Downtown Farmers Market",
            "300 S 200 W\\, Salt Lake City\\, UT 84101",
            None,
            "Markets",
        ),
        ("80001-x-1900", when(6, 19), "Red Rock Show", "86 S Main St\\, St. George\\, UT 84770", None, None),
        ("90001-x-1900", past, "Old Show", "741 W Kilby Ct\\, Salt Lake City\\, UT 84101", None, None),
    ]
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "X-WR-TIMEZONE:America/Boise"]
    for uid, start, title, loc, desc, cat in events:
        lines += [
            "BEGIN:VEVENT",
            f"UID:{uid}@nowplayingutah.com",
            f"DTSTART:{ical_time(start)}",
            f"SUMMARY:{title}",
            f"LOCATION:{loc}",
            f"URL:https://nowplayingutah.com/event/{uid}/",
        ]
        if desc:
            lines.append(f"DESCRIPTION:{desc}")
        if cat:
            lines.append(f"CATEGORIES:{cat}")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


GEOCODES: dict[str, tuple[float, float]] = {
    "301 south temple salt lake city ut 84101": (40.769288566905, -111.899749454832),
    "741 w kilby ct salt lake city ut 84101": (40.7539, -111.9067),
    "300 s 200 w salt lake city ut 84101": (40.7614, -111.8967),
    "86 s main st st george ut 84770": (37.1077, -113.5841),
    "1 e main st nampa id 83651": (43.5794, -116.5600),
    "100 s 300 w salt lake city ut 84101": (40.7666, -111.8994),
}


class Server:
    """Mock of the three hosts. It records each request."""

    def __init__(
        self,
        *,
        tm: dict[str, list[dict[str, Any]]] | None = None,
        feed: str | None = None,
        status: dict[str, list[int]] | None = None,
        tm_total: int | None = None,
    ) -> None:
        self.tm = tm if tm is not None else {"utah": utah_events(), "boise": boise_events()}
        self.feed = feed if feed is not None else npu_feed()
        self.status = {k: list(v) for k, v in (status or {}).items()}
        self.tm_total = tm_total
        self.requests: list[httpx.Request] = []

    def count(self, host: str) -> int:
        return sum(1 for r in self.requests if r.url.host == host)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        host = request.url.host
        queue = self.status.get(host)
        if queue:
            code = queue.pop(0)
            if code != 200:
                return httpx.Response(code, text="refused")
        if host == "app.ticketmaster.com":
            return self._tm(request)
        if host == "nowplayingutah.com":
            assert request.headers["user-agent"] == NPU_SETTING["client_name"]
            return httpx.Response(200, text=self.feed, headers={"content-type": "text/calendar"})
        if host == "geocoding.geo.census.gov":
            return self._census(request)
        raise AssertionError(f"The test sent a request to {host}.")

    def _tm(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/discovery/v2/events.json"
        q = {k: v[0] for k, v in parse_qs(request.url.query.decode()).items()}
        assert q["apikey"] == KEY and q["unit"] == "miles"
        region = next(r for r in ticketmaster.REGIONS if ticketmaster.geohash(r.lat, r.lon) == q["geoPoint"])
        lo = datetime.strptime(q["startDateTime"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        hi = datetime.strptime(q["endDateTime"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        found = [
            e
            for e in self.tm.get(region.key, [])
            if lo <= datetime.fromisoformat(e["dates"]["start"]["dateTime"].replace("Z", "+00:00")) < hi
        ]
        size, page = int(q["size"]), int(q["page"])
        part = found[page * size : (page + 1) * size]
        if self.tm_total is not None and not part:
            # A busy window: one filler event outside the collection polygons for each page.
            where = DEER_VALLEY if region.key == "utah" else NAMPA
            fill_id = f"Fill{region.key}{lo:%Y%m%d%H}p{page}"
            part = [tm_event(fill_id, f"Filler {fill_id}", lo + timedelta(hours=1), where)]
        total = self.tm_total if self.tm_total is not None else len(found)
        body: dict[str, Any] = {
            "page": {"size": size, "totalElements": total, "totalPages": -(-total // size), "number": page}
        }
        if part:
            body["_embedded"] = {"events": part}
        return httpx.Response(200, json=body)

    def _census(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/geocoder/locations/onelineaddress"
        q = {k: v[0] for k, v in parse_qs(request.url.query.decode()).items()}
        assert q["benchmark"] == "Public_AR_Current" and q["format"] == "json"
        point = GEOCODES.get(em.address_norm(q["address"]) or "")
        matches = (
            []
            if point is None
            else [{"coordinates": {"x": point[1], "y": point[0]}, "matchedAddress": q["address"].upper()}]
        )
        return httpx.Response(200, json={"result": {"input": {}, "addressMatches": matches}})


def run(dsn: str, key: str, server: Server, params: dict[str, Any] | None = None) -> RunResult:
    async def go() -> RunResult:
        pool = fakes.worker_pool(dsn)
        await pool.open(wait=True)
        client = EgressHttpClient(pool, container="worker", transport=httpx.MockTransport(server.handler))
        try:
            return await execute_run(pool, get_connector(key), egress=client, params=params)
        except RunError as exc:
            return exc.result
        finally:
            await client.aclose()
            await pool.close()

    return asyncio.run(go())


def events(su: psycopg.Connection) -> dict[str, dict[str, Any]]:
    cur = su.cursor(row_factory=dict_row)
    rows = cur.execute(
        """
        SELECT e.*, s.slug AS source, ST_Y(e.geom::geometry) AS lat, ST_X(e.geom::geometry) AS lon,
               (SELECT slug FROM core.area WHERE id = e.city_area_id) AS city_area,
               (SELECT array_agg(DISTINCT rs.slug ORDER BY rs.slug) FROM raw.record r
                  JOIN core.source rs ON rs.id = r.source_id
                 WHERE r.entity_type = 'event' AND r.entity_id = e.id) AS raw_sources
          FROM core.event e JOIN core.source s ON s.id = e.source_id ORDER BY e.id
        """
    ).fetchall()
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        out.setdefault(r["title"], r)
        out[f"{r['title']}#{r['id']}"] = r
    return out


def source_id(su: psycopg.Connection, slug: str) -> int:
    row = su.execute("SELECT id FROM core.source WHERE slug = %s", (slug,)).fetchone()
    assert row is not None
    return int(row[0])


def ledger(su: psycopg.Connection, provider: str) -> int:
    row = su.execute("SELECT count(*) FROM jobs.request_log WHERE provider_key = %s", (provider,)).fetchone()
    return int(row[0]) if row else 0


def enable_npu(su: psycopg.Connection) -> None:
    su.execute("UPDATE jobs.provider SET enabled = true, pause_reason = NULL WHERE key = 'nowplayingutah'")
    su.execute(
        "INSERT INTO ops.setting (key, value, updated_by) VALUES ('events.nowplayingutah', %s, 'test') "
        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
        (json.dumps(NPU_SETTING),),
    )


# ------------------------------------------------------------------ migration


def test_migration_rows(su: psycopg.Connection) -> None:
    text = MIGRATION.read_text()
    up = text.split("-- migrate:down", 1)[0]
    rows = {
        r[0]: r[1:]
        for r in su.execute(
            "SELECT key, egress_class, hosts, path_prefixes, daily_request_budget FROM jobs.provider "
            "WHERE key IN ('ticketmaster', 'nowplayingutah', 'census-geocoder')"
        )
    }
    assert rows["ticketmaster"] == ("licensed_api", ["app.ticketmaster.com"], ["/discovery/v2/events"], 120)
    assert rows["nowplayingutah"][0] == "open_data" and rows["nowplayingutah"][3] == 2
    assert rows["census-geocoder"] == (
        "open_data",
        ["geocoding.geo.census.gov"],
        ["/geocoder/locations/onelineaddress"],
        300,
    )
    # Each provider is off after install. The NowPlayingUtah row names the missing permission.
    for name in (
        "'Ticketmaster Discovery API', false",
        "'NowPlayingUtah iCal feed', false",
        "'U.S. Census Bureau geocoder', false",
    ):
        assert name in up
    assert "Off until the Utah Cultural Alliance gives permission and a client name" in up
    src = su.execute(
        "SELECT kind, provider_key, storage_rule, retention_days, licence, terms_url FROM core.source "
        "WHERE slug = 'ticketmaster'"
    ).fetchone()
    assert src is not None
    assert src[:4] == ("api", "ticketmaster", "expire", 30)
    assert "reasonable periods" in src[4] and "large number of calls" in src[4] and "120 calls" in src[4]
    assert src[5] == "https://developer.ticketmaster.com/support/terms-of-use/"
    assert "('events.purge', NULL, NULL, '{}', interval '1 day', true)" in up
    assert "('events.ticketmaster', 'ticketmaster', NULL, '{\"months\": 6}', interval '1 day', false)" in up


# ------------------------------------------------------------------ Ticketmaster


def test_ticketmaster_stores_only_events_inside_the_collection_polygons(
    su: psycopg.Connection, db: dict[str, str]
) -> None:
    server = Server()
    result = run(db["worker"], ticketmaster.CONNECTOR_KEY, server)
    assert result.outcome == "ok", result.error
    assert result.complete_pull
    # Two regions times six month windows, one page each.
    assert server.count("app.ticketmaster.com") == 12 == ledger(su, "ticketmaster")
    rows = events(su)
    assert {k for k in rows if "#" not in k} == {"Jonas Brothers", "Lehi Pops Concert", "Boise Comedy Night"}
    # Nampa (Canyon County) and Park City are outside the collection polygons. Parking is not an event.
    jonas = rows["Jonas Brothers"]
    assert jonas["source"] == "ticketmaster" and jonas["city_area"] == "ut-salt-lake-city"
    assert jonas["starts_at"] == when(5, 19, 30)
    assert jonas["ticket_urls"] == ["https://www.ticketmaster.com/event/EvtJonas"]
    assert jonas["review_state"] == "accepted" and jonas["category"] == "music"
    assert rows["Boise Comedy Night"]["tz"] == "America/Boise"
    venues = su.execute(
        "SELECT name, category, tags -> 'venue_keys' FROM core.place ORDER BY name"
    ).fetchall()
    assert [v[0] for v in venues] == ["Delta Center", "Idaho Central Arena", "Lehi Legacy Center"]
    assert all(v[1] == "venue" for v in venues)
    # Each Ticketmaster raw record expires 30 days after the event end (here the start, no end time).
    exp = su.execute(
        "SELECT expires_at FROM raw.record WHERE external_id = 'tm:EvtJonas' AND is_current"
    ).fetchone()
    assert exp is not None and exp[0] == when(5, 19, 30) + timedelta(days=30)
    nampa = su.execute(
        "SELECT entity_id, expires_at IS NOT NULL FROM raw.record WHERE external_id = 'tm:EvtNampa'"
    ).fetchone()
    assert nampa == (None, True)
    # No stored text holds the key.
    for table, col in (("jobs.run", "error"), ("raw.record", "payload::text"), ("raw.record", "source_url")):
        found = su.execute(f"SELECT count(*) FROM {table} WHERE {col} LIKE %s", (f"%{KEY}%",)).fetchone()
        assert found == (0,)


def test_second_run_updates_and_adds_no_row(su: psycopg.Connection, db: dict[str, str]) -> None:
    run(db["worker"], ticketmaster.CONNECTOR_KEY, Server())
    first = su.execute("SELECT count(*) FROM core.event").fetchone()
    result = run(db["worker"], ticketmaster.CONNECTOR_KEY, Server())
    assert result.outcome == "ok"
    assert su.execute("SELECT count(*) FROM core.event").fetchone() == first
    assert su.execute("SELECT count(*) FROM core.place").fetchone() == (3,)


def test_ticketmaster_daily_limit_120(su: psycopg.Connection, db: dict[str, str]) -> None:
    su.execute(
        """
        INSERT INTO jobs.request_log (container, provider_key, host, method, status_code, outcome)
        SELECT 'worker', 'ticketmaster', 'app.ticketmaster.com', 'GET', 200, 'ok' FROM generate_series(1, 120)
        """
    )
    server = Server()
    result = run(db["worker"], ticketmaster.CONNECTOR_KEY, server)
    assert result.outcome == "budget"
    assert server.count("app.ticketmaster.com") == 0
    assert su.execute("SELECT count(*) FROM core.event").fetchone() == (0,)


def test_ticketmaster_stops_at_the_limit_and_keeps_the_data(
    su: psycopg.Connection, db: dict[str, str]
) -> None:
    # A lower setting wins. Each window has 3 pages (450 events reported).
    su.execute("UPDATE jobs.provider SET daily_request_budget = 4 WHERE key = 'ticketmaster'")
    server = Server(tm_total=450)
    result = run(db["worker"], ticketmaster.CONNECTOR_KEY, server, params={"months": 12})
    assert result.outcome == "ok", result.error
    assert server.count("app.ticketmaster.com") == 4
    assert not result.complete_pull
    assert "Jonas Brothers" in events(su)
    su.execute("UPDATE jobs.provider SET daily_request_budget = 120 WHERE key = 'ticketmaster'")


def test_ticketmaster_worst_case_stays_at_120(su: psycopg.Connection, db: dict[str, str]) -> None:
    # 12 months, 2 regions, 1,000 events reported in each window: 5 pages each = 120 calls, no more.
    server = Server(tm_total=1000)
    result = run(db["worker"], ticketmaster.CONNECTOR_KEY, server, params={"months": 12})
    assert result.outcome == "ok", result.error
    assert server.count("app.ticketmaster.com") == 120 == ledger(su, "ticketmaster")
    again = run(db["worker"], ticketmaster.CONNECTOR_KEY, Server(), params={"months": 12})
    assert again.outcome == "budget"


def test_403_starts_the_stop_rule(su: psycopg.Connection, db: dict[str, str]) -> None:
    server = Server(status={"app.ticketmaster.com": [403]})
    result = run(db["worker"], ticketmaster.CONNECTOR_KEY, server)
    assert result.outcome == "blocked"
    assert server.count("app.ticketmaster.com") == 1
    row = su.execute(
        "SELECT paused_until > now() + interval '23 hours', block_count, enabled FROM jobs.provider "
        "WHERE key = 'ticketmaster'"
    ).fetchone()
    assert row == (True, 1, True)
    assert su.execute("SELECT count(*) FROM core.event").fetchone() == (0,)
    # The next run sends no request during the pause.
    later = run(db["worker"], ticketmaster.CONNECTOR_KEY, Server())
    assert later.outcome == "blocked"


def test_missing_key_sends_no_request(
    su: psycopg.Connection, db: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(ticketmaster.KEY_ENV)
    monkeypatch.setenv(ticketmaster.KEY_FILE_ENV, str(tmp_path / "ticketmaster_key"))
    server = Server()
    result = run(db["worker"], ticketmaster.CONNECTOR_KEY, server)
    assert result.outcome == "error"
    assert "ticketmaster_key" in (result.error or "")
    assert server.count("app.ticketmaster.com") == 0 == ledger(su, "ticketmaster")


# ------------------------------------------------------------------ NowPlayingUtah


def test_nowplayingutah_is_off_until_permission_and_client_name(
    su: psycopg.Connection, db: dict[str, str]
) -> None:
    row = su.execute("SELECT pause_reason FROM jobs.provider WHERE key = 'nowplayingutah'").fetchone()
    server = Server()
    # 1. Provider off (install state).
    assert run(db["worker"], nowplayingutah.CONNECTOR_KEY, server).outcome == "blocked"
    # 2. Provider on, but no setting.
    su.execute("UPDATE jobs.provider SET enabled = true WHERE key = 'nowplayingutah'")
    result = run(db["worker"], nowplayingutah.CONNECTOR_KEY, server)
    assert result.outcome == "error" and "permission" in (result.error or "")
    # 3. A browser client name is refused.
    su.execute(
        "INSERT INTO ops.setting (key, value, updated_by) VALUES ('events.nowplayingutah', %s, 'test')",
        (json.dumps({"permission": "yes", "client_name": "Mozilla/5.0 (Macintosh) Safari/605"}),),
    )
    result = run(db["worker"], nowplayingutah.CONNECTOR_KEY, server)
    assert result.outcome == "error" and "browser" in (result.error or "")
    assert server.count("nowplayingutah.com") == 0 == ledger(su, "nowplayingutah")
    assert row is not None


def test_nowplayingutah_403_stops_the_feed(su: psycopg.Connection, db: dict[str, str]) -> None:
    enable_npu(su)
    server = Server(status={"nowplayingutah.com": [403]})
    result = run(db["worker"], nowplayingutah.CONNECTOR_KEY, server)
    assert result.outcome == "blocked"
    row = su.execute(
        "SELECT paused_until > now() + interval '23 hours' FROM jobs.provider WHERE key = 'nowplayingutah'"
    ).fetchone()
    assert row == (True,)


# ------------------------------------------------------------------ full flow


def test_dedupe_geocode_once_and_purge(su: psycopg.Connection, db: dict[str, str]) -> None:
    enable_npu(su)
    assert run(db["worker"], ticketmaster.CONNECTOR_KEY, Server()).outcome == "ok"
    # First feed run: no address has a point yet. The events wait for the geocode job.
    first = run(db["worker"], nowplayingutah.CONNECTOR_KEY, Server())
    assert first.outcome == "ok", first.error
    assert first.counters.records_seen == 5  # The past event stays out.
    assert su.execute(
        "SELECT count(*) FROM core.event WHERE source_id = %s", (source_id(su, "nowplayingutah"),)
    ).fetchone() == (0,)
    # Geocode job: one request for each new address (4 addresses for 5 events).
    server = Server()
    geo = run(db["worker"], events_maintain.GEOCODE_KEY, server)
    assert geo.outcome == "ok", geo.error
    assert server.count("geocoding.geo.census.gov") == 4
    assert su.execute("SELECT count(*) FROM ops.geocode_cache WHERE geocoder = 'census'").fetchone() == (4,)
    # A second geocode run sends no request: the cache has each address.
    server2 = Server()
    assert run(db["worker"], events_maintain.GEOCODE_KEY, server2).outcome == "ok"
    assert server2.count("geocoding.geo.census.gov") == 0
    # Second feed run: the events at the new points are stored. The show in both sources is one row.
    second = run(db["worker"], nowplayingutah.CONNECTOR_KEY, Server())
    assert second.outcome == "ok", second.error
    rows = events(su)
    jonas = [r for k, r in rows.items() if "#" in k and "Jonas" in r["title"]]
    assert len(jonas) == 1
    j = jonas[0]
    assert j["raw_sources"] == ["nowplayingutah", "ticketmaster"]
    assert j["title"] == "Jonas Brothers: Greetings from Your Hometown Tour"  # NowPlayingUtah first.
    assert j["description"] == "The brothers play the Delta Center."  # NowPlayingUtah first.
    assert j["starts_at"] == when(5, 19, 30)  # Ticketmaster first.
    assert (round(j["lat"], 5), round(j["lon"], 5)) == (40.76829, -111.90106)  # Ticketmaster first.
    assert j["url"] == "https://nowplayingutah.com/event/48213-x-1930/"
    assert j["ticket_urls"] == ["https://www.ticketmaster.com/event/EvtJonas"]
    assert j["series_key"] == "npu:48213"
    kilby = [r for k, r in rows.items() if "#" in k and r["title"] == "Indie Night at Kilby"]
    assert len(kilby) == 2
    assert {r["series_key"] for r in kilby} == {"npu:55501"}
    assert len({r["venue_place_id"] for r in kilby}) == 1
    market = rows["Downtown Farmers Market"]
    assert market["all_day"] is True and market["category"] == "market"
    assert "Red Rock Show" not in rows  # St. George is outside the collection polygons.
    assert "Old Show" not in rows
    # The geocoded venue keeps the address and the cached point.
    kilby_place = su.execute(
        "SELECT name, category, ST_Y(geom::geometry), tags -> 'address_norms' FROM core.place WHERE id = %s",
        (kilby[0]["venue_place_id"],),
    ).fetchone()
    assert kilby_place is not None
    assert kilby_place[:3] == ("741 W Kilby Ct", "venue", 40.7539)
    assert kilby_place[3] == ["741 w kilby ct salt lake city ut 84101"]
    # The NowPlayingUtah raw records have no delete time.
    assert su.execute(
        "SELECT count(*) FROM raw.record WHERE source_id = %s AND expires_at IS NOT NULL",
        (source_id(su, "nowplayingutah"),),
    ).fetchone() == (0,)

    # Purge: the Ticketmaster records expire. The purge runs also with the global pause on.
    su.execute(
        "UPDATE raw.record SET expires_at = now() - interval '1 minute' WHERE source_id = %s",
        (source_id(su, "ticketmaster"),),
    )
    su.execute("UPDATE ops.setting SET value = 'true' WHERE key = 'egress.global_pause'")
    purge = run(db["worker"], events_maintain.PURGE_KEY, Server())
    assert purge.outcome == "ok", purge.error
    tm = source_id(su, "ticketmaster")
    assert su.execute("SELECT count(*) FROM raw.record WHERE source_id = %s", (tm,)).fetchone() == (0,)
    after = events(su)
    assert "Lehi Pops Concert" not in after and "Boise Comedy Night" not in after
    kept = after[f"{j['title']}#{j['id']}"]
    assert kept["ticket_urls"] == []
    assert kept["image_url"] is None
    assert all(v != tm for v in kept["field_source"].values())
    assert kept["source_id"] == source_id(su, "nowplayingutah")
    # The audit rows of the event connectors hold no values.
    assert su.execute(
        "SELECT count(*) FROM ops.audit_log WHERE table_name = 'core.event' "
        "AND (old_value IS NOT NULL OR new_value IS NOT NULL)"
    ).fetchone() == (0,)


def test_nowplayingutah_first_then_ticketmaster_also_joins(
    su: psycopg.Connection, db: dict[str, str]
) -> None:
    enable_npu(su)
    run(db["worker"], nowplayingutah.CONNECTOR_KEY, Server())
    run(db["worker"], events_maintain.GEOCODE_KEY, Server())
    run(db["worker"], nowplayingutah.CONNECTOR_KEY, Server())
    run(db["worker"], ticketmaster.CONNECTOR_KEY, Server())
    jonas = [r for k, r in events(su).items() if "#" in k and "Jonas" in r["title"]]
    assert len(jonas) == 1
    assert jonas[0]["raw_sources"] == ["nowplayingutah", "ticketmaster"]
    assert jonas[0]["starts_at"] == when(5, 19, 30)
    assert jonas[0]["title"] == "Jonas Brothers: Greetings from Your Hometown Tour"


# ------------------------------------------------------------------ review list


def add_review_items(su: psycopg.Connection) -> tuple[int, int, list[int]]:
    user = su.execute(
        "INSERT INTO auth.app_user (username, display_name, role) VALUES ('evt01', 'EVT-01 test', 'member') "
        "ON CONFLICT (username) DO UPDATE SET display_name = EXCLUDED.display_name RETURNING id"
    ).fetchone()
    assert user is not None
    sub = su.execute(
        """
        INSERT INTO core.submission (author_user_id, client, untrusted_text, sources, state)
        VALUES (%s, 'claude', 'Three events from a chat.', %s, 'in_review') RETURNING id
        """,
        (
            user[0],
            json.dumps([{"url": "https://example.org/market", "title": "Market", "accessed": "2026-11-14"}]),
        ),
    ).fetchone()
    assert sub is not None
    start = when(9, 18).isoformat()
    items = [
        {
            "title": "Winter Market",
            "starts_at": start,
            "address": "100 S 300 W, Salt Lake City, UT 84101",
            "category": "market",
        },
        {
            "title": "Nampa Fair",
            "starts_at": start,
            "address": "1 E Main St, Nampa, ID 83651",
            "url": "https://example.org/nampa",
        },
        {
            "title": "Lost Event",
            "starts_at": start,
            "address": "1 Nowhere Lane, Nocity, UT 84999",
            "url": "https://example.org/lost",
        },
    ]
    review_ids = []
    for seq, fields in enumerate(items):
        ri = su.execute(
            "INSERT INTO ops.review_item (kind, refs, summary) "
            "VALUES ('unreviewed_record', %s, %s) RETURNING id",
            (
                json.dumps({"handler": "submission_item", "submission_id": sub[0], "seq": seq}),
                "An event with an address and no point.",
            ),
        ).fetchone()
        assert ri is not None
        review_ids.append(int(ri[0]))
        su.execute(
            """
            INSERT INTO core.submission_item (submission_id, seq, action, target_type, fields, source_index,
                                              confidence, decision, review_item_id)
            VALUES (%s, %s, 'add_event', 'event', %s, 0, 'high', 'review', %s)
            """,
            (sub[0], seq, json.dumps(fields), ri[0]),
        )
    return int(user[0]), int(sub[0]), review_ids


def test_review_list_events_are_geocoded_and_decided_again(
    su: psycopg.Connection, db: dict[str, str]
) -> None:
    user_id, sub_id, review_ids = add_review_items(su)
    server = Server()
    result = run(db["worker"], events_maintain.GEOCODE_KEY, server)
    assert result.outcome == "ok", result.error
    assert server.count("geocoding.geo.census.gov") == 3
    states = dict(
        su.execute("SELECT id, state FROM ops.review_item WHERE id = ANY(%s)", (review_ids,)).fetchall()
    )
    assert [states[i] for i in review_ids] == ["accepted", "rejected", "open"]
    decisions = su.execute(
        "SELECT seq, decision, change_set_id IS NOT NULL FROM core.submission_item WHERE submission_id = %s "
        "ORDER BY seq",
        (sub_id,),
    ).fetchall()
    assert decisions == [(0, "auto", True), (1, "refused", False), (2, "review", False)]
    rows = events(su)
    assert set(k for k in rows if "#" not in k) == {"Winter Market"}
    market = rows["Winter Market"]
    assert market["review_state"] == "unreviewed"
    assert market["source"] == "ai-claude"
    assert market["created_by"] == f"ai:{user_id}:claude"
    assert market["url"] == "https://example.org/market"  # The URL of the submission source.
    audit = su.execute(
        "SELECT channel, change_set_id IS NOT NULL FROM ops.audit_log WHERE table_name = 'core.event' "
        "AND row_id = %s",
        (str(market["id"]),),
    ).fetchall()
    assert audit == [("parser", True)]
    # A second run changes nothing and sends no request.
    server2 = Server()
    run(db["worker"], events_maintain.GEOCODE_KEY, server2)
    assert server2.count("geocoding.geo.census.gov") == 0
    assert su.execute("SELECT count(*) FROM core.event").fetchone() == (1,)


def test_geocoder_off_sends_no_request(su: psycopg.Connection, db: dict[str, str]) -> None:
    su.execute("UPDATE jobs.provider SET enabled = false WHERE key = 'census-geocoder'")
    add_review_items(su)
    server = Server()
    assert run(db["worker"], events_maintain.GEOCODE_KEY, server).outcome == "blocked"
    assert server.count("geocoding.geo.census.gov") == 0


def test_census_geocoder_module_constants() -> None:
    assert census_geocoder.DAILY_LIMIT == 300
    assert census_geocoder.GEOCODER_URL.startswith("https://geocoding.geo.census.gov/")

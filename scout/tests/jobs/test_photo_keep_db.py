"""Database tests of the keep job (work package L10b). Set SCOUT_TEST_PG_URL (see tests/jobs/conftest.py).

Acceptance checks (PLAN.md section 13.3 row L10b):
- A favorite queues keep fetches through scout.egress (class photo). All workers share one pace.
- The server signs keep URLs only for a favorite, a core.candidate row or the photo filter set
  (OWNER-DECISIONS.md replaces "favorites and candidates only" with the filter set).
- Mock origin only: an httpx.MockTransport plays the photo Worker. No request leaves the process.

The tests use their own database. Each test connects as scout_worker, so the tests also prove the grants.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg_pool import AsyncConnectionPool

from scout.api import photos
from scout.egress.http import EgressHttpClient
from scout.jobs.photo_keep import PROVIDER_KEY, KeepState, TickReport, keep_tick
from tests.jobs.conftest import WORKER_PASSWORD, apply_migrations

KEY = bytes(range(32))
CONFIG = photos.ProxyConfig(key=KEY, origin=photos.DEFAULT_PROXY_ORIGIN)
PHOTO = "https://ssl.cdn-redfin.com/photo/48/islphoto/{n:03d}/genIslnoResize.9{n:06d}_{seq}_1.jpg"
LARGE = "https://ssl.cdn-redfin.com/photo/48/bigphoto/{n:03d}/9{n:06d}_{seq}_1.jpg"

# Listings:
#   1: in the band, 2,000 sqft. Passes the detail filter. Not in the owner filter set (sqft below 2,500).
#   2: in the owner filter set: 700,000 USD, 4 beds, 3,000 sqft.
#   3: outside the price band (fails the detail filter).
#   4: hidden. Values of the owner filter set.
#   5: in the band, 500,000 USD. Not in the owner filter set (price below 600,000).
SEED = """
INSERT INTO core.source (slug, name, kind) VALUES ('l10b-test', 'L10b test rows', 'import');
INSERT INTO auth.app_user (username, display_name, role)
VALUES ('anna', 'Anna', 'admin'), ('ben', 'Ben', 'member');
INSERT INTO core.listing (id, address_line, city, state, postal_code, county, address_key, geom, status,
                          list_price, in_band, beds, baths, sqft, property_type, source_id, created_by,
                          updated_by, hidden_at, hidden_by)
OVERRIDING SYSTEM VALUE
SELECT v.id, v.id || ' Keep St', 'Salt Lake City', 'UT', '84101', 'Salt Lake', v.id || ' keep st 84101',
       ST_SetSRID(ST_MakePoint(-111.9 + v.id * 0.001, 40.7), 4326)::geography, 'active',
       v.price, v.in_band, v.beds, 2.5, v.sqft, 'single_family', s.id, 'test', 'test',
       CASE WHEN v.hidden THEN now() END, CASE WHEN v.hidden THEN 'test' END
  FROM (VALUES (1, 450000, true, 3, 2000, false),
               (2, 700000, true, 4, 3000, false),
               (3, 1300000, false, 4, 3000, false),
               (4, 700000, true, 4, 3000, true),
               (5, 500000, true, 4, 3000, false)
       ) AS v(id, price, in_band, beds, sqft, hidden),
       core.source s
 WHERE s.slug = 'l10b-test';
"""

RESET = f"""
DELETE FROM ops.photo_keep;
DELETE FROM core.note;
DELETE FROM jobs.request_log;
DELETE FROM jobs.egress_host;
DROP TABLE IF EXISTS core.candidate;
UPDATE ops.setting SET value = 'false', updated_by = 'l10b-test' WHERE key = 'egress.global_pause';
UPDATE ops.setting SET value = '{{"filter_set": false}}', updated_by = 'l10b-test' WHERE key = 'photos.keep';
DELETE FROM ops.setting WHERE key = 'listings.detail_filter';
UPDATE jobs.provider SET enabled = true, min_gap_ms = 0, paused_until = NULL, pause_reason = NULL,
       block_count = 0
 WHERE key = '{PROVIDER_KEY}';
"""

OWNER_FILTER = {
    "filter_set": True,
    "min_price_usd": 600000,
    "max_price_usd": 1000000,
    "min_beds": 3,
    "max_beds": 6,
    "min_sqft": 2500,
    "max_sqft": 4000,
    "filter_sizes": ["l"],
    "rate_per_second": 1.0,
}


def _photo_rows() -> list[tuple]:
    rows = []
    for listing_id, count, gone in ((1, 3, {1}), (2, 2, set()), (3, 2, set()), (4, 2, set()), (5, 2, set())):
        for seq in range(count):
            rows.append(
                (
                    listing_id,
                    seq,
                    PHOTO.format(n=listing_id, seq=seq),
                    LARGE.format(n=listing_id, seq=seq),
                    seq in gone,
                )
            )
    return rows


@pytest.fixture(scope="module")
def keep_db() -> Iterator[dict[str, str]]:
    """Make a new database with all migrations and the L10b test rows. Yield the DSNs."""
    url = os.environ.get("SCOUT_TEST_PG_URL")
    if not url:
        if os.environ.get("SCOUT_TEST_REQUIRE_DB") == "1":
            pytest.fail("SCOUT_TEST_REQUIRE_DB is 1, but SCOUT_TEST_PG_URL is not set.")
        pytest.skip("SCOUT_TEST_PG_URL is not set. The database tests do not run.")
    name = "l10b_" + secrets.token_hex(4)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
    params = conninfo_to_dict(url)
    params["dbname"] = name
    dsn = make_conninfo(**params)
    worker = dict(params, user="scout_worker", password=WORKER_PASSWORD, application_name="l10b-test")
    try:
        apply_migrations(dsn)
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute(
                sql.SQL("ALTER ROLE scout_worker LOGIN PASSWORD {}").format(sql.Literal(WORKER_PASSWORD))
            )
            with conn.transaction():
                conn.execute(SEED)  # type: ignore[arg-type]
                with conn.cursor() as cur:
                    cur.executemany(
                        """
                        INSERT INTO core.listing_photo (listing_id, seq, url_medium, url_large, gone_at,
                                                        source_id, created_by, updated_by)
                        SELECT %s, %s, %s, %s, CASE WHEN %s THEN now() END, id, 'test', 'test'
                          FROM core.source WHERE slug = 'l10b-test'
                        """,
                        _photo_rows(),
                    )
        yield {"dsn": dsn, "worker": make_conninfo(**worker)}
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture
def su(keep_db: dict[str, str]) -> Iterator[psycopg.Connection]:
    """Reset the keep state and yield a superuser connection."""
    with psycopg.connect(keep_db["dsn"], autocommit=True) as conn:
        conn.execute(RESET)  # type: ignore[arg-type]
        yield conn


def favorite(conn: psycopg.Connection, listing_id: int, user: str = "anna") -> None:
    conn.execute(
        """
        INSERT INTO core.note (entity_type, entity_id, author_user_id, via, is_favorite)
        SELECT 'listing', %s, id, 'ui', true FROM auth.app_user WHERE username = %s
        """,
        (listing_id, user),
    )


def set_keep(conn: psycopg.Connection, value: dict) -> None:
    conn.execute(
        "UPDATE ops.setting SET value = %s, updated_by = 'l10b-test' WHERE key = 'photos.keep'",
        (json.dumps(value),),
    )


class MockWorker:
    """A mock of the photo Worker on img.scoutguide.net. It checks the keep signature like the Worker.

    reply(size, path) returns (status, headers). The default stores each photo in a dict "R2".
    """

    def __init__(self, reply: Callable[[str, str], tuple[int, dict[str, str]]] | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.r2: set[str] = set()
        self.reply = reply or self.store

    def store(self, size: str, path: str) -> tuple[int, dict[str, str]]:
        key = size + path
        kept = "exists" if key in self.r2 else "stored"
        self.r2.add(key)
        return 200, {"Content-Type": "image/jpeg", "X-Scout-Cache": "miss", "X-Scout-Kept": kept}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        query = parse_qs(url.query.decode())
        size, path = url.path[3], url.path[4:]
        self.calls.append(
            {"method": request.method, "host": url.host, "size": size, "path": path, "at": time.monotonic()}
        )
        expected = photos.url_signature(KEY, "keep", size, path, int(query["e"][0]))
        if url.host != "img.scoutguide.net" or query.get("s") != [expected]:
            return httpx.Response(403, text="The signature is not correct.\n")
        status, headers = self.reply(size, path)
        return httpx.Response(status, headers=headers)


def run_tick(dsn: str, worker: MockWorker, state: KeepState | None = None, **kwargs: Any) -> TickReport:
    async def main() -> TickReport:
        pool = AsyncConnectionPool(dsn, kwargs={"autocommit": True}, min_size=1, max_size=4, open=False)
        await pool.open(wait=True, timeout=30)
        client = EgressHttpClient(pool, container="worker", transport=httpx.MockTransport(worker))
        try:
            options: dict[str, Any] = {"sleep": _no_sleep, "rand": lambda: 0.0}
            options.update(kwargs)
            return await keep_tick(pool, client, state=state or KeepState(), config=CONFIG, **options)
        finally:
            await client.aclose()
            await pool.close()

    return asyncio.run(main())


async def _no_sleep(_seconds: float) -> None:
    return None


def keep_rows(conn: psycopg.Connection) -> list[tuple]:
    return conn.execute(
        "SELECT listing_id, seq, size, reason, state FROM ops.photo_keep ORDER BY listing_id, seq, size"
    ).fetchall()


def ledger(conn: psycopg.Connection) -> list[tuple]:
    return conn.execute("SELECT provider_key, host, outcome FROM jobs.request_log ORDER BY id").fetchall()


# A favorite queues keep fetches -------------------------------------------------------------------


def test_a_favorite_queues_keep_fetches_through_egress_class_photo(
    keep_db: dict[str, str], su: psycopg.Connection
) -> None:
    favorite(su, 1)
    worker = MockWorker()
    report = run_tick(keep_db["worker"], worker)
    # Listing 1 has photos 0 and 2 (photo 1 is gone). Each photo gets a medium and a large keep request.
    assert report.requests == 4 and report.kept == 4 and report.stopped is None
    # The keep workers run at the same time, so the order of the requests can change. The set cannot.
    assert sorted((c["method"], c["host"], c["size"]) for c in worker.calls) == [
        ("HEAD", "img.scoutguide.net", "l"),
        ("HEAD", "img.scoutguide.net", "l"),
        ("HEAD", "img.scoutguide.net", "m"),
        ("HEAD", "img.scoutguide.net", "m"),
    ]
    assert all(c["path"].startswith("/photo/48/") for c in worker.calls)
    assert keep_rows(su) == [
        (1, 0, "l", "favorite", "kept"),
        (1, 0, "m", "favorite", "kept"),
        (1, 2, "l", "favorite", "kept"),
        (1, 2, "m", "favorite", "kept"),
    ]
    # Each request went through scout.egress with the provider of class photo.
    assert ledger(su) == [(PROVIDER_KEY, "img.scoutguide.net", "ok")] * 4
    row = su.execute(
        "SELECT egress_class, hosts FROM jobs.provider WHERE key = %s", (PROVIDER_KEY,)
    ).fetchone()
    assert row == ("photo", ["img.scoutguide.net"])
    # The next tick has nothing to do. It resumes after the last kept photo.
    again = run_tick(keep_db["worker"], worker)
    assert again.requests == 0
    assert len(worker.calls) == 4


def test_the_install_gap_holds_for_all_workers(keep_db: dict[str, str], su: psycopg.Connection) -> None:
    """Real waits: 3 workers at 2 each second. The egress gap of migration 0060 (1000 ms) still holds."""
    su.execute("UPDATE jobs.provider SET min_gap_ms = 1000 WHERE key = %s", (PROVIDER_KEY,))
    favorite(su, 2)
    worker = MockWorker()
    report = run_tick(keep_db["worker"], worker, sleep=asyncio.sleep, budget_s=30.0)
    assert report.requests == 4
    gaps = [b["at"] - a["at"] for a, b in zip(worker.calls, worker.calls[1:], strict=False)]
    assert all(gap >= 0.95 for gap in gaps), gaps
    starts = [r[0] for r in su.execute("SELECT at FROM jobs.request_log ORDER BY id").fetchall()]
    assert all((b - a) >= timedelta(milliseconds=990) for a, b in zip(starts, starts[1:], strict=False))


def test_two_favorites_of_one_listing_give_one_copy(keep_db: dict[str, str], su: psycopg.Connection) -> None:
    favorite(su, 1, "anna")
    favorite(su, 1, "ben")
    worker = MockWorker()
    assert run_tick(keep_db["worker"], worker).requests == 4


# Only kept listings get keep requests -----------------------------------------------------------------


def test_no_keep_fetch_for_a_listing_that_the_app_does_not_keep(
    keep_db: dict[str, str], su: psycopg.Connection
) -> None:
    # Listing 3 fails the detail filter (price band). Listing 4 is hidden. Both are favorites.
    favorite(su, 3)
    favorite(su, 4)
    # A removed favorite keeps nothing.
    favorite(su, 5)
    su.execute("UPDATE core.note SET deleted_at = now() WHERE entity_id = 5")
    worker = MockWorker()
    report = run_tick(keep_db["worker"], worker)
    assert report.requests == 0 and worker.calls == []
    assert ledger(su) == [] and keep_rows(su) == []


def test_a_favorite_below_the_detail_filter_minimum_gets_no_keep_fetch(
    keep_db: dict[str, str], su: psycopg.Connection
) -> None:
    su.execute(
        "INSERT INTO ops.setting (key, value, updated_by) VALUES ('listings.detail_filter', %s, 'test')",
        (json.dumps({"min_sqft": 2500}),),
    )
    favorite(su, 1)  # 2,000 sqft
    favorite(su, 2)  # 3,000 sqft
    worker = MockWorker()
    run_tick(keep_db["worker"], worker)
    assert {row[0] for row in keep_rows(su)} == {2}


def test_the_photo_filter_set_keeps_the_large_photos(keep_db: dict[str, str], su: psycopg.Connection) -> None:
    set_keep(su, OWNER_FILTER)
    worker = MockWorker()
    report = run_tick(keep_db["worker"], worker)
    # Only listing 2 is in the owner filter set. Listing 4 has the same values but is hidden.
    assert report.kept == 2
    assert keep_rows(su) == [(2, 0, "l", "filter_set", "kept"), (2, 1, "l", "filter_set", "kept")]
    # A favorite goes before the filter set and keeps both sizes.
    favorite(su, 5)
    report = run_tick(keep_db["worker"], worker)
    assert [r[:4] for r in keep_rows(su) if r[0] == 5] == [
        (5, 0, "l", "favorite"),
        (5, 0, "m", "favorite"),
        (5, 1, "l", "favorite"),
        (5, 1, "m", "favorite"),
    ]


def test_an_off_market_or_sold_listing_leaves_the_filter_set(
    keep_db: dict[str, str], su: psycopg.Connection
) -> None:
    """Review finding: closed listings stay in core.listing. They must not grow the filter set."""
    set_keep(su, OWNER_FILTER)
    favorite(su, 5)
    try:
        for status in ("off_market", "sold"):
            su.execute("DELETE FROM ops.photo_keep")
            # Listing 2 passes the price, bed and sqft limits. Listing 5 is a favorite.
            su.execute("UPDATE core.listing SET status = %s WHERE id IN (2, 5)", (status,))
            worker = MockWorker()
            run_tick(keep_db["worker"], worker)
            # The favorite keeps both sizes. The closed listing of the filter set gets no keep item.
            assert {(r[0], r[2], r[3]) for r in keep_rows(su)} == {(5, "m", "favorite"), (5, "l", "favorite")}
            assert not any(c["path"].startswith("/photo/48/bigphoto/002/") for c in worker.calls)
            assert _filter_set_size(keep_db["worker"]) == 0
        su.execute("UPDATE core.listing SET status = 'pending' WHERE id IN (2, 5)")
        assert _filter_set_size(keep_db["worker"]) == 1
    finally:
        su.execute("UPDATE core.listing SET status = 'active' WHERE id IN (2, 5)")


def _filter_set_size(dsn: str) -> int:
    async def main() -> int:
        async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
            settings = photos.KeepSettings.model_validate(OWNER_FILTER)
            return await photos.filter_set_size(conn, photos.DetailFilter(), settings)

    return asyncio.run(main())


def test_a_filter_set_over_the_code_ceiling_keeps_nothing(
    keep_db: dict[str, str], su: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(photos, "MAX_FILTER_SET_LISTINGS", 0)
    set_keep(su, OWNER_FILTER)
    favorite(su, 1)
    run_tick(keep_db["worker"], MockWorker())
    assert {(r[0], r[3]) for r in keep_rows(su)} == {(1, "favorite")}


def test_a_candidate_row_gets_keep_fetches(keep_db: dict[str, str], su: psycopg.Connection) -> None:
    """core.candidate belongs to AG-1 (phase 5). The test makes a minimal copy of the table."""
    su.execute(
        """
        CREATE TABLE core.candidate (
          id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
          listing_id bigint NOT NULL REFERENCES core.listing(id),
          state text NOT NULL DEFAULT 'new'
        );
        GRANT SELECT ON core.candidate TO scout_worker, scout_app;
        INSERT INTO core.candidate (listing_id, state) VALUES (5, 'new'), (1, 'not_for_us');
        """
    )
    try:
        worker = MockWorker()
        run_tick(keep_db["worker"], worker)
        assert {(r[0], r[2], r[3]) for r in keep_rows(su)} == {
            (5, "m", "candidate"),
            (5, "l", "candidate"),
        }
    finally:
        su.execute("DROP TABLE core.candidate")


# Worker answers -----------------------------------------------------------------------------------


def test_a_missing_photo_waits_7_days_and_a_403_halves_the_rate(
    keep_db: dict[str, str], su: psycopg.Connection
) -> None:
    favorite(su, 1)
    worker = MockWorker(lambda size, path: (403, {"X-Scout-Cache": "miss", "X-Scout-Kept": "none"}))
    state = KeepState()
    report = run_tick(keep_db["worker"], worker, state=state)
    assert report.missing == 4 and report.kept == 0
    assert state.pacer.rate == photos.DEFAULT_KEEP_RATE / 16
    rows = su.execute(
        "SELECT state, last_status, next_try_at - now() FROM ops.photo_keep ORDER BY seq, size"
    ).fetchall()
    assert {r[0] for r in rows} == {"missing"} and {r[1] for r in rows} == {403}
    assert all(timedelta(days=6, hours=23) < r[2] <= timedelta(days=7) for r in rows)
    assert run_tick(keep_db["worker"], worker).requests == 0


def test_an_open_breaker_stops_the_job_for_the_retry_time(
    keep_db: dict[str, str], su: psycopg.Connection
) -> None:
    favorite(su, 1)
    paused = {"X-Scout-Cache": "miss", "X-Scout-Origin": "paused", "Retry-After": "3600"}
    worker = MockWorker(lambda size, path: (503, paused))
    state = KeepState()
    report = run_tick(keep_db["worker"], worker, state=state, concurrency=1)
    assert report.requests == 1 and report.stopped == "breaker_open"
    assert state.paused_until is not None
    assert timedelta(minutes=59) < state.paused_until - datetime.now(UTC) <= timedelta(hours=1)
    assert keep_rows(su) == []
    # During the pause the tick sends nothing.
    worker.reply = worker.store
    assert run_tick(keep_db["worker"], worker, state=state).stopped == "paused"
    assert len(worker.calls) == 1
    # After the pause the job resumes at the first photo that has no copy.
    state.paused_until = datetime.now(UTC) - timedelta(seconds=1)
    assert run_tick(keep_db["worker"], worker, state=state).kept == 4


def test_a_refused_keep_url_stops_the_tick(keep_db: dict[str, str], su: psycopg.Connection) -> None:
    favorite(su, 1)
    state = KeepState()
    other_key = photos.ProxyConfig(key=bytes(range(1, 33)), origin=photos.DEFAULT_PROXY_ORIGIN)

    async def main() -> TickReport:
        pool = AsyncConnectionPool(keep_db["worker"], kwargs={"autocommit": True}, open=False)
        await pool.open(wait=True)
        client = EgressHttpClient(pool, transport=httpx.MockTransport(MockWorker()))
        try:
            return await keep_tick(
                pool, client, state=state, config=other_key, sleep=_no_sleep, concurrency=1
            )
        finally:
            await client.aclose()
            await pool.close()

    report = asyncio.run(main())
    assert report.requests == 1 and report.stopped == "refused"
    assert state.paused_until is not None
    assert keep_rows(su) == []


def test_a_worker_with_no_bucket_stops_the_tick(keep_db: dict[str, str], su: psycopg.Connection) -> None:
    favorite(su, 1)
    worker = MockWorker(lambda size, path: (200, {"X-Scout-Cache": "miss", "X-Scout-Kept": "no_bucket"}))
    report = run_tick(keep_db["worker"], worker, concurrency=1)
    assert report.requests == 1 and report.stopped == "no_bucket"
    assert keep_rows(su) == []


def test_a_new_source_url_makes_the_photo_due_again(keep_db: dict[str, str], su: psycopg.Connection) -> None:
    favorite(su, 2)
    worker = MockWorker()
    assert run_tick(keep_db["worker"], worker).kept == 4
    new = LARGE.format(n=2, seq=0).replace("_0_1.jpg", "_0_2.jpg")
    su.execute("UPDATE core.listing_photo SET url_large = %s WHERE listing_id = 2 AND seq = 0", (new,))
    try:
        report = run_tick(keep_db["worker"], worker)
        assert report.kept == 1
        assert worker.calls[-1]["path"] == urlsplit(new).path
    finally:
        su.execute(
            "UPDATE core.listing_photo SET url_large = %s WHERE listing_id = 2 AND seq = 0",
            (LARGE.format(n=2, seq=0),),
        )


def test_the_tick_budget_stops_the_tick_and_the_next_tick_resumes(
    keep_db: dict[str, str], su: psycopg.Connection
) -> None:
    favorite(su, 1)
    ticks = iter(float(n) for n in range(100))
    worker = MockWorker()
    first = run_tick(keep_db["worker"], worker, budget_s=2.5, clock=lambda: next(ticks))
    assert 0 < first.requests < 4
    second = run_tick(keep_db["worker"], worker)
    assert first.requests + second.requests == 4
    assert len({(c["size"], c["path"]) for c in worker.calls}) == 4


# Order and resume with 3 workers ------------------------------------------------------------------


def thumb_up(conn: psycopg.Connection, listing_id: int, level: int = 2, user: str = "anna") -> None:
    """A thumb up (rating 1 to 5) of the listing panel. The trigger of migration 1310 sets is_favorite."""
    conn.execute(
        """
        INSERT INTO core.note (entity_type, entity_id, author_user_id, via, rating)
        SELECT 'listing', %s, id, 'ui', %s FROM auth.app_user WHERE username = %s
        """,
        (listing_id, level, user),
    )


def test_a_thumb_up_goes_before_the_filter_set_with_3_workers(
    keep_db: dict[str, str], su: psycopg.Connection
) -> None:
    """Each favorite photo starts before the first photo of the filter set. Real waits at 5 each second."""
    set_keep(su, {**OWNER_FILTER, "rate_per_second": 5, "concurrency": 3})
    thumb_up(su, 5)
    assert su.execute("SELECT is_favorite FROM core.note WHERE entity_id = 5").fetchone() == (True,)
    worker = MockWorker()
    report = run_tick(keep_db["worker"], worker, sleep=asyncio.sleep)
    assert report.kept == 6
    order = [c["path"].split("/")[4] for c in worker.calls]
    # Listing 5 (thumb up, 2 photos in 2 sizes) first. Then listing 2 (filter set, large photos only).
    assert order == ["005"] * 4 + ["002"] * 2, order
    assert {(r[0], r[3]) for r in keep_rows(su)} == {(5, "favorite"), (2, "filter_set")}
    # A thumb down is not a favorite. The job keeps no more photos of the listing.
    su.execute("UPDATE core.note SET rating = -2 WHERE entity_id = 5")
    assert run_tick(keep_db["worker"], worker).requests == 0


def test_3_workers_resume_at_the_next_photo_after_the_breaker(
    keep_db: dict[str, str], su: psycopg.Connection
) -> None:
    set_keep(su, {**OWNER_FILTER, "concurrency": 3})
    favorite(su, 1)
    favorite(su, 5)
    calls = {"n": 0}
    paused = {"X-Scout-Cache": "miss", "X-Scout-Origin": "paused", "Retry-After": "60"}
    worker = MockWorker()

    def reply(size: str, path: str) -> tuple[int, dict[str, str]]:
        calls["n"] += 1
        return (503, paused) if calls["n"] == 3 else worker.store(size, path)

    worker.reply = reply
    state = KeepState()
    first = run_tick(keep_db["worker"], worker, state=state)
    assert first.stopped == "breaker_open" and first.kept < 10
    assert state.paused_until is not None
    # During the pause the pass sends nothing.
    assert run_tick(keep_db["worker"], worker, state=state).stopped == "paused"
    # After the pause the pass sends each photo with no row, and no photo that has a copy.
    state.paused_until = datetime.now(UTC) - timedelta(seconds=1)
    worker.reply = worker.store
    second = run_tick(keep_db["worker"], worker, state=state)
    assert second.stopped is None
    # Listing 1: 2 photos in 2 sizes. Listing 5: 2 in 2 sizes. Listing 2 (filter set): 2 large photos.
    assert first.kept + second.kept == 10 and len(worker.r2) == 10
    assert second.requests == 10 - first.kept
    rows = keep_rows(su)
    assert len(rows) == 10 and {r[4] for r in rows} == {"kept"}


# Worker runtime -----------------------------------------------------------------------------------


def test_the_keep_loop_runs_beside_the_queues_and_stops_with_the_worker(
    keep_db: dict[str, str], su: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The keep job is its own task. It starts after the queues and is not a step of the maintenance tick."""
    from scout.jobs import runtime
    from tests.jobs.test_runtime import run_worker

    seen: list[bool] = []
    stopped: list[bool] = []
    holder: dict[str, runtime.WorkerRuntime] = {}
    original_init = runtime.WorkerRuntime.__init__

    def init(self: runtime.WorkerRuntime, *args: Any, **kwargs: Any) -> None:
        original_init(self, *args, **kwargs)
        holder["rt"] = self

    async def fake_keep_loop(_pool: Any, _egress: Any, *, stop: asyncio.Event) -> None:
        seen.append(holder["rt"].ready.is_set())
        await stop.wait()
        stopped.append(True)

    async def no_keep_tick(*_args: Any, **_kwargs: Any) -> TickReport:
        raise AssertionError("The maintenance step must not call keep_tick.")

    monkeypatch.setattr(runtime.WorkerRuntime, "__init__", init)
    monkeypatch.setattr(runtime, "keep_loop", fake_keep_loop)
    monkeypatch.setattr("scout.jobs.photo_keep.keep_tick", no_keep_tick)

    async def body(rt: runtime.WorkerRuntime) -> None:
        deadline = time.monotonic() + 20
        while not seen and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        # Two maintenance steps run while the keep loop runs.
        await asyncio.sleep(0.7)
        assert any(t.get_name() == "photo keep" and not t.done() for t in asyncio.all_tasks())

    asyncio.run(
        run_worker(
            keep_db["worker"],
            body,
            heartbeat_interval_s=0.3,
            run_scheduler=False,
            run_alerts=False,
            run_key_state=False,
            run_push=False,
        )
    )
    # The loop started once, after the worker was ready. The stop of the worker ended it.
    assert seen == [True]
    assert stopped == [True]


# Switches -----------------------------------------------------------------------------------------


def test_switches_stop_the_job_before_any_request(keep_db: dict[str, str], su: psycopg.Connection) -> None:
    favorite(su, 1)
    worker = MockWorker()
    su.execute("UPDATE jobs.provider SET enabled = false WHERE key = %s", (PROVIDER_KEY,))
    assert run_tick(keep_db["worker"], worker).stopped == "ProviderDisabled"
    su.execute("UPDATE jobs.provider SET enabled = true WHERE key = %s", (PROVIDER_KEY,))
    su.execute("UPDATE ops.setting SET value = 'true' WHERE key = 'egress.global_pause'")
    assert run_tick(keep_db["worker"], worker).stopped == "GlobalPauseOn"
    assert worker.calls == [] and ledger(su) == []


def test_the_provider_is_off_after_install(keep_db: dict[str, str]) -> None:
    """A new database has the provider row off and the owner filter value in photos.keep."""
    url = os.environ["SCOUT_TEST_PG_URL"]
    name = "l10b_fresh_" + secrets.token_hex(4)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
    params = conninfo_to_dict(url)
    params["dbname"] = name
    dsn = make_conninfo(**params)
    try:
        apply_migrations(dsn)
        with psycopg.connect(dsn, autocommit=True) as conn:
            row = conn.execute(
                "SELECT enabled, egress_class, min_gap_ms FROM jobs.provider WHERE key = %s", (PROVIDER_KEY,)
            ).fetchone()
            assert row == (False, "photo", 1000)
            value = conn.execute("SELECT value FROM ops.setting WHERE key = 'photos.keep'").fetchone()
            assert value is not None and value[0] == OWNER_FILTER
            assert photos.KeepSettings.model_validate(value[0]).filter_set is True
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))

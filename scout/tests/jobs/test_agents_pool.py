# ruff: noqa: E501 - long SQL lines in the test fixtures.
"""Database tests of the pool builder (work package AG-3).

Acceptance checks (subsystem-ai-agents.md section 12 row AG-3, PLAN.md section 13.7 row AG-3):
- Builder plans, favorites and "not for us" listings are excluded.
- A listing with the same photo set and criteria version is excluded.
- A price change into the price filter of the search gives reason price_band.
- A description that arrives after a screen without text gives reason new_text.
- Keyword hits and tag matches are in code_signals.
- An off-market listing's pool item becomes expired, and an old on-market item does not.
- With an open candidate job, the build adds no job, logs candidate_job_open and gives no error.
- The pool job sends 0 outbound requests (ledger test).
- Delta: the pool holds only listings that pass listings.detail_filter and have in_band = true.

Each build runs as scout_worker, so the tests also prove the grants of the worker role.
The tests run when SCOUT_TEST_PG_URL is set (scout/ops/ci/worker.sh). No test sends a network request.
The photo URLs are text in the database only.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import Iterator, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from scout.jobs import agents_pool as ap

# Wednesday 2026-11-18 15:00 UTC is 08:00 local time (MST).
NOW = datetime(2026, 11, 18, 15, 0, tzinfo=UTC)
SEARCH_ID = 9301
OTHER_SEARCH_ID = 9302
SEARCH = ap.PoolSearch(SEARCH_ID, "Utah main", 1, {"price_max": 900_000})
CDN = "https://ssl.cdn-redfin.com/photo/92"
# Other tests in this database add listings near Salt Lake City. The listings of these tests lie in a test zone
# far away. build() adds the zone to each search that has no area filter, so other rows never enter the pool.
ZONE_POINT = (-113.5, 37.1)
ZONE_SQL = """
INSERT INTO core.area (slug, name, kind, region, geom, source_id, created_by, updated_by)
VALUES ('ag3-zone', 'AG3 test zone', 'custom', 'utah',
        ST_Multi(ST_MakeEnvelope(-113.7, 36.9, -113.3, 37.3, 4326))::geography,
        (SELECT id FROM core.source WHERE slug = 'legacy-redfin'), 'test', 'test')
RETURNING id
"""
_zone: dict[str, int] = {}

AG3_CLEAN_SQL = """
DELETE FROM jobs.agent_pool_build;
DELETE FROM core.screen_item;
DELETE FROM core.candidate;
DELETE FROM jobs.agent_run;
DELETE FROM jobs.agent_job_watch;
DELETE FROM jobs.agent_job;
DELETE FROM core.photo_criterion WHERE saved_search_id IN (9301, 9302);
DELETE FROM core.note WHERE tags = '{ag3}';
DELETE FROM core.listing_event WHERE listing_id IN (SELECT id FROM core.listing WHERE address_key LIKE 'ag3-%');
DELETE FROM core.listing_photo WHERE listing_id IN (SELECT id FROM core.listing WHERE address_key LIKE 'ag3-%');
DELETE FROM core.listing_detail WHERE listing_id IN (SELECT id FROM core.listing WHERE address_key LIKE 'ag3-%');
UPDATE core.listing SET status = 'off_market' WHERE address_key LIKE 'ag3-%';
DELETE FROM core.area WHERE slug LIKE 'ag3-%';
DELETE FROM ops.setting WHERE key = 'listings.detail_filter';
INSERT INTO auth.app_user (username, display_name, role) VALUES
  ('ag3-a', 'AG3 person A', 'member'), ('ag3-b', 'AG3 person B', 'member')
ON CONFLICT (username) DO NOTHING;
-- The criteria refer to core.saved_search (AG-1 foreign keys, 0811). The tests give the filters in code.
INSERT INTO core.saved_search (id, user_id, name, filters, created_via) OVERRIDING SYSTEM VALUE
SELECT v.id, (SELECT id FROM auth.app_user WHERE username = 'ag3-a'), v.name, '{}', 'ui'
  FROM (VALUES (9301, 'AG3 main'), (9302, 'AG3 other')) AS v (id, name)
ON CONFLICT (id) DO NOTHING;
"""

CRITERIA_SQL = """
INSERT INTO core.photo_criterion (saved_search_id, key, label, definition, importance, weight, where_visible,
                                  keywords, photo_tags, sort, source_id, created_by, updated_by)
VALUES (%(sid)s, 'living_room_large_windows', 'Big living-room windows',
        'The main living room has windows that cover about half of one wall or more.', 'must', 4, 'interior',
        '{"wall of windows","floor-to-ceiling",vaulted}', '{Living}', 1,
        (SELECT id FROM core.source WHERE slug = 'legacy-redfin'), 'test', 'test'),
       (%(sid)s, 'big_yard', 'Big back yard', 'A flat back yard with room for a garden.', 'nice', 2, 'exterior',
        '{"large yard"}', '{Exterior}', 2,
        (SELECT id FROM core.source WHERE slug = 'legacy-redfin'), 'test', 'test'),
       (%(sid)s, 'old_rule', 'Old rule', 'Removed criterion.', 'nice', 1, 'any', '{}', '{}', 3,
        (SELECT id FROM core.source WHERE slug = 'legacy-redfin'), 'test', 'test')
"""


# ---------------------------------------------------------------- fixtures and helpers


@pytest.fixture
def su(db: dict[str, str]) -> Iterator[psycopg.Connection]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute(AG3_CLEAN_SQL)  # type: ignore[arg-type]
        for sid in (SEARCH_ID, OTHER_SEARCH_ID):
            conn.execute(CRITERIA_SQL, {"sid": sid})  # type: ignore[arg-type]
        conn.execute(
            "UPDATE core.photo_criterion SET active = false WHERE key = 'old_rule' AND saved_search_id IN (9301, 9302)"
        )
        _zone["id"] = int(one(conn, ZONE_SQL))
        ap.reset_warnings()
        yield conn
        # Other test files delete jobs.agent_job. A build row refers to a job, so remove the rows here.
        conn.execute("DELETE FROM jobs.agent_pool_build")


def one(conn: psycopg.Connection, query: str, *args: object) -> Any:
    row = conn.execute(query, args).fetchone()  # type: ignore[arg-type]
    assert row is not None
    return row[0]


def listing(
    su: psycopg.Connection,
    *,
    price: int | None = 650_000,
    status: str = "active",
    first_seen: datetime | None = None,
    list_date: date | None = None,
    sqft: int | None = 3000,
    beds: int | None = 4,
    baths: float | None = 3,
    lot: int | None = 9000,
    builder: bool = False,
    hidden: bool = False,
    lon: float = ZONE_POINT[0],
    lat: float = ZONE_POINT[1],
) -> int:
    key = "ag3-" + secrets.token_hex(6)
    # No price band since 2026-11-20: each listing has in_band true.
    in_band = True
    return int(
        one(
            su,
            """
            INSERT INTO core.listing (address_line, address_key, geom, status, list_price, list_date, sqft, beds,
                                      baths, lot_sqft, is_builder_plan, listing_kind, in_band, first_seen_at,
                                      hidden_at, hidden_by, source_id, created_by, updated_by)
            VALUES (%s, %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, (SELECT id FROM core.source WHERE slug = 'legacy-redfin'), 'test', 'test')
            RETURNING id
            """,
            key,
            key + "|84101",
            lon,
            lat,
            status,
            price,
            list_date,
            sqft,
            beds,
            baths,
            lot,
            builder,
            "builder_plan" if builder else "mls",
            in_band,
            first_seen or NOW - timedelta(hours=2),
            NOW - timedelta(days=1) if hidden else None,
            "user:1" if hidden else None,
        )
    )


def add_photos(su: psycopg.Connection, listing_id: int, photos: Sequence[tuple[str, str | None]]) -> None:
    """photos: (file name, room tag) in seq order."""
    for seq, (name, tag) in enumerate(photos):
        su.execute(
            """
            INSERT INTO core.listing_photo (listing_id, seq, url_medium, url_large, room_tag, source_id,
                                            created_by, updated_by)
            VALUES (%s, %s, %s, %s, %s, (SELECT id FROM core.source WHERE slug = 'legacy-redfin'), 'test', 'test')
            """,
            (
                listing_id,
                seq,
                f"{CDN}/mbphotov3/291/genMid.{name}.jpg",
                f"{CDN}/bigphoto/291/{name}.jpg",
                tag,
            ),
        )


def add_text(su: psycopg.Connection, listing_id: int, text: str) -> None:
    su.execute(
        """
        INSERT INTO core.listing_detail (listing_id, description, stories, fetched_at, source_id, created_by,
                                         updated_by)
        VALUES (%s, %s, 1, %s, (SELECT id FROM core.source WHERE slug = 'legacy-redfin'), 'test', 'test')
        """,
        (listing_id, text, NOW - timedelta(hours=1)),
    )


def mark(su: psycopg.Connection, listing_id: int, *, favorite: bool = False, dismissed: bool = False) -> None:
    su.execute(
        """
        INSERT INTO core.note (entity_type, entity_id, author_user_id, via, is_favorite, dismissed, tags)
        VALUES ('listing', %s, (SELECT id FROM auth.app_user WHERE username = 'ag3-b'), 'ui', %s, %s, '{ag3}')
        """,
        (listing_id, favorite, dismissed),
    )


def candidate(su: psycopg.Connection, listing_id: int, state: str, search_id: int = SEARCH_ID) -> None:
    decided = state != "new"
    su.execute(
        """
        INSERT INTO core.candidate (listing_id, saved_search_id, state, score, first_reviewed_at,
                                    last_reviewed_at, decided_by, decided_at)
        VALUES (%s, %s, %s, 4, %s, %s, %s, %s)
        """,
        (
            listing_id,
            search_id,
            state,
            NOW - timedelta(days=5),
            NOW - timedelta(days=5),
            "user:2" if decided else None,
            NOW - timedelta(days=4) if decided else None,
        ),
    )


def build(
    dsn: str, searches: Sequence[ap.PoolSearch] | None = (SEARCH,), now: datetime = NOW
) -> ap.PoolBuildReport:
    if searches is not None:
        searches = [
            s if "area_ids" in s.filters else replace(s, filters={**s.filters, "area_ids": [_zone["id"]]})
            for s in searches
        ]

    async def go() -> ap.PoolBuildReport:
        async with await psycopg.AsyncConnection.connect(dsn) as conn:
            return await ap.build_pool(conn, now=now, searches=searches)

    return asyncio.run(go())


def items(su: psycopg.Connection, listing_id: int, search_id: int = SEARCH_ID) -> list[dict[str, Any]]:
    cur = su.execute(
        """
        SELECT id, reason, state, had_text, criteria_version, photo_set, code_signals, queued_at, expired_at
          FROM core.screen_item WHERE listing_id = %s AND saved_search_id = %s ORDER BY id
        """,
        (listing_id, search_id),
    )
    cols = [d.name for d in cur.description or []]
    return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]


def screen(su: psycopg.Connection, item_id: int) -> None:
    """Mark one item as screened, as submit_screen_results does."""
    su.execute("UPDATE core.screen_item SET state = 'screened', result = 'match' WHERE id = %s", (item_id,))


# ---------------------------------------------------------------- exclusion rules


def test_builder_plans_favorites_and_not_for_us_listings_are_excluded(
    db: dict[str, str], su: psycopg.Connection
) -> None:
    keep = listing(su)
    builder = listing(su, builder=True)
    fav = listing(su)
    mark(su, fav, favorite=True)
    nfu = listing(su)
    mark(su, nfu, dismissed=True)
    cand_fav = listing(su)
    candidate(su, cand_fav, "favorite")
    cand_nfu = listing(su)
    candidate(su, cand_nfu, "not_for_us")
    above_old_band = listing(su, price=1_300_000)  # in_band true, but above the search maximum.
    above_search = listing(su, price=950_000)
    off = listing(su, status="pending")
    hidden = listing(su, hidden=True)
    removed_mark = listing(su)
    mark(su, removed_mark, favorite=True)
    su.execute(
        "UPDATE core.note SET deleted_at = now() WHERE entity_id = %s AND tags = '{ag3}'", (removed_mark,)
    )

    report = build(db["worker"])

    assert report.outcome == "ok"
    assert [i["reason"] for i in items(su, keep)] == ["new"]
    assert [i["reason"] for i in items(su, removed_mark)] == ["new"]
    for lid in (builder, fav, nfu, cand_fav, cand_nfu, above_old_band, above_search, off, hidden):
        assert items(su, lid) == [], lid
    # A favorite of one search is not a mark of the other search, but a person's mark covers each search.
    other = ap.PoolSearch(OTHER_SEARCH_ID, "Other", 1, {})
    build(db["worker"], searches=[other], now=NOW + timedelta(minutes=1))
    # The last build started at NOW. The listing came before it, so it goes to the backlog of the new search.
    assert [i["reason"] for i in items(su, cand_fav, OTHER_SEARCH_ID)] == ["backlog"]
    assert items(su, fav, OTHER_SEARCH_ID) == []


def test_the_pool_holds_only_listings_that_pass_the_detail_filter(
    db: dict[str, str], su: psycopg.Connection
) -> None:
    su.execute(
        "INSERT INTO ops.setting (key, value, updated_by) VALUES ('listings.detail_filter', %s, 'test')",
        (Jsonb({"min_sqft": 2500, "min_beds": 3}),),
    )
    big = listing(su, sqft=3200)
    small = listing(su, sqft=2000)
    no_size = listing(su, sqft=None)
    few_beds = listing(su, beds=2)
    no_price = listing(su, price=None)

    build(db["worker"], searches=[ap.PoolSearch(SEARCH_ID, "All", 1, {})])

    assert [i["reason"] for i in items(su, big)] == ["new"]
    # A listing with no price is in the band (in_band = true). The detail filter lets it pass.
    assert [i["reason"] for i in items(su, no_price)] == ["new"]
    for lid in (small, no_size, few_beds):
        assert items(su, lid) == []


def test_a_bad_detail_filter_adds_no_item_and_no_job(db: dict[str, str], su: psycopg.Connection) -> None:
    su.execute(
        "INSERT INTO ops.setting (key, value, updated_by) VALUES ('listings.detail_filter', %s, 'test')",
        (Jsonb({"min_sqft": "big"}),),
    )
    lid = listing(su)
    report = build(db["worker"])
    assert report.outcome == "detail_filter_not_valid"
    assert items(su, lid) == []
    assert one(su, "SELECT count(*) FROM jobs.agent_job") == 0
    assert one(su, "SELECT outcome FROM jobs.agent_pool_build") == "detail_filter_not_valid"


def test_a_listing_with_the_same_photo_set_and_criteria_version_is_excluded(
    db: dict[str, str], su: psycopg.Connection
) -> None:
    lid = listing(su)
    add_photos(su, lid, [("2196291_0_4", "Exterior"), ("2196291_1_4", "Living")])
    add_text(su, lid, "Bright home.")
    build(db["worker"])
    (first,) = items(su, lid)
    screen(su, first["id"])

    # The listing agent reorders the photos. The photo keys stay, so the photo set stays.
    su.execute("UPDATE core.listing_photo SET seq = seq + 10 WHERE listing_id = %s", (lid,))
    report = build(db["worker"], now=NOW + timedelta(days=1))

    assert [i["id"] for i in items(su, lid)] == [first["id"]]
    assert report.searches[SEARCH_ID].skipped.get("reviewed") == 1

    # A new photo gives a new photo set and the reason new_photos.
    add_photos(su, lid, [("2196291_2_4", "Kitchen")])
    build(db["worker"], now=NOW + timedelta(days=2))
    rows = items(su, lid)
    assert [r["reason"] for r in rows] == ["new", "new_photos"]
    assert rows[0]["photo_set"] != rows[1]["photo_set"]


def test_a_price_change_into_the_band_gives_price_band(db: dict[str, str], su: psycopg.Connection) -> None:
    long_ago = NOW - timedelta(days=60)
    # Listed above the search maximum of 900,000 USD. The price drops to 850,000 USD after the last build.
    drop = listing(su, price=850_000, first_seen=long_ago, list_date=long_ago.date())
    # Listed at 1,250,000 USD, above the search maximum. The price drops into the search filter.
    band = listing(su, price=880_000, first_seen=long_ago, list_date=long_ago.date())
    # An old listing with no price change gets no item.
    old = listing(su, price=600_000, first_seen=long_ago, list_date=long_ago.date())
    events = [
        (drop, long_ago, "listed", 950_000),
        (drop, NOW - timedelta(hours=3), "price_change", 850_000),
        (band, long_ago, "listed", 1_250_000),
        (band, NOW - timedelta(hours=5), "price_change", 880_000),
        (old, long_ago, "listed", 600_000),
    ]
    for lid, at, kind, price in events:
        su.execute(
            """
            INSERT INTO core.listing_event (listing_id, at, kind, price, source_id)
            VALUES (%s, %s, %s, %s, (SELECT id FROM core.source WHERE slug = 'legacy-redfin'))
            """,
            (lid, at, kind, price),
        )
    su.execute(
        """
        INSERT INTO jobs.agent_pool_build (started_at, finished_at, requested_by, outcome)
        VALUES (%s, %s, 'schedule', 'ok')
        """,
        (NOW - timedelta(hours=20), NOW - timedelta(hours=20)),
    )

    report = build(db["worker"])

    assert [i["reason"] for i in items(su, drop)] == ["price_band"]
    assert [i["reason"] for i in items(su, band)] == ["price_band"]
    assert items(su, old) == []
    assert report.searches[SEARCH_ID].skipped.get("older_than_backlog") == 1


def test_a_description_after_a_screen_without_text_gives_new_text(
    db: dict[str, str], su: psycopg.Connection
) -> None:
    lid = listing(su)
    add_photos(su, lid, [("2196300_0_4", "Living")])
    build(db["worker"])
    (first,) = items(su, lid)
    assert first["had_text"] is False
    screen(su, first["id"])

    add_text(su, lid, "A wall of windows faces the mountains.")
    build(db["worker"], now=NOW + timedelta(days=1))

    rows = items(su, lid)
    assert [(r["reason"], r["had_text"], r["state"]) for r in rows] == [
        ("new", False, "screened"),
        ("new_text", True, "pool"),
    ]
    assert rows[1]["code_signals"]["living_room_large_windows"]["keyword_hits"] == [
        {"word": "wall of windows", "count": 1}
    ]


def test_a_description_before_the_screen_replaces_the_pool_item(
    db: dict[str, str], su: psycopg.Connection
) -> None:
    lid = listing(su)
    build(db["worker"])
    add_text(su, lid, "Vaulted ceilings.")
    build(db["worker"], now=NOW + timedelta(hours=6))
    rows = items(su, lid)
    # The first item was never screened. The new item keeps the reason "new" and the old item expires.
    assert [(r["reason"], r["state"], r["had_text"]) for r in rows] == [
        ("new", "expired", False),
        ("new", "pool", True),
    ]


def test_keyword_hits_and_tag_matches_are_in_code_signals(db: dict[str, str], su: psycopg.Connection) -> None:
    lid = listing(su, lot=10890)
    add_photos(
        su,
        lid,
        [
            ("2196291_0_4", "Exterior"),
            ("2196291_1_4", "Living"),
            ("2196291_2_4", "Kitchen"),
            ("2196291_11_4", "living"),
        ],
    )
    add_text(su, lid, "Vaulted great room with a WALL OF WINDOWS. Floor to ceiling glass. Large yard.")

    report = build(db["worker"])

    (row,) = items(su, lid)
    assert row["code_signals"] == {
        "living_room_large_windows": {
            "keyword_hits": [
                {"word": "wall of windows", "count": 1},
                {"word": "floor-to-ceiling", "count": 1},
                {"word": "vaulted", "count": 1},
            ],
            "tag_photo_keys": ["2196291_1_4", "2196291_11_4"],
        },
        "big_yard": {
            "keyword_hits": [{"word": "large yard", "count": 1}],
            "tag_photo_keys": ["2196291_0_4"],
            "facts": {"lot.sqft": 10890},
        },
    }
    # The removed criterion gives no signal. The builder stored the photo keys from the file names.
    keys = [
        r[0]
        for r in su.execute(
            "SELECT photo_key FROM core.listing_photo WHERE listing_id = %s ORDER BY seq", (lid,)
        )
    ]
    assert keys == ["2196291_0_4", "2196291_1_4", "2196291_2_4", "2196291_11_4"]
    assert report.keys_filled == 4


def test_an_off_market_listing_expires_and_an_old_on_market_item_does_not(
    db: dict[str, str], su: psycopg.Connection
) -> None:
    gone = listing(su)
    stays = listing(su)
    soon = listing(su, status="coming_soon")
    build(db["worker"])
    su.execute("UPDATE core.screen_item SET queued_at = %s", (NOW - timedelta(days=45),))
    su.execute("UPDATE core.listing SET status = 'off_market' WHERE id = %s", (gone,))

    report = build(db["worker"], now=NOW + timedelta(days=1))

    (g,) = items(su, gone)
    assert (g["state"], g["expired_at"]) == ("expired", NOW + timedelta(days=1))
    assert [i["state"] for i in items(su, stays)] == ["pool"]
    assert [i["state"] for i in items(su, soon)] == ["pool"]
    assert report.items_expired == 1


def test_a_relisted_listing_revives_its_expired_item(db: dict[str, str], su: psycopg.Connection) -> None:
    lid = listing(su)
    build(db["worker"])
    su.execute("UPDATE core.listing SET status = 'off_market' WHERE id = %s", (lid,))
    build(db["worker"], now=NOW + timedelta(hours=1))
    assert [i["state"] for i in items(su, lid)] == ["expired"]
    su.execute("UPDATE core.listing SET status = 'active' WHERE id = %s", (lid,))
    build(db["worker"], now=NOW + timedelta(hours=2))
    rows = items(su, lid)
    # The same row comes back. The listing is not new after the last build, so it goes to the backlog.
    assert [(r["state"], r["reason"], r["expired_at"]) for r in rows] == [("pool", "backlog", None)]


def test_a_criteria_change_screens_only_undecided_candidates_again(
    db: dict[str, str], su: psycopg.Connection
) -> None:
    cand = listing(su)
    plain = listing(su)
    build(db["worker"])
    for lid in (cand, plain):
        screen(su, items(su, lid)[0]["id"])
    candidate(su, cand, "new")

    v2 = ap.PoolSearch(SEARCH_ID, "Utah main", 2, {"price_max": 900_000})
    build(db["worker"], searches=[v2], now=NOW + timedelta(days=1))

    assert [(r["reason"], r["criteria_version"]) for r in items(su, cand)] == [
        ("new", 1),
        ("criteria_change", 2),
    ]
    assert [r["reason"] for r in items(su, plain)] == ["new"]


def test_the_area_filter_uses_the_area_polygon(db: dict[str, str], su: psycopg.Connection) -> None:
    area_id = one(
        su,
        """
        INSERT INTO core.area (slug, name, kind, region, geom, source_id, created_by, updated_by)
        VALUES ('ag3-box', 'AG3 box', 'custom', 'utah',
                ST_Multi(ST_MakeEnvelope(-113.52, 37.08, -113.48, 37.12, 4326))::geography,
                (SELECT id FROM core.source WHERE slug = 'legacy-redfin'), 'test', 'test')
        RETURNING id
        """,
    )
    inside = listing(su)
    outside = listing(su, lon=-113.4, lat=37.1)
    build(db["worker"], searches=[ap.PoolSearch(SEARCH_ID, "Box", 1, {"area_ids": [area_id]})])
    assert [i["reason"] for i in items(su, inside)] == ["new"]
    assert items(su, outside) == []


def test_a_search_with_bad_filters_is_skipped(db: dict[str, str], su: psycopg.Connection) -> None:
    lid = listing(su)
    report = build(
        db["worker"], searches=[ap.PoolSearch(SEARCH_ID, "Bad", 1, {"price_max": 900_000, "zz": 1})]
    )
    assert report.searches[SEARCH_ID].error == "filter_not_valid"
    assert items(su, lid) == []


# ---------------------------------------------------------------- the candidate job


def test_a_build_with_pool_items_writes_one_candidate_job(db: dict[str, str], su: psycopg.Connection) -> None:
    listing(su)
    report = build(db["worker"])
    assert report.job_created
    row = su.execute(
        "SELECT id, kind, origin, requested_by, state, listing_id FROM jobs.agent_job"
    ).fetchall()
    assert row == [(report.job_id, "candidate_screen", "schedule", "schedule", "queued", None)]
    stored = su.execute(
        "SELECT job_id, job_created, items_added, pool_size, outcome FROM jobs.agent_pool_build"
    ).fetchone()
    assert stored == (report.job_id, True, 1, 1, "ok")


def test_an_empty_pool_writes_no_job(db: dict[str, str], su: psycopg.Connection) -> None:
    report = build(db["worker"])
    assert report.pool_size == 0
    assert report.job_id is None
    assert one(su, "SELECT count(*) FROM jobs.agent_job") == 0


def test_with_an_open_candidate_job_the_build_adds_no_job(
    db: dict[str, str], su: psycopg.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    open_id = one(
        su,
        """
        INSERT INTO jobs.agent_job (kind, origin, requested_by, state, claimed_at, lease_until, claim_token_hash,
                                    fired_at)
        VALUES ('candidate_screen', 'schedule', 'schedule', 'claimed', %s, %s, %s, %s)
        RETURNING id
        """,
        NOW - timedelta(minutes=10),
        NOW + timedelta(hours=2),
        secrets.token_bytes(32),
        NOW - timedelta(minutes=12),
    )
    lid = listing(su)
    caplog.set_level(logging.INFO)

    report = build(db["worker"])

    assert (report.job_id, report.job_created) == (open_id, False)
    assert [i["reason"] for i in items(su, lid)] == ["new"]
    assert one(su, "SELECT count(*) FROM jobs.agent_job") == 1
    assert any("candidate_job_open" in r.getMessage() for r in caplog.records)
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


# ---------------------------------------------------------------- no outbound request


def test_the_pool_job_sends_no_outbound_request(db: dict[str, str], su: psycopg.Connection) -> None:
    lid = listing(su)
    add_photos(su, lid, [("2196291_0_4", "Living")])
    add_text(su, lid, "A wall of windows.")
    ledger = one(su, "SELECT count(*) FROM jobs.request_log")
    home_ip = one(su, "SELECT count(*) FROM ops.home_ip_log")

    build(db["worker"])
    build(db["worker"], now=NOW + timedelta(days=1))

    assert one(su, "SELECT count(*) FROM jobs.request_log") == ledger == 0
    assert one(su, "SELECT count(*) FROM ops.home_ip_log") == home_ip


# ---------------------------------------------------------------- saved searches


def test_without_the_saved_search_table_each_search_with_criteria_has_no_filter(
    db: dict[str, str], su: psycopg.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    if one(su, "SELECT to_regclass('core.saved_search') IS NOT NULL"):
        pytest.skip("core.saved_search exists. Work package UI-01 owns that case.")
    lid = listing(su, price=1_100_000)
    caplog.set_level(logging.WARNING, logger="scout.jobs.agents_pool")
    report = build(db["worker"], searches=None)
    assert report.outcome == "ok"
    assert set(report.searches) == {SEARCH_ID, OTHER_SEARCH_ID}
    assert any("saved_search_missing" in r.getMessage() for r in caplog.records)
    # No structured filter: the listing above 900,000 USD enters each search. The version comes from AG-2.
    rows = su.execute(
        "SELECT saved_search_id, criteria_version, reason FROM core.screen_item WHERE listing_id = %s ORDER BY 1",
        (lid,),
    ).fetchall()
    has_versions = one(su, "SELECT to_regclass('core.criteria_version') IS NOT NULL")
    expected = {
        sid: (
            one(
                su,
                "SELECT coalesce(max(version), 1) FROM core.criteria_version WHERE saved_search_id = %s",
                sid,
            )
            if has_versions
            else 1
        )
        for sid in (SEARCH_ID, OTHER_SEARCH_ID)
    }
    assert rows == [
        (SEARCH_ID, expected[SEARCH_ID], "new"),
        (OTHER_SEARCH_ID, expected[OTHER_SEARCH_ID], "new"),
    ]


def test_without_photo_criteria_the_build_finds_no_search(db: dict[str, str], su: psycopg.Connection) -> None:
    su.execute("UPDATE core.photo_criterion SET active = false")
    listing(su)
    report = build(db["worker"], searches=None)
    assert report.outcome == "no_search"
    assert report.items_added == 0
    assert one(su, "SELECT outcome FROM jobs.agent_pool_build") == "no_search"

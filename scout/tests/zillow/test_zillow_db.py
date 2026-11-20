"""Database tests of the Zillow source (work package Z-01).

Checks:
1. The migration adds the provider (off), the source, the scheme zillow and the new listing kinds.
2. The sweep sends each request through scout.egress and the L2 budget. A split keeps each search at
   1,000 rows or fewer. The shared balance header does not change the credit count.
3. The match links a Zillow row to the Redfin listing by address, then by a point less than 40 m away,
   and stores the zpid as an external id.
4. Zillow-only active rows become listings with their subtype. offMarket rows and builder plans do not.
5. The price of each source is kept. The newer price is shown.
6. The import of the first-pull files sends 0 requests (also with the global pause on).
7. Zillow-only listings that two complete sweeps miss become off_market.
8. The sweep through the egress client of the worker (RunBudgetEgress) has one budget layer: 1 credit and
   1 counted request for each request, and no vendor balance for the Zillow provider.
9. A reprocess run is not a sighting. It moves no last_seen_at and no last_run_id, and it does not set a
   listing back to active.
10. Owner-and-other sweep (2026-11-20): each request has listingType By_Owner_and_Other. Stored slices of
   another search do not count. A Redfin listing that the search does not return keeps its status, and
   the old Zillow price does not override the Redfin price.

Requests go to an httpx.MockTransport. No test sends a request to the network.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs

import httpx
import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from scout.connectors.zillow import SCHEDULE_KIND, ZillowSweep, run_file_import
from scout.connectors.zillow import connector as zconnector
from scout.connectors.zillow.client import SharedBalanceGuard
from scout.connectors.zillow.connector import RedfinNotLoaded
from scout.connectors.zillow.reconcile import reconcile_zillow_only
from scout.connectors.zillow.sink import ListingSinkRouter
from scout.connectors.zillow.slices import BAND
from scout.egress.http import EgressHttpClient
from scout.ingest.connector import Candidate
from scout.ingest.runner import RunError, RunResult, execute_run
from scout.ingest.sinks import SinkResult
from scout.jobs import run_budget
from tests.zillow.fixtures import M_LAT, SLC_LAT, SLC_LON, make_page, make_property, ms

FAKE_KEY = "fake-key-z01-" + "3c9d1a"
HOST = "zillow.realtyapi.io"

# Synthetic market. Each row is (price, property).
A_LAT = SLC_LAT
B_LAT = SLC_LAT + 0.004
C_LAT = SLC_LAT + 0.008
REDFIN = [
    # (redfin id, street, unit, lat, price, status)
    ("8000001", "100 W Test St", None, A_LAT, 500_000, "active"),
    ("8000002", "Lot 7 Test Subdivision", None, B_LAT, 650_000, "active"),
    ("8000003", "300 N Sample Ave", None, C_LAT, 400_000, "pending"),
]


def market(*, fsbo: bool = True, auction_marketing: str = "active") -> list[dict[str, Any]]:
    """Return the synthetic Zillow rows of one sweep."""
    rows = [
        # Address match to Redfin A, with a newer price.
        make_property(900000101, "100 West Test Street", price=490_000, changed=ms(2026, 11, 10)),
        # Point match to Redfin B (15 m away, Redfin has no house number).
        make_property(900000102, "250 S Test Ave", lat=B_LAT + 15 * M_LAT, price=650_000),
        # offMarket row that matches Redfin C by address. The Redfin status stays.
        make_property(
            900000103,
            "300 North Sample Avenue",
            lat=C_LAT,
            price=400_000,
            marketing="offMarket",
            listing_status="preForeclosure",
            sub={},
        ),
        # Zillow-only rows.
        make_property(
            900000105,
            "9 E Spec Ln",
            lat=SLC_LAT + 0.016,
            price=700_000,
            sub={"isFSBA": True, "isNewConstruction": True},
            nc_type="builderSpec",
        ),
        make_property(
            900000106,
            "11 E Bid Way",
            lat=SLC_LAT + 0.020,
            price=330_000,
            sub={"isForAuction": True},
            marketing=auction_marketing,
        ),
        make_property(
            900000107, "13 E Bank Ct", lat=SLC_LAT + 0.024, price=380_000, sub={"isBankOwned": True}
        ),
        make_property(
            900000108,
            "Plan A, Test Community",
            lat=SLC_LAT + 0.028,
            price=600_000,
            sub={"isFSBA": True, "isNewConstruction": True},
            nc_type="builderPlan",
        ),
        make_property(
            900000109,
            "15 E Gone Dr",
            lat=SLC_LAT + 0.032,
            price=450_000,
            marketing="offMarket",
            listing_status="preForeclosure",
            sub={},
        ),
        make_property(900000110, "17 E Far Rd", lat=41.5, price=450_000),
    ]
    if fsbo:
        rows.append(
            make_property(900000104, "7 E Owner Rd", lat=SLC_LAT + 0.012, price=520_000, sub={"isFSBO": True})
        )
    return rows


def handler_for(
    rows: list[dict[str, Any]], seen: list[httpx.Request], *, phantom: int = 1100, extra: int = 0
) -> Callable:
    """Return a MockTransport handler. The full band (0 to 100,000,000 USD) reports phantom extra rows,
    so the sweep splits once.

    extra adds rows to each total that no page returns (an incomplete answer).
    """
    balance = {"value": 15_000}

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.url.host == HOST and request.url.path == "/search/byaddress"
        assert request.headers.get("x-realtyapi-key") == FAKE_KEY
        q = {k: v[0] for k, v in parse_qs(request.url.query.decode()).items()}
        assert q["listingStatus"] == "For_Sale" and q["location"] == "Salt Lake County, UT"
        # Owner, 2026-11-20: only the owner-and-other search. No full Zillow sweep.
        assert q["listingType"] == "By_Owner_and_Other" and "listingTypeOptions" not in q
        low, high = (int(x.split(":")[1]) for x in q["listPriceRange"].split(", "))
        page = int(q["page"])
        inside = [r for r in rows if low <= r["price"]["value"] <= high]
        total = len(inside) + extra + (phantom if (low, high) == (BAND.low, BAND.high) else 0)
        body = make_page(inside[(page - 1) * 200 : page * 200], total=total, page=page)
        # The shared account balance falls by 1,000 between requests (Redfin requests of the same account).
        balance["value"] -= 1000
        return httpx.Response(200, json=body, headers={"x-credits-remaining": str(balance["value"])})

    return handle


@asynccontextmanager
async def worker_pool(dsn: str) -> AsyncIterator[AsyncConnectionPool]:
    pool = AsyncConnectionPool(dsn, kwargs={"autocommit": True}, min_size=1, max_size=6, open=False)
    await pool.open(wait=True, timeout=30)
    try:
        yield pool
    finally:
        await pool.close()


def q(dsn: str, sql: str, *args: Any) -> list[tuple]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        return conn.execute(sql, args).fetchall()  # type: ignore[arg-type]


def area_id(dsn: str) -> int:
    return int(q(dsn, "SELECT id FROM core.area WHERE slug = 'ut-salt-lake-county'")[0][0])


def seed_redfin(dsn: str) -> dict[str, int]:
    ids = {}
    with psycopg.connect(dsn, autocommit=True) as conn:
        src = conn.execute("SELECT id FROM core.source WHERE slug = 'realtyapi-redfin'").fetchone()[0]  # type: ignore[index]
        for rid, street, unit, lat, price, status in REDFIN:
            lid = conn.execute(
                """INSERT INTO core.listing (address_line, unit, postal_code, address_key, geom, status,
                                            list_price,
                                            list_date, source_id, created_by, updated_by, field_source)
                   VALUES (%s, %s, '84101', %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, %s, %s,
                           '2026-09-01', %s, 'test:z01', 'test:z01',
                           jsonb_build_object('list_price', %s::int))
                   RETURNING id""",
                (street, unit, street.lower(), SLC_LON, lat, status, price, src, src),
            ).fetchone()[0]  # type: ignore[index]
            conn.execute(
                "INSERT INTO core.listing_external_id (scheme, external_id, listing_id)"
                " VALUES ('redfin', %s, %s)",
                (rid, lid),
            )
            ids[rid] = lid
    return ids


def enable(dsn: str, **settings: Any) -> None:
    sets = ", ".join(f"{k} = %s" for k in settings)
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(
            "UPDATE ops.setting SET value = 'false', updated_by = 'z01' WHERE key = 'egress.global_pause'"
        )
        conn.execute(
            f"UPDATE jobs.provider SET enabled = true {', ' + sets if sets else ''}"
            " WHERE key = 'realtyapi-zillow'",
            tuple(settings.values()),
        )  # type: ignore[arg-type]


async def sweep_once(
    db: dict[str, str], rows: list[dict[str, Any]], seen: list[httpx.Request], **kw: Any
) -> RunResult:
    async with worker_pool(db["worker"]) as pool:
        egress = EgressHttpClient(pool, transport=httpx.MockTransport(handler_for(rows, seen, **kw)))
        try:
            return await execute_run(pool, ZillowSweep(), area_id=area_id(db["dsn"]), egress=egress)
        finally:
            await egress.aclose()


@pytest.fixture
def key(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("SCOUT_REALTYAPI_KEY", FAKE_KEY)
    return FAKE_KEY


# ---------------------------------------------------------------- migration


def test_migration_objects(db: dict[str, str]) -> None:
    provider = q(
        db["dsn"],
        "SELECT enabled, egress_class, hosts, path_prefixes FROM jobs.provider"
        " WHERE key = 'realtyapi-zillow'",
    )
    assert provider == [(False, "licensed_api", ["zillow.realtyapi.io"], ["/search/byaddress"])]
    assert q(
        db["dsn"], "SELECT provider_key, trust_rank FROM core.source WHERE slug = 'realtyapi-zillow'"
    ) == [("realtyapi-zillow", 60)]
    ids = seed_redfin(db["dsn"])
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute(
            "INSERT INTO core.listing_external_id (scheme, external_id, listing_id)"
            " VALUES ('zillow', '1', %s)",
            (ids["8000001"],),
        )
        conn.execute("UPDATE core.listing SET listing_kind = 'auction' WHERE id = %s", (ids["8000001"],))
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("UPDATE core.listing SET listing_kind = 'zillow' WHERE id = %s", (ids["8000001"],))


# ---------------------------------------------------------------- sweep


async def test_sweep_matches_creates_and_keeps_both_prices(db: dict[str, str], key: str) -> None:
    ids = seed_redfin(db["dsn"])
    enable(db["dsn"])
    # The last stored balance of the Redfin provider of the same account.
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute(
            "INSERT INTO jobs.provider_usage (provider_key, day, vendor_balance, vendor_balance_at)"
            " VALUES ('realtyapi-redfin', current_date - 1, 18000, now() - interval '1 day')"
        )
    seen: list[httpx.Request] = []
    result = await sweep_once(db, market(), seen)
    assert result.outcome == "ok" and result.complete_pull
    # One probe of the full band (more than 1,000 rows), then one page for each half.
    assert result.requests_made == 3 and len(seen) == 3
    assert {r.url.host for r in seen} == {HOST}
    log = q(db["dsn"], "SELECT host, outcome FROM jobs.request_log WHERE provider_key = 'realtyapi-zillow'")
    assert log == [(HOST, "ok")] * 3
    # The balance header fell by 1,000 each time. The counter still shows 1 credit for each request.
    assert q(
        db["dsn"],
        "SELECT requests, credits, vendor_balance FROM jobs.provider_usage "
        "WHERE provider_key = 'realtyapi-zillow'",
    ) == [(3, 3, None)]
    # The Redfin balance falls by the 3 Zillow credits. The next Redfin drop thus counts only Redfin credits.
    assert q(
        db["dsn"],
        "SELECT vendor_balance FROM jobs.provider_usage WHERE provider_key = 'realtyapi-redfin'",
    ) == [(17_997,)]
    parts = q(
        db["dsn"],
        "SELECT query ->> 'priceMin', query ->> 'priceMax', last_rows FROM jobs.search_part "
        "WHERE provider_key = 'realtyapi-zillow' ORDER BY 1::int",
    )
    # A first sweep reads the full band (no price band since 2026-11-20).
    assert [(int(a), int(b)) for a, b, _ in parts] == [(0, 50_000_000), (50_000_001, 100_000_000)]
    assert all(n <= 1000 for _, _, n in parts)
    # Each slice names the search that made it.
    assert q(
        db["dsn"],
        "SELECT DISTINCT query ->> 'listingType' FROM jobs.search_part"
        " WHERE provider_key = 'realtyapi-zillow'",
    ) == [("By_Owner_and_Other",)]

    z = {
        r[0]: r[1:]
        for r in q(db["dsn"], "SELECT zpid, listing_id, match_method, skip_reason FROM core.listing_zillow")
    }
    assert z["900000101"] == (ids["8000001"], "address", None)
    assert z["900000102"][0] == ids["8000002"] and z["900000102"][1] == "point"
    assert z["900000103"] == (ids["8000003"], "address", None)
    assert z["900000108"] == (None, "none", "builder_plan")
    assert z["900000109"] == (None, "none", "off_market")
    assert z["900000110"] == (None, "none", "outside_area")
    ext = dict(
        q(db["dsn"], "SELECT external_id, portal_path FROM core.listing_external_id WHERE scheme = 'zillow'")
    )
    assert ext["900000101"] == "/homedetails/900000101_zpid/"

    # Zillow-only listings with their subtype. No listing for the offMarket row or the builder plan.
    created = dict(
        q(
            db["dsn"],
            "SELECT z.zpid, l.listing_kind || '/' || l.status FROM core.listing_zillow z "
            "JOIN core.listing l ON l.id = z.listing_id WHERE z.match_method = 'created'",
        )
    )
    assert created == {
        "900000104": "fsbo/active",
        "900000105": "new_construction/active",
        "900000106": "auction/active",
        "900000107": "bank_owned/active",
    }
    city = q(
        db["dsn"],
        "SELECT a.slug FROM core.listing l JOIN core.area a ON a.id = l.city_area_id "
        "JOIN core.listing_zillow z ON z.listing_id = l.id WHERE z.zpid = '900000104'",
    )
    assert city == [("ut-z01-test-city",)]

    # The Redfin status of C stays pending. The offMarket Zillow price is kept but not shown.
    assert q(db["dsn"], "SELECT status, list_price FROM core.listing WHERE id = %s", ids["8000003"]) == [
        ("pending", 400_000)
    ]
    # The newer Zillow price of A is shown. Both prices are kept.
    assert q(
        db["dsn"],
        "SELECT list_price, (field_source ->> 'list_price')::int = (SELECT id FROM core.source "
        "WHERE slug = 'realtyapi-zillow') FROM core.listing WHERE id = %s",
        ids["8000001"],
    ) == [(490_000, True)]
    prices = q(
        db["dsn"],
        "SELECT s.slug, p.price FROM core.listing_source_price p JOIN core.source s ON s.id = p.source_id "
        "WHERE p.listing_id = %s ORDER BY 1",
        ids["8000001"],
    )
    assert prices == [("realtyapi-redfin", 500_000), ("realtyapi-zillow", 490_000)]
    events = q(db["dsn"], "SELECT kind, price FROM core.listing_event WHERE listing_id = %s", ids["8000001"])
    assert events == [("price_change", 490_000)]
    # A second sweep with the same data changes no listing and adds no event.
    before = q(db["dsn"], "SELECT count(*) FROM core.listing_event")
    second = await sweep_once(db, market(), [])
    assert second.outcome == "ok" and second.counters.rows_created == 0
    assert q(db["dsn"], "SELECT count(*) FROM core.listing_event") == before


class FakeRedfinSink:
    """Stands for the listing sink of L6: a changed price writes list_price, field_source and an event."""

    async def apply(self, conn: Any, ctx: Any, candidate: Candidate, raw_id: int) -> SinkResult:
        cur = await conn.execute(
            "SELECT l.id, l.list_price FROM core.listing l"
            " JOIN core.listing_external_id e ON e.listing_id = l.id"
            " WHERE e.scheme = 'redfin' AND e.external_id = %s",
            (candidate.data["scheme_external_id"],),
        )
        lid, old = await cur.fetchone()
        new = candidate.data["list_price"]
        if new != old:
            await conn.execute(
                "UPDATE core.listing SET list_price = %s,"
                " field_source = field_source || jsonb_build_object('list_price', %s::int) WHERE id = %s",
                (new, ctx.source_id, lid),
            )
            await conn.execute(
                "INSERT INTO core.listing_event (listing_id, at, kind, price, status, source_id)"
                " VALUES (%s, now(), 'price_change', %s, 'active', %s)",
                (lid, new, ctx.source_id),
            )
        return SinkResult(lid, updated=new != old)


async def test_a_redfin_row_keeps_the_newer_zillow_price(db: dict[str, str], key: str) -> None:
    ids = seed_redfin(db["dsn"])
    enable(db["dsn"])
    await sweep_once(db, market(), [])
    a = ids["8000001"]
    assert q(db["dsn"], "SELECT list_price FROM core.listing WHERE id = %s", a) == [(490_000,)]
    router = ListingSinkRouter(FakeRedfinSink())
    redfin = int(q(db["dsn"], "SELECT id FROM core.source WHERE slug = 'realtyapi-redfin'")[0][0])
    ctx = SimpleNamespace(connector_key="realtyapi-redfin", source_id=redfin, run_id=None)

    async def redfin_row(price: int) -> None:
        data = {
            "id_scheme": "redfin",
            "scheme_external_id": "8000001",
            "list_price": price,
            "status": "active",
            "list_date": "2026-09-01",
        }
        async with worker_pool(db["worker"]) as pool, pool.connection() as conn, conn.transaction():
            await router.apply(conn, ctx, Candidate("listing", data), None)  # type: ignore[arg-type]

    def events() -> list[tuple]:
        return q(db["dsn"], "SELECT kind, price FROM core.listing_event WHERE listing_id = %s ORDER BY id", a)

    # The same Redfin price again: the newer Zillow price stays. No event.
    await redfin_row(500_000)
    assert q(db["dsn"], "SELECT list_price FROM core.listing WHERE id = %s", a) == [(490_000,)]
    assert events() == [("price_change", 490_000)]
    # Redfin changes its price: that change is now the newer one. One event.
    await redfin_row(480_000)
    assert q(db["dsn"], "SELECT list_price FROM core.listing WHERE id = %s", a) == [(480_000,)]
    assert events() == [("price_change", 490_000), ("price_change", 480_000)]
    prices = q(
        db["dsn"],
        "SELECT s.slug, p.price FROM core.listing_source_price p JOIN core.source s ON s.id = p.source_id "
        "WHERE p.listing_id = %s ORDER BY 1",
        a,
    )
    assert prices == [("realtyapi-redfin", 480_000), ("realtyapi-zillow", 490_000)]
    # The next Zillow sweep with the old Zillow price changes nothing.
    await sweep_once(db, market(), [])
    assert q(db["dsn"], "SELECT list_price FROM core.listing WHERE id = %s", a) == [(480_000,)]
    assert len(events()) == 2


# Zillow rows of the synthetic market that are Redfin listings (agent listings). Owner, 2026-11-20: the
# owner-and-other search does not return them.
REDFIN_ZPIDS = (900000101, 900000102, 900000103)


def owner_rows() -> list[dict[str, Any]]:
    """Return the rows of the owner-and-other search: the market with no row of a Redfin listing."""
    return [r for r in market() if r["zpid"] not in REDFIN_ZPIDS]


async def test_a_redfin_listing_keeps_its_status_when_the_owner_search_does_not_return_it(
    db: dict[str, str], key: str
) -> None:
    """Owner, 2026-11-20: a complete owner-and-other sweep does not return the Redfin listings.

    The Redfin listings keep their status and miss_count. The old Zillow price does not override a
    Redfin price after STALE_AFTER, and a newer Redfin price change wins at once.
    """
    ids = seed_redfin(db["dsn"])
    enable(db["dsn"])
    first = await sweep_once(db, market(), [])
    assert first.complete_pull
    a = ids["8000001"]
    assert q(db["dsn"], "SELECT list_price FROM core.listing WHERE id = %s", a) == [(490_000,)]
    before = q(
        db["dsn"],
        "SELECT id, status, miss_count, off_market_date FROM core.listing WHERE created_by = 'test:z01' "
        "ORDER BY id",
    )
    # Two complete owner-and-other sweeps. Then the reconcile step runs on the two complete runs.
    for _ in range(2):
        result = await sweep_once(db, owner_rows(), [])
        assert result.outcome == "ok" and result.complete_pull
    async with worker_pool(db["worker"]) as pool, pool.connection() as conn, conn.transaction():
        src = (
            await (
                await conn.execute("SELECT id FROM core.source WHERE slug = 'realtyapi-zillow'")
            ).fetchone()
        )[0]  # type: ignore[index]
        rec = await reconcile_zillow_only(conn, area_id=area_id(db["dsn"]), source_id=src)
    assert rec.set_off_market == 0 and rec.missed_once == 0
    # The Redfin listings keep their status, their miss_count and their events (only the price event of A).
    assert (
        q(
            db["dsn"],
            "SELECT id, status, miss_count, off_market_date FROM core.listing WHERE created_by = 'test:z01' "
            "ORDER BY id",
        )
        == before
    )
    assert q(
        db["dsn"],
        "SELECT kind FROM core.listing_event WHERE listing_id = ANY(%s) ORDER BY id",
        list(ids.values()),
    ) == [("price_change",)]
    # The zpid stays on the Redfin listing (the Open in Zillow link).
    assert q(
        db["dsn"],
        "SELECT listing_id FROM core.listing_external_id"
        " WHERE scheme = 'zillow' AND external_id = '900000101'",
    ) == [(a,)]
    # The Zillow-only owner rows stay active.
    assert q(
        db["dsn"],
        "SELECT count(*) FROM core.listing l JOIN core.listing_zillow z ON z.listing_id = l.id "
        "WHERE z.match_method = 'created' AND l.status = 'active'",
    ) == [(4,)]

    router = ListingSinkRouter(FakeRedfinSink())
    redfin = int(q(db["dsn"], "SELECT id FROM core.source WHERE slug = 'realtyapi-redfin'")[0][0])
    ctx = SimpleNamespace(connector_key="realtyapi-redfin", source_id=redfin, run_id=None)

    async def redfin_row(price: int) -> None:
        data = {
            "id_scheme": "redfin",
            "scheme_external_id": "8000001",
            "list_price": price,
            "status": "active",
            "list_date": "2026-09-01",
        }
        async with worker_pool(db["worker"]) as pool, pool.connection() as conn, conn.transaction():
            await router.apply(conn, ctx, Candidate("listing", data), None)  # type: ignore[arg-type]

    def shown() -> list[tuple]:
        return q(
            db["dsn"],
            "SELECT l.list_price, s.slug FROM core.listing l"
            " JOIN core.source s ON s.id = (l.field_source ->> 'list_price')::int WHERE l.id = %s",
            a,
        )

    # The daily Redfin refresh with the same Redfin price. The Zillow price change (2026-11-10) is newer
    # and is less than STALE_AFTER old, so it stays.
    await redfin_row(500_000)
    assert shown() == [(490_000, "realtyapi-zillow")]
    # The Zillow price was last seen 8 days ago (more than STALE_AFTER). The next Redfin refresh shows
    # the Redfin price again.
    q(
        db["dsn"],
        "UPDATE core.listing_source_price SET last_seen_at = now() - interval '8 days'"
        " WHERE listing_id = %s AND source_id = (SELECT id FROM core.source WHERE slug = 'realtyapi-zillow')"
        " RETURNING 1",
        a,
    )
    await redfin_row(500_000)
    assert shown() == [(500_000, "realtyapi-redfin")]
    # A later owner-and-other sweep does not bring the old Zillow price back.
    await sweep_once(db, owner_rows(), [])
    assert shown() == [(500_000, "realtyapi-redfin")]


async def test_a_redfin_price_change_wins_over_an_old_zillow_price(db: dict[str, str], key: str) -> None:
    """The Zillow price is not stale yet. A Redfin price change that Scout sees later still wins."""
    ids = seed_redfin(db["dsn"])
    enable(db["dsn"])
    await sweep_once(db, market(), [])
    await sweep_once(db, owner_rows(), [])
    a = ids["8000001"]
    router = ListingSinkRouter(FakeRedfinSink())
    redfin = int(q(db["dsn"], "SELECT id FROM core.source WHERE slug = 'realtyapi-redfin'")[0][0])
    ctx = SimpleNamespace(connector_key="realtyapi-redfin", source_id=redfin, run_id=None)
    data = {
        "id_scheme": "redfin",
        "scheme_external_id": "8000001",
        "list_price": 495_000,
        "status": "active",
        "list_date": "2026-09-01",
    }
    async with worker_pool(db["worker"]) as pool, pool.connection() as conn, conn.transaction():
        await router.apply(conn, ctx, Candidate("listing", data), None)  # type: ignore[arg-type]
    assert q(db["dsn"], "SELECT list_price, status FROM core.listing WHERE id = %s", a) == [
        (495_000, "active")
    ]


async def test_the_sweep_ignores_the_slices_of_another_search(db: dict[str, str], key: str) -> None:
    """Stored slices with no listingType (the full search) do not count. The sweep reads the full band."""
    seed_redfin(db["dsn"])
    enable(db["dsn"])
    area = area_id(db["dsn"])
    # The slices of a full search: ten slices of about 500 rows each.
    step = 100_000
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        for i in range(10):
            low = 0 if i == 0 else 200_000 + i * step + 1
            high = 100_000_000 if i == 9 else 200_000 + (i + 1) * step
            conn.execute(
                "INSERT INTO jobs.search_part (provider_key, area_id, kind, query, last_rows, enabled, label)"
                " VALUES ('realtyapi-zillow', %s, 'location', %s, 500, true, %s)",
                (
                    area,
                    json.dumps({"locationName": "Salt Lake County, UT", "priceMin": low, "priceMax": high}),
                    f"zillow-old-{i}",
                ),
            )
    async with worker_pool(db["worker"]) as pool, pool.connection() as conn:
        assert await zconnector.load_slices(conn, area) == []
        assert await zconnector.load_slices(conn, area, "Any") == []
    seen: list[httpx.Request] = []
    result = await sweep_once(db, owner_rows(), seen, phantom=0)
    assert result.outcome == "ok" and result.complete_pull
    # One request: the full band with the few owner-and-other rows.
    assert len(seen) == 1
    assert parse_qs(seen[0].url.query.decode())["listPriceRange"] == ["min:0, max:100000000"]
    parts = q(
        db["dsn"],
        "SELECT query ->> 'listingType', (query ->> 'priceMin')::bigint, (query ->> 'priceMax')::bigint,"
        " last_rows FROM jobs.search_part WHERE provider_key = 'realtyapi-zillow'",
    )
    assert parts == [("By_Owner_and_Other", 0, 100_000_000, len(owner_rows()))]
    # The next sweep uses the stored slice of its own search: the full band, one page.
    async with worker_pool(db["worker"]) as pool, pool.connection() as conn:
        stored = await zconnector.load_slices(conn, area)
    assert stored == [(BAND, len(owner_rows()))]
    assert zconnector.sweep_credit_limit([(BAND, len(owner_rows()))]) < zconnector.FIRST_SWEEP_CREDITS


async def test_zillow_only_off_market_and_reconcile(db: dict[str, str], key: str) -> None:
    seed_redfin(db["dsn"])
    enable(db["dsn"])
    await sweep_once(db, market(), [])
    # The auction row turns offMarket: its Zillow-only listing is off_market at once.
    await sweep_once(db, market(fsbo=False, auction_marketing="offMarket"), [])
    status = dict(
        q(
            db["dsn"],
            "SELECT z.zpid, l.status FROM core.listing_zillow z JOIN core.listing l "
            "ON l.id = z.listing_id WHERE z.zpid IN ('900000104', '900000106')",
        )
    )
    assert status == {"900000104": "active", "900000106": "off_market"}
    kinds = q(
        db["dsn"],
        "SELECT e.kind FROM core.listing_event e JOIN core.listing_zillow z ON z.listing_id = e.listing_id "
        "WHERE z.zpid = '900000106' ORDER BY e.id",
    )
    assert kinds == [("listed",), ("off_market",)]
    # The FSBO row is missing from two complete sweeps. The reconcile step sets off_market.
    await sweep_once(db, market(fsbo=False), [])
    async with worker_pool(db["worker"]) as pool, pool.connection() as conn, conn.transaction():
        src = (
            await (
                await conn.execute("SELECT id FROM core.source WHERE slug = 'realtyapi-zillow'")
            ).fetchone()
        )[0]  # type: ignore[index]
        result = await reconcile_zillow_only(conn, area_id=area_id(db["dsn"]), source_id=src)
    assert result.set_off_market == 1
    assert q(
        db["dsn"],
        "SELECT l.status, l.miss_count FROM core.listing l JOIN core.listing_zillow z "
        "ON z.listing_id = l.id WHERE z.zpid = '900000104'",
    ) == [("off_market", 2)]
    # A listing with a Redfin id is never touched by this step.
    assert q(
        db["dsn"], "SELECT count(*) FROM core.listing WHERE created_by = 'test:z01' AND status = 'off_market'"
    ) == [(0,)]


async def test_a_zillow_only_listing_moves_to_the_new_redfin_listing(db: dict[str, str], key: str) -> None:
    seed_redfin(db["dsn"])
    enable(db["dsn"])
    await sweep_once(db, market(), [])
    old_id, stored_key = q(
        db["dsn"],
        "SELECT l.id, l.address_key FROM core.listing l JOIN core.listing_zillow z ON z.listing_id = l.id "
        "WHERE z.zpid = '900000104'",
    )[0]
    # The key has the form of the Redfin connector (L5), so the Redfin merge (L6) can find the home.
    assert stored_key == "7 e owner rd||84101"
    # Redfin lists the FSBO home now. The Redfin merge made a second listing (a key or point difference).
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        src = conn.execute("SELECT id FROM core.source WHERE slug = 'realtyapi-redfin'").fetchone()[0]  # type: ignore[index]
        new_id = conn.execute(
            """INSERT INTO core.listing (address_line, postal_code, address_key, geom, status, list_price,
                                        source_id, created_by, updated_by)
               VALUES ('7 East Owner Road', '84101', '7 east owner road||84101',
                       ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, 'active', 520000, %s,
                       'test:z01', 'test:z01')
               RETURNING id""",
            (SLC_LON, SLC_LAT + 0.012 + 5 * M_LAT, src),
        ).fetchone()[0]  # type: ignore[index]
        conn.execute(
            "INSERT INTO core.listing_external_id (scheme, external_id, listing_id)"
            " VALUES ('redfin', '8000009', %s)",
            (new_id,),
        )
    await sweep_once(db, market(), [])
    assert q(db["dsn"], "SELECT listing_id FROM core.listing_zillow WHERE zpid = '900000104'") == [(new_id,)]
    assert q(
        db["dsn"],
        "SELECT listing_id FROM core.listing_external_id"
        " WHERE scheme = 'zillow' AND external_id = '900000104'",
    ) == [(new_id,)]
    assert q(db["dsn"], "SELECT status, status_detail FROM core.listing WHERE id = %s", old_id) == [
        ("off_market", f"Zillow: same home as listing {new_id}")
    ]
    assert q(
        db["dsn"],
        "SELECT kind, detail ->> 'reason' FROM core.listing_event WHERE listing_id = %s ORDER BY id",
        old_id,
    ) == [("listed", None), ("off_market", "same_home_as_redfin_listing")]


async def test_a_changed_column_of_a_zillow_only_listing_writes_an_audit_row(
    db: dict[str, str], key: str
) -> None:
    seed_redfin(db["dsn"])
    enable(db["dsn"])
    await sweep_once(db, market(), [])
    rows = market()
    for prop in rows:
        if prop["zpid"] == 900000105:
            prop["bathrooms"] = 3.5
    await sweep_once(db, rows, [])
    lid = q(db["dsn"], "SELECT listing_id FROM core.listing_zillow WHERE zpid = '900000105'")[0][0]
    assert q(db["dsn"], "SELECT baths FROM core.listing WHERE id = %s", lid) == [(Decimal("3.5"),)]
    # The old value is numeric in the database. The audit row holds it as a JSON number.
    assert q(
        db["dsn"],
        "SELECT old_value, new_value FROM ops.audit_log WHERE table_name = 'core.listing' AND row_id = %s"
        " AND field = 'baths'",
        str(lid),
    ) == [(2.5, 3.5)]


async def test_an_incomplete_sweep_counts_no_miss(db: dict[str, str], key: str) -> None:
    seed_redfin(db["dsn"])
    enable(db["dsn"])
    first = await sweep_once(db, market(), [])
    assert first.complete_pull
    # Each page reports 10 rows more than it returns. The run is not complete.
    for _ in range(2):
        result = await sweep_once(db, market(fsbo=False), [], extra=10)
        assert result.outcome == "ok" and not result.complete_pull
    async with worker_pool(db["worker"]) as pool, pool.connection() as conn, conn.transaction():
        src = (
            await (
                await conn.execute("SELECT id FROM core.source WHERE slug = 'realtyapi-zillow'")
            ).fetchone()
        )[0]  # type: ignore[index]
        result = await reconcile_zillow_only(conn, area_id=area_id(db["dsn"]), source_id=src)
    assert result.runs == (first.run_id,) and result.set_off_market == 0
    assert q(
        db["dsn"],
        "SELECT l.status FROM core.listing l JOIN core.listing_zillow z "
        "ON z.listing_id = l.id WHERE z.zpid = '900000104'",
    ) == [("active",)]


async def test_the_sweep_refuses_to_run_with_no_redfin_listing(db: dict[str, str], key: str) -> None:
    enable(db["dsn"])
    seen: list[httpx.Request] = []
    with pytest.raises(RunError) as info:
        await sweep_once(db, market(), seen)
    assert isinstance(info.value.__cause__, RedfinNotLoaded)
    assert seen == [] and q(db["dsn"], "SELECT count(*) FROM jobs.request_log") == [(0,)]


async def test_the_budget_stops_the_sweep(db: dict[str, str], key: str) -> None:
    seed_redfin(db["dsn"])
    enable(db["dsn"], daily_credit_limit=1)
    seen: list[httpx.Request] = []
    result = await sweep_once(db, market(), seen)
    assert result.outcome == "budget" and len(seen) == 1
    assert q(db["dsn"], "SELECT count(*) FROM core.listing_zillow") == [(0,)]


# ---------------------------------------------------------------- worker egress client (review fix)


def account_handler(
    rows: list[dict[str, Any]], seen: list[httpx.Request], account: dict[str, int]
) -> Callable:
    """Return a handler with the balance of the shared account. Each request costs 1 credit."""
    inner = handler_for(rows, seen)

    def handle(request: httpx.Request) -> httpx.Response:
        response = inner(request)
        account["value"] -= 1
        response.headers["x-credits-remaining"] = str(account["value"])
        return response

    return handle


def set_redfin_balance(dsn: str, balance: int) -> None:
    """Store a vendor balance for the Redfin provider, as a Redfin response does."""
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(
            """
            INSERT INTO jobs.provider_usage (provider_key, day, vendor_balance, vendor_balance_at)
            VALUES ('realtyapi-redfin', current_date, %s, clock_timestamp())
            ON CONFLICT (provider_key, day) DO UPDATE
               SET vendor_balance = excluded.vendor_balance, vendor_balance_at = excluded.vendor_balance_at
            """,
            (balance,),
        )


def zillow_usage(dsn: str) -> list[tuple]:
    return q(
        dsn,
        "SELECT requests, credits, vendor_balance FROM jobs.provider_usage "
        "WHERE provider_key = 'realtyapi-zillow'",
    )


async def test_the_worker_egress_client_counts_each_request_one_time(db: dict[str, str], key: str) -> None:
    """Two sweeps through RunBudgetEgress. Redfin uses 300 credits of the same account between them."""
    seed_redfin(db["dsn"])
    enable(db["dsn"])
    run_budget.clear_run_limits()
    account = {"value": 15_000}
    set_redfin_balance(db["dsn"], account["value"])
    seen: list[httpx.Request] = []
    area = area_id(db["dsn"])
    async with worker_pool(db["worker"]) as pool:
        plain = EgressHttpClient(
            pool, transport=httpx.MockTransport(account_handler(market(), seen, account))
        )
        egress = run_budget.RunBudgetEgress(pool, plain, container="worker")
        try:
            first = await execute_run(pool, ZillowSweep(), area_id=area, egress=egress)
            assert first.outcome == "ok" and first.complete_pull
            assert first.requests_made == 3 and len(seen) == 3
            # One budget layer: the client of the run in RunBudgetEgress. The guard is below it.
            assert isinstance(egress._inner, SharedBalanceGuard) and egress._inner.inner is plain
            assert run_budget.run_credit_limit(first.run_id) == zconnector.FIRST_SWEEP_CREDITS
            assert egress.run_client(first.run_id).run_credits == 3
            assert zillow_usage(db["dsn"]) == [(3, 3, None)]
            assert q(
                db["dsn"],
                "SELECT vendor_balance FROM jobs.provider_usage WHERE provider_key = 'realtyapi-redfin'",
            ) == [(14_997,)]

            # One day of Redfin requests: the account balance and the stored Redfin balance drop by 300.
            account["value"] -= 300
            set_redfin_balance(db["dsn"], account["value"])
            second = await execute_run(pool, ZillowSweep(), area_id=area, egress=egress)
            assert second.outcome == "ok" and second.complete_pull
            # The stored slices merge to the full band again (few rows), so the sweep sends 3 requests again.
            assert second.requests_made == 3 and len(seen) == 6
            # The guard is not added a second time.
            assert egress._inner.inner is plain
            assert run_budget.run_credit_limit(second.run_id) is not None
        finally:
            await egress.aclose()
    # Credits = requests. The Redfin credits are not in the Zillow counter. No Zillow vendor balance.
    assert zillow_usage(db["dsn"]) == [(6, 6, None)]
    assert q(db["dsn"], "SELECT enabled FROM jobs.provider WHERE key = 'realtyapi-zillow'") == [(True,)]
    assert q(
        db["dsn"],
        "SELECT count(*) FROM jobs.request_log WHERE provider_key = 'realtyapi-zillow' AND outcome = 'ok'",
    ) == [(6,)]
    # The stored Redfin balance drops by 1 for each HTTP 200 of Zillow.
    assert q(
        db["dsn"],
        "SELECT vendor_balance FROM jobs.provider_usage WHERE provider_key = 'realtyapi-redfin'",
    ) == [(14_694,)]
    assert account["value"] == 14_694


async def test_the_run_credit_limit_applies_in_the_worker_egress_client(
    db: dict[str, str], key: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_redfin(db["dsn"])
    enable(db["dsn"])
    run_budget.clear_run_limits()
    monkeypatch.setattr(zconnector, "sweep_credit_limit", lambda planned: 2)
    seen: list[httpx.Request] = []
    async with worker_pool(db["worker"]) as pool:
        plain = EgressHttpClient(pool, transport=httpx.MockTransport(handler_for(market(), seen)))
        egress = run_budget.RunBudgetEgress(pool, plain, container="worker")
        try:
            # The sweep needs 3 requests. The limit of 2 credits stops the third request.
            try:
                result = await execute_run(pool, ZillowSweep(), area_id=area_id(db["dsn"]), egress=egress)
            except RunError:
                result = None
        finally:
            await egress.aclose()
    assert len(seen) == 2
    assert result is None or not result.complete_pull
    assert zillow_usage(db["dsn"]) == [(2, 2, None)]


# ---------------------------------------------------------------- reprocess (review fix)


def sighting_state(dsn: str) -> dict[str, list[tuple]]:
    """Return each sighting value and each status that a reprocess run must not change."""
    return {
        "listing": q(
            dsn,
            "SELECT l.id, l.status, l.miss_count, l.last_run_id, l.last_seen_at, l.list_price "
            "FROM core.listing l WHERE EXISTS (SELECT 1 FROM core.listing_external_id e "
            "WHERE e.listing_id = l.id AND e.scheme = 'zillow') ORDER BY l.id",
        ),
        "zillow": q(
            dsn,
            "SELECT zpid, listing_id, last_run_id, last_seen_at, skip_reason FROM core.listing_zillow "
            "ORDER BY zpid",
        ),
        "price": q(
            dsn,
            "SELECT listing_id, source_id, price, is_active, last_run_id, last_seen_at, price_observed_at "
            "FROM core.listing_source_price ORDER BY 1, 2",
        ),
        "event": q(dsn, "SELECT id, listing_id, kind, run_id FROM core.listing_event ORDER BY id"),
    }


async def test_a_reprocess_run_is_not_a_sighting(db: dict[str, str], key: str) -> None:
    seed_redfin(db["dsn"])
    enable(db["dsn"])
    await sweep_once(db, market(), [])
    # The FSBO row is missing from two complete sweeps. The reconcile step sets off_market.
    await sweep_once(db, market(fsbo=False), [])
    last = await sweep_once(db, market(fsbo=False), [])
    async with worker_pool(db["worker"]) as pool:
        async with pool.connection() as conn, conn.transaction():
            src = (
                await (
                    await conn.execute("SELECT id FROM core.source WHERE slug = 'realtyapi-zillow'")
                ).fetchone()
            )[0]  # type: ignore[index]
            first = await reconcile_zillow_only(conn, area_id=area_id(db["dsn"]), source_id=src)
        assert first.set_off_market == 1
        before = sighting_state(db["dsn"])
        fsbo = (
            "SELECT l.id FROM core.listing l JOIN core.listing_zillow z ON z.listing_id = l.id "
            "WHERE z.zpid = '900000104'"
        )
        fsbo_id = q(db["dsn"], fsbo)[0][0]
        fsbo_row = [r for r in before["listing"] if r[0] == fsbo_id][0]
        assert fsbo_row[1:3] == ("off_market", 2)

        seen: list[httpx.Request] = []
        egress = EgressHttpClient(pool, transport=httpx.MockTransport(handler_for(market(), seen)))
        try:
            result = await execute_run(pool, ZillowSweep(), reprocess=True, egress=egress)
        finally:
            await egress.aclose()
        assert result.outcome == "ok" and seen == []
        # The reprocess run read the raw record of each zpid, also of the zpid that left the search.
        assert result.counters.records_seen == len(market())

        after = sighting_state(db["dsn"])
        # No relisted event, no status change, no changed last_seen_at, last_run_id or miss_count.
        assert after["event"] == before["event"]
        assert after["listing"] == before["listing"]
        assert after["zillow"] == before["zillow"]
        assert after["price"] == before["price"]
        assert not [r for r in after["zillow"] if r[2] == result.run_id]
        assert max(r[2] for r in after["zillow"]) == last.run_id

        # The reconcile step has no new work. The listing gets no second off_market event.
        async with pool.connection() as conn, conn.transaction():
            again = await reconcile_zillow_only(conn, area_id=area_id(db["dsn"]), source_id=src)
        assert again.set_off_market == 0 and again.missed_once == 0
    assert q(
        db["dsn"],
        "SELECT kind FROM core.listing_event WHERE listing_id = %s ORDER BY id",
        fsbo_id,
    ) == [("listed",), ("off_market",)]


async def test_a_reprocess_run_applies_a_raw_record_that_is_newer_than_the_status(
    db: dict[str, str], key: str
) -> None:
    """A raw record that is newer than the last status event still changes the status (lost data step)."""
    seed_redfin(db["dsn"])
    enable(db["dsn"])
    await sweep_once(db, market(), [])
    lid = q(db["dsn"], "SELECT listing_id FROM core.listing_zillow WHERE zpid = '900000106'")[0][0]
    # The state of a pull run that stored the raw records and stopped before the data step: the listing
    # has an older status and an older sighting than the raw record.
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute(
            "UPDATE core.listing SET status = 'off_market', miss_count = 2,"
            " last_seen_at = now() - interval '3 days' WHERE id = %s",
            (lid,),
        )
        conn.execute(
            "UPDATE core.listing_event SET at = now() - interval '3 days' WHERE listing_id = %s", (lid,)
        )
    raw_run = q(
        db["dsn"],
        "SELECT r.last_run_id FROM raw.record r JOIN core.listing_zillow z ON z.raw_record_id = r.id "
        "WHERE z.zpid = '900000106'",
    )[0][0]
    async with worker_pool(db["worker"]) as pool:
        result = await execute_run(pool, ZillowSweep(), reprocess=True, egress=None)
    assert result.outcome == "ok"
    assert q(db["dsn"], "SELECT status, miss_count, last_run_id FROM core.listing WHERE id = %s", lid) == [
        ("active", 0, raw_run)
    ]
    assert q(db["dsn"], "SELECT kind FROM core.listing_event WHERE listing_id = %s ORDER BY id", lid) == [
        ("listed",),
        ("relisted",),
    ]


async def test_a_disabled_provider_sends_nothing(db: dict[str, str], key: str) -> None:
    seed_redfin(db["dsn"])
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute(
            "UPDATE ops.setting SET value = 'false', updated_by = 'z01' WHERE key = 'egress.global_pause'"
        )
    seen: list[httpx.Request] = []
    result = await sweep_once(db, market(), seen)
    assert result.outcome == "blocked" and seen == []


def test_schedule_rows_are_off_and_only_for_areas_with_a_location(db: dict[str, str]) -> None:
    from scout.connectors.zillow.__main__ import SCHEDULE_SQL, SWEEP_LOCAL_TIME
    from scout.connectors.zillow.connector import LOCATIONS

    params = {
        "kind": SCHEDULE_KIND,
        "provider": "realtyapi-zillow",
        "at": SWEEP_LOCAL_TIME,
        "slugs": sorted(LOCATIONS),
    }
    q(db["dsn"], "DELETE FROM jobs.schedule WHERE kind = %s RETURNING id", SCHEDULE_KIND)
    # The worker role runs the command. It can insert schedule rows.
    with psycopg.connect(db["worker"], autocommit=True) as conn:
        conn.execute(SCHEDULE_SQL, params)  # type: ignore[arg-type]
        conn.execute(SCHEDULE_SQL, params)  # type: ignore[arg-type]
        rows = conn.execute(
            "SELECT a.slug, s.enabled, s.run_interval = interval '1 day' FROM jobs.schedule s"
            " JOIN core.area a ON a.id = s.area_id WHERE s.kind = %s",
            (SCHEDULE_KIND,),
        ).fetchall()
    q(db["dsn"], "DELETE FROM jobs.schedule WHERE kind = %s RETURNING id", SCHEDULE_KIND)
    assert rows == [("ut-salt-lake-county", False, True)]


# ---------------------------------------------------------------- import


def write_files(folder: Path) -> None:
    rows = market()
    low = [r for r in rows if r["price"]["value"] <= 712_500]
    high = [r for r in rows if r["price"]["value"] > 712_500]
    high.append(make_property(900000111, "19 E High Pl", lat=SLC_LAT + 0.036, price=1_300_000))
    (folder / "slco_225000_712500_p1.json").write_text(json.dumps(make_page(low)))
    (folder / "slco_712501_1200000_p1.json").write_text(json.dumps(make_page(high)))
    # Files that the import ignores.
    (folder / "lehi_test.json").write_text(json.dumps(make_page(rows)))
    (folder / "zillow_only.json").write_text("[]")


async def test_import_of_the_first_pull_sends_zero_requests(db: dict[str, str], tmp_path: Path) -> None:
    ids = seed_redfin(db["dsn"])
    write_files(tmp_path)
    # The global pause stays on (the clean step sets it). The import needs no network.
    async with worker_pool(db["worker"]) as pool:
        result = await run_file_import(pool, tmp_path)
        assert result.run.outcome == "ok" and result.run.requests_made == 0
        assert result.areas_with_slices == ("ut-salt-lake-county",)
        assert q(db["dsn"], "SELECT count(*) FROM jobs.request_log") == [(0,)]
        z = dict(q(db["dsn"], "SELECT zpid, coalesce(skip_reason, match_method) FROM core.listing_zillow"))
        # The row at 1,300,000 USD becomes a listing (no price band since 2026-11-20).
        assert z["900000101"] == "address" and z["900000111"] == "created" and z["900000104"] == "created"
        assert q(db["dsn"], "SELECT count(*) FROM core.listing_zillow WHERE skip_reason = 'out_of_band'") == [
            (0,)
        ]
        assert q(db["dsn"], "SELECT list_price FROM core.listing WHERE id = %s", ids["8000001"]) == [
            (490_000,)
        ]
        assert q(db["dsn"], "SELECT kind FROM jobs.run WHERE id = %s", result.run.run_id) == [("import",)]
        parts = q(
            db["dsn"],
            "SELECT label, last_rows FROM jobs.search_part WHERE provider_key = 'realtyapi-zillow' "
            "ORDER BY label",
        )
        assert [p[0] for p in parts] == [
            "zillow-ut-salt-lake-county-225000-712500",
            "zillow-ut-salt-lake-county-712501-1200000",
        ]
        # The first pull was a full search. The owner-and-other sweep does not use its slices.
        assert q(
            db["dsn"],
            "SELECT DISTINCT query ->> 'listingType' FROM jobs.search_part"
            " WHERE provider_key = 'realtyapi-zillow'",
        ) == [("Any",)]
        async with pool.connection() as conn:
            assert await zconnector.load_slices(conn, area_id(db["dsn"])) == []
        listings = q(db["dsn"], "SELECT count(*) FROM core.listing")
        # A reprocess of the stored raw records sends 0 requests and makes no duplicate.
        again = await execute_run(pool, ZillowSweep(), reprocess=True)
        assert again.outcome == "ok" and again.requests_made == 0 and again.counters.rows_created == 0
        assert q(db["dsn"], "SELECT count(*) FROM core.listing") == listings
        raw = q(
            db["dsn"],
            "SELECT count(*),"
            " count(*) FILTER (WHERE payload::text ~ '//|photos[.]|zillow[.]com|zillowstatic')"
            " FROM raw.record "
            "WHERE external_id LIKE 'zillow:%%'",
        )
        assert raw == [(11, 0)]


async def test_import_refuses_with_no_redfin_listing(db: dict[str, str], tmp_path: Path) -> None:
    write_files(tmp_path)
    async with worker_pool(db["worker"]) as pool:
        with pytest.raises(RedfinNotLoaded):
            await run_file_import(pool, tmp_path)

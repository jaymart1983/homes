"""Open house search (2026-11-19): the AiR listing filters open_house_from and open_house_to.

Set SCOUT_TEST_PG_URL to run the DB test (see conftest.py). It uses the seed listings 21 to 24.

Checks:
- A listing matches when open_house_at or an open_house event starts in the days. Both ends are inclusive.
- A past open house never matches. Each end alone works. A bad day is refused.
- The rows of list_listings have open_house_at: the first open house in the days.
- The map GeoJSON field open_houses holds the future starts from both sources.
- The weekend window of the map filter (saved_search.open_house_window).
"""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import psycopg
import pytest

from scout.air import tools
from scout.api.listings import OPEN_HOUSES_SQL
from scout.core.saved_search import LOCAL_TZ, open_house_window


def _at(day: date, hour: int) -> datetime:
    return datetime.combine(day, time(hour), LOCAL_TZ)


def _ctx() -> tools.ToolCtx:
    return tools.ToolCtx(pool=None, thread_id=1, user_id=None, snapshot={}, mode="chat")  # type: ignore[arg-type]


def test_open_house_days_filter_the_listing_tools(database: dict) -> None:
    today = datetime.now(LOCAL_TZ).date()
    d2, d3 = today + timedelta(days=2), today + timedelta(days=3)
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        for listing_id, opens in ((21, _at(d2, 12)), (22, _at(today + timedelta(days=10), 11))):
            conn.execute("UPDATE core.listing SET open_house_at = %s WHERE id = %s", (opens, listing_id))
        for listing_id, at in (
            (22, _at(d3, 10)),
            (23, _at(today + timedelta(days=5), 10)),
            (24, datetime.now(UTC) - timedelta(days=1)),
        ):
            conn.execute(
                "INSERT INTO core.listing_event (listing_id, at, kind, source_id)"
                " SELECT %s, %s, 'open_house', id FROM core.source WHERE slug = 'legacy-redfin'",
                (listing_id, at),
            )
        geo = conn.execute(f"SELECT {OPEN_HOUSES_SQL} FROM core.listing l WHERE l.id = 22").fetchone()  # noqa: S608

    def days(start: str, end: str) -> dict[str, Any]:
        return {"scope": "all", "status": "", "limit": 50, "open_house_from": start, "open_house_to": end}

    async def main() -> tuple[Any, ...]:
        async with await psycopg.AsyncConnection.connect(database["dsn"], autocommit=True) as conn:
            await conn.execute("SET ROLE scout_worker")
            both = await tools.list_listings(_ctx(), conn, days(d2.isoformat(), d3.isoformat()))
            until = await tools.list_listings(_ctx(), conn, days("", d3.isoformat()))
            later = await tools.list_listings(_ctx(), conn, days((today + timedelta(days=4)).isoformat(), ""))
            stats = await tools.listing_stats(_ctx(), conn, days(d2.isoformat(), d3.isoformat()))
            refused = []
            for bad in (days("this weekend", ""), days(d3.isoformat(), d2.isoformat())):
                with pytest.raises(tools.ToolRefused) as exc:
                    await tools.list_listings(_ctx(), conn, bad)
                refused.append(exc.value.code)
            plain = await tools.list_listings(_ctx(), conn, {"scope": "all", "status": "", "limit": 50})
            return both, until, later, stats, refused, plain

    both, until, later, stats, refused, plain = asyncio.run(main())
    by_id = {r["id"]: r for r in both["rows"]}
    assert set(by_id) == {21, 22} and both["total"] == 2 and stats["total"] == 2
    # Listing 22: the event on day 3 is the first open house in the days, not open_house_at on day 10.
    assert datetime.fromisoformat(by_id[22]["open_house_at"]) == _at(d3, 10)
    assert datetime.fromisoformat(by_id[21]["open_house_at"]) == _at(d2, 12)
    # The past event of listing 24 never matches.
    assert {r["id"] for r in until["rows"]} == {21, 22}
    assert {r["id"] for r in later["rows"]} == {22, 23}
    assert refused == ["bad_date", "bad_date"]
    # With no filter, the newest rows (ids 201 to 250) have no open house and thus no key.
    assert plain["rows"] and all("open_house_at" not in r for r in plain["rows"])
    assert [datetime.fromisoformat(t) for t in geo[0]] == [_at(d3, 10), _at(today + timedelta(days=10), 11)]


def test_the_weekend_window_of_the_map_filter() -> None:
    thursday = datetime(2026, 11, 19, 12, tzinfo=LOCAL_TZ)
    sunday = datetime(2026, 11, 22, 9, tzinfo=LOCAL_TZ)
    monday = datetime(2026, 11, 23, tzinfo=LOCAL_TZ)
    assert open_house_window("weekend", thursday) == (datetime(2026, 11, 21, tzinfo=LOCAL_TZ), monday)
    assert open_house_window("weekend", sunday) == (sunday, monday)
    assert open_house_window("next_7_days", thursday) == (thursday, thursday + timedelta(days=7))
    assert open_house_window("any", thursday) is None

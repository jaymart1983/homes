"""Round 4: garage, parking and view facts of the listings (view core.listing_features, migration 1303).

Set SCOUT_TEST_PG_URL to run the tests (see conftest.py). The seed listings of conftest.py are used.

Checks:
- garage_spaces comes from the MLS entry "# of Garage Spaces", else from the listing text ("3-car").
- parking_total and the view entries come from the amenities. A bad amenities value gives no fact.
- The AiR tools list_listings and listing_stats show the facts and filter with min_garage (worker role).
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import psycopg

from scout.air import tools

AMENITIES = {
    1: [
        {
            "group": "Parking/Garage Information",
            "entries": [
                {"name": "# of Garage Spaces", "values": ["4"]},
                {"name": "Parking Total", "values": ["6"]},
            ],
        },
        {"group": "Exterior", "entries": [{"name": "View", "values": ["Mountain(s)", "Valley"]}]},
    ],
    2: [{"group": "Interior", "entries": [{"name": "Heating", "values": ["Forced Air"]}]}],
    3: {"Interior": ["x"]},
}
TEXT = {
    1: "Big lot.",
    2: "Oversized 3-car garage and a yard.",
    3: "Two car garage? No: a three car garage.",
    4: None,
}


def _seed(dsn: str) -> None:
    with psycopg.connect(dsn, autocommit=True) as conn:
        for n in (1, 2, 3, 4):
            conn.execute(
                """
                INSERT INTO core.listing_detail (listing_id, description, amenities, fetched_at, source_id,
                                                 created_by, updated_by)
                SELECT %s, %s, %s::jsonb, now(), id, 'test', 'test' FROM core.source ORDER BY id LIMIT 1
                ON CONFLICT (listing_id) DO UPDATE SET description = EXCLUDED.description,
                                                       amenities = EXCLUDED.amenities
                """,
                (n, TEXT[n], json.dumps(AMENITIES.get(n))),
            )


def test_features_from_amenities_and_text(database: dict) -> None:
    _seed(database["dsn"])
    with psycopg.connect(database["dsn"]) as conn:
        conn.execute("SET ROLE scout_readonly")
        rows = {
            r[0]: r[1:]
            for r in conn.execute(
                "SELECT listing_id, garage_spaces, garage_source, parking_total, view_notes"
                " FROM core.listing_features WHERE listing_id IN (1, 2, 3, 4)"
            ).fetchall()
        }
    assert rows[1] == (4, "mls", 6, ["View: Mountain(s), Valley"])
    assert rows[2] == (3, "listing_text", None, None)
    assert rows[3][:2] == (2, "listing_text")  # The first match of the text wins.
    assert rows[4][:2] == (None, None)


def _ctx() -> tools.ToolCtx:
    return tools.ToolCtx(pool=None, thread_id=1, user_id=None, snapshot={}, mode="chat")  # type: ignore[arg-type]


def test_tools_show_the_facts_and_filter_by_garage(database: dict) -> None:
    _seed(database["dsn"])

    async def main() -> tuple[Any, Any, Any]:
        async with await psycopg.AsyncConnection.connect(database["dsn"], autocommit=True) as conn:
            await conn.execute("SET ROLE scout_worker")
            base = {"scope": "all", "status": "", "limit": 50}
            listed = await tools.list_listings(_ctx(), conn, {**base, "min_garage": 3})
            stats = await tools.listing_stats(_ctx(), conn, {"scope": "all", "status": "", "min_garage": 0})
            one = await tools.get_listing(_ctx(), conn, {"listing_id": 1})
            return listed, stats, one

    listed, stats, one = asyncio.run(main())
    by_id = {r["id"]: r for r in listed["rows"]}
    assert set(by_id) >= {1, 2} and 3 not in by_id and 4 not in by_id
    assert by_id[1]["garage_spaces"] == 4 and by_id[1]["view_notes"] == ["View: Mountain(s), Valley"]
    assert by_id[2]["garage_source"] == "listing_text"
    assert stats["garage_spaces"]["4+"] >= 1 and stats["garage_spaces"]["3"] >= 1
    assert one["garage_spaces"] == 4 and one["parking_total"] == 6

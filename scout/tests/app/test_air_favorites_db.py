"""AiR and AiF rate listings (scout.core.marks.set_ai_rating, migrations 1301 and 1310).

Set SCOUT_TEST_PG_URL to run the tests (see conftest.py).

Checks:
- The worker role sets and clears the rating of AiR or AiF. One row for each AI actor and listing.
- An up rating is the favorite of the AI. A down rating is its "not for us".
- A person's rating stays. list_marks returns the actor and the name AiR or AiF.
- A rating on a listing that does not exist is refused. An unknown actor and a bad rating are refused.
- Each change writes one audit row with the actor ai:<actor>.
"""

from __future__ import annotations

import asyncio

import psycopg
import pytest

from scout.core import marks
from tests.app.conftest import make_user


def _run(dsn: str, role: str, fn):  # type: ignore[no-untyped-def]
    async def main():  # type: ignore[no-untyped-def]
        async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
            await conn.execute(f"SET ROLE {role}")
            return await fn(conn)

    return asyncio.run(main())


def test_ai_ratings_have_their_own_rows(database: dict) -> None:
    dsn = database["dsn"]
    with psycopg.connect(dsn, autocommit=True) as conn:
        username = make_user(conn, "member")
        person = conn.execute("SELECT id FROM auth.app_user WHERE username = %s", (username,)).fetchone()[0]

    async def person_rating(conn):  # type: ignore[no-untyped-def]
        change = marks.MarkChange(rating=5)
        return await marks.set_mark(conn, user_id=person, entity_type="listing", entity_id=3, change=change)

    _run(dsn, "scout_app", person_rating)

    async def ai(conn):  # type: ignore[no-untyped-def]
        a = await marks.set_ai_rating(conn, actor="aif", listing_id=3, rating=3)
        b = await marks.set_ai_rating(conn, actor="aif", listing_id=3, rating=3)
        c = await marks.set_ai_rating(conn, actor="air", listing_id=4, rating=-2)
        d = await marks.set_ai_rating(conn, actor="air", listing_id=4, rating=None)
        with pytest.raises(marks.MarkTargetMissing):
            await marks.set_ai_rating(conn, actor="air", listing_id=999_999, rating=2)
        with pytest.raises(marks.MarkRefused):
            await marks.set_ai_rating(conn, actor="bot", listing_id=3, rating=2)
        for bad in (0, 6, -6, True):
            with pytest.raises(marks.MarkRefused):
                await marks.set_ai_rating(conn, actor="air", listing_id=3, rating=bad)
        return a, b, c, d

    a, b, c, d = _run(dsn, "scout_worker", ai)
    assert a["user_name"] == "AiF" and a["actor"] == "aif" and a["user_id"] is None
    assert a["rating"] == 3 and a["is_favorite"] and not a["dismissed"]
    assert b["rating"] == 3
    assert c["rating"] == -2 and c["dismissed"] and not c["is_favorite"]
    assert d["rating"] is None and not d["dismissed"] and not d["is_favorite"]

    rows = _run(
        dsn, "scout_app", lambda conn: marks.list_marks(conn, entity_type="listing", entity_ids=[3, 4])
    )
    on3 = {(r["actor"], r["user_id"]): r for r in rows if r["entity_id"] == 3}
    assert on3[("user", person)]["rating"] == 5 and on3[("aif", None)]["rating"] == 3
    assert on3[("aif", None)]["user_name"] == "AiF"
    assert not [r for r in rows if r["entity_id"] == 4]

    with psycopg.connect(dsn) as conn:
        n = conn.execute(
            "SELECT count(*) FROM core.note WHERE entity_type = 'listing' AND entity_id = 3 AND actor = 'aif'"
        ).fetchone()[0]
        audit = conn.execute(
            "SELECT actor, channel, field, new_value FROM ops.audit_log"
            " WHERE table_name = 'core.note' AND actor LIKE 'ai:a%'"
            " ORDER BY id"
        ).fetchall()
    assert n == 1
    assert audit == [
        ("ai:aif", "agent", "rating", 3),
        ("ai:air", "agent", "rating", -2),
        ("ai:air", "agent", "rating", None),
    ]

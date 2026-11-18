"""Round 4: AiR and AiF favorite listings (scout.core.marks.set_ai_favorite, migration 1301).

Set SCOUT_TEST_PG_URL to run the tests (see conftest.py).

Checks:
- The worker role sets and clears the favorite of AiR or AiF. One row for each AI actor and listing.
- A person's favorite stays. list_marks returns the actor and the name AiR or AiF.
- A favorite on a listing that does not exist is refused. An unknown actor is refused.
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


def test_ai_favorites_have_their_own_rows(database: dict) -> None:
    dsn = database["dsn"]
    with psycopg.connect(dsn, autocommit=True) as conn:
        username = make_user(conn, "member")
        person = conn.execute("SELECT id FROM auth.app_user WHERE username = %s", (username,)).fetchone()[0]

    async def person_fav(conn):  # type: ignore[no-untyped-def]
        change = marks.MarkChange(is_favorite=True)
        return await marks.set_mark(conn, user_id=person, entity_type="listing", entity_id=3, change=change)

    _run(dsn, "scout_app", person_fav)

    async def ai(conn):  # type: ignore[no-untyped-def]
        a = await marks.set_ai_favorite(conn, actor="aif", listing_id=3, favorite=True)
        b = await marks.set_ai_favorite(conn, actor="aif", listing_id=3, favorite=True)
        c = await marks.set_ai_favorite(conn, actor="air", listing_id=4, favorite=True)
        d = await marks.set_ai_favorite(conn, actor="air", listing_id=4, favorite=False)
        with pytest.raises(marks.MarkTargetMissing):
            await marks.set_ai_favorite(conn, actor="air", listing_id=999_999, favorite=True)
        with pytest.raises(marks.MarkRefused):
            await marks.set_ai_favorite(conn, actor="bot", listing_id=3, favorite=True)
        return a, b, c, d

    a, b, c, d = _run(dsn, "scout_worker", ai)
    assert a["user_name"] == "AiF" and a["actor"] == "aif" and a["is_favorite"] and a["user_id"] is None
    assert b["is_favorite"] and c["is_favorite"] and not d["is_favorite"]

    rows = _run(
        dsn, "scout_app", lambda conn: marks.list_marks(conn, entity_type="listing", entity_ids=[3, 4])
    )
    on3 = {(r["actor"], r["user_id"]): r for r in rows if r["entity_id"] == 3}
    assert on3[("user", person)]["is_favorite"] and on3[("aif", None)]["is_favorite"]
    assert on3[("aif", None)]["user_name"] == "AiF"
    assert not [r for r in rows if r["entity_id"] == 4]

    with psycopg.connect(dsn) as conn:
        n = conn.execute(
            "SELECT count(*) FROM core.note WHERE entity_type = 'listing' AND entity_id = 3 AND actor = 'aif'"
        ).fetchone()[0]
        audit = conn.execute(
            "SELECT actor, channel, field FROM ops.audit_log"
            " WHERE table_name = 'core.note' AND actor LIKE 'ai:a%'"
            " ORDER BY id"
        ).fetchall()
    assert n == 1
    assert audit == [
        ("ai:aif", "agent", "is_favorite"),
        ("ai:air", "agent", "is_favorite"),
        ("ai:air", "agent", "is_favorite"),
    ]

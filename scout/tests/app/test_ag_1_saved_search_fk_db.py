"""AG-1 review fix: foreign keys from the agent tables to core.saved_search (0811_ag_1_saved_search_fk.sql).

- An agent row with an unknown saved search is refused.
- delete_search() refuses the delete of a search that has criteria, pool items or candidates.
  The rows stay. The person gets a SavedSearchError (HTTP 409).
- delete_search() still deletes a search with no agent rows.

These tests need a database (see conftest.py).
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator

import psycopg
import pytest

from scout.core import saved_search as ss
from tests.app.conftest import make_user

# The criterion is inactive (a removed criterion). Thus the 3-search limit of AG-2 does not apply.
CRITERION_SQL = """
INSERT INTO core.photo_criterion (saved_search_id, key, label, definition, importance, where_visible, active,
                                  source_id, created_by, updated_by)
VALUES (%s, %s, 'Big windows', 'The living room has large windows.', 'nice', 'interior', false,
        (SELECT id FROM core.source WHERE slug = 'user'), 'user:1', 'user:1')
"""


@pytest.fixture(autouse=True)
def _remove_module_rows(database: dict) -> Iterator[None]:
    """Remove the listings and searches of this module after each test.

    The app tests share one database. Other modules count the listings, so these rows must not stay.
    """
    yield
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        searches = "SELECT id FROM core.saved_search WHERE name LIKE 'ag1 fk %'"
        listings = "SELECT id FROM core.listing WHERE address_line LIKE 'ag1 fk %'"
        for table in ("core.candidate", "core.screen_item"):
            conn.execute(
                f"DELETE FROM {table} WHERE saved_search_id IN ({searches}) OR listing_id IN ({listings})"
            )
        conn.execute(f"DELETE FROM core.photo_criterion WHERE saved_search_id IN ({searches})")
        conn.execute(f"DELETE FROM core.saved_search WHERE id IN ({searches})")
        conn.execute(f"DELETE FROM core.listing WHERE id IN ({listings})")


def _search(conn: psycopg.Connection, user_id: int) -> int:
    row = conn.execute(
        """
        INSERT INTO core.saved_search (user_id, name, filters, created_via)
        VALUES (%s, 'ag1 fk ' || md5(random()::text), '{}', 'ui') RETURNING id
        """,
        (user_id,),
    ).fetchone()
    assert row
    return int(row[0])


def _user(conn: psycopg.Connection) -> int:
    name = make_user(conn)
    row = conn.execute("SELECT id FROM auth.app_user WHERE username = %s", (name,)).fetchone()
    assert row
    return int(row[0])


def _listing(conn: psycopg.Connection) -> int:
    row = conn.execute(
        """
        INSERT INTO core.listing (address_line, address_key, geom, status, list_price, source_id,
                                  created_by, updated_by)
        SELECT 'ag1 fk ' || n, 'ag1 fk ' || n || '|84101', 'SRID=4326;POINT(-111.9 40.7)', 'active', 450000,
               (SELECT id FROM core.source WHERE slug = 'legacy-redfin'),
               'migration:legacy', 'migration:legacy'
          FROM (SELECT md5(random()::text) AS n) s
        RETURNING id
        """
    ).fetchone()
    assert row
    return int(row[0])


def _delete(dsn: str, user_id: int, search_id: int) -> None:
    async def run() -> None:
        async with await psycopg.AsyncConnection.connect(dsn) as conn:
            await ss.delete_search(conn, user_id, search_id)

    asyncio.run(run())


def _exists(conn: psycopg.Connection, search_id: int) -> bool:
    row = conn.execute("SELECT count(*) FROM core.saved_search WHERE id = %s", (search_id,)).fetchone()
    return bool(row and row[0] == 1)


def test_unknown_saved_search_is_refused(superuser: psycopg.Connection) -> None:
    missing = 2_000_000_000
    lid = _listing(superuser)
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        superuser.execute(CRITERION_SQL, (missing, "ag1_fk_unknown"))
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        superuser.execute(
            "INSERT INTO core.screen_item (listing_id, saved_search_id, criteria_version, photo_set,"
            " had_text, reason) VALUES (%s, %s, 1, 'set-a', true, 'new')",
            (lid, missing),
        )
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        superuser.execute(
            "INSERT INTO core.candidate (listing_id, saved_search_id, score, first_reviewed_at,"
            " last_reviewed_at) VALUES (%s, %s, 1, now(), now())",
            (lid, missing),
        )


def test_delete_of_a_search_with_criteria_is_refused(database: dict, superuser: psycopg.Connection) -> None:
    uid = _user(superuser)
    sid = _search(superuser, uid)
    superuser.execute(CRITERION_SQL, (sid, "ag1_fk_criterion"))
    # A removed criterion (active = false) still keeps the search.
    with pytest.raises(ss.SavedSearchError) as err:
        _delete(database["dsn"], uid, sid)
    assert not isinstance(err.value, ss.SavedSearchNotFound)
    assert _exists(superuser, sid)
    row = superuser.execute(
        "SELECT count(*) FROM core.photo_criterion WHERE saved_search_id = %s", (sid,)
    ).fetchone()
    assert row == (1,)


def test_delete_of_a_search_with_a_candidate_or_pool_item_is_refused(
    database: dict, superuser: psycopg.Connection
) -> None:
    uid = _user(superuser)
    lid = _listing(superuser)
    with_candidate = _search(superuser, uid)
    with_item = _search(superuser, uid)
    superuser.execute(
        "INSERT INTO core.candidate (listing_id, saved_search_id, score, first_reviewed_at, last_reviewed_at)"
        " VALUES (%s, %s, 4, now(), now())",
        (lid, with_candidate),
    )
    superuser.execute(
        "INSERT INTO core.screen_item (listing_id, saved_search_id, criteria_version, photo_set, had_text,"
        " reason) VALUES (%s, %s, 1, 'set-a', true, 'new')",
        (lid, with_item),
    )
    for sid in (with_candidate, with_item):
        with pytest.raises(ss.SavedSearchError):
            _delete(database["dsn"], uid, sid)
        assert _exists(superuser, sid)


def test_delete_of_a_search_without_agent_rows_works(database: dict, superuser: psycopg.Connection) -> None:
    uid = _user(superuser)
    sid = _search(superuser, uid)
    _delete(database["dsn"], uid, sid)
    assert not _exists(superuser, sid)
    with pytest.raises(ss.SavedSearchNotFound):
        _delete(database["dsn"], uid, sid)

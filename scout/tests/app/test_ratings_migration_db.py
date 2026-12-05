"""Data moves of the migrations 1310 (listing ratings), 1311 (File visited_at) and 1312 (no listing visited).

Set SCOUT_TEST_PG_URL to run the tests (see conftest.py).

The test runs in one transaction and rolls it back at the end. It does these steps:
1. It applies the down parts of 1312, 1311 and 1310. This checks that each down part works.
2. It writes old marks: favorites, "not for us", star ratings, an AiF favorite and visited marks, and Files.
3. It applies the up parts of 1310, 1311 and 1312 again and checks the moved data.
"""

from __future__ import annotations

from pathlib import Path

import psycopg

from tests.app.conftest import _up_part

MIGRATIONS = Path(__file__).resolve().parents[2] / "db" / "migrations"
NAMES = ("1310_listing_ratings.sql", "1311_file_visited.sql", "1312_listing_visited_to_files.sql")


def _down_part(name: str) -> str:
    return (MIGRATIONS / name).read_text(encoding="utf-8").split("-- migrate:down", 1)[1]


def _up(name: str) -> str:
    return _up_part((MIGRATIONS / name).read_text(encoding="utf-8"))


def _user(conn: psycopg.Connection, name: str) -> int:
    row = conn.execute(
        "INSERT INTO auth.app_user (username, display_name, role) VALUES (%s, %s, 'member') RETURNING id",
        (f"{name}-mig1310", name.title()),
    ).fetchone()
    assert row is not None
    return int(row[0])


def _note(conn: psycopg.Connection, listing: int, user: int | None, **marks: object) -> None:
    cols = ["entity_type", "entity_id", "author_user_id", "actor", "via", *marks]
    actor = "user" if user is not None else "aif"
    values = ["listing", listing, user, actor, "ui", *marks.values()]
    conn.execute(
        f"INSERT INTO core.note ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})",  # noqa: S608
        values,
    )


def _file(
    conn: psycopg.Connection, title: str, listing: int | None, body: str = "", deleted: bool = False
) -> int:
    row = conn.execute(
        "INSERT INTO core.file (title, kind, listing_id, body_md, created_by, updated_by, deleted_at)"
        " VALUES (%s, 'house', %s, %s, 'air', 'air', CASE WHEN %s THEN now() END) RETURNING id",
        (title, listing, body, deleted),
    ).fetchone()
    assert row is not None
    return int(row[0])


def test_old_marks_move_to_ratings_and_visited_moves_to_files(database: dict) -> None:
    with psycopg.connect(database["dsn"]) as conn:
        for name in reversed(NAMES):
            conn.execute(_down_part(name))  # type: ignore[arg-type]
        anna, ben = _user(conn, "anna"), _user(conn, "ben")
        # 1310: favorites, "not for us" and star ratings of persons, and a favorite of AiF.
        _note(conn, 201, anna, is_favorite=True, rating=1)
        _note(conn, 202, anna, dismissed=True, rating=5)
        _note(conn, 203, anna, rating=5)
        _note(conn, 204, anna, rating=4)
        _note(conn, 205, anna, rating=3)
        _note(conn, 206, anna, rating=2)
        _note(conn, 207, anna, rating=1)
        _note(conn, 201, None, is_favorite=True)
        # 1312: visited marks of two persons on listing 208. Ben's mark is older.
        _note(conn, 208, anna, visited=True, updated_at="2026-10-05T00:00:00Z")
        _note(conn, 208, ben, visited=True, is_favorite=True, updated_at="2026-10-01T00:00:00Z")
        by_link = _file(conn, "Linked", 208)
        by_chip = _file(conn, "Chip", None, "See [[listing:208]] and [[listing:2080]].")
        other = _file(conn, "Other", 209, "Only [[listing:2080]].")
        gone = _file(conn, "Deleted", 208, deleted=True)

        for name in NAMES:
            conn.execute(_up(name))  # type: ignore[arg-type]

        rows = conn.execute(
            "SELECT entity_id, actor, rating, is_favorite, dismissed FROM core.note"
            " WHERE entity_type = 'listing'"
            " AND (author_user_id = %s OR (author_user_id IS NULL AND entity_id = 201))"
            " ORDER BY entity_id, actor",
            (anna,),
        ).fetchall()
        assert rows == [
            (201, "aif", 3, True, False),
            (201, "user", 3, True, False),
            (202, "user", -3, False, True),
            (203, "user", 3, True, False),
            (204, "user", 1, True, False),
            (205, "user", None, False, False),
            (206, "user", -1, False, True),
            (207, "user", -3, False, True),
            (208, "user", None, False, False),
        ]
        visited = conn.execute(
            "SELECT count(*) FROM core.note WHERE entity_type = 'listing' AND visited"
        ).fetchone()
        assert visited == (0,)
        assert conn.execute(
            "SELECT rating, is_favorite FROM core.note WHERE entity_id = 208 AND author_user_id = %s", (ben,)
        ).fetchone() == (3, True)
        files = dict(
            conn.execute(
                "SELECT id, to_char(visited_at AT TIME ZONE 'UTC', 'YYYY-MM-DD') FROM core.file"
                " WHERE id = ANY(%s)",
                ([by_link, by_chip, other, gone],),
            ).fetchall()
        )
        assert files == {by_link: "2026-10-01", by_chip: "2026-10-01", other: None, gone: None}
        conn.rollback()

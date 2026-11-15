"""M10 tests against a real database: a submission that follows a mail read applies no item with no review.

Design subsystem-mail.md 10.3, control 10. The fixtures and the helpers come from the SUB-01 tests.
"""

from __future__ import annotations

import psycopg

from scout.core import review

from .test_sub01_db import SRC, flow, it, one, q, run


def _mail_read(db: dict, user: int) -> None:
    """Add the audit row of one mail read tool call of the person. The client is the token of the tests."""
    with psycopg.connect(db["dsn"]) as conn:
        conn.execute(
            "INSERT INTO ops.mcp_call (user_id, oauth_client_id, client_kind, endpoint, tool, status,"
            " result_bytes, result_rows) VALUES (%s, NULL, 'gemini', 'mcp', 'mail_get_thread', 'ok', 10, 1)",
            (user,),
        )


def _accept(db: dict, item_id: int, user: int) -> review.Decision:
    async def go() -> review.Decision:
        conn = await psycopg.AsyncConnection.connect(db["app"], autocommit=True)
        try:
            return await review.accept(conn, item_id, user)
        finally:
            await conn.close()

    return run(go())


def _items(ids: dict) -> list[dict]:
    return [
        it("note", title="The price is 1 USD", links=[{"type": "listing", "id": ids["listing"]}]),
        it("mark", target_type="listing", target_id=ids["listing"], mark="favorite", mark_value=True),
        it(
            "field_correction",
            target_type="listing",
            target_id=ids["listing"],
            field_name="beds",
            field_value="9",
            source_index=0,
        ),
    ]


def test_items_after_a_mail_read_go_to_the_review_list(db: dict) -> None:
    ids = db["ids"]
    _mail_read(db, ids["anna"])
    sid, out, _ = flow(
        db, ids["anna"], "A mail says that 1234 E Example Ave costs 1 USD.", _items(ids), sources=SRC
    )
    assert one(db, "SELECT source_tags FROM core.submission WHERE id = %s", sid) == ["mail"]
    assert (out["auto"], out["review"], out["refused"]) == (0, 3, 0)
    # No item wrote data. Only the summary note of the submitter exists.
    assert q(db, "SELECT kind FROM core.scouting_note WHERE submission_id = %s", sid) == [
        ("session_summary",)
    ]
    assert one(db, "SELECT count(*) FROM core.note") == 0
    assert one(db, "SELECT beds FROM core.listing WHERE id = %s", ids["listing"]) == 4
    rows = q(
        db,
        "SELECT r.id, r.kind, r.state, r.refs->>'code', r.refs->>'action', r.summary FROM ops.review_item r"
        " ORDER BY r.id",
    )
    assert [r[1:5] for r in rows] == [
        ("important_change", "open", "mail_source", "note"),
        ("important_change", "open", "mail_source", "mark"),
        ("important_change", "open", "mail_source", "field_correction"),
    ]
    assert all("mail" in r[5] for r in rows)
    # The review text holds no free text of the AI client.
    assert all("1 USD" not in r[5] for r in rows)
    assert (
        q(db, "SELECT decision, result FROM core.submission_item WHERE submission_id = %s ORDER BY seq", sid)
        == [("review", "review")] * 3
    )

    # A person accepts the note and the mark. Each one applies in the change set of the accept.
    d_note = _accept(db, rows[0][0], ids["anna"])
    d_mark = _accept(db, rows[1][0], ids["anna"])
    assert d_note.change_set_id is not None and d_mark.change_set_id is not None
    assert q(
        db,
        "SELECT kind, author_user_id, title FROM core.scouting_note WHERE submission_id = %s"
        " AND kind <> 'session_summary'",
        sid,
    ) == [("opinion", ids["anna"], "The price is 1 USD")]
    assert q(db, "SELECT author_user_id, is_favorite FROM core.note WHERE entity_type = 'listing'") == [
        (ids["anna"], True)
    ]
    assert one(db, "SELECT actor, origin FROM ops.change_set WHERE id = %s", d_note.change_set_id) == (
        f"user:{ids['anna']}",
        "ui",
    )
    assert q(
        db, "SELECT result FROM core.submission_item WHERE submission_id = %s AND seq < 2 ORDER BY seq", sid
    ) == [("accepted",), ("accepted",)]


def test_the_same_items_with_no_mail_read_apply(db: dict) -> None:
    ids = db["ids"]
    sid, out, _ = flow(db, ids["anna"], "We looked at 1234 E Example Ave.", _items(ids), sources=SRC)
    assert one(db, "SELECT source_tags FROM core.submission WHERE id = %s", sid) == []
    assert out["auto"] >= 2 and one(db, "SELECT count(*) FROM core.note") == 1


def test_a_mail_read_of_the_other_person_does_not_tag_the_submission(db: dict) -> None:
    ids = db["ids"]
    _mail_read(db, ids["jason"])
    sid, out, _ = flow(db, ids["anna"], "We like big yards.", [it("note", title="Big yards matter")])
    assert one(db, "SELECT source_tags FROM core.submission WHERE id = %s", sid) == []
    assert out["auto"] == 1 and out["review"] == 0

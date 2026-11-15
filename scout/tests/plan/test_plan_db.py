"""Scouting plan tests against a real database (work package CH-0). Set SCOUT_TEST_PG_URL, see conftest.py.

Covered checks of PLAN.md CH-0 and subsystem-shared-chat.md 11 (row CH-0):
- the near-duplicate check, the replace rule, the daily limits and the audit rows of the service
- fixtures 1 to 4 of the context function, the Boise note, summary_line, disagreements
- the context function as scout_worker (no right on the schema auth)
"""

from __future__ import annotations

import asyncio
import json
import secrets
from collections.abc import Awaitable, Callable
from typing import Any

import psycopg
import pytest

from scout.core import plan_context as pc
from scout.core import plan_notes as pn


def run(dsn: str, fn: Callable[[psycopg.AsyncConnection], Awaitable[Any]]) -> Any:
    """Run fn on a new connection inside one transaction. Roll the transaction back at the end."""

    async def main() -> Any:
        conn = await psycopg.AsyncConnection.connect(dsn)
        try:
            # Open the outer transaction. The service blocks then become savepoints.
            await conn.execute("SELECT 1")
            return await fn(conn)
        finally:
            await conn.rollback()
            await conn.close()

    return asyncio.run(main())


async def audit_rows(conn: psycopg.AsyncConnection, note_id: int) -> list[tuple]:
    cur = await conn.execute(
        "SELECT actor, channel, action, field, old_value, new_value FROM ops.audit_log"
        " WHERE table_name = 'core.scouting_note' AND row_id = %s ORDER BY id",
        (str(note_id),),
    )
    return await cur.fetchall()


def ai(user_id: int, client: str = "gemini") -> pn.Actor:
    return pn.Actor(user_id=user_id, client=client, ai=True, channel="mcp")


# Service ----------------------------------------------------------------------------------------------


def test_ai_note_sets_person_client_origin_and_writes_one_audit_row(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> None:
        note = pn.NoteInput(
            title="Sandy parks are close",
            kind="fact",
            topics=["outdoors"],
            links=[pn.LinkRef("area", name="Sandy")],
            sources=[{"url": "https://example.org/parks", "title": "Parks"}],
        )
        res = await pn.create_note(conn, ai(ids["anna"]), note)
        assert res.status == "saved"
        assert res.links == [{"type": "area", "id": ids["sandy"], "name": "Sandy"}]
        assert res.summary_line.startswith("Anna (Gemini, ")
        assert res.summary_line.endswith(") fact about Sandy: Sandy parks are close")
        cur = await conn.execute(
            "SELECT author_user_id, client, origin FROM core.scouting_note WHERE id = %s", (res.note_id,)
        )
        assert await cur.fetchone() == (ids["anna"], "gemini", "ai_saved")
        rows = await audit_rows(conn, res.note_id)
        assert len(rows) == 1
        actor, channel, action, field, old, new = rows[0]
        assert (actor, channel, action, field, old) == (
            f"ai:{ids['anna']}:gemini",
            "mcp",
            "insert",
            None,
            None,
        )
        assert new["title"] == "Sandy parks are close"
        assert new["links"] == [{"type": "area", "id": ids["sandy"]}]

    run(database["app"], go)


def test_near_duplicate_returns_possible_duplicate_and_writes_nothing(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> None:
        cur = await conn.execute("SELECT count(*) FROM core.scouting_note")
        before = (await cur.fetchone())[0]
        cur = await conn.execute("SELECT count(*) FROM ops.audit_log")
        audit_before = (await cur.fetchone())[0]
        note = pn.NoteInput(
            title="Oakwood Elementary is very good!",
            stance="likes",
            topics=["schools"],
            links=[pn.LinkRef("area", ids["millcreek"])],
        )
        res = await pn.create_note(conn, ai(ids["anna"]), note)
        assert res.status == "possible_duplicate"
        assert res.duplicate_note_id == ids["note_oakwood"]
        assert res.note_id is None
        cur = await conn.execute("SELECT count(*) FROM core.scouting_note")
        assert (await cur.fetchone())[0] == before
        cur = await conn.execute("SELECT count(*) FROM ops.audit_log")
        assert (await cur.fetchone())[0] == audit_before
        # The other person with the same title is no duplicate. Another link is no duplicate.
        res = await pn.create_note(conn, ai(ids["jason"], "claude"), note)
        assert res.status == "saved"
        other = pn.NoteInput(
            title="Oakwood Elementary is very good!", links=[pn.LinkRef("area", ids["sandy"])]
        )
        res = await pn.create_note(conn, ai(ids["anna"]), other)
        assert res.status == "saved"

    run(database["app"], go)


def test_replace_keeps_links_supersedes_old_note_and_writes_two_audit_rows(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> None:
        note = pn.NoteInput(
            title="Oakwood is good, but the class sizes are large",
            stance="mixed",
            topics=["schools"],
            replaces_note_id=ids["note_oakwood"],
        )
        res = await pn.create_note(conn, ai(ids["anna"]), note)
        assert res.status == "saved"
        assert res.links == [{"type": "area", "id": ids["millcreek"], "name": "Millcreek"}]
        cur = await conn.execute(
            "SELECT status FROM core.scouting_note WHERE id = %s", (ids["note_oakwood"],)
        )
        assert (await cur.fetchone())[0] == "superseded"
        new_rows = await audit_rows(conn, res.note_id)
        old_rows = await audit_rows(conn, ids["note_oakwood"])
        assert [r[2] for r in new_rows] == ["insert"]
        assert [(r[2], r[3], r[4], r[5]) for r in old_rows] == [("update", "status", "active", "superseded")]

    run(database["app"], go)


def test_replace_by_a_different_author_is_refused(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> None:
        note = pn.NoteInput(title="Not your note", replaces_note_id=ids["note_oakwood"])
        with pytest.raises(pn.PlanNoteError) as e:
            await pn.create_note(conn, ai(ids["jason"], "claude"), note)
        assert e.value.code == "not_author"
        cur = await conn.execute(
            "SELECT status FROM core.scouting_note WHERE id = %s", (ids["note_oakwood"],)
        )
        assert (await cur.fetchone())[0] == "active"

    run(database["app"], go)


def test_daily_limits_through_the_service(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> None:
        used = await pn.ai_notes_today(conn, ids["jason"])
        for _ in range(pn.AI_DAILY_LIMIT - used):
            res = await pn.create_note(
                conn, ai(ids["jason"], "claude"), pn.NoteInput(title=secrets.token_hex(12))
            )
            assert res.status == "saved"
        with pytest.raises(pn.PlanNoteError) as e:
            await pn.create_note(conn, ai(ids["jason"], "claude"), pn.NoteInput(title="AI note 21"))
        assert e.value.code == "daily_limit"
        # A session summary from the parser still goes in. A typed note and a pin as note 21 are accepted.
        parser = pn.Actor(user_id=ids["jason"], client="claude", ai=True, channel="parser")
        res = await pn.create_note(conn, parser, pn.NoteInput(title="Summary", kind="session_summary"))
        assert res.status == "saved"
        res = await pn.create_note(conn, pn.Actor(user_id=ids["jason"]), pn.NoteInput(title="Typed note 21"))
        assert res.status == "saved"
        pin = pn.Actor(user_id=ids["jason"], client="scout_chat")
        res = await pn.create_note(conn, pin, pn.NoteInput(title="Pin", pinned_text="The full AI reply."))
        assert res.status == "saved"
        cur = await conn.execute(
            "SELECT origin, client FROM core.scouting_note WHERE id = %s", (res.note_id,)
        )
        assert await cur.fetchone() == ("pinned_message", "scout_chat")

    run(database["app"], go)


def test_session_summary_is_refused_for_an_actor_that_is_not_the_parser(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> int:
        actors = (
            ai(ids["jason"], "claude"),  # MCP client
            pn.Actor(user_id=ids["jason"], client="scout_chat", ai=True, channel="agent"),
            pn.Actor(user_id=ids["jason"]),  # typed in the app
            pn.Actor(user_id=ids["jason"], client="ui", ai=False, channel="parser"),
        )
        for actor in actors:
            with pytest.raises(pn.PlanNoteError) as e:
                await pn.create_note(conn, actor, pn.NoteInput(title="Not a summary", kind="session_summary"))
            assert e.value.code == "invalid", actor
        cur = await conn.execute(
            "SELECT count(*) FROM core.scouting_note WHERE author_user_id = %s AND title = 'Not a summary'",
            (ids["jason"],),
        )
        row = await cur.fetchone()
        return int(row[0]) if row else -1

    assert run(database["app"], go) == 0


def test_unknown_topic_and_missing_link_are_refused(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> None:
        with pytest.raises(pn.PlanNoteError) as e:
            await pn.create_note(conn, ai(ids["anna"]), pn.NoteInput(title="x", topics=["no_such_topic"]))
        assert e.value.code == "unknown_topic"
        with pytest.raises(pn.PlanNoteError) as e:
            await pn.create_note(
                conn, ai(ids["anna"]), pn.NoteInput(title="x", links=[pn.LinkRef("listing", -5)])
            )
        assert e.value.code == "link_not_found"
        with pytest.raises(pn.PlanNoteError) as e:
            await pn.create_note(
                conn, ai(ids["anna"]), pn.NoteInput(title="x", links=[pn.LinkRef("area", name="Atlantis")])
            )
        assert e.value.code == "link_not_found"

    run(database["app"], go)


def test_listing_link_by_address(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> None:
        link = pn.LinkRef("listing", name="1234 E Example Ave, Millcreek, UT")
        res = await pn.create_note(conn, ai(ids["anna"]), pn.NoteInput(title="Nice yard", links=[link]))
        assert res.links == [{"type": "listing", "id": ids["listing_school"], "name": "1234 E Example Ave"}]

    run(database["app"], go)


def test_archive_and_restore_write_one_audit_row_each(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> None:
        jason = pn.Actor(user_id=ids["jason"])
        await pn.archive_note(conn, jason, ids["note_parks"])
        cur = await conn.execute(
            "SELECT status, archived_by FROM core.scouting_note WHERE id = %s", (ids["note_parks"],)
        )
        assert await cur.fetchone() == ("archived", f"user:{ids['jason']}")
        await pn.restore_note(conn, jason, ids["note_parks"])
        cur = await conn.execute("SELECT status FROM core.scouting_note WHERE id = %s", (ids["note_parks"],))
        assert (await cur.fetchone())[0] == "active"
        rows = await audit_rows(conn, ids["note_parks"])
        assert [(r[0], r[2], r[3], r[4], r[5]) for r in rows] == [
            (f"user:{ids['jason']}", "update", "status", "active", "archived"),
            (f"user:{ids['jason']}", "update", "status", "archived", "active"),
        ]
        with pytest.raises(pn.PlanNoteError) as e:
            await pn.restore_note(conn, jason, ids["note_parks"])
        assert e.value.code == "not_active"

    run(database["app"], go)


def test_search_notes_filters(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> None:
        jason = ids["jason"]
        res = await pn.search_notes(conn, jason, topics=["schools"])
        assert [n["note_id"] for n in res["notes"]] == [
            ids["note_question"],
            ids["note_boise"],
            ids["note_oakwood"],
        ]
        res = await pn.search_notes(conn, jason, author="other", client="gemini")
        assert [n["note_id"] for n in res["notes"]] == [ids["note_oakwood"]]
        res = await pn.search_notes(conn, jason, stance="likes", area="Millcreek")
        assert {n["note_id"] for n in res["notes"]} == {ids["note_oakwood"], ids["note_parks"]}
        res = await pn.search_notes(conn, jason, text="oakwood")
        assert [n["note_id"] for n in res["notes"]] == [ids["note_oakwood"]]
        res = await pn.search_notes(conn, jason, entity_type="area", entity_id=ids["boise"])
        assert [n["note_id"] for n in res["notes"]] == [ids["note_boise"]]
        # Keyset paging.
        page1 = await pn.search_notes(conn, jason, limit=2)
        assert len(page1["notes"]) == 2 and page1["next_cursor"]
        page2 = await pn.search_notes(conn, jason, limit=2, cursor=page1["next_cursor"])
        assert not {n["note_id"] for n in page1["notes"]} & {n["note_id"] for n in page2["notes"]}
        one = await pn.get_note(conn, ids["note_oakwood"])
        assert one["subject_name"] == "Oakwood Elementary"
        assert one["person"] == "Anna"

    run(database["app"], go)


# Context function -------------------------------------------------------------------------------------


def _all_notes(result: dict) -> list[dict]:
    return sorted(
        result["notes_from_other_person"] + result["notes_from_you"],
        key=lambda n: (-n["score"], n["rank"]),
    )


def test_fixture_1_school_match_ranks_first_with_score_85(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> dict:
        return await pc.get_context(conn, ids["jason"], listing=str(ids["listing_school"]))

    result = run(database["app"], go)
    first = _all_notes(result)[0]
    assert first["note_id"] == ids["note_oakwood"]
    assert first["score"] == 85
    assert "Oakwood Elementary" in first["why_matched"]
    assert first["summary_line"].endswith(") likes Millcreek: Oakwood Elementary is very good")
    assert first["summary_line"].startswith("Anna (Gemini, ")
    assert result["notes_from_other_person"][0]["note_id"] == ids["note_oakwood"]
    assert result["you_are"] == "Jason"
    assert result["other_person"] == "Anna"
    assert result["subject"]["schools"] == ["Oakwood Elementary", "Example Jr High"]
    assert result["subject"]["areas"][:2] == ["Millcreek", "Salt Lake County"]
    assert result["key_facts"]["price"] == 689000
    assert "how_to_use" in result
    assert len(pc.dumps(result).encode()) <= pc.CONTEXT_MAX_BYTES


def test_fixture_2_area_match_ranks_first_with_score_80(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> dict:
        return await pc.get_context(conn, ids["jason"], listing="2200 E Other Rd")

    result = run(database["app"], go)
    first = _all_notes(result)[0]
    assert first["note_id"] == ids["note_oakwood"]
    assert first["score"] == 80


def test_fixture_3_area_and_topic_returns_oakwood_first(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> dict:
        return await pc.get_context(conn, ids["jason"], area="Millcreek", topics=["schools"])

    result = run(database["app"], go)
    notes = _all_notes(result)
    assert notes[0]["note_id"] == ids["note_oakwood"]
    assert ids["note_boise"] not in {n["note_id"] for n in notes}
    # Note C (Jason dislikes Millcreek) and note F (Anna likes Millcreek) disagree.
    millcreek = [
        d
        for d in result["disagreements"]
        if d["link"] == {"type": "area", "id": ids["millcreek"], "name": "Millcreek"}
    ]
    assert len(millcreek) == 1
    assert {ids["note_parks"], ids["note_oakwood"]} == set(millcreek[0]["likes_note_ids"])
    assert millcreek[0]["dislikes_note_ids"] == [ids["note_traffic"]]
    assert millcreek[0]["summary"] == "Anna likes Millcreek. Jason dislikes Millcreek."


def test_fixture_4_topic_alone_returns_school_notes_newest_first(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> dict:
        return await pc.get_context(conn, ids["jason"], topics=["schools"])

    result = run(database["app"], go)
    ordered = sorted(result["notes_from_other_person"] + result["notes_from_you"], key=lambda n: n["rank"])
    assert [n["note_id"] for n in ordered] == [ids["note_question"], ids["note_boise"], ids["note_oakwood"]]
    assert result["subject"] is None


def test_boise_note_does_not_appear_for_a_millcreek_listing(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> dict:
        return await pc.get_context(
            conn, ids["jason"], listing=str(ids["listing_school"]), topics=["schools"]
        )

    result = run(database["app"], go)
    assert ids["note_boise"] not in {n["note_id"] for n in _all_notes(result)}


def test_criterion_goes_to_household_criteria(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> dict:
        return await pc.get_context(conn, ids["anna"], listing=str(ids["listing_school"]))

    result = run(database["app"], go)
    crit = result["household_criteria"]
    assert [c["note_id"] for c in crit] == [ids["note_criterion"]]
    assert crit[0]["summary_line"].endswith(") criterion: a basement for the workshop")
    assert crit[0]["summary_line"].startswith("Jason (Scout chat, ")
    assert ids["note_criterion"] not in {n["note_id"] for n in _all_notes(result)}
    # For Anna, Jason is the other person.
    assert result["you_are"] == "Anna"


def test_unclear_name_returns_candidates_and_no_notes(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> dict:
        return await pc.get_context(conn, ids["jason"], listing="Example Ave")

    result = run(database["app"], go)
    assert result["subject"] is None
    assert {c["id"] for c in result["candidates"]} == {ids["listing_school"], ids["listing_near"]}
    assert result["notes_from_other_person"] == [] and result["notes_from_you"] == []


def test_point_and_place_subjects(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> tuple[dict, dict]:
        by_point = await pc.get_context(conn, ids["jason"], point=(40.69, -111.85))
        by_place = await pc.get_context(conn, ids["jason"], place="Millcreek Coffee")
        return by_point, by_place

    by_point, by_place = run(database["app"], go)
    assert ids["note_oakwood"] in {n["note_id"] for n in _all_notes(by_point)}
    assert by_place["subject"]["id"] == ids["place"]
    assert ids["note_oakwood"] in {n["note_id"] for n in _all_notes(by_place)}


def test_near_record_link_matches(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> dict:
        await pn.create_note(
            conn,
            ai(ids["anna"]),
            pn.NoteInput(title="Great coffee nearby", links=[pn.LinkRef("place", ids["place"])]),
        )
        return await pc.get_context(conn, ids["jason"], listing=str(ids["listing_school"]))

    result = run(database["app"], go)
    match = [n for n in _all_notes(result) if n["summary_line"].endswith("Great coffee nearby")]
    assert match and match[0]["score"] == 50


def test_context_runs_as_scout_worker(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> dict:
        return await pc.get_context(conn, ids["jason"], listing=str(ids["listing_school"]))

    result = run(database["worker"], go)
    assert result["you_are"] == "Jason"
    assert _all_notes(result)[0]["note_id"] == ids["note_oakwood"]


def test_layer_one_fields_for_a_record(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> dict:
        return await pc.record_plan_notes(conn, ids["jason"], "listing", ids["listing_school"])

    result = run(database["app"], go)
    assert len(result["plan_notes"]) <= 3
    assert result["plan_notes"][0]["note_id"] == ids["note_oakwood"]
    assert result["plan_notes_more"] >= 0
    assert set(result["plan_notes"][0]) >= {"note_id", "summary_line", "why_matched"}
    json.dumps(result)


def test_pinned_text_is_cut_in_the_context(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> dict:
        pin = pn.Actor(user_id=ids["anna"], client="scout_chat")
        await pn.create_note(
            conn,
            pin,
            pn.NoteInput(
                title="Pinned Millcreek reply",
                pinned_text="p" * 2000,
                links=[pn.LinkRef("area", ids["millcreek"])],
            ),
        )
        return await pc.get_context(conn, ids["jason"], area=str(ids["millcreek"]))

    result = run(database["app"], go)
    pinned = [n for n in _all_notes(result) if n["summary_line"].endswith("Pinned Millcreek reply")]
    assert pinned and len(pinned[0]["pinned_text"]) == 300 and pinned[0]["has_more_text"] is True

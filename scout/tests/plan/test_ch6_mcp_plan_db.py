"""CH-6 tests against a real database: the Scouting plan read tools of /mcp.

Set SCOUT_TEST_PG_URL, see conftest.py.

Covered checks of PLAN.md 13.4 (row CH-6) and subsystem-shared-chat.md 11 (row CH-6):
- get_scout_context returns the note of the owner example with why_matched, and scout_url links.
- get_scout_context accepts both location forms. The context result is under 8 kB.
- get_scout_context adds preferences only when the phase 5 table core.preference_item exists.
- search_scouting_notes: topics, one note, a point location, the 50 kB page limit with a cursor.
- The layer 1 fields (plan_notes, plan_notes_more) for a record.
- Client kind from the token for notes: ai:<user id>:<client>, origin ai_saved.
- Each tool call writes one ops.mcp_call row with no free text.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from scout.auth.client_kind import actor_for_caller, actor_for_submission
from scout.auth.oauth_store import Caller
from scout.core import plan_notes as pn
from scout.core.plan_notes import PlanNoteError, dumps
from scout.mcp.tools import plan as plan_tools
from scout.mcp.tools.base import Location, RequestContext, request_var

ORIGIN = "https://testserver"


def run(dsn: str, fn: Callable[[psycopg.AsyncConnection], Awaitable[Any]]) -> Any:
    """Run fn on a new connection inside one transaction. Roll the transaction back at the end."""

    async def main() -> Any:
        conn = await psycopg.AsyncConnection.connect(dsn)
        try:
            await conn.execute("SELECT 1")
            return await fn(conn)
        finally:
            await conn.rollback()
            await conn.close()

    return asyncio.run(main())


def all_notes(result: dict[str, Any]) -> list[dict[str, Any]]:
    return result["notes_from_other_person"] + result["notes_from_you"]


# get_scout_context ------------------------------------------------------------------------------------


def test_context_owner_example_has_note_why_matched_and_urls(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> dict[str, Any]:
        return await plan_tools.scout_context(conn, ids["jason"], ORIGIN, listing=str(ids["listing_school"]))

    result = run(database["app"], go)
    other = result["notes_from_other_person"]
    oak = next(n for n in other if n["note_id"] == ids["note_oakwood"])
    assert oak["why_matched"]
    assert "Anna" in oak["summary_line"]
    assert oak["scout_url"] == f"{ORIGIN}/n/{ids['note_oakwood']}"
    assert result["subject"]["scout_url"] == f"{ORIGIN}/l/{ids['listing_school']}"
    assert "scout_url" in result["how_to_use"]
    assert "preferences" not in result
    assert len(dumps(result).encode()) < 8000


def test_context_location_area_form(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> dict[str, Any]:
        return await plan_tools.scout_context(
            conn, ids["jason"], ORIGIN, location=Location(area="Millcreek"), topics=["schools"]
        )

    result = run(database["app"], go)
    assert result["subject"]["type"] == "area"
    assert result["subject"]["id"] == ids["millcreek"]
    assert result["subject"]["scout_url"] == f"{ORIGIN}/a/t-millcreek"
    assert ids["note_oakwood"] in [n["note_id"] for n in all_notes(result)]


def test_context_location_point_form(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> dict[str, Any]:
        return await plan_tools.scout_context(
            conn, ids["anna"], ORIGIN, location=Location(lat=40.69, lon=-111.85)
        )

    result = run(database["app"], go)
    assert result["subject"]["type"] == "point"
    assert result["subject"]["scout_url"].startswith(f"{ORIGIN}/map?c=40.69000,-111.85000,")
    found = [n["note_id"] for n in all_notes(result)]
    assert ids["note_traffic"] in found
    assert ids["note_boise"] not in found


def test_context_explicit_subject_wins_over_location(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> dict[str, Any]:
        return await plan_tools.scout_context(
            conn, ids["jason"], ORIGIN, area="Boise", location=Location(area="Millcreek")
        )

    result = run(database["app"], go)
    assert result["subject"]["id"] == ids["boise"]


def test_context_unclear_name_gives_candidates_with_urls(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> dict[str, Any]:
        return await plan_tools.scout_context(conn, ids["jason"], ORIGIN, listing="Example Ave")

    result = run(database["app"], go)
    assert result["subject"] is None
    assert len(result["candidates"]) >= 2
    assert all(c["scout_url"].startswith(f"{ORIGIN}/l/") for c in result["candidates"])
    assert all_notes(result) == []


PREFERENCE_TABLE = """
CREATE TABLE core.preference_item (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  person_user_id   int REFERENCES auth.app_user(id),
  topic            text NOT NULL,
  statement        text NOT NULL,
  polarity         text NOT NULL,
  strength         smallint NOT NULL,
  evidence         jsonb NOT NULL DEFAULT '[]',
  first_seen_at    timestamptz NOT NULL DEFAULT now(),
  last_seen_at     timestamptz NOT NULL DEFAULT now(),
  status           text NOT NULL DEFAULT 'active',
  locked_by_person boolean NOT NULL DEFAULT false,
  journal_entry_id bigint
);
"""


def test_context_adds_preferences_when_phase5_table_exists(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> dict[str, Any]:
        # The superuser makes a stand-in of the phase 5 table (PLAN.md 4.5) inside the test transaction.
        await conn.execute(PREFERENCE_TABLE)  # type: ignore[arg-type]
        await conn.execute("GRANT SELECT ON core.preference_item TO scout_app")
        await conn.execute(
            """
            INSERT INTO core.preference_item (person_user_id, topic, statement, polarity, strength, status)
            SELECT CASE WHEN g %% 3 = 0 THEN NULL ELSE %s END,
                   CASE WHEN g = 9 THEN 'schools' ELSE 'yard' END,
                   'Statement ' || g, 'likes', CASE WHEN g = 9 THEN 1 ELSE 3 END,
                   CASE WHEN g = 10 THEN 'rejected' ELSE 'active' END
              FROM generate_series(1, 12) g
            """,
            (ids["anna"],),
        )
        await conn.execute("SET LOCAL ROLE scout_app")
        return await plan_tools.scout_context(
            conn, ids["jason"], ORIGIN, area="Millcreek", topics=["schools"]
        )

    result = run(database["dsn"], go)
    prefs = result["preferences"]
    assert len(prefs) == 8
    # The item with the requested topic comes first, also with the lowest strength.
    assert prefs[0]["topic"] == "schools"
    assert prefs[0]["statement"] == "Statement 9"
    assert all(p["statement"] != "Statement 10" for p in prefs)
    assert {p["person"] for p in prefs} <= {"Anna", "both"}
    assert len(dumps(result).encode()) < 8000


def test_context_skips_preferences_without_select_right(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> dict[str, Any]:
        await conn.execute(PREFERENCE_TABLE)  # type: ignore[arg-type]
        await conn.execute("SET LOCAL ROLE scout_app")
        return await plan_tools.scout_context(conn, ids["jason"], ORIGIN, area="Millcreek")

    result = run(database["dsn"], go)
    assert "preferences" not in result


# search_scouting_notes --------------------------------------------------------------------------------


def test_search_by_topic_has_urls_on_notes_and_links(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> dict[str, Any]:
        return await plan_tools.scouting_notes(conn, ids["jason"], ORIGIN, topics=["schools"])

    result = run(database["app"], go)
    found = {n["note_id"]: n for n in result["notes"]}
    assert {ids["note_oakwood"], ids["note_boise"], ids["note_question"]} <= set(found)
    oak = found[ids["note_oakwood"]]
    assert oak["scout_url"] == f"{ORIGIN}/n/{ids['note_oakwood']}"
    assert oak["links"][0]["scout_url"] == f"{ORIGIN}/a/t-millcreek"
    assert "data" in result["how_to_use"]


def test_search_one_note_by_id(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> dict[str, Any]:
        return await plan_tools.scouting_notes(conn, ids["anna"], ORIGIN, note_id=ids["note_parks"])

    result = run(database["app"], go)
    assert [n["note_id"] for n in result["notes"]] == [ids["note_parks"]]

    async def missing(conn: psycopg.AsyncConnection) -> None:
        await plan_tools.scouting_notes(conn, ids["anna"], ORIGIN, note_id=999999)

    with pytest.raises(PlanNoteError) as err:
        run(database["app"], missing)
    assert err.value.code == "note_not_found"


def test_search_point_location_matches_area_and_near_records(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> dict[str, Any]:
        return await plan_tools.scouting_notes(
            conn, ids["jason"], ORIGIN, location=Location(lat=40.69, lon=-111.85, radius_m=1000)
        )

    found = [n["note_id"] for n in run(database["app"], go)["notes"]]
    assert ids["note_oakwood"] in found
    assert ids["note_traffic"] in found
    assert ids["note_boise"] not in found
    assert ids["note_criterion"] not in found


def test_search_area_location_form(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> dict[str, Any]:
        return await plan_tools.scouting_notes(conn, ids["jason"], ORIGIN, location=Location(area="Boise"))

    found = [n["note_id"] for n in run(database["app"], go)["notes"]]
    assert found == [ids["note_boise"]]


def test_search_page_stays_under_byte_limit_and_cursor_continues(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> tuple[list[int], list[int], int]:
        first = await plan_tools.scouting_notes(conn, ids["jason"], ORIGIN, max_bytes=2500)
        assert len(dumps(first).encode()) <= 2500
        assert first["next_cursor"]
        seen = [n["note_id"] for n in first["notes"]]
        cursor = first["next_cursor"]
        rest: list[int] = []
        while cursor:
            page = await plan_tools.scouting_notes(conn, ids["jason"], ORIGIN, cursor=cursor, max_bytes=2500)
            rest += [n["note_id"] for n in page["notes"]]
            cursor = page["next_cursor"]
        full = await plan_tools.scouting_notes(conn, ids["jason"], ORIGIN)
        return seen, rest, len(full["notes"])

    seen, rest, total = run(database["app"], go)
    assert len(seen) < total
    assert len(seen) + len(rest) == total
    assert not set(seen) & set(rest)


def test_search_entity_type_needs_entity_id(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> None:
        await plan_tools.scouting_notes(conn, ids["jason"], ORIGIN, entity_type="area")

    with pytest.raises(PlanNoteError):
        run(database["app"], go)


# Layer 1 ----------------------------------------------------------------------------------------------


def test_plan_fields_for_a_record(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> dict[str, Any]:
        return await plan_tools.plan_fields(conn, ids["jason"], ORIGIN, "listing", ids["listing_school"])

    fields = run(database["app"], go)
    assert 1 <= len(fields["plan_notes"]) <= 3
    assert fields["plan_notes_more"] >= 0
    assert all(n["scout_url"].startswith(f"{ORIGIN}/n/") for n in fields["plan_notes"])
    assert ids["note_oakwood"] in [n["note_id"] for n in fields["plan_notes"]]


# Client kind ------------------------------------------------------------------------------------------


def caller(user_id: int, kind: str, client_row_id: int = 0) -> Caller:
    return Caller(
        token_id=1,
        user_id=user_id,
        username="u",
        display_name="U",
        role="member",
        client_row_id=client_row_id,
        client_kind=kind,
        scopes=("scout:read", "scout:write"),
    )


def test_note_from_token_gets_person_client_and_origin(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> list[tuple]:
        out = []
        for actor, title in (
            (actor_for_caller(caller(ids["anna"], "gemini")), "From the Gemini token"),
            (actor_for_submission(ids["jason"], "claude"), "From a Claude submission"),
        ):
            # Only the parser can save a session summary (CH-0). The MCP actor saves an opinion.
            kind = "session_summary" if actor.channel == "parser" else "opinion"
            res = await pn.create_note(conn, actor, pn.NoteInput(title=title, kind=kind))
            cur = await conn.execute(
                "SELECT author_user_id, client, origin FROM core.scouting_note WHERE id = %s", (res.note_id,)
            )
            row = await cur.fetchone()
            cur = await conn.execute(
                "SELECT DISTINCT actor, channel FROM ops.audit_log"
                " WHERE table_name = 'core.scouting_note' AND row_id = %s",
                (str(res.note_id),),
            )
            out.append((row, await cur.fetchall()))
        return out

    (gem_row, gem_audit), (cl_row, cl_audit) = run(database["app"], go)
    assert gem_row == (ids["anna"], "gemini", "ai_saved")
    assert gem_audit == [(f"ai:{ids['anna']}:gemini", "mcp")]
    assert cl_row == (ids["jason"], "claude", "ai_saved")
    assert cl_audit == [(f"ai:{ids['jason']}:claude", "parser")]


# Tool calls with the audit row -------------------------------------------------------------------------


class _Pool:
    def __init__(self, conn: psycopg.AsyncConnection) -> None:
        self.conn = conn

    @asynccontextmanager
    async def connection(self):  # type: ignore[no-untyped-def]
        yield self.conn


def test_tool_calls_write_one_audit_row_each(database: dict) -> None:
    ids = database["ids"]

    async def go(conn: psycopg.AsyncConnection) -> tuple[dict, dict, dict, list[tuple]]:
        cur = await conn.execute(
            "INSERT INTO auth.oauth_client"
            " (client_id, client_kind, client_name, redirect_uris, token_auth_method)"
            " VALUES ('ch6-test-client', 'gemini', 'Claude', %s, 'none') RETURNING id",
            (["https://oauth-redirect.googleusercontent.com/r/ch6-test"],),
        )
        row = await cur.fetchone()
        assert row is not None
        ctx = RequestContext(
            caller=caller(ids["jason"], "gemini", int(row[0])),
            pools=SimpleNamespace(app=_Pool(conn)),  # type: ignore[arg-type]
            settings=SimpleNamespace(public_origin=ORIGIN),  # type: ignore[arg-type]
        )
        token = request_var.set(ctx)
        try:
            ok = json.loads(await plan_tools.get_scout_context(listing=str(ids["listing_school"])))
            with pytest.raises(ToolError) as err:
                await plan_tools.get_scout_context(area="Millcreek", listing="1")
            refused = {"error": str(err.value)}
            notes = json.loads(await plan_tools.search_scouting_notes(topics=["schools"], text="Oakwood"))
        finally:
            request_var.reset(token)
        cur = await conn.execute(
            "SELECT tool, status, client_kind, user_id, result_rows, coalesce(result_bytes, 1) > 0,"
            " error_code FROM ops.mcp_call"
            " WHERE oauth_client_id = %s ORDER BY id",
            (int(row[0]),),
        )
        return ok, refused, notes, await cur.fetchall()

    ok, refused, notes, rows = run(database["app"], go)
    assert ok["notes_from_other_person"]
    assert "one subject" in refused["error"]
    assert notes["notes"]
    assert [r[:4] for r in rows] == [
        ("get_scout_context", "ok", "gemini", ids["jason"]),
        ("get_scout_context", "refused", "gemini", ids["jason"]),
        ("search_scouting_notes", "ok", "gemini", ids["jason"]),
    ]
    assert rows[0][4] >= 1
    assert all(r[5] for r in rows)
    assert [r[6] for r in rows] == [None, "invalid", None]

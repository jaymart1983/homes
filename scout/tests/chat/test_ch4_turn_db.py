"""CH-4 tests against a real database: the AI turn of the worker with a scripted model.

Set SCOUT_TEST_PG_URL, see conftest.py. The model is a script. No request leaves the computer.
The worker code connects as scout_worker. The tap of a card connects as scout_app.

Checks of subsystem-shared-chat.md section 11 (row CH-4):
- The message "What about the Millcreek one?" finds the Millcreek area. Its notes are in the digest.
- Messages in the 1.5-second window join one turn. An AI message starts no turn.
- A note sent in an earlier digest is not sent again until it changes. After a summary reset the full
  digest is sent. An earlier user turn is byte-identical in the next request.
- A proposal tool returns the "proposed" result and writes no data. A tap shows the new state in the
  next turn.
- A read tool runs in the worker. A chip for an id that no tool returned is dropped.
- Round 5 is never sent. A refusal stores failed. A second trigger during a turn waits for the lock.
- A summary keeps the history well under the limit. The next turn sends no summary request (hysteresis).
- The model reads a real message id from the request text and pins the right message.
- A billed response that the SDK cannot parse (streamed tool input) writes one estimated usage row.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Any

import anthropic
import httpx2
import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from scout.ai import budget, claude_chat
from scout.ai import chat_provider as cp
from scout.core.chat import proposals
from scout.core.chat.threads import ChatError
from scout.egress import claude_api
from scout.jobs import chat_turn

ORIGIN = "https://app.scoutguide.net"


def attempt(model: str = claude_chat.MODEL) -> budget.Attempt:
    return budget.Attempt(model=model, input_tokens=1000, output_tokens=100, cache_read=500)


def end(text: str) -> cp.RoundResult:
    return cp.RoundResult(cp.STOP_END, text, [], [attempt()], claude_chat.MODEL)


def calls(*items: tuple[str, dict[str, Any]]) -> cp.RoundResult:
    tool_calls = [cp.ToolCall(f"toolu_{i}", name, args) for i, (name, args) in enumerate(items)]
    return cp.RoundResult(cp.STOP_TOOLS, "", tool_calls, [attempt()], claude_chat.MODEL)


class ScriptSession:
    def __init__(self, provider: ScriptProvider) -> None:
        self._provider = provider

    async def send(self, results: Any, on_text: Any, *, last_round: bool = False) -> cp.RoundResult:
        p = self._provider
        p.sends.append({"results": list(results), "last_round": last_round})
        item = p.script.pop(0)
        if isinstance(item, Exception):
            raise item
        if callable(item):
            return await item(on_text)
        if item.text:
            await on_text(item.text)
        return item

    def request_chars(self) -> int:
        return 3000


class ScriptProvider:
    """A model that follows a script. It records each turn input and each send."""

    name = "script"

    def __init__(self, *script: Any, summary: str | None = None) -> None:
        self.script = list(script)
        self.turns: list[cp.TurnInput] = []
        self.sends: list[dict[str, Any]] = []
        self.summaries: list[str] = []
        self._summary = summary

    def open(self, turn: cp.TurnInput) -> ScriptSession:
        self.turns.append(turn)
        return ScriptSession(self)

    async def summarize(self, system: str, text: str, *, max_tokens: int) -> cp.RoundResult:
        self.summaries.append(text)
        if self._summary is None:
            raise RuntimeError("no summary in the script")
        return cp.RoundResult(
            cp.STOP_END, self._summary, [], [attempt(claude_chat.SUMMARY_MODEL)], "claude-haiku-5-5"
        )


def factory(provider: ScriptProvider) -> Any:
    @asynccontextmanager
    async def make(pool: Any, prepare: Any) -> AsyncIterator[ScriptProvider]:
        yield provider

    return make


def run_turn(db: dict, thread_id: int, provider: ScriptProvider, **kw: Any) -> dict[str, Any]:
    async def main() -> dict[str, Any]:
        pool = AsyncConnectionPool(
            db["worker"], min_size=1, max_size=4, kwargs={"autocommit": True}, open=False
        )
        await pool.open(wait=True, timeout=30)
        try:
            return await chat_turn.run_turn(
                pool,
                thread_id,
                provider_factory=kw.pop("provider_factory", factory(provider)),
                origin=ORIGIN,
                **kw,
            )
        finally:
            await pool.close()

    return asyncio.run(main())


def as_app(db: dict, fn: Callable[[psycopg.AsyncConnection], Awaitable[Any]]) -> Any:
    async def main() -> Any:
        async with await psycopg.AsyncConnection.connect(db["app"], autocommit=True) as conn:
            return await fn(conn)

    return asyncio.run(main())


@pytest.fixture
def su(chat_db: dict) -> Any:
    with psycopg.connect(chat_db["dsn"], autocommit=True, row_factory=dict_row) as conn:
        yield conn


def new_thread(su: Any, user_id: int, title: str = "CH-4 test", ai_mode: str = "mention") -> int:
    row = su.execute(
        "INSERT INTO core.chat_thread (title, created_by, ai_mode) VALUES (%s, %s, %s) RETURNING id",
        (title, user_id, ai_mode),
    ).fetchone()
    return int(row["id"])


def say(su: Any, thread_id: int, user_id: int, body: str, *, think: bool = False) -> int:
    asks = "@scout" in body
    row = su.execute(
        "INSERT INTO core.chat_message (thread_id, author_kind, author_user_id, kind, body, asks_ai,"
        " think_harder) VALUES (%s, 'person', %s, 'text', %s, %s, %s) RETURNING id",
        (thread_id, user_id, body, asks, think and asks),
    ).fetchone()
    return int(row["id"])


def message(su: Any, message_id: int) -> dict[str, Any]:
    return su.execute("SELECT * FROM core.chat_message WHERE id = %s", (message_id,)).fetchone()


def notes_block(user_text: str) -> str:
    if "<scouting_plan_notes>" not in user_text:
        return ""
    return user_text[user_text.index("<scouting_plan_notes>") : user_text.index("</scouting_plan_notes>")]


# One turn, the digest and the history -------------------------------------------------------------


def test_turn_digest_history_and_summary_reset(
    chat_db: dict, su: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = chat_db["ids"]
    thread = new_thread(su, ids["jason"])
    say(su, thread, ids["jason"], "What about the Millcreek one?")
    last = say(su, thread, ids["anna"], "@scout is it near a train station?")

    p1 = ScriptProvider(end("Anna, I have no station data yet."))
    out = run_turn(chat_db, thread, p1)
    assert out["state"] == "done" and out["rounds"] == 1

    # Both messages of the 1.5-second window are in one user turn of one request.
    assert len(p1.turns) == 1 and len(p1.sends) == 1
    first_text = p1.turns[0].user_text
    assert '<message author="Jason" sent="' in first_text and "What about the Millcreek one?" in first_text
    assert (
        '<message author="Anna" sent="' in first_text and "@scout is it near a train station?" in first_text
    )
    assert first_text.index("Jason") < first_text.index("Anna")
    assert "<now>" in first_text
    assert p1.turns[0].model == "claude-sonnet-5-5"
    assert p1.turns[0].history == [] and p1.turns[0].summary is None

    # "What about the Millcreek one?" finds the Millcreek area. Its notes are in the digest.
    block = notes_block(first_text)
    lines = [json.loads(line) for line in block.split("\n") if line.startswith("{")]
    note_ids = [entry["note_id"] for entry in lines if "note_id" in entry]
    assert ids["note_oakwood"] in note_ids
    assert ids["note_boise"] not in note_ids
    assert len(note_ids) <= 8
    oak = next(entry for entry in lines if entry.get("note_id") == ids["note_oakwood"])
    assert "Anna" in oak["summary_line"]

    reply = message(su, out["message_id"])
    assert reply["author_kind"] == "ai" and reply["kind"] == "text" and reply["state"] == "done"
    assert reply["body"] == "Anna, I have no station data yet."
    assert reply["model"] == "claude-sonnet-5-5"
    turn_row = su.execute(
        "SELECT * FROM core.chat_turn WHERE ai_message_id = %s", (out["message_id"],)
    ).fetchone()
    assert turn_row["upto_message_id"] == last and turn_row["rounds"] == 1
    assert turn_row["context"] in first_text
    use = su.execute("SELECT * FROM ops.ai_usage WHERE message_id = %s", (out["message_id"],)).fetchall()
    assert len(use) == 1 and use[0]["feature"] == "chat" and use[0]["model"] == "claude-sonnet-5-5"
    assert use[0]["cost_usd"] > Decimal(0) and use[0]["first_token_ms"] is not None
    sent = su.execute("SELECT digest_sent FROM core.chat_thread WHERE id = %s", (thread,)).fetchone()[
        "digest_sent"
    ]
    assert str(ids["note_oakwood"]) in sent

    # No new person message: the job ends and sends nothing. An AI message starts no turn.
    p_none = ScriptProvider()
    assert run_turn(chat_db, thread, p_none)["skipped"] == "no_request"
    assert p_none.turns == []

    # Turn 2: the earlier user turn is byte-identical. The note is not sent again.
    say(su, thread, ids["anna"], "@scout and the schools in Millcreek?")
    p2 = ScriptProvider(end("Anna, see the note about Oakwood."))
    run_turn(chat_db, thread, p2)
    t2 = p2.turns[0]
    assert t2.system == p1.turns[0].system
    assert [s.name for s in t2.tools] == [s.name for s in p1.turns[0].tools]
    assert json.dumps([dict(s.input_schema) for s in t2.tools]) == json.dumps(
        [dict(s.input_schema) for s in p1.turns[0].tools]
    )
    assert len(t2.history) == 1
    assert t2.history[0].user_text == first_text
    assert t2.history[0].assistant_text == "Anna, I have no station data yet."
    assert str(ids["note_oakwood"]) not in notes_block(t2.user_text)
    assert f'"note_id": {ids["note_oakwood"]}' not in t2.user_text

    # Turn 3: the note changed. It is sent again.
    su.execute(
        "UPDATE core.scouting_note SET body = 'We read the pages again.', updated_at = now() WHERE id = %s",
        (ids["note_oakwood"],),
    )
    say(su, thread, ids["jason"], "@scout anything new on Millcreek?")
    p3 = ScriptProvider(end("Jason, Anna changed her note."))
    run_turn(chat_db, thread, p3)
    assert f'"note_id": {ids["note_oakwood"]}' in notes_block(p3.turns[0].user_text)
    assert len(p3.turns[0].history) == 2
    assert p3.turns[0].history[0].user_text == first_text

    # Turn 4: the history is too long. Haiku writes a summary. The full digest is sent again.
    monkeypatch.setattr(chat_turn, "HISTORY_TOKEN_LIMIT", 10)
    say(su, thread, ids["anna"], "@scout what do we know about Millcreek?")
    p4 = ScriptProvider(end("Anna, here is what we know."), summary="The couple talked about Millcreek.")
    run_turn(chat_db, thread, p4)
    t4 = p4.turns[0]
    assert len(p4.summaries) == 1 and "What about the Millcreek one?" in p4.summaries[0]
    assert t4.summary == "The couple talked about Millcreek."
    assert len(t4.history) == 1 and "anything new on Millcreek" in t4.history[0].user_text
    assert f'"note_id": {ids["note_oakwood"]}' in notes_block(t4.user_text)
    row = su.execute(
        "SELECT summary, summary_upto_id FROM core.chat_thread WHERE id = %s", (thread,)
    ).fetchone()
    assert row["summary"] == "The couple talked about Millcreek." and row["summary_upto_id"] is not None
    assert (
        su.execute("SELECT count(*) AS n FROM ops.ai_usage WHERE feature = 'chat_summary'").fetchone()["n"]
        >= 1
    )

    # Turn 5: the summary and the kept turn are stable. The summarized turns are not sent again.
    monkeypatch.setattr(chat_turn, "HISTORY_TOKEN_LIMIT", 12_000)
    say(su, thread, ids["anna"], "@scout thanks")
    p5 = ScriptProvider(end("You are welcome."))
    run_turn(chat_db, thread, p5)
    t5 = p5.turns[0]
    assert t5.summary == t4.summary
    assert [h.user_text for h in t5.history] == [t4.history[0].user_text, t4.user_text]
    assert "What about the Millcreek one?" not in "".join(h.user_text for h in t5.history)


def test_think_harder_and_modes(chat_db: dict, su: Any) -> None:
    ids = chat_db["ids"]
    thread = new_thread(su, ids["jason"])
    say(su, thread, ids["jason"], "@scout compare the two homes", think=True)
    p1 = ScriptProvider(end("Jason, ok."))
    run_turn(chat_db, thread, p1)
    assert p1.turns[0].user_text.endswith(claude_chat.THINK_PHRASE)
    say(su, thread, ids["jason"], "@scout and the price?")
    p2 = ScriptProvider(end("Jason, 689,000 USD."))
    run_turn(chat_db, thread, p2)
    assert claude_chat.THINK_PHRASE not in p2.turns[0].user_text
    assert p2.turns[0].history[0].user_text.endswith(claude_chat.THINK_PHRASE)

    # Mention mode: a message with no "@scout" starts no turn.
    say(su, thread, ids["anna"], "I like that one")
    stale = su.execute(
        "INSERT INTO core.chat_message (thread_id, author_kind, kind, body, state)"
        " VALUES (%s, 'ai', 'text', 'half a reply', 'streaming') RETURNING id",
        (thread,),
    ).fetchone()["id"]
    idle = ScriptProvider()
    assert run_turn(chat_db, thread, idle)["skipped"] == "no_request"
    # A reply of a job that ended with no final write does not keep the state streaming.
    assert message(su, stale)["state"] == "failed"
    # The mode off never answers.
    off = new_thread(su, ids["jason"], ai_mode="off")
    say(su, off, ids["jason"], "@scout hello")
    assert run_turn(chat_db, off, idle)["skipped"] == "ai_off"
    # The mode every answers each person message. The message that waited joins the turn.
    every = new_thread(su, ids["jason"], ai_mode="every")
    say(su, every, ids["anna"], "Which area has the best parks?")
    p3 = ScriptProvider(end("Anna, Millcreek has many parks."))
    assert run_turn(chat_db, every, p3)["state"] == "done"
    # A hidden message is not sent to the model.
    hidden = say(su, every, ids["anna"], "@scout secret text to hide")
    su.execute("UPDATE core.chat_message SET deleted_at = now() WHERE id = %s", (hidden,))
    say(su, every, ids["jason"], "And the price range?")
    p4 = ScriptProvider(end("Jason, 600,000 to 700,000 USD."))
    run_turn(chat_db, every, p4)
    assert "secret text to hide" not in p4.turns[0].user_text
    assert "And the price range?" in p4.turns[0].user_text


# Proposal cards -----------------------------------------------------------------------------------


def test_proposal_card_writes_no_data_and_tap_shows_in_next_turn(chat_db: dict, su: Any) -> None:
    ids = chat_db["ids"]
    thread = new_thread(su, ids["jason"])
    say(su, thread, ids["anna"], "@scout remember that I like the parks in Sandy")
    notes_before = su.execute("SELECT count(*) AS n FROM core.scouting_note").fetchone()["n"]
    marks_before = su.execute("SELECT count(*) AS n FROM core.note").fetchone()["n"]
    args = {
        "title": "Sandy has good parks",
        "body": "",
        "kind": "opinion",
        "stance": "likes",
        "topics": ["outdoors"],
        "links": [{"type": "area", "id": ids["sandy"]}],
        "subject_kind": "",
        "subject_name": "",
        "mark": "",
        "mark_type": "",
        "mark_id": 0,
    }
    bad = dict(args, links=[{"type": "area", "id": 99999999}])
    p1 = ScriptProvider(
        calls(("write_note", args), ("write_note", bad), ("write_note", {"title": ""})),
        end("Anna, tap Save on the card to keep the note."),
    )
    out = run_turn(chat_db, thread, p1)
    assert out["state"] == "done" and out["rounds"] == 2

    results = p1.sends[1]["results"]
    assert [r.is_error for r in results] == [False, True, True]
    good = json.loads(results[0].content)
    assert good["status"] == "proposed" and good["state"] == "waiting_for_tap"
    assert "Do not say that the action is done" in good["tell_user"]
    assert "99999999" in json.loads(results[1].content)["message"]
    card_id = good["proposal_message_id"]
    card = message(su, card_id)
    assert card["kind"] == "proposal" and card["proposal_state"] == "open" and card["author_kind"] == "ai"
    assert (
        card["proposal"]["tool"] == "write_note"
        and card["proposal"]["args"]["title"] == "Sandy has good parks"
    )
    assert "Sandy has good parks" in card["body"] and "Sandy" in card["body"]
    assert card["refs"] == [{"entity_type": "area", "entity_id": ids["sandy"]}]
    # The proposal wrote one card and no other data.
    assert su.execute("SELECT count(*) AS n FROM core.scouting_note").fetchone()["n"] == notes_before
    assert su.execute("SELECT count(*) AS n FROM core.note").fetchone()["n"] == marks_before
    cards = su.execute(
        "SELECT count(*) AS n FROM core.chat_message WHERE thread_id = %s AND kind = 'proposal'", (thread,)
    ).fetchone()["n"]
    assert cards == 1

    # The same proposal again gives the same card.
    say(su, thread, ids["anna"], "@scout did you save it?")
    p2 = ScriptProvider(calls(("write_note", args)), end("Anna, the card still waits. Tap Save."))
    run_turn(chat_db, thread, p2)
    again = json.loads(p2.sends[1]["results"][0].content)
    assert again["status"] == "already_proposed" and again["proposal_message_id"] == card_id
    open_line = next(
        line for line in p2.turns[0].user_text.split("\n") if f'"proposal_message_id": {card_id}' in line
    )
    assert json.loads(open_line) == {"proposal_message_id": card_id, "state": "open", "tool": "write_note"}

    # Anna taps Save. The note is hers, from the Scout chat, with the AI mark.
    view = as_app(
        chat_db, lambda conn: proposals.tap(conn, ids["anna"], thread, card_id, "accept", route="test")
    )
    assert view["proposal_state"] == "done"
    note = su.execute(
        "SELECT * FROM core.scouting_note WHERE title = 'Sandy has good parks' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert (
        note["author_user_id"] == ids["anna"]
        and note["client"] == "scout_chat"
        and note["origin"] == "ai_saved"
    )
    link = su.execute("SELECT * FROM core.scouting_note_link WHERE note_id = %s", (note["id"],)).fetchone()
    assert (link["entity_type"], link["entity_id"]) == ("area", ids["sandy"])
    audit = su.execute(
        "SELECT * FROM ops.audit_log WHERE table_name = 'core.chat_message' AND row_id = %s"
        " AND field = 'proposal_state'",
        (str(card_id),),
    ).fetchone()
    assert audit["actor"] == f"user:{ids['anna']}" and audit["new_value"]["state"] == "done"
    assert "Sandy has good parks" not in json.dumps(audit["new_value"])
    # A second tap is refused.
    with pytest.raises(ChatError) as err:
        as_app(chat_db, lambda conn: proposals.tap(conn, ids["jason"], thread, card_id, "accept"))
    assert err.value.code == "not_open"
    assert (
        su.execute(
            "SELECT count(*) AS n FROM core.scouting_note WHERE title = 'Sandy has good parks'"
        ).fetchone()["n"]
        == 1
    )

    # The next turn shows the new state. The model learns about the tap only from the server.
    say(su, thread, ids["anna"], "@scout is it saved now?")
    p3 = ScriptProvider(end("Anna, yes. The note is saved."))
    run_turn(chat_db, thread, p3)
    done_line = next(
        line for line in p3.turns[0].user_text.split("\n") if f'"proposal_message_id": {card_id}' in line
    )
    assert json.loads(done_line) == {
        "note_id": note["id"],
        "proposal_message_id": card_id,
        "state": "done",
        "tool": "write_note",
    }
    # The stored context of turn 2 still says open. An earlier turn never changes.
    assert open_line in p3.turns[0].history[1].user_text


def test_dismiss_mark_pin_and_report_cards(chat_db: dict, su: Any) -> None:
    ids = chat_db["ids"]
    thread = new_thread(su, ids["jason"])
    asked = say(su, thread, ids["jason"], "@scout favorite the Example Ave home and pin this")
    mark_args = {"title": "", "mark": "favorite", "mark_type": "listing", "mark_id": ids["listing_school"]}
    p1 = ScriptProvider(
        calls(
            ("write_note", mark_args),
            ("pin_message", {"message_id": asked, "title": "Favorite request", "note": "", "topics": []}),
            ("request_area_report", {"listing_id": ids["listing_school"], "reason": "Jason asked."}),
            (
                "propose_data_change",
                {"summary": "The price of the home is 650,000 USD now.", "about": [], "source_urls": []},
            ),
        ),
        end("Jason, tap the cards."),
    )
    run_turn(chat_db, thread, p1)
    results = [json.loads(r.content) for r in p1.sends[1]["results"]]
    # One reply can make 3 cards or fewer.
    assert [r["status"] for r in results] == ["proposed", "proposed", "proposed", "refused"]
    mark_card, pin_card, report_card = (r["proposal_message_id"] for r in results[:3])
    assert "1234 E Example Ave" in message(su, mark_card)["body"]

    def tap(card: int, action: str, user: str = "jason") -> dict[str, Any]:
        return as_app(
            chat_db, lambda conn: proposals.tap(conn, ids[user], thread, card, action, route="test")
        )

    assert tap(mark_card, "accept")["proposal_state"] == "done"
    fav = su.execute(
        "SELECT is_favorite FROM core.note WHERE author_user_id = %s AND entity_type = 'listing'"
        " AND entity_id = %s",
        (ids["jason"], ids["listing_school"]),
    ).fetchone()
    assert fav["is_favorite"] is True
    assert tap(pin_card, "accept", "anna")["proposal_state"] == "done"
    pin = su.execute("SELECT * FROM core.scouting_note WHERE source_message_id = %s", (asked,)).fetchone()
    assert pin["origin"] == "pinned_message" and pin["author_user_id"] == ids["anna"]
    # The area report service is not in this build. The card fails with a clear code.
    failed = tap(report_card, "accept")
    assert failed["proposal_state"] == "failed" and failed["proposal"]["result"]["code"] == "not_available"

    say(su, thread, ids["jason"], "@scout send the price fix")
    p2 = ScriptProvider(
        calls(
            (
                "propose_data_change",
                {"summary": "The price of the home is 650,000 USD now.", "about": [], "source_urls": []},
            )
        ),
        end("Jason, tap Send."),
    )
    run_turn(chat_db, thread, p2)
    change_card = json.loads(p2.sends[1]["results"][0].content)["proposal_message_id"]
    subs = su.execute("SELECT count(*) AS n FROM core.submission").fetchone()["n"]
    assert tap(change_card, "dismiss")["proposal_state"] == "dismissed"
    assert su.execute("SELECT count(*) AS n FROM core.submission").fetchone()["n"] == subs
    with pytest.raises(ChatError):
        tap(change_card, "accept")
    # A tap on a message that is not a card is refused.
    with pytest.raises(ChatError) as err:
        tap(asked, "accept")
    assert err.value.code == "not_a_card"


def test_data_change_card_goes_to_the_submission_service(chat_db: dict, su: Any) -> None:
    ids = chat_db["ids"]
    thread = new_thread(su, ids["jason"])
    say(su, thread, ids["anna"], "@scout the coffee place closed")
    args = {
        "summary": "Millcreek Coffee is closed for good. Anna saw the sign on 2026-11-14.",
        "about": [{"type": "place", "id": ids["place"]}],
        "source_urls": [],
    }
    p = ScriptProvider(calls(("propose_data_change", args)), end("Anna, tap Send."))
    run_turn(chat_db, thread, p)
    card = json.loads(p.sends[1]["results"][0].content)["proposal_message_id"]
    view = as_app(
        chat_db, lambda conn: proposals.tap(conn, ids["anna"], thread, card, "accept", route="test")
    )
    assert view["proposal_state"] == "done"
    sub = su.execute(
        "SELECT * FROM core.submission WHERE id = %s", (view["proposal"]["result"]["submission_id"],)
    ).fetchone()
    assert sub["author_user_id"] == ids["anna"] and sub["state"] == "queued"
    assert sub["untrusted_text"].startswith("Millcreek Coffee is closed")
    # The submission waits for the Scout AI review. The tap changed no place row.
    job = su.execute(
        "SELECT count(*) AS n FROM jobs.procrastinate_jobs WHERE task_name = 'scout:submissions.parse'"
        " AND args->>'submission_id' = %s",
        (str(sub["id"]),),
    ).fetchone()
    assert job["n"] == 1


# Read tools, chips and rounds ---------------------------------------------------------------------


def test_read_tools_run_in_the_worker_and_unknown_chips_are_dropped(chat_db: dict, su: Any) -> None:
    ids = chat_db["ids"]
    thread = new_thread(su, ids["jason"])
    say(su, thread, ids["jason"], "@scout which homes are in Millcreek?")
    calls_before = su.execute("SELECT count(*) AS n FROM ops.mcp_call").fetchone()["n"]
    empty_loc = {"lat": 0, "lon": 0, "radius_m": 0, "area": ""}
    p = ScriptProvider(
        calls(
            (
                "search_listings",
                {"location": dict(empty_loc, area="Millcreek"), "price_min": 0, "limit": 0, "cursor": ""},
            ),
            (
                "get_scout_context",
                {"area": "Millcreek", "listing": "", "place": "", "event": "", "topics": [], "text": ""},
            ),
            ("get_record", {"type": "listing", "id": str(ids["listing_school"]), "location": empty_loc}),
            ("query_data", {"sql": "SELECT 1"}),
            ("get_record", {"type": "listing", "id": "0", "location": empty_loc}),
        ),
        end(
            f"Jason, see [[listing:{ids['listing_school']}]] at 1234 E Example Ave and [[listing:987654]]. "
            f"Not in Millcreek: [[listing:{ids['listing_boise']}]]."
        ),
    )
    out = run_turn(chat_db, thread, p)
    results = p.sends[1]["results"]
    assert [r.is_error for r in results] == [False, False, False, True, True]
    listings = json.loads(results[0].content)
    found = {row["id"] for row in listings["listings"]}
    assert ids["listing_school"] in found and ids["listing_boise"] not in found
    context = json.loads(results[1].content)
    assert context["subject"]["id"] == ids["millcreek"] and context["you_are"] == "Jason"
    assert json.loads(results[2].content)["record"]["id"] == ids["listing_school"]
    # The chat has no free SQL tool.
    assert json.loads(results[3].content)["code"] == "unknown_tool"

    reply = message(su, out["message_id"])
    assert reply["refs"] == [{"entity_type": "listing", "entity_id": ids["listing_school"]}]
    assert "[[listing:987654]]" not in reply["body"]
    assert f"[[listing:{ids['listing_boise']}]]" not in reply["body"]
    assert f"[[listing:{ids['listing_school']}]]" in reply["body"]

    # Each tool call of the chat AI has one audit row with the client kind scout_chat.
    rows = su.execute(
        "SELECT tool, status, client_kind, user_id, oauth_client_id FROM ops.mcp_call WHERE id > "
        "(SELECT coalesce(max(id), 0) - (count(*) - %s) FROM ops.mcp_call) ORDER BY id",
        (calls_before,),
    ).fetchall()
    assert [(r["tool"], r["status"]) for r in rows] == [
        ("search_listings", "ok"),
        ("get_scout_context", "ok"),
        ("get_record", "ok"),
        ("get_record", "refused"),
    ]
    assert {r["client_kind"] for r in rows} == {"scout_chat"}
    assert {r["user_id"] for r in rows} == {ids["jason"]} and {r["oauth_client_id"] for r in rows} == {None}
    use = su.execute(
        "SELECT tool_rounds FROM ops.ai_usage WHERE message_id = %s ORDER BY id", (out["message_id"],)
    ).fetchall()
    assert [u["tool_rounds"] for u in use] == [1, 2]


def test_round_5_is_never_sent(chat_db: dict, su: Any) -> None:
    ids = chat_db["ids"]
    thread = new_thread(su, ids["jason"])
    say(su, thread, ids["jason"], "@scout loop")
    before = su.execute("SELECT count(*) AS n FROM ops.mcp_call WHERE tool = 'list_areas'").fetchone()["n"]
    loop = ("list_areas", {"kind": "city", "collect_only": False, "limit": 0, "cursor": ""})
    p = ScriptProvider(*(calls(loop) for _ in range(6)))
    out = run_turn(chat_db, thread, p)
    assert len(p.sends) == 4
    assert [s["last_round"] for s in p.sends] == [False, False, False, True]
    assert len(p.script) == 2
    # The tool call in the response of round 4 did not run.
    after = su.execute("SELECT count(*) AS n FROM ops.mcp_call WHERE tool = 'list_areas'").fetchone()["n"]
    assert after - before == 3
    reply = message(su, out["message_id"])
    assert reply["state"] == "done" and reply["body"] == chat_turn.TEXT_NO_TEXT
    assert (
        su.execute(
            "SELECT rounds FROM core.chat_turn WHERE ai_message_id = %s", (out["message_id"],)
        ).fetchone()["rounds"]
        == 4
    )
    assert (
        su.execute(
            "SELECT count(*) AS n FROM ops.ai_usage WHERE message_id = %s", (out["message_id"],)
        ).fetchone()["n"]
        == 4
    )


def test_refusal_error_stop_and_missing_key(chat_db: dict, su: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    ids = chat_db["ids"]
    thread = new_thread(su, ids["jason"])
    say(su, thread, ids["jason"], "@scout refuse this")
    refusal = cp.RoundResult(
        cp.STOP_REFUSAL,
        attempts=[
            attempt(),
            budget.Attempt(model="claude-sonnet-5", input_tokens=900, output_tokens=5, attempt=2),
        ],
        model="claude-sonnet-5",
        refusal_category="general_harms",
    )
    out = run_turn(chat_db, thread, ScriptProvider(refusal))
    reply = message(su, out["message_id"])
    assert out["state"] == "failed" and reply["state"] == "failed"
    assert reply["body"] == "Scout did not answer this request. Reason: general_harms."
    use = su.execute(
        "SELECT model, attempt FROM ops.ai_usage WHERE message_id = %s ORDER BY id", (out["message_id"],)
    ).fetchall()
    assert [(u["model"], u["attempt"]) for u in use] == [("claude-sonnet-5-5", 1), ("claude-sonnet-5", 2)]

    # A failed turn has no assistant text in the next request. Its user turn stays in the history.
    say(su, thread, ids["jason"], "@scout fail now")
    out = run_turn(chat_db, thread, p2 := ScriptProvider(RuntimeError("boom")))
    reply = message(su, out["message_id"])
    assert reply["state"] == "failed" and reply["body"] == chat_turn.TEXT_API_ERROR
    assert p2.turns[0].history[0].assistant_text is None
    assert "refuse this" in p2.turns[0].history[0].user_text

    # A person stops the reply. The partial text stays with the state stopped.
    monkeypatch.setattr(chat_turn, "FLUSH_S", 0.0)
    say(su, thread, ids["jason"], "@scout long answer")

    async def slow(on_text: Any) -> cp.RoundResult:
        await on_text("Part one. ")
        su.execute(
            "UPDATE core.chat_message SET state = 'stopped' WHERE thread_id = %s AND state = 'streaming'",
            (thread,),
        )
        await on_text("Part two.")
        return end("never used")

    out = run_turn(chat_db, thread, ScriptProvider(slow))
    reply = message(su, out["message_id"])
    assert out["state"] == "stopped" and reply["state"] == "stopped"
    assert reply["body"].startswith("Part one.")
    est = su.execute(
        "SELECT price_known FROM ops.ai_usage WHERE message_id = %s", (out["message_id"],)
    ).fetchall()
    assert [e["price_known"] for e in est] == [False]
    deltas = su.execute(
        "SELECT body FROM ops.chat_delta WHERE message_id = %s ORDER BY seq", (out["message_id"],)
    ).fetchall()
    assert deltas and deltas[0]["body"] == "Part one. "

    # No API key: one system line, no request and no turn row.
    say(su, thread, ids["jason"], "@scout hello again")

    @asynccontextmanager
    async def no_key(pool: Any, prepare: Any) -> AsyncIterator[Any]:
        raise claude_api.ApiKeyMissing("The Claude API key file does not exist.")
        yield

    turns_before = su.execute(
        "SELECT count(*) AS n FROM core.chat_turn WHERE thread_id = %s", (thread,)
    ).fetchone()["n"]
    out = run_turn(chat_db, thread, ScriptProvider(), provider_factory=no_key)
    assert out["skipped"] == "no_api_key"
    last = su.execute(
        "SELECT kind, body FROM core.chat_message WHERE thread_id = %s ORDER BY id DESC LIMIT 1", (thread,)
    ).fetchone()
    assert last["kind"] == "system" and last["body"] == chat_turn.TEXT_NO_KEY
    assert (
        su.execute("SELECT count(*) AS n FROM core.chat_turn WHERE thread_id = %s", (thread,)).fetchone()["n"]
        == turns_before
    )
    # The same line is not written two times in a row.
    run_turn(chat_db, thread, ScriptProvider(), provider_factory=no_key)
    assert (
        su.execute(
            "SELECT count(*) AS n FROM core.chat_message WHERE thread_id = %s AND kind = 'system'", (thread,)
        ).fetchone()["n"]
        == 1
    )


def test_second_trigger_waits_for_the_lock(chat_db: dict, su: Any) -> None:
    ids = chat_db["ids"]
    thread = new_thread(su, ids["jason"])
    say(su, thread, ids["jason"], "@scout wait for the lock")
    provider = ScriptProvider(end("Jason, done."))
    result: dict[str, Any] = {}
    with psycopg.connect(chat_db["dsn"], autocommit=True) as holder:
        holder.execute("SELECT pg_advisory_lock(%s)", (chat_turn.lock_key(thread),))
        worker = threading.Thread(target=lambda: result.update(run_turn(chat_db, thread, provider)))
        worker.start()
        time.sleep(1.0)
        # The first turn holds the lock. The second job waits and sends nothing.
        assert worker.is_alive()
        assert provider.turns == []
        holder.execute("SELECT pg_advisory_unlock(%s)", (chat_turn.lock_key(thread),))
        worker.join(timeout=30)
    assert not worker.is_alive()
    assert result["state"] == "done" and len(provider.turns) == 1


def test_start_cloud_job_goes_to_the_card_service_of_ch7(chat_db: dict, su: Any) -> None:
    ids = chat_db["ids"]
    thread = new_thread(su, ids["jason"])
    say(su, thread, ids["jason"], "@scout research the Example Ave home")
    jobs_before = su.execute("SELECT count(*) AS n FROM jobs.agent_job").fetchone()["n"]
    args = {
        "kind": "house_research",
        "listing_id": ids["listing_school"],
        "search_id": 0,
        "reason": "Jason asked.",
    }
    p = ScriptProvider(
        calls(("start_cloud_job", args), ("start_cloud_job", dict(args, kind="delete_all"))),
        end("Jason, tap Start on the card."),
    )
    out = run_turn(chat_db, thread, p)
    assert out["state"] == "done"
    good, bad = p.sends[1]["results"]
    result = json.loads(good.content)
    assert not good.is_error and result["status"] == "proposed"
    card = message(su, result["proposal_message_id"])
    assert card["kind"] == "proposal" and card["proposal"]["tool"] == "start_cloud_job"
    assert card["proposal"]["args"]["listing_id"] == ids["listing_school"]
    assert card["proposal"]["args"]["search_id"] is None
    assert bad.is_error
    # The tool call wrote a card and no job. Only a tap of a person starts a job.
    assert su.execute("SELECT count(*) AS n FROM jobs.agent_job").fetchone()["n"] == jobs_before
    # The card of CH-7 has its own buttons. The tap service of this package refuses it.
    with pytest.raises(ChatError) as err:
        as_app(chat_db, lambda conn: proposals.tap(conn, ids["jason"], thread, card["id"], "accept"))
    assert err.value.code == "other_card"


# Summary hysteresis -------------------------------------------------------------------------------


def test_summary_runs_one_time_and_the_next_turn_sends_no_summary(chat_db: dict, su: Any) -> None:
    """Replies of about 2,300 tokens. Turn 7 is above the limit and summarizes. Turn 8 does not."""
    ids = chat_db["ids"]
    thread = new_thread(su, ids["jason"])
    filler = "The area has parks, schools and a short drive to work. " * 167  # about 9,200 characters
    counts: list[int] = []
    providers: list[ScriptProvider] = []
    for n in range(1, 9):
        say(su, thread, ids["jason"], f"@scout question {n}")
        p = ScriptProvider(end(f"Jason, answer {n}. {filler}"), summary="Jason asked about the area.")
        out = run_turn(chat_db, thread, p)
        assert out["state"] == "done"
        counts.append(len(p.summaries))
        providers.append(p)
    assert counts == [0, 0, 0, 0, 0, 0, 1, 0]

    t7, t8 = providers[6].turns[0], providers[7].turns[0]
    assert t7.summary == "Jason asked about the area." and t8.summary == t7.summary
    # The kept turns use half of the limit or less. Turn 8 adds turn 7 and stays under the limit.
    assert chat_turn.estimate_tokens(t7.history) <= chat_turn.HISTORY_TOKEN_LIMIT // 2
    assert chat_turn.estimate_tokens(t8.history, t8.summary) <= chat_turn.HISTORY_TOKEN_LIMIT
    # The earlier turns of turn 8 are the turns of turn 7 with no change (prompt cache).
    assert [h.user_text for h in t8.history[:-1]] == [h.user_text for h in t7.history]
    assert t8.history[-1].user_text == t7.user_text
    assert (
        su.execute(
            "SELECT count(*) AS n FROM core.chat_thread WHERE id = %s AND summary IS NOT NULL", (thread,)
        ).fetchone()["n"]
        == 1
    )


# Message ids for pin_message ----------------------------------------------------------------------


def test_model_takes_the_pin_id_from_the_request_text(chat_db: dict, su: Any) -> None:
    ids = chat_db["ids"]
    thread = new_thread(su, ids["jason"])
    asked = say(su, thread, ids["jason"], "@scout which park is best?")
    first = run_turn(chat_db, thread, ScriptProvider(end("Jason, Sugar House Park is best.")))
    reply_id = first["message_id"]
    # This person message is a finished message too. A guessed id could pin it.
    say(su, thread, ids["anna"], "Nice.")
    pin_ask = say(su, thread, ids["anna"], "@scout pin that reply")

    p = ScriptProvider()

    async def pick(on_text: Any) -> cp.RoundResult:
        text = p.turns[-1].user_text
        assert f'id="{pin_ask}">@scout pin that reply</message>' in text
        block = text[text.index("<recent_replies>") : text.index("</recent_replies>")]
        entries = [json.loads(line) for line in block.split("\n") if line.startswith("{")]
        newest = entries[-1]
        assert newest["start"].startswith("Jason, Sugar House Park")
        args = {"message_id": newest["message_id"], "title": "", "note": "", "topics": []}
        return calls(("pin_message", args))

    p.script = [pick, end("Anna, tap Pin on the card.")]
    run_turn(chat_db, thread, p)
    # The earlier person message also has its id in the history.
    assert f'id="{asked}">@scout which park is best?</message>' in p.turns[0].history[0].user_text
    result = json.loads(p.sends[1]["results"][0].content)
    assert result["status"] == "proposed"
    card = message(su, result["proposal_message_id"])
    assert card["proposal"]["args"]["message_id"] == reply_id
    view = as_app(
        chat_db,
        lambda conn: proposals.tap(
            conn, ids["anna"], thread, result["proposal_message_id"], "accept", route="test"
        ),
    )
    assert view["proposal_state"] == "done"
    pin = su.execute(
        "SELECT source_message_id FROM core.scouting_note WHERE source_message_id = %s", (reply_id,)
    ).fetchone()
    assert pin is not None


# A billed response that the SDK cannot parse ------------------------------------------------------


def _sse(*events: dict[str, Any]) -> bytes:
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def _bad_tool_json_body() -> bytes:
    start = {
        "id": "msg_bad",
        "type": "message",
        "role": "assistant",
        "model": "claude-sonnet-5-5",
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
        "usage": {"input_tokens": 9000, "output_tokens": 1},
    }
    tool = {"type": "tool_use", "id": "toolu_bad", "name": "list_areas", "input": {}}
    return _sse(
        {"type": "message_start", "message": start},
        {"type": "content_block_start", "index": 0, "content_block": tool},
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "input_json_delta", "partial_json": '{"kind": }}x'},
        },
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": "tool_use", "stop_sequence": None},
            "usage": {"output_tokens": 40},
        },
        {"type": "message_stop"},
    )


def test_sdk_parse_error_after_a_200_writes_one_estimated_usage_row(chat_db: dict, su: Any) -> None:
    ids = chat_db["ids"]
    thread = new_thread(su, ids["jason"])
    say(su, thread, ids["jason"], "@scout list the cities")
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, content=_bad_tool_json_body()
        )

    @asynccontextmanager
    async def mock_sdk(pool: Any, prepare: Any) -> AsyncIterator[Any]:
        client = anthropic.AsyncAnthropic(
            api_key="test-key-not-real",
            max_retries=0,
            http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
        )
        try:
            yield claude_chat.ClaudeChatProvider(client, prepare)
        finally:
            await client.close()

    out = run_turn(chat_db, thread, ScriptProvider(), provider_factory=mock_sdk)
    assert len(seen) == 1
    reply = message(su, out["message_id"])
    assert out["state"] == "failed" and reply["body"] == chat_turn.TEXT_API_ERROR
    use = su.execute(
        "SELECT feature, model, price_known, cost_usd FROM ops.ai_usage WHERE message_id = %s",
        (out["message_id"],),
    ).fetchall()
    assert len(use) == 1
    assert use[0]["feature"] == "chat" and use[0]["model"] == "claude-sonnet-5-5"
    assert use[0]["price_known"] is False and use[0]["cost_usd"] > Decimal(0)

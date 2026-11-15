"""Proposal cards of the Scout chat tools (work package CH-4).

Design: subsystem-shared-chat.md sections 4.6 and 9.2. PLAN.md sections 8.4 and 13.7 (row CH-4).

The chat AI has four internal write tools. None of them is on /mcp. None of them changes data:
- write_note: one Scouting note, or one mark on a record, or both.
- pin_message: pin a message of the thread to the Scouting plan.
- request_area_report: ask for the area report of a listing.
- propose_data_change: an addition or a correction of Scout data. A tap sends it to the same processing
  service as send_to_scout (scout.core.submissions). Scout AI then reviews it as data.
The fifth card tool, start_cloud_job, belongs to CH-7 (scout.core.chat.cloud_jobs).

Flow:
1. The AI turn (worker) calls propose(). The function validates the arguments and writes one "proposal"
   message with the state open. It returns the "proposed" tool result. It writes no other data.
2. A person taps the card (app). tap() reads the arguments from the stored card, never from the request.
   It runs the action as the person who taps, in the same transaction as the state change.
3. The next AI turn reads the state of each card from the database (open_cards()). The model thus learns
   about a tap only from the server.

Rules:
- Each text argument comes from the model. It is data. The web app shows it as text.
- A card is open for OPEN_CARD_DAYS days. After that time a tap gives the state expired.
- A person can tap a card one time. A second tap is refused.
- One audit row for each tap. The row holds ids and codes, never chat text.
- An action that this build does not have (for example the area report service of phase 3) gives the
  state failed with the code not_available. register_executor() adds the action later.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from scout.core import marks, submissions
from scout.core import plan_notes as pn
from scout.core.chat import threads as th
from scout.core.chat.threads import ChatError

log = logging.getLogger(__name__)

WRITE_NOTE = "write_note"
PIN_MESSAGE = "pin_message"
REQUEST_AREA_REPORT = "request_area_report"
PROPOSE_DATA_CHANGE = "propose_data_change"
CARD_TOOLS = (WRITE_NOTE, PIN_MESSAGE, REQUEST_AREA_REPORT, PROPOSE_DATA_CHANGE)

OPEN_CARD_DAYS = 7
MAX_CARDS_PER_TURN = 3
OPEN_CARDS_IN_TURN = 8
TELL_USER = "Tell the person to tap the card. Do not say that the action is done."
NOTE_CHAT_KINDS = ("opinion", "fact", "decision", "question", "criterion")
MARKS = ("favorite", "not_for_us", "visited", "want_to_go")
MARK_TYPES = ("listing", "place", "event")
CLIENT = "scout_chat"

BUTTON_DISMISS = {"id": "dismiss", "label": "Not now"}
ACCEPT_LABEL = {
    WRITE_NOTE: "Save",
    PIN_MESSAGE: "Pin",
    REQUEST_AREA_REPORT: "Request",
    PROPOSE_DATA_CHANGE: "Send",
}


class CardFailed(Exception):
    """The action of a card cannot run. code is a stable key. The message is safe to show to a person."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# Arguments ----------------------------------------------------------------------------------------------
# The chat tools use strict schemas with no optional field (scout.ai.tool_adapter).
# An empty text, the number 0 and an empty list mean "no value".


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class LinkArg(_Args):
    type: Literal["area", "listing", "place", "event"]
    id: int = Field(ge=1)


class WriteNoteArgs(_Args):
    title: str = Field(default="", max_length=120)
    body: str = Field(default="", max_length=1000)
    kind: Literal["opinion", "fact", "decision", "question", "criterion"] = "opinion"
    stance: Literal["", "likes", "dislikes", "mixed", "neutral"] = ""
    topics: list[str] = Field(default_factory=list, max_length=6)
    links: list[LinkArg] = Field(default_factory=list, max_length=pn.MAX_LINKS)
    subject_kind: Literal["", "school", "street", "employer", "other"] = ""
    subject_name: str = Field(default="", max_length=120)
    mark: Literal["", "favorite", "not_for_us", "visited", "want_to_go"] = ""
    mark_type: Literal["", "listing", "place", "event"] = ""
    mark_id: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _check(self) -> WriteNoteArgs:
        if not self.title and not self.mark:
            raise ValueError("Give a title for a note, or a mark, or both.")
        if self.mark and (not self.mark_type or self.mark_id < 1):
            raise ValueError("A mark needs mark_type and mark_id.")
        if not self.mark and (self.mark_type or self.mark_id):
            raise ValueError("mark_type and mark_id need a mark.")
        if not self.title and (self.body or self.links or self.topics or self.subject_name):
            raise ValueError("A note needs a title.")
        if bool(self.subject_kind) != bool(self.subject_name):
            raise ValueError("Give subject_kind and subject_name together.")
        unknown = [t for t in self.topics if t not in pn.TOPIC_KEYS]
        if unknown:
            raise ValueError("A topic key is not known.")
        return self


class PinMessageArgs(_Args):
    message_id: int = Field(ge=1)
    title: str = Field(default="", max_length=120)
    note: str = Field(default="", max_length=1000)
    topics: list[str] = Field(default_factory=list, max_length=6)

    @model_validator(mode="after")
    def _check(self) -> PinMessageArgs:
        if [t for t in self.topics if t not in pn.TOPIC_KEYS]:
            raise ValueError("A topic key is not known.")
        return self


class AreaReportArgs(_Args):
    listing_id: int = Field(ge=1)
    reason: str = Field(default="", max_length=200)


class DataChangeArgs(_Args):
    summary: str = Field(min_length=10, max_length=4000)
    about: list[LinkArg] = Field(default_factory=list, max_length=12)
    source_urls: list[str] = Field(default_factory=list, max_length=5)

    @model_validator(mode="after")
    def _check(self) -> DataChangeArgs:
        for url in self.source_urls:
            if not url.startswith("https://") or len(url) > 500 or any(c.isspace() for c in url):
                raise ValueError("Each source URL must start with https:// and have no space.")
        return self


ARG_MODELS: dict[str, type[_Args]] = {
    WRITE_NOTE: WriteNoteArgs,
    PIN_MESSAGE: PinMessageArgs,
    REQUEST_AREA_REPORT: AreaReportArgs,
    PROPOSE_DATA_CHANGE: DataChangeArgs,
}


def validation_text(exc: ValidationError) -> str:
    """Return a short error text for the model. It holds field names and rule texts, no input value."""
    parts = []
    for err in exc.errors(include_input=False, include_url=False)[:5]:
        where = ".".join(str(p) for p in err.get("loc", ())) or "arguments"
        parts.append(f"{where}: {str(err.get('msg', 'not valid'))[:120]}")
    return "The arguments are not valid. " + " ".join(parts)


# Card text ------------------------------------------------------------------------------------------------


def _one_line(text: str, limit: int) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def card_text(tool: str, args: _Args, names: Mapping[tuple[str, int], str], extra: str = "") -> str:
    """Return the card text in plain words. Each value of the model is shown as text."""
    if isinstance(args, WriteNoteArgs):
        parts = []
        if args.title:
            about = ", ".join(
                names.get((link.type, link.id), f"{link.type} {link.id}") for link in args.links
            )
            parts.append(f'Save this note to the Scouting plan? "{_one_line(args.title, 120)}"')
            if args.body:
                parts.append(_one_line(args.body, 300))
            if about:
                parts.append(f"About: {about}.")
        if args.mark:
            target = names.get((args.mark_type, args.mark_id), f"{args.mark_type} {args.mark_id}")
            label = args.mark.replace("_", " ")
            parts.append(f'Set the mark "{label}" on {target}?')
        return " ".join(parts)
    if isinstance(args, PinMessageArgs):
        title = f' with the title "{_one_line(args.title, 120)}"' if args.title else ""
        return f"Pin this message to the Scouting plan{title}? {extra}".strip()
    if isinstance(args, AreaReportArgs):
        target = names.get(("listing", args.listing_id), f"listing {args.listing_id}")
        return f"Request the area report for {target}? It reads permits, activity nearby and parcel data."
    if isinstance(args, DataChangeArgs):
        return (
            "Send this change to Scout for review? "
            f'"{_one_line(args.summary, 400)}" Scout AI checks it before it changes data.'
        )
    raise ValueError(f"The tool {tool!r} has no card text.")


def card_refs(args: _Args) -> list[dict[str, Any]]:
    """Return the record chips of a card."""
    pairs: list[tuple[str, int]] = []
    if isinstance(args, WriteNoteArgs):
        pairs += [(link.type, link.id) for link in args.links]
        if args.mark:
            pairs.append((args.mark_type, args.mark_id))
    elif isinstance(args, AreaReportArgs):
        pairs.append(("listing", args.listing_id))
    elif isinstance(args, DataChangeArgs):
        pairs += [(link.type, link.id) for link in args.about]
    seen: list[tuple[str, int]] = []
    for pair in pairs:
        if pair not in seen:
            seen.append(pair)
    return [{"entity_type": t, "entity_id": i} for t, i in seen[: th.MAX_REFS]]


# Step 1: the card (worker) ---------------------------------------------------------------------------------


def proposed(message_id: int) -> dict[str, Any]:
    return {
        "status": "proposed",
        "proposal_message_id": message_id,
        "state": "waiting_for_tap",
        "tell_user": TELL_USER,
    }


async def _cards_after(conn: AsyncConnection, thread_id: int, after_message_id: int) -> int:
    cur = await conn.execute(
        "SELECT count(*) FROM core.chat_message WHERE thread_id = %s AND kind = 'proposal' AND id > %s",
        (thread_id, after_message_id),
    )
    row = await cur.fetchone()
    return int(row[0]) if row else 0


async def propose(
    conn: AsyncConnection,
    *,
    thread_id: int,
    tool: str,
    raw: Mapping[str, Any] | None,
    turn_message_id: int = 0,
) -> tuple[dict[str, Any], bool]:
    """Run one card tool of the chat AI. Write one proposal message and no other data.

    Return (tool result, is_error). turn_message_id is the AI message of the turn: the function counts
    the cards after it for the limit of one turn.
    """
    model = ARG_MODELS.get(tool)
    if model is None:
        return {"status": "error", "message": "This tool does not exist."}, True
    try:
        args = model.model_validate(dict(raw or {}))
    except ValidationError as exc:
        return {"status": "invalid", "message": validation_text(exc)}, True

    async with conn.transaction():
        rows = await pn.fetch_dicts(
            conn, "SELECT kind, archived_at FROM core.chat_thread WHERE id = %s FOR SHARE", (thread_id,)
        )
        if not rows or rows[0]["kind"] != "chat" or rows[0]["archived_at"] is not None:
            return {"status": "error", "message": "This thread takes no card."}, True
        if await _cards_after(conn, thread_id, turn_message_id) >= MAX_CARDS_PER_TURN:
            return {
                "status": "refused",
                "message": f"One reply can make {MAX_CARDS_PER_TURN} cards or fewer. Ask the person first.",
            }, True

        refs = card_refs(args)
        pairs = [(r["entity_type"], int(r["entity_id"])) for r in refs]
        names = await pn.record_names(conn, pairs) if pairs else {}
        missing = [p for p in pairs if p not in names]
        if missing:
            kind, rid = missing[0]
            return {"status": "invalid", "message": f"The {kind} {rid} does not exist in Scout."}, True

        extra = ""
        if isinstance(args, PinMessageArgs):
            msg = await pn.fetch_dicts(
                conn,
                "SELECT kind, state, deleted_at, left(body, 120) AS head FROM core.chat_message"
                " WHERE id = %s AND thread_id = %s",
                (args.message_id, thread_id),
            )
            ok = (
                msg
                and msg[0]["deleted_at"] is None
                and msg[0]["kind"] in th.PINNABLE_KINDS
                and msg[0]["state"] in ("done", "stopped")
                and msg[0]["head"].strip()
            )
            if not ok:
                return {
                    "status": "invalid",
                    "message": "The message_id is not a finished text message of this thread.",
                }, True
            extra = f'"{_one_line(msg[0]["head"], 100)}"'

        stored = args.model_dump(mode="json")
        dup = await pn.fetch_dicts(
            conn,
            "SELECT id FROM core.chat_message WHERE thread_id = %s AND kind = 'proposal'"
            " AND proposal_state = 'open' AND proposal->>'tool' = %s AND proposal->'args' = %s"
            " AND created_at > now() - make_interval(days => %s) ORDER BY id DESC LIMIT 1",
            (thread_id, tool, Jsonb(stored), OPEN_CARD_DAYS),
        )
        if dup:
            return dict(proposed(int(dup[0]["id"])), status="already_proposed"), False

        proposal = {
            "tool": tool,
            "args": stored,
            "buttons": [{"id": "accept", "label": ACCEPT_LABEL[tool]}, BUTTON_DISMISS],
        }
        cur = await conn.execute(
            "INSERT INTO core.chat_message (thread_id, author_kind, kind, body, refs, proposal,"
            " proposal_state, state) VALUES (%s, 'ai', 'proposal', %s, %s, %s, 'open', 'done')"
            " RETURNING id, created_at",
            (thread_id, card_text(tool, args, names, extra), Jsonb(refs), Jsonb(proposal)),
        )
        row = await cur.fetchone()
        assert row is not None
        await conn.execute(
            "UPDATE core.chat_thread SET last_message_at = %s WHERE id = %s", (row[1], thread_id)
        )
    log.info("The chat AI made the card %s (%s) in the thread %s.", row[0], tool, thread_id)
    return proposed(int(row[0])), False


# Step 3: the card states for the next AI turn --------------------------------------------------------------


async def open_cards(
    conn: AsyncConnection, thread_id: int, now: datetime | None = None
) -> list[dict[str, Any]]:
    """Return the state of the last cards of the thread, oldest first, for the <open_cards> block.

    The list holds the last OPEN_CARDS_IN_TURN cards in each state, so the model also sees a card that a
    person tapped after the last turn. An open card that is too old shows as expired.
    """
    now = now or datetime.now(UTC)
    rows = await pn.fetch_dicts(
        conn,
        "SELECT id, proposal->>'tool' AS tool, proposal_state, created_at, proposal->'result' AS result"
        " FROM core.chat_message WHERE thread_id = %s AND kind = 'proposal' AND deleted_at IS NULL"
        " ORDER BY id DESC LIMIT %s",
        (thread_id, OPEN_CARDS_IN_TURN),
    )
    out = []
    for r in reversed(rows):
        state = r["proposal_state"] or "open"
        if state == "open" and now - r["created_at"] > timedelta(days=OPEN_CARD_DAYS):
            state = "expired"
        card: dict[str, Any] = {"proposal_message_id": int(r["id"]), "tool": r["tool"], "state": state}
        result = r["result"] if isinstance(r["result"], dict) else {}
        # Only codes and ids go to the model. A result text of an action stays out.
        for key in ("code", "note_id", "submission_id", "job_id"):
            if isinstance(result.get(key), (str, int)) and not isinstance(result.get(key), bool):
                card[key] = result[key]
        out.append(card)
    return out


# Step 2: the tap (app) ---------------------------------------------------------------------------------

Executor = Callable[[AsyncConnection, int, int, Any, str | None], Awaitable[dict[str, Any]]]


async def _run_write_note(
    conn: AsyncConnection, user_id: int, thread_id: int, args: WriteNoteArgs, route: str | None
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    if args.title:
        actor = pn.Actor(user_id=user_id, client=CLIENT, ai=True, channel="ui")
        note = pn.NoteInput(
            title=args.title,
            body=args.body,
            kind=args.kind,
            stance=args.stance or None,
            topics=args.topics,
            links=[pn.LinkRef(link.type, id=link.id) for link in args.links],
            subject_kind=args.subject_kind or None,
            subject_name=args.subject_name or None,
        )
        try:
            saved = await pn.create_note(conn, actor, note, route=route)
        except pn.PlanNoteError as exc:
            raise CardFailed(exc.code, exc.message) from None
        if saved.status != "saved":
            raise CardFailed(
                "possible_duplicate", f"A note like this exists already (note {saved.duplicate_note_id})."
            )
        result["note_id"] = saved.note_id
    if args.mark:
        fields = {
            "favorite": {"is_favorite": True},
            "not_for_us": {"dismissed": True},
            "visited": {"visited": True},
            "want_to_go": {"want_to_go": True},
        }[args.mark]
        try:
            # The tap is an action of the person, like the button in the app (PLAN.md section 8.4).
            await marks.set_mark(
                conn,
                user_id=user_id,
                entity_type=args.mark_type,
                entity_id=args.mark_id,
                change=marks.MarkChange(**fields),
                via="ui",
                route=route,
            )
        except marks.MarkError as exc:
            raise CardFailed("mark_refused", str(exc)) from None
        result["mark"] = args.mark
    return result


async def _run_pin(
    conn: AsyncConnection, user_id: int, thread_id: int, args: PinMessageArgs, route: str | None
) -> dict[str, Any]:
    try:
        saved = await th.pin_message(
            conn,
            user_id,
            args.message_id,
            title=args.title or None,
            body=args.note,
            topics=args.topics,
            route=route,
        )
    except ChatError as exc:
        raise CardFailed(exc.code, exc.message) from None
    except pn.PlanNoteError as exc:
        raise CardFailed(exc.code, exc.message) from None
    return {"note_id": saved.note_id}


async def _run_data_change(
    conn: AsyncConnection, user_id: int, thread_id: int, args: DataChangeArgs, route: str | None
) -> dict[str, Any]:
    # core.submission.client has no value for the Scout chat yet (SUB-01). mcp_other is the generic value.
    who = submissions.Submitter(user_id=user_id, client_kind="mcp_other")
    res = await submissions.submit(
        conn,
        who,
        summary=args.summary,
        sources=[{"url": url} for url in args.source_urls] or None,
        about=[{"type": link.type, "id": link.id} for link in args.about] or None,
        kind_hint="data_change",
    )
    if res.status == "refused":
        raise CardFailed(res.code or "refused", res.message)
    return {"submission_id": res.submission_id, "duplicate": res.status == "duplicate"}


async def _not_available(
    conn: AsyncConnection, user_id: int, thread_id: int, args: Any, route: str | None
) -> dict[str, Any]:
    raise CardFailed(
        "not_available", "This Scout build does not have this action yet. Use the button in the app."
    )


EXECUTORS: dict[str, Executor] = {
    WRITE_NOTE: _run_write_note,
    PIN_MESSAGE: _run_pin,
    REQUEST_AREA_REPORT: _not_available,
    PROPOSE_DATA_CHANGE: _run_data_change,
}


def register_executor(tool: str, fn: Executor) -> None:
    """Set the action of a card tool. The area report package (AI-8a) registers its request service here."""
    if tool not in CARD_TOOLS:
        raise ValueError(f"The tool {tool!r} is not a card tool.")
    EXECUTORS[tool] = fn


async def tap(
    conn: AsyncConnection,
    user_id: int,
    thread_id: int,
    message_id: int,
    action: str,
    *,
    route: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Run or close one card as the person who taps. Return the message view.

    action is accept or dismiss. The arguments come from the stored card.
    """
    if action not in ("accept", "dismiss"):
        raise ChatError("invalid", "The action must be accept or dismiss.")
    now = now or datetime.now(UTC)
    async with conn.transaction():
        rows = await pn.fetch_dicts(
            conn,
            "SELECT id, thread_id, kind, proposal, proposal_state, created_at, deleted_at"
            " FROM core.chat_message WHERE id = %s FOR UPDATE",
            (message_id,),
        )
        if not rows or int(rows[0]["thread_id"]) != thread_id or rows[0]["deleted_at"] is not None:
            raise ChatError("message_not_found", "The card does not exist in this thread.")
        row = rows[0]
        proposal = row["proposal"] if isinstance(row["proposal"], dict) else None
        if row["kind"] != "proposal" or proposal is None:
            raise ChatError("not_a_card", "The message is not a proposal card.")
        tool = proposal.get("tool")
        if tool not in CARD_TOOLS:
            raise ChatError("other_card", "This card has its own buttons. Use them.")
        if row["proposal_state"] != "open":
            raise ChatError("not_open", f"The card is {row['proposal_state']} already.")

        result: dict[str, Any] = {}
        if now - row["created_at"] > timedelta(days=OPEN_CARD_DAYS):
            state = "expired"
        elif action == "dismiss":
            state = "dismissed"
        else:
            try:
                args = ARG_MODELS[tool].model_validate(proposal.get("args") or {})
                async with conn.transaction():
                    result = await EXECUTORS[tool](conn, user_id, thread_id, args, route)
                state = "done"
            except ValidationError:
                state, result = "failed", {"code": "invalid", "message": "The stored card is not valid."}
            except CardFailed as exc:
                state, result = "failed", {"code": exc.code, "message": exc.message[:300]}
        stored = dict(proposal, result=result, tapped_by=user_id, tapped_at=now.isoformat())
        await conn.execute(
            "UPDATE core.chat_message SET proposal_state = %s, proposal = %s WHERE id = %s",
            (state, Jsonb(stored), message_id),
        )
        await th._audit(
            conn,
            user_id,
            "core.chat_message",
            str(message_id),
            "update",
            field_name="proposal_state",
            old="open",
            new={"state": state, "tool": tool, "action": action, "code": result.get("code")},
            route=route,
        )
    msg = await th.get_message(conn, message_id)
    assert msg is not None
    return msg


def tool_names() -> Sequence[str]:
    return CARD_TOOLS

"""Favorite hook, "Start house research" review handler and finding feedback (work package AG-12).

Sources: PLAN.md sections 7.4 and 13.7 (row AG-12), subsystem-ai-agents.md sections 3.2, 4.5 and 8.

Favorite hook (after_mark_change):
1. The mark service (core/marks.py, work package UI-01) calls after_mark_change() after each write of a
   mark row, in the same transaction. The hook acts only when is_favorite changes from false to true
   on a listing.
2. A favorite from the Scout UI (via "ui") queues one favorite_research job with origin "favorite".
   The job starts 10 minutes later (AG-6). The unique open-job index stops a second job for the same
   listing, so a favorite from the second person adds no job.
3. A favorite from a send_to_scout "mark" item (via "scout_parser", "claude", "gemini" or "mcp_other")
   queues no agent job. It adds one open needs_research review item. A person starts the research
   with the "Start house research" button of that item.
4. A favorite from a migration does nothing.

Review handler "needs_research":
- The choice "start_house_research" queues one favorite_research job with origin "button" and no wait.
  The weekly limit of AG-6 still applies at fire time. Job 11 of a week waits until the next Monday.
- The listing comes from refs.listing_id, or from refs.target_type "listing" and refs.target_id.
- Work package AI-8a adds the choice "request_area_report". It replaces this handler with
  register_research_handler(extra_choices=..., extra_apply=...).

Finding feedback (record_feedback, feedback_from_submission_item):
- One row of core.finding_feedback for each person and target. A second verdict updates the row.
- The target is one photo finding, or one item (key) of one research report.
- The submission processing (SUB-01) calls feedback_from_submission_item() for a "note" item of kind
  "feedback" with a finding link. The note itself is written by SUB-01.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

from scout.core import review
from scout.core.changesets import ChangeSet
from scout.jobs import agents_fire

log = logging.getLogger(__name__)

# Channels of a mark write (core.note.via). "ui" is a person in the Scout app.
VIA_UI = "ui"
VIA_SUBMISSION = frozenset({"scout_parser", "claude", "gemini", "mcp_other"})
VIA_NONE = frozenset({"migration"})

# Channels of a feedback row (core.finding_feedback.via).
FEEDBACK_VIA = frozenset({"ui", "claude", "gemini", "mcp_other", "scout_parser", "scout_chat"})
FEEDBACK_VERDICTS = frozenset({"correct", "wrong"})
MAX_FEEDBACK_NOTE = 500
_ITEM_KEY_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")

NEEDS_RESEARCH_KIND = "needs_research"
START_RESEARCH = review.Choice("start_house_research", "Start house research")
ORIGIN_SUBMISSION_FAVORITE = "submission_favorite"


class FavoriteError(Exception):
    """A favorite hook input or a feedback input is not valid."""


class FeedbackTargetNotFound(FavoriteError):
    """The finding, the report or the report item of a feedback does not exist."""


@dataclass(frozen=True)
class HookResult:
    """Result of after_mark_change().

    action is one of: none, job, review_item.
    job_id and job_created are set for the action "job". review_item_id is set for "review_item".
    """

    action: str
    job_id: int | None = None
    job_created: bool = False
    review_item_id: int | None = None


NO_ACTION = HookResult("none")

# Listeners for a new favorite from the Scout UI, for example the code collectors of AI-8a.
# A listener gets the connection, the listing id and the user id. It runs in the mark transaction.
FavoriteListener = Callable[[AsyncConnection, int, int], Awaitable[None]]
_LISTENERS: dict[str, FavoriteListener] = {}


def register_favorite_listener(name: str, listener: FavoriteListener) -> None:
    """Register one listener for a new UI favorite of a listing."""
    _LISTENERS[name] = listener


def unregister_favorite_listener(name: str) -> None:
    """Remove one listener. Tests use this function."""
    _LISTENERS.pop(name, None)


async def run_favorite_listeners(conn: AsyncConnection, listing_id: int, user_id: int) -> None:
    """Run each listener for a listing that gets a research job. A bad listener does not stop the caller.

    The favorite hook calls it for a UI favorite. The chat card "Start" (work package CH-7) also calls it,
    so that the code collectors run before the research agent.
    """
    for name, listener in list(_LISTENERS.items()):
        try:
            async with conn.transaction():
                await listener(conn, listing_id, user_id)
        except Exception:  # noqa: BLE001 - a bad listener must not stop the favorite.
            log.exception("The favorite listener %r failed. The favorite stays.", name)


def _check_id(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise FavoriteError(f"The {name} must be a positive integer.")
    return value


async def _listing_exists(conn: AsyncConnection, listing_id: int) -> bool:
    cur = await conn.execute(
        "SELECT EXISTS (SELECT 1 FROM core.listing WHERE id = %s AND hidden_at IS NULL)", (listing_id,)
    )
    row = await cur.fetchone()
    return bool(row and row[0])


async def _open_research_item(conn: AsyncConnection, listing_id: int) -> int | None:
    """Return the id of an open needs_research item of this hook for the listing, or None."""
    cur = await conn.execute(
        """
        SELECT id FROM ops.review_item
         WHERE kind = %s AND state = 'open'
           AND refs ->> 'origin' = %s AND refs ->> 'listing_id' = %s
         ORDER BY id LIMIT 1
        """,
        (NEEDS_RESEARCH_KIND, ORIGIN_SUBMISSION_FAVORITE, str(listing_id)),
    )
    row = await cur.fetchone()
    return int(row[0]) if row else None


async def add_research_review_item(
    conn: AsyncConnection,
    listing_id: int,
    user_id: int,
    *,
    submission_id: int | None = None,
    client: str | None = None,
) -> int:
    """Add one open needs_research review item for a favorite from a submission. Return its id.

    An open item of this hook for the same listing is reused, so a second favorite adds no second item.
    The summary is code text from typed values only.
    """
    listing_id = _check_id(listing_id, "listing id")
    user_id = _check_id(user_id, "user id")
    found = await _open_research_item(conn, listing_id)
    if found is not None:
        return found
    refs: dict[str, Any] = {
        "origin": ORIGIN_SUBMISSION_FAVORITE,
        "listing_id": listing_id,
        "target_type": "listing",
        "target_id": listing_id,
        "requested_by_user_id": user_id,
    }
    if submission_id is not None:
        refs["submission_id"] = _check_id(submission_id, "submission id")
    if client is not None:
        refs["client"] = str(client)[:20]
    summary = (
        f"A favorite from an AI chat marks listing {listing_id}. "
        "Scout started no research. Tap Start house research to queue the research agent."
    )
    item_id = await review.create(conn, NEEDS_RESEARCH_KIND, summary, refs)
    log.info("The favorite hook added the review item %s for listing %s.", item_id, listing_id)
    return item_id


async def after_mark_change(
    conn: AsyncConnection,
    *,
    user_id: int,
    entity_type: str,
    entity_id: int,
    via: str,
    was_favorite: bool,
    is_favorite: bool,
    submission_id: int | None = None,
) -> HookResult:
    """Run the favorite hook after a mark write. The caller owns the transaction.

    The hook acts only for a listing whose favorite mark changes from false to true.
    """
    if entity_type != "listing" or not is_favorite or was_favorite:
        return NO_ACTION
    listing_id = _check_id(entity_id, "listing id")
    user_id = _check_id(user_id, "user id")
    if via in VIA_NONE:
        return NO_ACTION
    if via == VIA_UI:
        queued = await agents_fire.queue_agent_job(
            conn,
            agents_fire.KIND_FAVORITE,
            requested_by=f"user:{user_id}",
            origin="favorite",
            listing_id=listing_id,
        )
        await run_favorite_listeners(conn, listing_id, user_id)
        return HookResult("job", job_id=queued.job_id, job_created=queued.created)
    if via in VIA_SUBMISSION:
        item_id = await add_research_review_item(
            conn, listing_id, user_id, submission_id=submission_id, client=via
        )
        return HookResult("review_item", review_item_id=item_id)
    raise FavoriteError(f"The mark channel {via!r} is not known.")


# Review handler -----------------------------------------------------------------------------------


def listing_of_item(refs: Mapping[str, Any]) -> int:
    """Return the listing id of a needs_research item. Raise ReviewInputError when the refs have none."""
    value = refs.get("listing_id")
    if value is None and refs.get("target_type") == "listing":
        value = refs.get("target_id")
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise review.ReviewInputError("This review item names no listing. Scout cannot start house research.")
    return value


async def start_house_research(cs: ChangeSet, listing_id: int) -> agents_fire.QueueResult:
    """Queue one favorite_research job for a listing because a person tapped the button."""
    if not await _listing_exists(cs.conn, listing_id):
        raise review.ReviewInputError(f"The listing {listing_id} does not exist or is hidden.")
    result = await agents_fire.queue_agent_job(
        cs.conn,
        agents_fire.KIND_FAVORITE,
        requested_by=cs.actor,
        origin="button",
        listing_id=listing_id,
    )
    log.info(
        "A review accept queued research for listing %s (job %s, new %s).",
        listing_id,
        result.job_id,
        result.created,
    )
    return result


ExtraApply = Callable[[ChangeSet, review.ReviewItem, str], Awaitable[None]]


def register_research_handler(
    extra_choices: tuple[review.Choice, ...] = (), extra_apply: ExtraApply | None = None
) -> review.ReviewHandler:
    """Register the needs_research handler. Return it.

    AI-8a calls this function with its "request_area_report" choice and its apply function.
    The choice "start_house_research" stays the first choice.
    """

    async def apply(cs: ChangeSet, item: review.ReviewItem, choice: str) -> None:
        if choice == START_RESEARCH.id:
            await start_house_research(cs, listing_of_item(item.refs))
            return
        if extra_apply is None:
            raise review.UnknownChoice(f"The choice {choice!r} is not available for this item.")
        await extra_apply(cs, item, choice)

    handler = review.ReviewHandler(
        apply=apply,
        choices=(START_RESEARCH, *extra_choices),
        description="Start house research for the listing of a needs_research item.",
    )
    review.unregister_handler(NEEDS_RESEARCH_KIND)
    review.register_handler(NEEDS_RESEARCH_KIND, handler)
    return handler


register_research_handler()


# Finding feedback ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class FeedbackResult:
    """Result of record_feedback(). created is False when the person's row existed and changed."""

    feedback_id: int
    created: bool


def _clean_note(note: Any) -> str | None:
    if note is None:
        return None
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", str(note)).strip()
    return text[:MAX_FEEDBACK_NOTE] or None


async def _report_has_item(conn: AsyncConnection, report_id: int, item_key: str) -> bool | None:
    """Return None when the report does not exist, else True when it has the item key."""
    cur = await conn.execute(
        """
        SELECT EXISTS (SELECT 1 FROM jsonb_array_elements(items) AS it WHERE it ->> 'key' = %s)
          FROM core.research_report WHERE id = %s
        """,
        (item_key, report_id),
    )
    row = await cur.fetchone()
    return None if row is None else bool(row[0])


async def record_feedback(
    conn: AsyncConnection,
    *,
    user_id: int,
    verdict: str,
    via: str,
    finding_id: int | None = None,
    report_id: int | None = None,
    item_key: str | None = None,
    note: Any = None,
) -> FeedbackResult:
    """Write the feedback of one person on one finding or one report item. The caller owns the transaction."""
    user_id = _check_id(user_id, "user id")
    if verdict not in FEEDBACK_VERDICTS:
        raise FavoriteError("The verdict must be correct or wrong.")
    if via not in FEEDBACK_VIA:
        raise FavoriteError(f"The feedback channel {via!r} is not known.")
    text = _clean_note(note)
    if finding_id is not None:
        if report_id is not None or item_key is not None:
            raise FavoriteError("Give a finding id, or a report id with an item key. Do not give both.")
        finding_id = _check_id(finding_id, "finding id")
        cur = await conn.execute(
            "SELECT EXISTS (SELECT 1 FROM core.photo_finding WHERE id = %s)", (finding_id,)
        )
        row = await cur.fetchone()
        if not (row and row[0]):
            raise FeedbackTargetNotFound(f"The finding {finding_id} does not exist.")
        cur = await conn.execute(
            """
            INSERT INTO core.finding_feedback (finding_id, user_id, verdict, note, via)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (finding_id, user_id) WHERE finding_id IS NOT NULL
            DO UPDATE SET verdict = EXCLUDED.verdict, note = EXCLUDED.note, via = EXCLUDED.via,
                          created_at = now()
            RETURNING id, (xmax = 0) AS created
            """,
            (finding_id, user_id, verdict, text, via),
        )
    else:
        if report_id is None or item_key is None:
            raise FavoriteError("Give a finding id, or a report id with an item key.")
        report_id = _check_id(report_id, "report id")
        if not isinstance(item_key, str) or not _ITEM_KEY_RE.match(item_key):
            raise FavoriteError("The item key must have 1 to 80 letters, digits or the signs _ . : -.")
        has_item = await _report_has_item(conn, report_id, item_key)
        if has_item is None:
            raise FeedbackTargetNotFound(f"The report {report_id} does not exist.")
        if not has_item:
            raise FeedbackTargetNotFound(f"The report {report_id} has no item {item_key!r}.")
        cur = await conn.execute(
            """
            INSERT INTO core.finding_feedback (report_id, item_key, user_id, verdict, note, via)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (report_id, item_key, user_id) WHERE report_id IS NOT NULL
            DO UPDATE SET verdict = EXCLUDED.verdict, note = EXCLUDED.note, via = EXCLUDED.via,
                          created_at = now()
            RETURNING id, (xmax = 0) AS created
            """,
            (report_id, item_key, user_id, verdict, text, via),
        )
    out = await cur.fetchone()
    assert out is not None
    return FeedbackResult(int(out[0]), bool(out[1]))


def _int_field(fields: Mapping[str, Any], name: str) -> int | None:
    value = fields.get(name)
    if value is None:
        return None
    if isinstance(value, str) and value.isdigit():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise FavoriteError(f"The field {name} must be a positive integer.")
    return value


async def feedback_from_submission_item(
    conn: AsyncConnection, *, user_id: int, fields: Mapping[str, Any]
) -> FeedbackResult | None:
    """Write core.finding_feedback for a send_to_scout "note" item of kind "feedback".

    Input fields (from the parser item, data only):
    - finding_id, or report_id with item_key: the finding link.
    - verdict: "wrong" (default) or "correct".
    - text: the note text. The first 500 characters go to the feedback note.
    Return None when the item has no finding link. SUB-01 then writes the note only.
    The channel is scout_parser. The AI client stays in the submission row.
    """
    if fields.get("kind") not in (None, "feedback"):
        return None
    finding_id = _int_field(fields, "finding_id")
    report_id = _int_field(fields, "report_id")
    item_key = fields.get("item_key")
    if finding_id is None and report_id is None:
        return None
    verdict = fields.get("verdict") or "wrong"
    return await record_feedback(
        conn,
        user_id=user_id,
        verdict=str(verdict),
        via="scout_parser",
        finding_id=finding_id,
        report_id=None if finding_id is not None else report_id,
        item_key=None if finding_id is not None else (str(item_key) if item_key is not None else None),
        note=fields.get("text"),
    )

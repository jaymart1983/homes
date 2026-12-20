"""Files: neighborhood, house and research details in Markdown (AIR-PLAN sections 3.4 and 4 "S4 Files").

A person writes a File in the Files drawer. AiR (stream S3) creates and changes Files with the actor "air".
Each change of the title, the text or the status adds 1 to the version. The autosave of the web app sends the
version it read. A different version in the database gives VersionConflict (HTTP 409).

Other rows:
- core.file_note: one note of each person on each File.
- core.file_review: a review request. One open review for each File.
- core.file_comment: comments. A comment during an open review gets the review id.
- core.file_seen: the last open of each person. A change of another actor after it makes the File unread.

core.file.visited_at (owner, 2026-11-18): the time when a person marked the File as visited, or null.
set_visited() changes it. The change does not add 1 to the version and does not change updated_at.

The functions run in the transaction of the caller. They do not commit.
"""

from __future__ import annotations

import re
from typing import Any

from psycopg import AsyncConnection
from psycopg.errors import CheckViolation
from psycopg.rows import dict_row

KINDS = ("house", "neighborhood", "research", "note")
STATUSES = ("active", "archived")
MAX_TITLE = 120
MAX_BODY = 200_000
MAX_NOTE = 20_000
MAX_COMMENT = 4000
MAX_REVIEW_NOTE = 2000
EXCERPT_CHARS = 160
# The most listings of one File in the File list (listing_ids).
MAX_LISTING_IDS = 400
# The executive summary of a File (owner, 2026-11-18). The database check has the same limit.
MAX_SUMMARY = 4000
_ACTOR_RE = re.compile(r"^(user:[0-9]{1,10}|air)$")
_MD_MARKS = re.compile(r"[#>*_`|\[\]]+")


class FileError(ValueError):
    """A File value is not valid."""


class FileNotFound(LookupError):
    """The File does not exist or is deleted."""


class VersionConflict(Exception):
    """Another actor changed the File after the version that the caller read."""

    def __init__(self, current: dict[str, Any]) -> None:
        super().__init__("Another person changed the File. Load it again.")
        self.current = current


class ReviewError(Exception):
    """A review step is not permitted."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def actor_user_id(actor: str) -> int | None:
    """Return the user id of the actor "user:<id>". Return None for "air"."""
    if not _ACTOR_RE.fullmatch(actor):
        raise FileError(f"The actor {actor!r} is not valid. Use user:<id> or air.")
    return int(actor[5:]) if actor.startswith("user:") else None


def clean_title(title: str) -> str:
    """Return the title on one line. Raise FileError for an empty or a long title."""
    text = " ".join(str(title).split())
    if not 1 <= len(text) <= MAX_TITLE:
        raise FileError(f"The title must have 1 to {MAX_TITLE} characters.")
    return text


def _check_body(body: str) -> str:
    if len(body) > MAX_BODY:
        raise FileError(f"The File text must have {MAX_BODY} characters or fewer.")
    return body


def excerpt(body: str, limit: int = EXCERPT_CHARS) -> str:
    """Return a short plain text start of the Markdown text."""
    text = " ".join(_MD_MARKS.sub(" ", body[: limit * 4]).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def check_summary(text: str) -> str:
    """Return the executive summary text, trimmed. Raise FileError when it is too long."""
    clean = (text or "").strip()
    if len(clean) > MAX_SUMMARY:
        raise FileError(f"The executive summary must have {MAX_SUMMARY} characters or fewer.")
    return clean


def listing_ids(listing_id: int | None, body: str, limit: int = MAX_LISTING_IDS) -> list[int]:
    """Return the listings of a File: its own listing first, then each [[listing:N]] chip of the text.

    Each listing shows once. The map marks these listings with the tab of the File (owner, 2026-11-18).
    """
    out: list[int] = [int(listing_id)] if listing_id else []
    for kind, raw in _REF_RE.findall(body or ""):
        rid = int(raw)
        if kind == "listing" and rid not in out:
            out.append(rid)
            if len(out) >= limit:
                break
    return out


# ---------------------------------------------------------------- read

_FILE_COLUMNS = """
f.id, f.title, f.kind, f.listing_id, f.saved_area_id, f.place_id, f.area_id, f.body_md, f.created_by,
f.created_by_user_id, f.owner_user_id,
f.updated_by, f.source_run_id, f.status, f.version, f.created_at, f.updated_at, f.visited_at,
f.summary_md, f.summary_at
"""


async def get_file(conn: AsyncConnection, file_id: int) -> dict[str, Any] | None:
    """Return one File with its text, or None when it does not exist or is deleted.

    The query reads no table of the schema auth, so the worker (stream S3) can call it.
    """
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        f"SELECT {_FILE_COLUMNS} FROM core.file f WHERE f.id = %s AND f.deleted_at IS NULL",  # noqa: S608
        (file_id,),
    )
    return await cur.fetchone()


async def list_files(
    conn: AsyncConnection,
    *,
    q: str | None = None,
    limit: int = 50,
    listing_id: int | None = None,
    status: str | None = "active",
    user_id: int | None = None,
    saved_area_id: int | None = None,
    place_id: int | None = None,
    area_id: int | None = None,
    scope: str = "all",
) -> list[dict[str, Any]]:
    """Return the Files visible to user_id, newest change first.

    When user_id is provided, files are filtered to the user's own Files plus Files shared via
    core.account_share or core.item_share (respecting scope='all'|'mine'|'shared').
    """
    from scout.core import sharing

    limit = max(1, min(int(limit), 500))
    norm_scope = sharing.normalize_scope(scope)
    where = ["f.deleted_at IS NULL"]
    params: dict[str, Any] = {"limit": limit, "me": user_id, "actor": f"user:{user_id}"}
    if status is not None:
        if status not in STATUSES:
            raise FileError("The status must be active or archived.")
        where.append("f.status = %(status)s")
        params["status"] = status
    if listing_id is not None:
        where.append("f.listing_id = %(listing)s")
        params["listing"] = listing_id
    # The link filters: the File of one saved area, place or area.
    if saved_area_id is not None:
        where.append("f.saved_area_id = %(saved_area)s")
        params["saved_area"] = saved_area_id
    if place_id is not None:
        where.append("f.place_id = %(place)s")
        params["place"] = place_id
    if area_id is not None:
        where.append("f.area_id = %(area)s")
        params["area"] = area_id
    words = (q or "").split()[:8]
    for i, word in enumerate(words):
        key = f"w{i}"
        params[key] = "%" + word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append(f"(f.title ILIKE %({key})s OR f.body_md ILIKE %({key})s)")

    acct_shares: dict[int, sharing.Permission] = {}
    item_shares: dict[int, sharing.Permission] = {}
    if user_id is not None:
        acct_shares = await sharing.account_shares_incoming(conn, user_id)
        item_shares = await sharing.item_shares_incoming(conn, user_id, "file")
        if norm_scope == "mine":
            where.append("f.owner_user_id = %(me)s")
        elif norm_scope == "shared":
            shared_owners = list(acct_shares.keys())
            shared_ids = list(item_shares.keys())
            clauses = ["f.owner_user_id IS NULL"]
            if shared_owners:
                params["shared_owners"] = shared_owners
                clauses.append("f.owner_user_id = ANY(%(shared_owners)s)")
            if shared_ids:
                params["shared_ids"] = shared_ids
                clauses.append("f.id = ANY(%(shared_ids)s)")
            where.append("(f.owner_user_id IS DISTINCT FROM %(me)s AND (" + " OR ".join(clauses) + "))")
        else:
            shared_owners = list(acct_shares.keys())
            shared_ids = list(item_shares.keys())
            clauses = ["f.owner_user_id = %(me)s", "f.owner_user_id IS NULL"]
            if shared_owners:
                params["shared_owners"] = shared_owners
                clauses.append("f.owner_user_id = ANY(%(shared_owners)s)")
            if shared_ids:
                params["shared_ids"] = shared_ids
                clauses.append("f.id = ANY(%(shared_ids)s)")
            where.append("(" + " OR ".join(clauses) + ")")

    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        f"""
        SELECT f.id, f.title, f.kind, f.listing_id, f.saved_area_id, f.place_id, f.area_id,
               f.body_md AS body_md, f.owner_user_id,
               f.created_by, f.updated_by, f.status, f.version, f.created_at, f.updated_at, f.visited_at,
               f.summary_md, f.summary_at,
               (SELECT max(ar.finished_at) FROM core.air_run ar
                 WHERE ar.file_id = f.id AND ar.state = 'done') AS research_done_at,
               s.seen_at AS seen_at,
               r.id AS review_id, r.state AS review_state, r.reviewer_user_id, r.requested_by,
               CASE WHEN %(me)s::int IS NULL THEN false
                    ELSE coalesce(
                      greatest(
                        CASE WHEN f.updated_by <> %(actor)s THEN f.updated_at END,
                        (SELECT max(c.created_at) FROM core.file_comment c
                          WHERE c.file_id = f.id AND c.author_user_id <> %(me)s),
                        (SELECT max(n.updated_at) FROM core.file_note_block n
                          WHERE n.file_id = f.id AND n.author_user_id IS DISTINCT FROM %(me)s
                            AND n.body <> '')
                      ) > coalesce(s.seen_at, '-infinity'::timestamptz), false) END AS unread
          FROM core.file f
          LEFT JOIN LATERAL (SELECT id, state, reviewer_user_id, requested_by FROM core.file_review
                              WHERE file_id = f.id ORDER BY (state = 'open') DESC, id DESC LIMIT 1) r ON true
          LEFT JOIN core.file_seen s ON s.file_id = f.id AND s.user_id = %(me)s
         WHERE {" AND ".join(where)}
         ORDER BY f.updated_at DESC, f.id DESC
         LIMIT %(limit)s
        """,  # noqa: S608
        params,
    )
    rows = await cur.fetchall()
    out = []
    for row in rows:
        review_id = row.pop("review_id")
        state = row.pop("review_state")
        reviewer = row.pop("reviewer_user_id")
        requested_by = row.pop("requested_by")
        body = row.pop("body_md") or ""
        row["excerpt"] = excerpt(body)
        row["listing_ids"] = listing_ids(row.get("listing_id"), body)
        # Owner, 2026-11-18: a research run finished after the last open of this reader. The tile pulses.
        done_at, seen_at = row.pop("research_done_at"), row.pop("seen_at")
        row["research_new"] = done_at is not None and (seen_at is None or done_at > seen_at)
        row["review"] = (
            None
            if review_id is None
            else {"id": review_id, "state": state, "reviewer_user_id": reviewer, "requested_by": requested_by}
        )
        if user_id is not None:
            owner_id = row.get("owner_user_id")
            if owner_id is None:
                access = "edit"
            else:
                access = (
                    sharing.resolve_access(
                        user_id=user_id,
                        owner_user_id=int(owner_id),
                        item_id=int(row["id"]),
                        acct_shares=acct_shares,
                        item_shares=item_shares,
                    )
                    or "view"
                )
            row["access"] = access
            row["mine"] = access == "owner"
        out.append(row)
    return out


# ---------------------------------------------------------------- write


async def create_file(
    conn: AsyncConnection,
    *,
    title: str,
    kind: str,
    body_md: str,
    actor: str,
    listing_id: int | None = None,
    saved_area_id: int | None = None,
    source_run_id: int | None = None,
    place_id: int | None = None,
    area_id: int | None = None,
    owner_user_id: int | None = None,
) -> int:
    """Create a File. Return its id."""
    user_id = actor_user_id(actor)
    effective_owner = owner_user_id if owner_user_id is not None else user_id
    if kind not in KINDS:
        raise FileError("The kind must be house, neighborhood, research or note.")
    cur = await conn.execute(
        """
        INSERT INTO core.file (title, kind, listing_id, saved_area_id, place_id, area_id, body_md, created_by,
                               created_by_user_id, owner_user_id, updated_by, source_run_id)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (
            clean_title(title),
            kind,
            listing_id or None,
            saved_area_id or None,
            place_id or None,
            area_id or None,
            _check_body(body_md or ""),
            actor,
            user_id,
            effective_owner,
            actor,
            source_run_id,
        ),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def update_file(
    conn: AsyncConnection,
    file_id: int,
    *,
    actor: str,
    title: str | None = None,
    body_md: str | None = None,
    append_md: str | None = None,
    status: str | None = None,
    expected_version: int | None = None,
    summary_md: str | None = None,
) -> int:
    """Change the title, the text or the status of a File. Return the new version.

    append_md adds a paragraph at the end of the text. expected_version: the version that the caller read.
    A different version raises VersionConflict with the current version and text.
    A call with no change returns the current version.
    summary_md: a new executive summary (AiF or a researcher). A text change by AiR or AiF with no new summary
    marks the summary stale. The worker tick then writes a new one (scout.air.file_summary).
    """
    actor_user_id(actor)
    sets: list[str] = []
    params: dict[str, Any] = {"id": file_id, "actor": actor, "expected": expected_version}
    if title is not None:
        sets.append("title = %(title)s")
        params["title"] = clean_title(title)
    if body_md is not None:
        sets.append("body_md = %(body)s")
        params["body"] = _check_body(body_md)
    if append_md:
        base = "%(body)s" if body_md is not None else "body_md"
        sets.append(
            f"body_md = CASE WHEN {base} = '' THEN %(append)s"
            f" ELSE rtrim({base}, E'\\n') || E'\\n\\n' || %(append)s END"
        )
        if body_md is not None:
            sets.remove("body_md = %(body)s")
        params["append"] = append_md
    if status is not None:
        if status not in STATUSES:
            raise FileError("The status must be active or archived.")
        sets.append("status = %(status)s")
        params["status"] = status
    if summary_md is not None and not sets:
        # A summary alone does not change the version. A person who edits the File gets no conflict.
        await set_summary(conn, file_id, summary_md)
    elif summary_md is not None:
        sets.append("summary_md = %(summary)s, summary_at = now(), summary_stale = false")
        params["summary"] = check_summary(summary_md)
    elif not actor.startswith("user:") and (body_md is not None or append_md):
        sets.append("summary_stale = true")
    if not sets:
        current = await get_file(conn, file_id)
        if current is None:
            raise FileNotFound(f"The File {file_id} does not exist.")
        if expected_version is not None and current["version"] != expected_version:
            raise VersionConflict(current)
        return int(current["version"])
    try:
        cur = await conn.execute(
            f"""
            UPDATE core.file
           SET {", ".join(sets)}, updated_by = %(actor)s, updated_at = now(), version = version + 1
         WHERE id = %(id)s AND deleted_at IS NULL
           AND (%(expected)s::int IS NULL OR version = %(expected)s::int)
        RETURNING version
            """,  # noqa: S608
            params,
        )
    except CheckViolation:
        raise FileError(f"The File text must have {MAX_BODY} characters or fewer.") from None
    row = await cur.fetchone()
    if row is None:
        current = await get_file(conn, file_id)
        if current is None:
            raise FileNotFound(f"The File {file_id} does not exist.")
        raise VersionConflict(current)
    return int(row[0])


# ---------------------------------------------------------------- executive summary (owner, 2026-11-18)


async def set_summary(conn: AsyncConnection, file_id: int, summary_md: str) -> None:
    """Write the executive summary of a File. The version and the text do not change."""
    cur = await conn.execute(
        "UPDATE core.file SET summary_md = %s, summary_at = now(), summary_stale = false"
        " WHERE id = %s AND deleted_at IS NULL",
        (check_summary(summary_md), file_id),
    )
    if cur.rowcount == 0:
        raise FileNotFound(f"The File {file_id} does not exist.")


async def mark_summary_stale(conn: AsyncConnection, file_id: int) -> None:
    """Ask the worker tick for a new executive summary of a File (a research run ended)."""
    await conn.execute(
        "UPDATE core.file SET summary_stale = true WHERE id = %s AND deleted_at IS NULL AND body_md <> ''",
        (file_id,),
    )


async def stale_summaries(conn: AsyncConnection, *, limit: int, quiet_s: int) -> list[int]:
    """Return the Files that need a new summary, oldest change first.

    A File with an active AiR run waits for the end of the run. A File that changed in the last quiet_s
    seconds waits too, so that a burst of AiF changes gives one summary.
    """
    cur = await conn.execute(
        """
        SELECT f.id FROM core.file f
         WHERE f.summary_stale AND f.deleted_at IS NULL
           AND f.updated_at < now() - make_interval(secs => %(quiet)s)
           AND NOT EXISTS (SELECT 1 FROM core.air_run r
                            WHERE r.file_id = f.id AND r.state IN ('queued', 'running'))
         ORDER BY f.updated_at
         LIMIT %(limit)s
        """,
        {"quiet": quiet_s, "limit": limit},
    )
    return [int(r[0]) for r in await cur.fetchall()]


async def delete_file(conn: AsyncConnection, file_id: int, *, actor: str) -> None:
    """Soft delete a File. Raise FileNotFound when it does not exist."""
    actor_user_id(actor)
    cur = await conn.execute(
        """
        UPDATE core.file SET deleted_at = now(), updated_by = %s, updated_at = now()
         WHERE id = %s AND deleted_at IS NULL
        """,
        (actor, file_id),
    )
    if cur.rowcount != 1:
        raise FileNotFound(f"The File {file_id} does not exist.")


async def mark_seen(conn: AsyncConnection, file_id: int, user_id: int) -> None:
    """Record that the person opened the File now."""
    await conn.execute(
        """
        INSERT INTO core.file_seen (file_id, user_id) VALUES (%s, %s)
        ON CONFLICT (file_id, user_id) DO UPDATE SET seen_at = now()
        """,
        (file_id, user_id),
    )


# ---------------------------------------------------------------- notes


async def notes(conn: AsyncConnection, file_id: int) -> list[dict[str, Any]]:
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        """
        SELECT author_user_id, body, updated_at FROM core.file_note
         WHERE file_id = %s ORDER BY author_user_id
        """,
        (file_id,),
    )
    return await cur.fetchall()


async def put_note(conn: AsyncConnection, file_id: int, user_id: int, body: str) -> Any:
    """Write the note of the person on the File. Return the change time."""
    if len(body) > MAX_NOTE:
        raise FileError(f"A note must have {MAX_NOTE} characters or fewer.")
    if await get_file(conn, file_id) is None:
        raise FileNotFound(f"The File {file_id} does not exist.")
    cur = await conn.execute(
        """
        INSERT INTO core.file_note (file_id, author_user_id, body) VALUES (%s, %s, %s)
        ON CONFLICT (file_id, author_user_id) DO UPDATE SET body = EXCLUDED.body, updated_at = now()
        RETURNING updated_at
        """,
        (file_id, user_id, body),
    )
    row = await cur.fetchone()
    assert row is not None
    return row[0]


# ---------------------------------------------------------------- note blocks (round 4)

_BLOCK_COLUMNS = "id, author_user_id, actor, seq, body, updated_at"


class NotYours(FileError):
    """A person may change only the note blocks of that person."""


async def note_blocks(conn: AsyncConnection, file_id: int) -> list[dict[str, Any]]:
    """Return the Notes of a File as ordered blocks."""
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        f"SELECT {_BLOCK_COLUMNS} FROM core.file_note_block WHERE file_id = %s ORDER BY seq, id",  # noqa: S608
        (file_id,),
    )
    return await cur.fetchall()


async def add_note_block(conn: AsyncConnection, file_id: int, user_id: int, body: str) -> dict[str, Any]:
    """Add a block of the person at the end of the Notes. Return the block."""
    if len(body) > MAX_NOTE:
        raise FileError(f"A note must have {MAX_NOTE} characters or fewer.")
    if await get_file(conn, file_id) is None:
        raise FileNotFound(f"The File {file_id} does not exist.")
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        f"""
        INSERT INTO core.file_note_block (file_id, author_user_id, actor, seq, body)
        VALUES (%(file)s, %(user)s, 'user',
                (SELECT coalesce(max(seq), -1) + 1 FROM core.file_note_block WHERE file_id = %(file)s),
                %(body)s)
        RETURNING {_BLOCK_COLUMNS}
        """,  # noqa: S608 - _BLOCK_COLUMNS is a module constant.
        {"file": file_id, "user": user_id, "body": body},
    )
    row = await cur.fetchone()
    assert row is not None
    return row


async def edit_note_block(
    conn: AsyncConnection, file_id: int, block_id: int, user_id: int, body: str
) -> dict[str, Any] | None:
    """Change a block of the person. An empty text deletes the block and returns None.

    Raise NotYours for a block of another author and FileNotFound for an unknown block.
    """
    if len(body) > MAX_NOTE:
        raise FileError(f"A note must have {MAX_NOTE} characters or fewer.")
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        "SELECT author_user_id FROM core.file_note_block WHERE id = %s AND file_id = %s FOR UPDATE",
        (block_id, file_id),
    )
    found = await cur.fetchone()
    if found is None:
        raise FileNotFound(f"The note block {block_id} does not exist.")
    if found["author_user_id"] != user_id:
        raise NotYours("This block belongs to another author. Add your text in a new block.")
    if not body.strip():
        await cur.execute("DELETE FROM core.file_note_block WHERE id = %s", (block_id,))
        return None
    await cur.execute(
        f"UPDATE core.file_note_block SET body = %s, updated_at = now() WHERE id = %s"  # noqa: S608
        f" RETURNING {_BLOCK_COLUMNS}",
        (body, block_id),
    )
    return await cur.fetchone()


# ---------------------------------------------------------------- review and comments

_REVIEW_COLUMNS = "id, file_id, state, reviewer_user_id, requested_by, note, created_at, done_at"


async def current_review(conn: AsyncConnection, file_id: int) -> dict[str, Any] | None:
    """Return the open review, else the newest review, else None."""
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        f"""
        SELECT {_REVIEW_COLUMNS} FROM core.file_review
         WHERE file_id = %s ORDER BY (state = 'open') DESC, id DESC LIMIT 1
        """,  # noqa: S608
        (file_id,),
    )
    return await cur.fetchone()


async def active_users(conn: AsyncConnection) -> list[dict[str, Any]]:
    """Return the persons that can log in: roles admin and member, not disabled."""
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        """
        SELECT id, display_name FROM auth.app_user
         WHERE role IN ('admin', 'member') AND disabled_at IS NULL
         ORDER BY id
        """
    )
    return await cur.fetchall()


async def request_review(
    conn: AsyncConnection, file_id: int, *, requested_by: int, reviewer_user_id: int, note: str | None = None
) -> dict[str, Any]:
    """Open a review of the File for the reviewer. Return the review."""
    if await get_file(conn, file_id) is None:
        raise FileNotFound(f"The File {file_id} does not exist.")
    if reviewer_user_id == requested_by:
        raise ReviewError(400, "Pick the other person as the reviewer.")
    if reviewer_user_id not in {u["id"] for u in await active_users(conn)}:
        raise ReviewError(400, "The reviewer is not a person of Scout.")
    note = (note or "").strip() or None
    if note is not None and len(note) > MAX_REVIEW_NOTE:
        raise ReviewError(400, f"The review note must have {MAX_REVIEW_NOTE} characters or fewer.")
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        f"""
        INSERT INTO core.file_review (file_id, requested_by, reviewer_user_id, note)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (file_id) WHERE state = 'open' DO NOTHING
        RETURNING {_REVIEW_COLUMNS}
        """,  # noqa: S608
        (file_id, requested_by, reviewer_user_id, note),
    )
    row = await cur.fetchone()
    if row is None:
        raise ReviewError(409, "The File already has an open review.")
    return row


async def finish_review(conn: AsyncConnection, file_id: int, *, user_id: int) -> dict[str, Any]:
    """Mark the open review done. Only the reviewer or the requester can do it. Return the review."""
    if await get_file(conn, file_id) is None:
        raise FileNotFound(f"The File {file_id} does not exist.")
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        f"""
        UPDATE core.file_review SET state = 'done', done_at = now()
         WHERE file_id = %s AND state = 'open' AND %s IN (reviewer_user_id, requested_by)
        RETURNING {_REVIEW_COLUMNS}
        """,  # noqa: S608
        (file_id, user_id),
    )
    row = await cur.fetchone()
    if row is None:
        if (review := await current_review(conn, file_id)) is not None and review["state"] == "open":
            raise ReviewError(403, "Only the reviewer or the requester can end the review.")
        raise ReviewError(409, "The File has no open review.")
    return row


async def comments(conn: AsyncConnection, file_id: int) -> list[dict[str, Any]]:
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        """
        SELECT id, review_id, author_user_id, body, created_at FROM core.file_comment
         WHERE file_id = %s ORDER BY created_at, id
        """,
        (file_id,),
    )
    return await cur.fetchall()


async def add_comment(conn: AsyncConnection, file_id: int, *, user_id: int, body: str) -> dict[str, Any]:
    """Add a comment. A comment during an open review gets the review id. Return the comment."""
    text = body.strip()
    if not 1 <= len(text) <= MAX_COMMENT:
        raise FileError(f"A comment must have 1 to {MAX_COMMENT} characters.")
    if await get_file(conn, file_id) is None:
        raise FileNotFound(f"The File {file_id} does not exist.")
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        """
        INSERT INTO core.file_comment (file_id, review_id, author_user_id, body)
        SELECT %(file)s, (SELECT id FROM core.file_review WHERE file_id = %(file)s AND state = 'open'),
               %(user)s, %(body)s
        RETURNING id, review_id, author_user_id, body, created_at
        """,
        {"file": file_id, "user": user_id, "body": text},
    )
    row = await cur.fetchone()
    assert row is not None
    return row


async def other_parties(conn: AsyncConnection, file_id: int, user_id: int) -> list[int]:
    """Return the persons to notify about a comment of the user.

    During an open review: the other person of the review. Else: owner and collaborators with access.
    """
    from scout.core import sharing

    review = await current_review(conn, file_id)
    if review is not None and review["state"] == "open":
        parties = {review["requested_by"], review["reviewer_user_id"]}
        if user_id in parties:
            return sorted(parties - {user_id})
    row = await get_file(conn, file_id)
    if row is not None and row.get("owner_user_id") is not None:
        recipients = await sharing.users_with_item_access(
            conn,
            item_type="file",
            item_id=file_id,
            owner_user_id=int(row["owner_user_id"]),
        )
        return sorted(recipients - {user_id})
    return [u["id"] for u in await active_users(conn) if u["id"] != user_id]


async def set_visited(conn: AsyncConnection, file_id: int, visited: bool) -> Any:
    """Mark a File as visited or not visited. Return visited_at after the change.

    visited True sets now() when the File has no visited_at. A File that has visited_at keeps it.
    visited False clears visited_at. Raise FileNotFound for a File that does not exist or is deleted.
    """
    cur = await conn.execute(
        """
        UPDATE core.file
           SET visited_at = CASE WHEN %(visited)s THEN coalesce(visited_at, now()) END
         WHERE id = %(id)s AND deleted_at IS NULL
        RETURNING visited_at
        """,
        {"id": file_id, "visited": bool(visited)},
    )
    row = await cur.fetchone()
    if row is None:
        raise FileNotFound(f"The File {file_id} does not exist.")
    return row[0]


# ---------------------------------------------------------------- live view of an AiR File

_REF_RE = re.compile(r"\[\[(listing|place|event):(\d{1,15})\]\]")
MAX_REFS = 400
_REF_SQL = {
    "listing": "SELECT id, concat_ws(', ', address_line, city) AS label FROM core.listing WHERE id = ANY(%s)",
    "place": "SELECT id, name AS label FROM core.place WHERE id = ANY(%s)",
    "event": "SELECT id, title AS label FROM core.event WHERE id = ANY(%s)",
}


async def body_refs(conn: AsyncConnection, body: str) -> list[dict[str, Any]]:
    """Return the record refs [{type, id, label}] of the chips in a File text, MAX_REFS or fewer.

    The view shows a chip as a link with this label. A chip of a record that does not exist gets no ref.
    """
    wanted: dict[str, list[int]] = {}
    count = 0
    for kind, raw in _REF_RE.findall(body or ""):
        ids = wanted.setdefault(kind, [])
        rid = int(raw)
        if rid not in ids and count < MAX_REFS:
            ids.append(rid)
            count += 1
    out: list[dict[str, Any]] = []
    for kind, ids in wanted.items():
        cur = conn.cursor(row_factory=dict_row)
        await cur.execute(_REF_SQL[kind], (ids,))
        out += [{"type": kind, "id": int(r["id"]), "label": r["label"] or None} for r in await cur.fetchall()]
    return out


async def live_run(conn: AsyncConnection, file_id: int) -> dict[str, Any] | None:
    """Return the newest AiR run that writes this File: {id, kind, state, progress:{done, total}}, or None."""
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        "SELECT id, kind, state, progress_done, progress_total FROM core.air_run"
        " WHERE file_id = %s ORDER BY id DESC LIMIT 1",
        (file_id,),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    return {
        "id": int(row["id"]),
        "kind": row["kind"],
        "state": row["state"],
        "progress": {"done": int(row["progress_done"]), "total": int(row["progress_total"])},
    }

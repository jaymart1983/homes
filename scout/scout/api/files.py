"""Files API (AIR-PLAN section 3.4): the Files drawer, notes, review and comments.

- GET    /api/files?q=&listing_id=&saved_area_id=&place_id=&area_id=&status=active
         Files with excerpt, current review and unread.
- POST   /api/files                                Create a File.
- GET    /api/files/{id}                           One File with notes, review and comments. Marks it seen.
- PATCH  /api/files/{id}                           Change title, text or status. 409 on a stale version.
                                                   {"visited": true|false} sets or clears visited_at.
                                                   A visited-only change needs no version.
- DELETE /api/files/{id}                           Soft delete.
- PUT    /api/files/{id}/notes/mine                The note of the person (old, round 3).
- POST   /api/files/{id}/notes/blocks              Add a Notes block of the person at the end (round 4).
- PUT    /api/files/{id}/notes/blocks/{block_id}   Change a block of the person. Empty text deletes it.
- POST   /api/files/{id}/review                    Flag the File for the other person. Notifies the reviewer.
- POST   /api/files/{id}/review/done               End the review. Notifies the other person.
- POST   /api/files/{id}/comments                  Add a comment. Notifies the other person.
- GET    /api/users                                The persons (roles admin and member).

Each request is one transaction of the app pool. A notification goes in the same transaction
(scout.notify.send). Each response goes through the output filter (E-8).
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictBool, model_validator

from scout import notify
from scout.api.output_filter import scrub
from scout.auth.deps import check_change, get_pools, require_user
from scout.auth.sessions import SessionInfo
from scout.core import files

router = APIRouter(prefix="/api", tags=["files"], dependencies=[Depends(require_user), Depends(check_change)])

FileId = Annotated[int, Path(ge=1, le=2**62)]
User = Annotated[SessionInfo, Depends(require_user)]
Kind = Literal["house", "neighborhood", "research", "note"]


class CreateBody(BaseModel):
    title: str = Field(min_length=1, max_length=files.MAX_TITLE)
    kind: Kind
    listing_id: int | None = Field(default=None, ge=1, le=2**62)
    saved_area_id: int | None = Field(default=None, ge=1, le=2**62)
    place_id: int | None = Field(default=None, ge=1, le=2**62)
    area_id: int | None = Field(default=None, ge=1, le=2**62)
    body_md: str = Field(default="", max_length=files.MAX_BODY)


class PatchBody(BaseModel):
    version: int | None = Field(default=None, ge=1)
    title: str | None = Field(default=None, min_length=1, max_length=files.MAX_TITLE)
    body_md: str | None = Field(default=None, max_length=files.MAX_BODY)
    status: Literal["active", "archived"] | None = None
    # True sets visited_at to now() when it is not set. False clears it. The version does not change.
    visited: StrictBool | None = None

    @model_validator(mode="after")
    def _version_for_text(self) -> PatchBody:
        if self.version is None and (self.visited is None or self.has_text_change()):
            raise ValueError("Send the version with a change of the title, the text or the status.")
        return self

    def has_text_change(self) -> bool:
        return self.title is not None or self.body_md is not None or self.status is not None


class NoteBody(BaseModel):
    body: str = Field(max_length=files.MAX_NOTE)


class ReviewBody(BaseModel):
    reviewer_user_id: int = Field(ge=1, le=2**31 - 1)
    note: str | None = Field(default=None, max_length=files.MAX_REVIEW_NOTE)


class CommentBody(BaseModel):
    body: str = Field(min_length=1, max_length=files.MAX_COMMENT)


def _out(value: Any) -> Any:
    return scrub(jsonable_encoder(value))


def _actor(session: SessionInfo) -> str:
    return f"user:{session.user_id}"


def _link(file_id: int) -> str:
    return f"/?file={file_id}"


def _error(exc: Exception) -> HTTPException:
    if isinstance(exc, files.FileNotFound):
        return HTTPException(status.HTTP_404_NOT_FOUND, "The File does not exist.")
    if isinstance(exc, files.ReviewError):
        return HTTPException(exc.status, str(exc))
    return HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))


async def _names(conn: Any) -> dict[int, str]:
    return {u["id"]: u["display_name"] for u in await files.active_users(conn)}


def _actor_name(actor: str | None, names: dict[int, str]) -> str | None:
    if not actor:
        return None
    if actor == "air":
        return "AiR"
    if actor.startswith("user:") and actor[5:].isdigit():
        return names.get(int(actor[5:]))
    return None


def _file_out(row: dict[str, Any], names: dict[int, str]) -> dict[str, Any]:
    return {**row, "updated_by_name": _actor_name(row.get("updated_by"), names)}


def _review_out(review: dict[str, Any] | None) -> dict[str, Any] | None:
    if review is None:
        return None
    keys = ("id", "state", "reviewer_user_id", "requested_by", "note", "created_at", "done_at")
    return {k: review[k] for k in keys}


# ---------------------------------------------------------------- Files


@router.get("/files")
async def list_files(
    request: Request,
    user: User,
    q: Annotated[str | None, Query(max_length=200)] = None,
    listing_id: Annotated[int | None, Query(ge=1, le=2**62)] = None,
    saved_area_id: Annotated[int | None, Query(ge=1, le=2**62)] = None,
    place_id: Annotated[int | None, Query(ge=1, le=2**62)] = None,
    area_id: Annotated[int | None, Query(ge=1, le=2**62)] = None,
    file_status: Annotated[Literal["active", "archived", "all"], Query(alias="status")] = "active",
) -> Any:
    """List the Files, newest change first."""
    async with get_pools(request).app.connection() as conn:
        rows = await files.list_files(
            conn,
            q=q,
            limit=200,
            listing_id=listing_id,
            status=None if file_status == "all" else file_status,
            user_id=user.user_id,
            saved_area_id=saved_area_id,
            place_id=place_id,
            area_id=area_id,
        )
    return _out({"files": rows})


@router.post("/files", status_code=status.HTTP_201_CREATED)
async def create_file(body: CreateBody, request: Request, user: User) -> Any:
    """Create a File."""
    async with get_pools(request).app.connection() as conn:
        try:
            file_id = await files.create_file(
                conn,
                title=body.title,
                kind=body.kind,
                body_md=body.body_md,
                actor=_actor(user),
                listing_id=body.listing_id,
                saved_area_id=body.saved_area_id,
                place_id=body.place_id,
                area_id=body.area_id,
            )
        except files.FileError as exc:
            raise _error(exc) from None
        await files.mark_seen(conn, file_id, user.user_id)
        row = await files.get_file(conn, file_id)
        names = await _names(conn)
    assert row is not None
    return _out({"file": _file_out(row, names)})


@router.get("/files/{file_id}")
async def get_file(file_id: FileId, request: Request, user: User) -> Any:
    """Return one File with the notes, the current review and the comments. Mark the File seen."""
    async with get_pools(request).app.connection() as conn:
        row = await files.get_file(conn, file_id)
        if row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "The File does not exist.")
        names = await _names(conn)
        result = {
            "file": _file_out(row, names),
            "notes": await files.notes(conn, file_id),
            "note_blocks": await files.note_blocks(conn, file_id),
            "review": _review_out(await files.current_review(conn, file_id)),
            "comments": await files.comments(conn, file_id),
            "refs": await files.body_refs(conn, row.get("body_md") or ""),
            "run": await files.live_run(conn, file_id),
        }
        await files.mark_seen(conn, file_id, user.user_id)
        # Opening the File reads its notifications.
        await conn.execute(
            "UPDATE ops.notification SET read_at = now()"
            " WHERE user_id = %s AND link = %s AND read_at IS NULL",
            (user.user_id, _link(file_id)),
        )
    return _out(result)


@router.get("/files/{file_id}/live")
async def get_file_live(
    file_id: FileId, request: Request, since: Annotated[int, Query(ge=0, le=2**31 - 1)] = 0
) -> Any:
    """Return the AiR run of a File and the text when its version is newer than `since`.

    The File view polls this while AiR writes the File. It marks nothing seen.
    """
    async with get_pools(request).app.connection() as conn:
        row = await files.get_file(conn, file_id)
        if row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "The File does not exist.")
        version = int(row["version"])
        changed = version > since
        result = {
            "version": version,
            "title": row["title"],
            "body_md": row.get("body_md") if changed else None,
            "refs": await files.body_refs(conn, row.get("body_md") or "") if changed else None,
            "run": await files.live_run(conn, file_id),
            "summary_md": row.get("summary_md") or "",
            "summary_at": row.get("summary_at"),
        }
    return _out(result)


@router.patch("/files/{file_id}")
async def patch_file(file_id: FileId, body: PatchBody, request: Request, user: User) -> Any:
    """Change the title, the text, the status or the visited flag. A stale version gives 409 with the text.

    A visited-only change needs no version and does not change the version.
    """
    conflict: dict[str, Any] | None = None
    async with get_pools(request).app.connection() as conn:
        try:
            if body.has_text_change() or body.visited is None:
                await files.update_file(
                    conn,
                    file_id,
                    actor=_actor(user),
                    title=body.title,
                    body_md=body.body_md,
                    status=body.status,
                    expected_version=body.version,
                )
            if body.visited is not None:
                await files.set_visited(conn, file_id, body.visited)
        except files.VersionConflict as exc:
            names = await _names(conn)
            current = exc.current
            conflict = {
                "version": current["version"],
                "title": current["title"],
                "body_md": current["body_md"],
                "status": current["status"],
                "updated_by": current["updated_by"],
                "updated_by_name": _actor_name(current["updated_by"], names),
                "updated_at": current["updated_at"],
                "detail": "Another person changed the File.",
            }
        except (files.FileError, files.FileNotFound) as exc:
            raise _error(exc) from None
        else:
            await files.mark_seen(conn, file_id, user.user_id)
            cur = await conn.execute(
                "SELECT version, updated_at, visited_at FROM core.file WHERE id = %s", (file_id,)
            )
            stamp = await cur.fetchone()
    if conflict is not None:
        return JSONResponse(_out(conflict), status_code=status.HTTP_409_CONFLICT)
    assert stamp is not None
    return _out({"version": stamp[0], "updated_at": stamp[1], "visited_at": stamp[2]})


@router.delete("/files/{file_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_file(file_id: FileId, request: Request, user: User) -> Response:
    """Soft delete a File."""
    async with get_pools(request).app.connection() as conn:
        try:
            await files.delete_file(conn, file_id, actor=_actor(user))
        except files.FileNotFound as exc:
            raise _error(exc) from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put("/files/{file_id}/notes/mine")
async def put_note(file_id: FileId, body: NoteBody, request: Request, user: User) -> Any:
    """Write the note of the person. One note for each person and File."""
    async with get_pools(request).app.connection() as conn:
        try:
            stamp = await files.put_note(conn, file_id, user.user_id, body.body)
        except (files.FileError, files.FileNotFound) as exc:
            raise _error(exc) from None
        await files.mark_seen(conn, file_id, user.user_id)
    return _out({"updated_at": stamp})


@router.post("/files/{file_id}/notes/blocks", status_code=status.HTTP_201_CREATED)
async def add_note_block(file_id: FileId, body: NoteBody, request: Request, user: User) -> Any:
    """Add a block of the person at the end of the Notes (round 4)."""
    async with get_pools(request).app.connection() as conn:
        try:
            block = await files.add_note_block(conn, file_id, user.user_id, body.body)
        except (files.FileError, files.FileNotFound) as exc:
            raise _error(exc) from None
        await files.mark_seen(conn, file_id, user.user_id)
    return _out({"block": block})


@router.put("/files/{file_id}/notes/blocks/{block_id}")
async def put_note_block(
    file_id: FileId, block_id: Annotated[int, Path(ge=1)], body: NoteBody, request: Request, user: User
) -> Any:
    """Change a block of the person. An empty text deletes it. A block of another author gives 403."""
    async with get_pools(request).app.connection() as conn:
        try:
            async with conn.transaction():
                block = await files.edit_note_block(conn, file_id, block_id, user.user_id, body.body)
        except files.NotYours as exc:
            raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from None
        except (files.FileError, files.FileNotFound) as exc:
            raise _error(exc) from None
        await files.mark_seen(conn, file_id, user.user_id)
    return _out({"block": block})


# ---------------------------------------------------------------- review and comments


@router.post("/files/{file_id}/review", status_code=status.HTTP_201_CREATED)
async def request_review(file_id: FileId, body: ReviewBody, request: Request, user: User) -> Any:
    """Flag the File for review by the other person. Notify the reviewer."""
    async with get_pools(request).app.connection() as conn:
        try:
            review = await files.request_review(
                conn,
                file_id,
                requested_by=user.user_id,
                reviewer_user_id=body.reviewer_user_id,
                note=body.note,
            )
        except (files.FileNotFound, files.ReviewError) as exc:
            raise _error(exc) from None
        row = await files.get_file(conn, file_id)
        assert row is not None
        who = user.display_name or "The other person"
        await notify.send(
            conn,
            user_id=body.reviewer_user_id,
            kind="file.review_requested",
            title=f"Review: {row['title']}",
            body=review["note"] or f"{who} asks you to review this File.",
            link=_link(file_id),
            dedupe_key=f"file.review_requested:{review['id']}",
        )
    return _out({"review": _review_out(review)})


@router.post("/files/{file_id}/review/done")
async def finish_review(file_id: FileId, request: Request, user: User) -> Any:
    """End the open review. Notify the other person of the review."""
    async with get_pools(request).app.connection() as conn:
        try:
            review = await files.finish_review(conn, file_id, user_id=user.user_id)
        except (files.FileNotFound, files.ReviewError) as exc:
            raise _error(exc) from None
        row = await files.get_file(conn, file_id)
        assert row is not None
        reviewer, requester = review["reviewer_user_id"], review["requested_by"]
        other = requester if user.user_id == reviewer else reviewer
        if other != user.user_id:
            who = user.display_name or "The other person"
            await notify.send(
                conn,
                user_id=other,
                kind="file.review_done",
                title=f"Reviewed: {row['title']}",
                body=f"{who} marked the review done.",
                link=_link(file_id),
                dedupe_key=f"file.review_done:{review['id']}",
            )
    return _out({"review": _review_out(review)})


@router.post("/files/{file_id}/comments", status_code=status.HTTP_201_CREATED)
async def add_comment(file_id: FileId, body: CommentBody, request: Request, user: User) -> Any:
    """Add a comment. Notify the other person."""
    async with get_pools(request).app.connection() as conn:
        try:
            comment = await files.add_comment(conn, file_id, user_id=user.user_id, body=body.body)
        except (files.FileError, files.FileNotFound) as exc:
            raise _error(exc) from None
        row = await files.get_file(conn, file_id)
        assert row is not None
        who = user.display_name or "The other person"
        for other in await files.other_parties(conn, file_id, user.user_id):
            await notify.send(
                conn,
                user_id=other,
                kind="file.comment",
                title=f"{who} on {row['title']}",
                body=comment["body"],
                link=_link(file_id),
                dedupe_key=f"file.comment:{comment['id']}:{other}",
            )
        await files.mark_seen(conn, file_id, user.user_id)
    return _out({"comment": comment})


@router.get("/users")
async def list_users(request: Request) -> Any:
    """Return the persons that can review a File: roles admin and member."""
    async with get_pools(request).app.connection() as conn:
        users = await files.active_users(conn)
    return _out({"users": users})

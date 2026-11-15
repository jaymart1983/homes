"""Plan API: the Scouting plan notes for the Plan tab, the map layer and the panels (work package CH-9).

Design: subsystem-shared-chat.md sections 7.3 and 7.4, PLAN.md sections 9.2 and 9.3.

- GET  /api/plan/meta                    Topics, persons, clients, kinds and stances for the filters.
- GET  /api/plan/notes                   Notes, newest first, with the filters of section 7.3.
- GET  /api/plan/notes/{id}              One note with its full pinned text.
- POST /api/plan/notes                   Add a typed note (origin typed, client ui).
- POST /api/plan/notes/{id}/replace      Replace an own note. The old note becomes superseded.
- POST /api/plan/notes/{id}/archive      Archive any active note.
- POST /api/plan/notes/{id}/restore      Undo an archive.
- GET  /api/plan/disagreements           Pairs of opposite stances on the same link.
- GET  /api/plan/notes.geojson           The "Plan notes" map layer.
- GET  /api/plan/context                 Context notes for a listing, place, event or area.
- POST /api/plan/pins                    Pin a chat message (CH-2): one note with origin pinned_message.

Rules:
- Each route needs a full session of a person (role admin or member). An agent session gets 403.
- The server sets the person, the client (ui) and the origin (typed). The request cannot set them.
- The CH-0 service (scout.core.plan_notes) writes each change and its ops.audit_log row.
- Each response goes through the output filter (E-8). Note text is data. The web app shows it as text.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response, status
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field

from scout.api.output_filter import scrub
from scout.api.read import GEOJSON_MEDIA_TYPE, etag_response
from scout.auth.deps import check_change, get_pools, require_user
from scout.auth.sessions import SessionInfo
from scout.core import plan_context as pc
from scout.core import plan_map
from scout.core import plan_notes as pn
from scout.core.chat import threads as th

PERSON_ROLES = ("admin", "member")
# The panel shows more notes than an MCP result. The context function still ranks them (design value).
PANEL_MAX_BYTES = 32000
# state=archived reads 50 notes for each read. This limit stops the scan after 2,500 notes.
ARCHIVED_MAX_READS = 50

_STATUS = {
    "invalid": status.HTTP_400_BAD_REQUEST,
    "unknown_topic": status.HTTP_400_BAD_REQUEST,
    "link_not_found": status.HTTP_400_BAD_REQUEST,
    "link_unclear": status.HTTP_400_BAD_REQUEST,
    "too_many_links": status.HTTP_400_BAD_REQUEST,
    "area_not_found": status.HTTP_400_BAD_REQUEST,
    "not_author": status.HTTP_403_FORBIDDEN,
    "note_not_found": status.HTTP_404_NOT_FOUND,
    "not_active": status.HTTP_409_CONFLICT,
    "immutable": status.HTTP_409_CONFLICT,
    "daily_limit": status.HTTP_429_TOO_MANY_REQUESTS,
    # Pin codes of the chat service (CH-2).
    "message_not_found": status.HTTP_404_NOT_FOUND,
    "message_hidden": status.HTTP_409_CONFLICT,
    "message_not_done": status.HTTP_409_CONFLICT,
    "not_pinnable": status.HTTP_409_CONFLICT,
}


async def require_person(session: Annotated[SessionInfo, Depends(require_user)]) -> SessionInfo:
    """Return the session of a person. An agent user cannot read or write the Scouting plan (section 9.3)."""
    if session.role not in PERSON_ROLES:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the two persons can use the Scouting plan.")
    return session


router = APIRouter(
    prefix="/api/plan",
    tags=["plan"],
    dependencies=[Depends(require_person), Depends(check_change)],
)

Person = Annotated[SessionInfo, Depends(require_person)]


def error_status(exc: pn.PlanNoteError | th.ChatError) -> int:
    """Return the HTTP status for a refused note change."""
    return _STATUS.get(exc.code, status.HTTP_400_BAD_REQUEST)


def _http(exc: pn.PlanNoteError | th.ChatError) -> HTTPException:
    # The web app shows detail as text. The stable code goes in a header.
    return HTTPException(error_status(exc), exc.message, headers={"X-Scout-Error": exc.code})


def _out(value: Any) -> Any:
    return scrub(jsonable_encoder(value))


def _actor(session: SessionInfo) -> pn.Actor:
    return pn.Actor(user_id=session.user_id, client="ui", ai=False, channel="ui")


async def _decorate(conn: Any, notes: list[dict[str, Any]], viewer_id: int) -> list[dict[str, Any]]:
    """Add the fields of a Plan card: the client label, the local date, the pin point and can_replace."""
    points = await plan_map.map_points(conn, [int(n["note_id"]) for n in notes])
    for n in notes:
        n["client_label"] = pn.client_label(n["client"])
        n["date"] = pn.local_day(datetime.fromisoformat(n["created_at"])).isoformat()
        n["can_replace"] = n["author_user_id"] == viewer_id and n["status"] == "active"
        n["map_point"] = points.get(int(n["note_id"]))
    return notes


# Reads ------------------------------------------------------------------------------------------


@router.get("/meta")
async def meta(request: Request, session: Person) -> dict:
    """Return the values of the Plan filters and the viewer id."""
    async with get_pools(request).app.connection() as conn:
        topics = await pn.fetch_dicts(conn, "SELECT key, label FROM core.note_topic ORDER BY sort, key", ())
        persons = await pn.fetch_dicts(
            conn, "SELECT id, display_name, active FROM core.plan_person ORDER BY id", ()
        )
        used = await pn.fetch_dicts(
            conn, "SELECT DISTINCT client FROM core.scouting_note ORDER BY client", ()
        )
    clients = sorted({*pn.CLIENT_LABELS, *(r["client"] for r in used)})
    return _out(
        {
            "viewer_id": session.user_id,
            "topics": topics,
            "persons": persons,
            "clients": [{"key": c, "label": pn.client_label(c)} for c in clients],
            "kinds": list(pn.KINDS),
            "stances": list(pn.STANCES),
            "subject_kinds": list(pn.SUBJECT_KINDS),
        }
    )


@router.get("/notes")
async def list_notes(
    request: Request,
    session: Person,
    text: Annotated[str | None, Query(max_length=200)] = None,
    topic: Annotated[list[str] | None, Query()] = None,
    author: Annotated[str | None, Query(pattern=r"^(me|other|both|[1-9][0-9]{0,9})$")] = None,
    client: Annotated[str | None, Query(pattern=r"^[a-z][a-z0-9_]{1,31}$")] = None,
    stance: Annotated[Literal["likes", "dislikes", "mixed", "neutral"] | None, Query()] = None,
    kind: Annotated[str | None, Query(pattern=r"^[a-z_]{1,32}$")] = None,
    area: Annotated[int | None, Query(ge=1)] = None,
    entity_type: Annotated[Literal["area", "listing", "place", "event"] | None, Query()] = None,
    entity_id: Annotated[int | None, Query(ge=1)] = None,
    state: Annotated[Literal["active", "archived", "all"], Query()] = "active",
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=pn.PAGE_LIMIT)] = pn.PAGE_LIMIT,
) -> dict:
    """Return notes, newest first. Each filter narrows the list. state=archived shows archived notes only."""
    if topic and (len(topic) > 10 or any(t not in pn.TOPIC_KEYS for t in topic)):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Give 10 or fewer topics. Each must be a topic key.")
    if kind is not None and kind not in pn.KINDS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"The kind must be one of: {', '.join(pn.KINDS)}.")
    if (entity_type is None) != (entity_id is None):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Give entity_type and entity_id together.")
    filters: dict[str, Any] = {
        "text": text,
        "topics": topic or (),
        "author": author,
        "client": client,
        "stance": stance,
        "kind": kind,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "area": area,
        "include_archived": state in ("archived", "all"),
    }
    async with get_pools(request).app.connection() as conn:
        try:
            if state == "archived":
                notes, next_cursor = await _archived_page(conn, session.user_id, filters, cursor, limit)
            else:
                result = await pn.search_notes(conn, session.user_id, cursor=cursor, limit=limit, **filters)
                notes, next_cursor = result["notes"], result["next_cursor"]
        except pn.PlanNoteError as exc:
            raise _http(exc) from None
        notes = await _decorate(conn, notes, session.user_id)
    return _out({"notes": notes, "next_cursor": next_cursor})


async def _archived_page(
    conn: Any, viewer_id: int, filters: dict[str, Any], cursor: str | None, limit: int
) -> tuple[list[dict[str, Any]], str | None]:
    """Return one page of archived notes only, and the cursor after the last note of the page.

    The search returns active and archived notes. This function reads more pages until it has
    `limit` archived notes or the search has no more rows. Then the page is full, also when many
    active notes are newer than the archived notes.
    """
    found: list[dict[str, Any]] = []
    for _ in range(ARCHIVED_MAX_READS):
        result = await pn.search_notes(conn, viewer_id, cursor=cursor, limit=pn.PAGE_LIMIT, **filters)
        for n in result["notes"]:
            if n["status"] != "archived":
                continue
            found.append(n)
            if len(found) == limit:
                # The next page starts after this note. A later note of this read comes again.
                last = datetime.fromisoformat(n["created_at"])
                return found, pn._encode_cursor(last, int(n["note_id"]))
        cursor = result["next_cursor"]
        if cursor is None:
            return found, None
    # The read limit stops a very long scan. The cursor lets the web app load the next page.
    return found, cursor


@router.get("/notes.geojson")
async def notes_geojson(request: Request) -> Response:
    """Return the "Plan notes" map layer: one pin for each active note with a point or a link."""
    async with get_pools(request).app.connection() as conn:
        payload = await plan_map.pins_geojson(conn)
    return etag_response(request, payload, GEOJSON_MEDIA_TYPE)


@router.get("/notes/{note_id}")
async def one_note(request: Request, session: Person, note_id: Annotated[int, Path(ge=1)]) -> dict:
    """Return one note with its full pinned text. A superseded or archived note is also returned."""
    async with get_pools(request).app.connection() as conn:
        note = await pn.get_note(conn, note_id)
        if note is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"The note {note_id} does not exist.")
        await _decorate(conn, [note], session.user_id)
    return _out({"note": note})


@router.get("/disagreements")
async def disagreements(request: Request, session: Person) -> dict:
    """Return the pairs of opposite stances (likes and dislikes) of two persons on the same link."""
    async with get_pools(request).app.connection() as conn:
        result = await plan_map.disagreements(conn)
        notes = await _decorate(conn, list(result["notes"].values()), session.user_id)
    return _out({"disagreements": result["disagreements"], "notes": notes})


@router.get("/context")
async def context(
    request: Request,
    session: Person,
    listing: Annotated[int | None, Query(ge=1)] = None,
    place: Annotated[int | None, Query(ge=1)] = None,
    event: Annotated[int | None, Query(ge=1)] = None,
    area: Annotated[int | None, Query(ge=1)] = None,
) -> dict:
    """Return the Plan section of a panel: the notes of the context function for one record."""
    given = {k: v for k, v in (("listing", listing), ("place", place), ("event", event), ("area", area)) if v}
    if len(given) != 1:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Give exactly one of listing, place, event or area.")
    async with get_pools(request).app.connection() as conn:
        try:
            result = await pc.get_context(conn, session.user_id, max_bytes=PANEL_MAX_BYTES, **given)
        except pn.PlanNoteError as exc:
            raise _http(exc) from None
    for key in ("notes_from_other_person", "notes_from_you", "household_criteria"):
        for item in result.get(key, []):
            item["client_label"] = pn.client_label(item["client"])
    return _out(result)


# Writes -----------------------------------------------------------------------------------------


class LinkIn(BaseModel):
    type: Literal["area", "listing", "place", "event"]
    id: int = Field(ge=1)


class PointIn(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)


class NoteIn(BaseModel):
    """The fields of a typed note. The server sets the person, the client and the origin."""

    title: str = Field(min_length=1, max_length=120)
    body: str = Field(default="", max_length=1000)
    kind: Literal["opinion", "fact", "decision", "question", "criterion"] = "opinion"
    stance: Literal["likes", "dislikes", "mixed", "neutral"] | None = None
    topics: list[str] = Field(default_factory=list, max_length=10)
    links: list[LinkIn] = Field(default_factory=list, max_length=pn.MAX_LINKS)
    subject_kind: Literal["school", "street", "employer", "other"] | None = None
    subject_name: str | None = Field(default=None, max_length=120)
    point: PointIn | None = None

    def to_input(self, replaces: int | None = None) -> pn.NoteInput:
        subject = self.subject_name.strip() if self.subject_name and self.subject_name.strip() else None
        return pn.NoteInput(
            title=self.title,
            body=self.body,
            kind=self.kind,
            stance=self.stance,
            topics=self.topics,
            links=[pn.LinkRef(lk.type, id=lk.id) for lk in self.links],
            subject_kind=self.subject_kind if subject else None,
            subject_name=subject,
            point=(self.point.lat, self.point.lon) if self.point else None,
            replaces_note_id=replaces,
        )


async def _save(request: Request, session: SessionInfo, note: pn.NoteInput, route: str) -> dict:
    async with get_pools(request).app.connection() as conn:
        try:
            res = await pn.create_note(conn, _actor(session), note, route=route, check_duplicate=False)
        except pn.PlanNoteError as exc:
            raise _http(exc) from None
        assert res.note_id is not None
        saved = await pn.get_note(conn, res.note_id)
        assert saved is not None
        await _decorate(conn, [saved], session.user_id)
    return _out({"status": res.status, "note": saved, "summary_line": res.summary_line})


@router.post("/notes", status_code=status.HTTP_201_CREATED)
async def add_note(request: Request, session: Person, body: NoteIn) -> dict:
    """Add a typed note. The person is the session user. The client is ui. The origin is typed."""
    return await _save(request, session, body.to_input(), "POST /api/plan/notes")


@router.post("/notes/{note_id}/replace", status_code=status.HTTP_201_CREATED)
async def replace_note(
    request: Request, session: Person, body: NoteIn, note_id: Annotated[int, Path(ge=1)]
) -> dict:
    """Replace an own active note with a new note. A note of the other person gives 403.

    The form has no point and no sources. The new note keeps the point and the sources of the old note
    when the request has no point. create_note also keeps the old links when the request has no link.
    """
    note = body.to_input(note_id)
    async with get_pools(request).app.connection() as conn:
        old = await pn.get_note(conn, note_id)
    if old is not None:
        if note.point is None and old.get("point"):
            note.point = (float(old["point"]["lat"]), float(old["point"]["lon"]))
        note.sources = list(old.get("sources") or [])
    return await _save(request, session, note, "POST /api/plan/notes/{id}/replace")


async def _status_change(request: Request, session: SessionInfo, note_id: int, archive: bool) -> dict:
    route = f"POST /api/plan/notes/{{id}}/{'archive' if archive else 'restore'}"
    async with get_pools(request).app.connection() as conn:
        try:
            if archive:
                await pn.archive_note(conn, _actor(session), note_id, route=route)
            else:
                await pn.restore_note(conn, _actor(session), note_id, route=route)
        except pn.PlanNoteError as exc:
            raise _http(exc) from None
        note = await pn.get_note(conn, note_id)
        assert note is not None
        await _decorate(conn, [note], session.user_id)
    return _out({"note": note})


@router.post("/notes/{note_id}/archive")
async def archive(request: Request, session: Person, note_id: Annotated[int, Path(ge=1)]) -> dict:
    """Archive an active note. A person can archive any note (section 5.2 rule 4). Restore undoes it."""
    return await _status_change(request, session, note_id, archive=True)


@router.post("/notes/{note_id}/restore")
async def restore(request: Request, session: Person, note_id: Annotated[int, Path(ge=1)]) -> dict:
    """Undo an archive. The note becomes active again."""
    return await _status_change(request, session, note_id, archive=False)


# Pins (CH-2) ------------------------------------------------------------------------------------


class PinIn(BaseModel):
    """The pin sheet (subsystem-shared-chat.md 7.2). Empty fields take the values of the message.

    title None: the first line of the message, cut to 120 characters. links None: the chips of the message.
    """

    message_id: int = Field(ge=1)
    title: str | None = Field(default=None, max_length=120)
    body: str = Field(default="", max_length=1000)
    kind: Literal["opinion", "fact", "decision", "question", "criterion"] = "opinion"
    stance: Literal["likes", "dislikes", "mixed", "neutral"] | None = None
    topics: list[str] = Field(default_factory=list, max_length=10)
    links: list[LinkIn] | None = Field(default=None, max_length=pn.MAX_LINKS)


@router.post("/pins", status_code=status.HTTP_201_CREATED)
async def pin_message(request: Request, session: Person, body: PinIn) -> dict:
    """Pin a chat message. The person of the session is the author. The message text is the pinned text."""
    links = [pn.LinkRef(lk.type, id=lk.id) for lk in body.links] if body.links is not None else None
    async with get_pools(request).app.connection() as conn:
        try:
            res = await th.pin_message(
                conn,
                session.user_id,
                body.message_id,
                title=body.title,
                body=body.body,
                kind=body.kind,
                stance=body.stance,
                topics=body.topics,
                links=links,
                route="POST /api/plan/pins",
            )
        except (th.ChatError, pn.PlanNoteError) as exc:
            raise _http(exc) from None
        assert res.note_id is not None
        saved = await pn.get_note(conn, res.note_id)
        assert saved is not None
        await _decorate(conn, [saved], session.user_id)
    return _out({"status": res.status, "note": saved, "summary_line": res.summary_line})

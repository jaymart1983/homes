"""Read routes for the deep link views of the web app (PLAN.md section 7.5, work package DL-01).

The web app routes each URL form of scout.core.links. Most forms open a view that exists:
/l/<id> the map with the listing panel, /n/<id> the Plan page with the note, /a/<slug> and /map the map.
Three forms need a small read route:

- GET /api/links/place/{id}       One place. on_map tells the web app that the map layer shows it.
- GET /api/links/event/{id}       One event (phase 2 has no event layer, so the link page shows it).
- GET /api/links/submission/{id}  One send_to_scout submission with its state and item results.

Rules:
- Each route needs a full session of a person (admin or member). An agent user gets 403.
- Each response uses an explicit field list. No route returns a source URL, an image URL or a description.
- Each response goes through the output filter (E-8).
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Request, status
from fastapi.encoders import jsonable_encoder
from psycopg.rows import dict_row

from scout.api.output_filter import scrub
from scout.auth.deps import check_change, get_pools, require_user
from scout.auth.sessions import SessionInfo

PERSON_ROLES = ("admin", "member")
# The rule of the campground layer of the map (scout.api.read.places_geojson with category=campground).
MAP_PLACE_CATEGORY = "campground"


async def require_person(session: Annotated[SessionInfo, Depends(require_user)]) -> SessionInfo:
    """Return the session of a person. Raise 403 for another role."""
    if session.role not in PERSON_ROLES:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the two persons can open Scout links.")
    return session


router = APIRouter(
    prefix="/api/links",
    tags=["links"],
    dependencies=[Depends(require_person), Depends(check_change)],
)

RecordId = Annotated[int, Path(ge=1, le=9_007_199_254_740_991)]


def _out(payload: Any) -> Any:
    return scrub(jsonable_encoder(payload))


def _not_found(kind: str, record_id: int) -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, f"The {kind} {record_id} does not exist.")


@router.get("/place/{place_id}")
async def place(request: Request, place_id: RecordId) -> dict:
    """Return one place with its point. on_map is true when the map layer of phase 2 shows the place."""
    async with get_pools(request).app.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT p.id, p.name, p.category, p.status, p.address_line, p.city, p.state, p.review_state,
                   ST_Y(p.geom::geometry) AS lat, ST_X(p.geom::geometry) AS lon,
                   (p.hidden_at IS NOT NULL) AS hidden,
                   (p.hidden_at IS NULL AND p.duplicate_of IS NULL AND p.review_state = 'accepted'
                    AND p.geom IS NOT NULL AND p.category = %(category)s) AS on_map
              FROM core.place p
             WHERE p.id = %(id)s
            """,
            {"id": place_id, "category": MAP_PLACE_CATEGORY},
        )
        row = await cur.fetchone()
    if row is None:
        raise _not_found("place", place_id)
    return _out({"place": row})


@router.get("/event/{event_id}")
async def event(request: Request, event_id: RecordId) -> dict:
    """Return one event with its time, venue and point."""
    async with get_pools(request).app.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT e.id, e.title, e.category, e.starts_at, e.ends_at, e.all_day, e.tz, e.status,
                   e.review_state, e.venue_text, e.venue_place_id, v.name AS venue_name,
                   a.name AS city_area_name,
                   ST_Y(coalesce(e.geom, v.geom)::geometry) AS lat,
                   ST_X(coalesce(e.geom, v.geom)::geometry) AS lon,
                   (e.hidden_at IS NOT NULL) AS hidden,
                   (e.created_by LIKE 'ai:%%') AS ai_added
              FROM core.event e
              LEFT JOIN core.place v ON v.id = e.venue_place_id
              LEFT JOIN core.area a ON a.id = e.city_area_id
             WHERE e.id = %s
            """,
            (event_id,),
        )
        row = await cur.fetchone()
    if row is None:
        raise _not_found("event", event_id)
    return _out({"event": row})


@router.get("/submission/{submission_id}")
async def submission(request: Request, submission_id: RecordId) -> dict:
    """Return one submission: person, AI client, state, item results and the notes that it gave.

    Both persons can open each submission. The Scouting plan is shared (PLAN.md section 7.4 item 6).
    The text that the AI client sent is in untrusted_summary. The web app shows it as plain text.
    """
    async with get_pools(request).app.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT s.id, s.client, s.state, s.outcome_code, s.kind_hint, s.created_at, s.processed_at,
                   s.author_user_id, u.display_name AS author_name,
                   s.untrusted_text AS untrusted_summary,
                   jsonb_array_length(s.sources) AS source_count
              FROM core.submission s
              JOIN auth.app_user u ON u.id = s.author_user_id
             WHERE s.id = %s
            """,
            (submission_id,),
        )
        row = await cur.fetchone()
        if row is None:
            raise _not_found("submission", submission_id)
        await cur.execute(
            """
            SELECT i.seq, i.action, i.decision, i.result, i.target_type, i.target_id, i.review_item_id,
                   r.state AS review_state
              FROM core.submission_item i
              LEFT JOIN ops.review_item r ON r.id = i.review_item_id
             WHERE i.submission_id = %s
             ORDER BY i.seq
            """,
            (submission_id,),
        )
        items = await cur.fetchall()
        await cur.execute(
            "SELECT n.id, n.kind, n.title FROM core.scouting_note n WHERE n.submission_id = %s ORDER BY n.id",
            (submission_id,),
        )
        notes = await cur.fetchall()
    return _out({"submission": {**row, "items": items, "notes": notes}})

"""Read tools list_marks and get_submission_status (PLAN.md sections 7.2 and 4.4). Work package MCP-02.

list_marks with a point returns only the marked records inside the radius. A record with no point (for
example a news item) is not in a result with a location. An area mark is in the result when the area
touches the circle, or when the area is the given area or lies inside it.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from psycopg.rows import dict_row
from pydantic import Field

from scout.core import links
from scout.mcp.tools.base import (
    LOCATION_IGNORED,
    Call,
    CursorArg,
    LimitArg,
    LocationArg,
    Page,
    PhotosArg,
    ToolInputError,
    add_plan_notes,
    cut_text,
    direct_plan_notes,
    mark_view,
    photo_block,
    resolve_location,
    run_tool,
)

HOW_TO_USE = (
    "These are the marks that the two persons set in Scout. Label them as Scout data. Give the scout_url of "
    "each record that you name. Tell the user which person set each mark."
)

LIST_MARKS_DESCRIPTION = (
    "Use when: the user asks for the couple's favorites, ratings, visited records, want-to-go records or "
    "'not for us' records, for example 'favorites near me' or 'which homes did my wife like in Millcreek'. "
    "Do not use when: the user asks for homes for sale in general (use search_listings) or for notes "
    "(use search_scouting_notes). "
    "Returns: JSON text with the marked records (listing, place, event, area, news item), each with "
    "scout_url, the person, the marks, the couple's notes (plan_notes) and, with a point, distance_m. "
    "50 or fewer for each page, with next_cursor. "
    "Optional location argument: lat and lon with radius_m (default 2000, 50000 or less) gives only the "
    "records inside the circle, nearest first. area gives only the records inside that area."
)

GET_SUBMISSION_STATUS_DESCRIPTION = (
    "Use when: the user asks what happened to a summary, a correction or an addition that an AI sent with "
    "send_to_scout, or you want to check an earlier send_to_scout call. "
    "Do not use when: the user asks about Scout data itself. "
    "Returns: JSON text with the caller's own submissions, newest first: state (queued, parsing, applied, "
    "partly_applied, in_review, rejected, failed), the decision of each item, and scout_url. 50 or fewer for "
    "each page, with next_cursor. "
    "The optional location argument (lat, lon, radius_m, or area) is accepted. "
    "This tool does not filter by it."
)

MarkKind = Literal["favorite", "rating", "visited", "want_to_go", "not_for_us", "any"]
Person = Literal["me", "other", "both"]
MarkEntity = Literal["listing", "place", "event", "area", "news_item"]

_MARK_WHERE = {
    "favorite": "n.is_favorite",
    "rating": "n.rating IS NOT NULL",
    "visited": "n.visited",
    "want_to_go": "n.want_to_go",
    "not_for_us": "n.dismissed",
    "any": "(n.is_favorite OR n.rating IS NOT NULL OR n.visited OR n.want_to_go OR n.dismissed"
    " OR cardinality(n.tags) > 0)",
}

# One row for each mark with the point and the name of its record. Hidden records are left out.
_MARKS_FROM = """
  FROM core.note n
  LEFT JOIN core.plan_person pp ON pp.id = n.author_user_id
  LEFT JOIN core.listing l ON n.entity_type = 'listing' AND l.id = n.entity_id AND l.hidden_at IS NULL
  LEFT JOIN core.place p ON n.entity_type = 'place' AND p.id = n.entity_id AND p.hidden_at IS NULL
  LEFT JOIN core.event e ON n.entity_type = 'event' AND e.id = n.entity_id AND e.hidden_at IS NULL
  LEFT JOIN core.area ar ON n.entity_type = 'area' AND ar.id = n.entity_id
  LEFT JOIN core.news_item ni ON n.entity_type = 'news_item' AND ni.id = n.entity_id AND ni.hidden_at IS NULL
"""
_POINT = "coalesce(l.geom, p.geom, e.geom)"


async def list_marks(
    location: LocationArg = None,
    mark: Annotated[MarkKind, Field(description="The mark to list. Default: favorite.")] = "favorite",
    person: Annotated[Person, Field(description="Marks of me, of the other person, or both.")] = "both",
    entity_types: Annotated[
        list[MarkEntity] | None, Field(max_length=5, description="Record types. Default: all.")
    ] = None,
    include_photos: PhotosArg = False,
    limit: LimitArg = 20,
    cursor: CursorArg = None,
) -> str:
    """Return the marked records of the couple as JSON text."""
    args = dict(locals())

    async def body(call: Call) -> Page:
        offset = call.offset()
        place = await resolve_location(call.conn, location)
        where = [
            "n.deleted_at IS NULL",
            _MARK_WHERE[mark],
            "(l.id IS NOT NULL OR p.id IS NOT NULL OR e.id IS NOT NULL OR ar.id IS NOT NULL"
            " OR ni.id IS NOT NULL)",
        ]
        params: dict[str, Any] = {
            "me": call.user_id,
            "types": list(entity_types or []),
            "limit": limit + 1,
            "offset": offset,
        }
        if person == "me":
            where.append("n.author_user_id = %(me)s")
        elif person == "other":
            where.append("n.author_user_id <> %(me)s")
        if entity_types:
            where.append("n.entity_type = ANY(%(types)s)")
        distance = "NULL::float8"
        order = "n.updated_at DESC, n.id DESC"
        if place is not None:
            params.update(place.params())
            if place.is_point:
                where.append(f"({place.where(_POINT)} OR (ar.id IS NOT NULL AND {place.where('ar.geom')}))")
                distance = f"coalesce({place.distance(_POINT)}, 0)"
                order = "distance_m ASC, n.id"
            else:
                where.append(
                    f"({place.where(_POINT)} OR ar.id = %(loc_area)s OR (ar.id IS NOT NULL"
                    f" AND {place.where('ar.label_point')}))"
                )
        async with call.conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                f"""
                SELECT n.id AS mark_id, n.entity_type, n.entity_id, n.author_user_id,
                       coalesce(pp.display_name, 'user ' || n.author_user_id) AS person,
                       n.is_favorite, n.rating, n.visited, n.want_to_go, n.dismissed, n.tags, n.via,
                       n.updated_at,
                       coalesce(l.address_line, p.name, e.title, ar.name, ni.title) AS name,
                       ar.slug AS area_slug,
                       l.list_price, l.status AS listing_status, l.beds, l.baths, l.sqft,
                       p.category AS place_category, p.status AS place_status, e.starts_at,
                       ST_Y({_POINT}::geometry) AS lat, ST_X({_POINT}::geometry) AS lon,
                       {distance} AS distance_m
                  {_MARKS_FROM}
                 WHERE {" AND ".join(where)}
                 ORDER BY {order}
                 LIMIT %(limit)s OFFSET %(offset)s
                """,  # noqa: S608 - each SQL part is a constant of this module. Values are bound.
                params,
            )
            rows = await cur.fetchall()
        has_more = len(rows) > limit
        rows = rows[:limit]
        pairs = [(r["entity_type"], int(r["entity_id"])) for r in rows if r["entity_type"] != "news_item"]
        notes = await direct_plan_notes(call.conn, pairs)
        items = []
        for r in rows:
            etype, rid = r["entity_type"], int(r["entity_id"])
            key: int | str = r["area_slug"] if etype == "area" else rid
            item: dict[str, Any] = {
                "type": etype,
                "id": rid,
                "scout_url": links.record_url(etype, key, call.origin),
                "name": r["name"],
                "marked_by": mark_view(r, call.user_id),
                "marked_at": r["updated_at"],
                "set_by_ai": r["via"] not in ("ui", "migration"),
            }
            if r["lat"] is not None:
                item["point"] = {"lat": round(float(r["lat"]), 6), "lon": round(float(r["lon"]), 6)}
            if r["distance_m"] is not None and place is not None and place.is_point:
                item["distance_m"] = round(float(r["distance_m"]))
            if etype == "listing":
                item.update(
                    {
                        "list_price": r["list_price"],
                        "status": r["listing_status"],
                        "beds": r["beds"],
                        "baths": r["baths"],
                        "sqft": r["sqft"],
                    }
                )
                if include_photos:
                    item.update(await photo_block(call, rid))
            elif etype == "place":
                item.update({"category": r["place_category"], "status": r["place_status"]})
            elif etype == "event":
                item["starts_at"] = r["starts_at"]
            if etype != "news_item":
                add_plan_notes(item, (etype, rid), notes, call.origin)
            items.append(item)
        payload = {
            "marks": items,
            "location_used": place.as_dict(call.origin) if place else None,
            "how_to_use": HOW_TO_USE,
        }
        return Page(payload, "marks", offset, has_more, call.fingerprint())

    return await run_tool("list_marks", args, body, include_photos=include_photos)


# get_submission_status ----------------------------------------------------------------------------------

SUBMISSION_HOW_TO_USE = (
    "These are the caller's own send_to_scout submissions. 'queued' and 'parsing' mean that Scout did not "
    "finish the review. 'in_review' means that a person must decide. Do not tell the user that Scout data "
    "changed unless an item has the decision 'auto' and the submission state is applied or partly_applied."
)

SubmissionState = Literal["queued", "parsing", "applied", "partly_applied", "in_review", "rejected", "failed"]


async def get_submission_status(
    submission_id: Annotated[int | None, Field(ge=1, description="One submission id.")] = None,
    states: Annotated[
        list[SubmissionState] | None, Field(max_length=7, description="Only these states.")
    ] = None,
    location: LocationArg = None,
    limit: LimitArg = 10,
    cursor: CursorArg = None,
) -> str:
    """Return the caller's submissions with their state as JSON text."""
    args = dict(locals())

    async def body(call: Call) -> Page:
        offset = call.offset()
        where = ["s.author_user_id = %(me)s"]
        params: dict[str, Any] = {
            "me": call.user_id,
            "id": submission_id,
            "states": list(states or []),
            "limit": limit + 1,
            "offset": offset,
        }
        if submission_id is not None:
            where.append("s.id = %(id)s")
        if states:
            where.append("s.state = ANY(%(states)s)")
        async with call.conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                f"""
                SELECT s.id, s.client, s.state, s.kind_hint, s.created_at, s.processed_at,
                       left(s.untrusted_text, 300) AS text_start, length(s.untrusted_text) AS text_len,
                       jsonb_array_length(s.sources) AS source_count
                  FROM core.submission s
                 WHERE {" AND ".join(where)}
                 ORDER BY s.created_at DESC, s.id DESC
                 LIMIT %(limit)s OFFSET %(offset)s
                """,  # noqa: S608 - each SQL part is a constant of this module. Values are bound.
                params,
            )
            rows = await cur.fetchall()
            has_more = len(rows) > limit
            rows = rows[:limit]
            ids = [int(r["id"]) for r in rows]
            items_by: dict[int, list[dict[str, Any]]] = {}
            if ids:
                await cur.execute(
                    """
                    SELECT i.submission_id, i.seq, i.action, i.target_type, i.target_id, i.confidence,
                           i.decision, i.change_set_id, r.state AS review_state, cs.undone_at
                      FROM core.submission_item i
                      LEFT JOIN ops.review_item r ON r.id = i.review_item_id
                      LEFT JOIN ops.change_set cs ON cs.id = i.change_set_id
                     WHERE i.submission_id = ANY(%s)
                     ORDER BY i.submission_id, i.seq
                    """,
                    (ids,),
                )
                for i in await cur.fetchall():
                    items_by.setdefault(int(i["submission_id"]), []).append(_item_view(i, call.origin))
        if submission_id is not None and not rows:
            raise ToolInputError("not_found", "You have no submission with this id.")
        out = []
        for r in rows:
            out.append(
                {
                    "type": "submission",
                    "id": r["id"],
                    "scout_url": links.submission_url(r["id"], call.origin),
                    "state": r["state"],
                    "client": r["client"],
                    "kind_hint": r["kind_hint"],
                    "created_at": r["created_at"],
                    "processed_at": r["processed_at"],
                    "untrusted_summary_start": cut_text(r["text_start"], 300)
                    + ("…" if r["text_len"] > 300 else ""),
                    "source_count": r["source_count"],
                    "items": items_by.get(int(r["id"]), []),
                }
            )
        payload: dict[str, Any] = {
            "submissions": out,
            "how_to_use": SUBMISSION_HOW_TO_USE,
            "location_used": None,
        }
        if location is not None:
            payload["location_note"] = LOCATION_IGNORED
        return Page(payload, "submissions", offset, has_more, call.fingerprint())

    return await run_tool("get_submission_status", args, body)


def _item_view(row: dict[str, Any], origin: str) -> dict[str, Any]:
    item: dict[str, Any] = {
        "seq": row["seq"],
        "action": row["action"],
        "decision": row["decision"],
        "confidence": row["confidence"],
    }
    if row["target_type"] in ("listing", "place", "event", "note") and row["target_id"]:
        item["target"] = {
            "type": row["target_type"],
            "id": row["target_id"],
            "scout_url": links.record_url(row["target_type"], row["target_id"], origin),
        }
    if row["review_state"]:
        item["review_state"] = row["review_state"]
    if row["change_set_id"]:
        item["applied"] = row["undone_at"] is None
        if row["undone_at"] is not None:
            item["undone"] = True
    return item


TOOLS = (
    ("list_marks", "Couple's marks and favorites", LIST_MARKS_DESCRIPTION, list_marks),
    (
        "get_submission_status",
        "Status of send_to_scout submissions",
        GET_SUBMISSION_STATUS_DESCRIPTION,
        get_submission_status,
    ),
)

"""Read tool list_marks (PLAN.md section 7.2). Work package MCP-02.

AIR-PLAN decision D1 removed send_to_scout. So get_submission_status is gone too.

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
    Call,
    CursorArg,
    LimitArg,
    LocationArg,
    Page,
    PhotosArg,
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
    "Use when: the user asks for the couple's favorites, ratings (listing only: 1 to 5 is a thumb up, "
    "-1 to -5 a thumb down, 5 strongest), visited records, want-to-go records or "
    "'not for us' records, for example 'favorites near me' or 'which homes did my wife like in Millcreek'. "
    "Do not use when: the user asks for homes for sale in general (use search_listings). "
    "Returns: JSON text with the marked records (listing, place, event, area, news item), each with "
    "scout_url, the person, the marks and, with a point, distance_m. "
    "50 or fewer for each page, with next_cursor. "
    "Optional location argument: lat and lon with radius_m (default 2000, 50000 or less) gives only the "
    "records inside the circle, nearest first. area gives only the records inside that area."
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
                       coalesce(pp.display_name, CASE n.actor WHEN 'air' THEN 'AiR' WHEN 'aif' THEN 'AiF' END,
                                'user ' || n.author_user_id) AS person,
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
            items.append(item)
        payload = {
            "marks": items,
            "location_used": place.as_dict(call.origin) if place else None,
            "how_to_use": HOW_TO_USE,
        }
        return Page(payload, "marks", offset, has_more, call.fingerprint())

    return await run_tool("list_marks", args, body, include_photos=include_photos)


TOOLS = (("list_marks", "Couple's marks and favorites", LIST_MARKS_DESCRIPTION, list_marks),)

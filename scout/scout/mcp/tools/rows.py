"""Row shapes of listings, places and events in /mcp results. Work package MCP-02.

Rules (PLAN.md sections 7.2 and 7.5, E-8):
- Each record has type, id and scout_url.
- No record has a portal URL or a portal photo URL. The SQL selects no such column.
- External free text is in fields whose names start with untrusted_.
- Each record carries the marks of both persons.
"""

from __future__ import annotations

from typing import Any

from scout.api.read import LEGACY_NOTE
from scout.core import links
from scout.mcp.tools.base import Call, marks_for, photo_block

# SQL parts. Each part is a constant. The alias of core.listing is l, of core.place is p, of core.event is e.
LISTING_COLUMNS = """
  l.id, l.address_line, l.unit, l.city, l.state, l.postal_code, l.status, l.list_price, l.list_date,
  l.beds, l.baths, l.sqft, l.lot_sqft, l.year_built, l.property_type, l.hoa_fee_monthly, l.open_house_at,
  l.in_band, l.price_known, l.is_builder_plan, l.listing_kind, l.off_market_date,
  ST_Y(l.geom::geometry) AS lat, ST_X(l.geom::geometry) AS lon,
  ca.slug AS area_slug, ca.name AS area_name, (src.slug LIKE 'legacy%%') AS legacy
"""
LISTING_JOINS = """
  LEFT JOIN core.area ca ON ca.id = l.city_area_id
  LEFT JOIN core.source src ON src.id = l.source_id
"""

PLACE_COLUMNS = """
  p.id, p.name, p.category, pc.label AS category_label, p.status, p.address_line, p.city, p.state,
  p.postal_code, p.phone, p.website, p.opening_hours, p.cuisine, p.review_state, p.location_class,
  ST_Y(p.geom::geometry) AS lat, ST_X(p.geom::geometry) AS lon,
  ca.slug AS area_slug, ca.name AS area_name
"""
PLACE_JOINS = """
  LEFT JOIN core.place_category pc ON pc.key = p.category
  LEFT JOIN core.area ca ON ca.id = p.city_area_id
"""

EVENT_COLUMNS = """
  e.id, e.title, e.category, e.starts_at, e.ends_at, e.all_day, e.tz, e.venue_place_id, e.venue_text,
  e.url, e.status, e.review_state, e.series_key,
  ST_Y(e.geom::geometry) AS lat, ST_X(e.geom::geometry) AS lon,
  ca.slug AS area_slug, ca.name AS area_name
"""
EVENT_JOINS = """
  LEFT JOIN core.area ca ON ca.id = e.city_area_id
"""


def _area(row: dict[str, Any], origin: str) -> dict[str, Any] | None:
    if not row.get("area_slug"):
        return None
    return {
        "slug": row["area_slug"],
        "name": row["area_name"],
        "scout_url": links.area_url(row["area_slug"], origin),
    }


def _point(row: dict[str, Any]) -> dict[str, Any] | None:
    if row.get("lat") is None:
        return None
    return {"lat": round(float(row["lat"]), 6), "lon": round(float(row["lon"]), 6)}


def _distance(row: dict[str, Any]) -> int | None:
    value = row.get("distance_m")
    return None if value is None else round(float(value))


def listing_item(row: dict[str, Any], origin: str) -> dict[str, Any]:
    """Shape one listing row. The row comes from LISTING_COLUMNS."""
    address = row["address_line"] + (f" #{row['unit']}" if row.get("unit") else "")
    item: dict[str, Any] = {
        "type": "listing",
        "id": row["id"],
        "scout_url": links.listing_url(row["id"], origin),
        "address": address,
        "city": row["city"],
        "state": row["state"],
        "postal_code": row["postal_code"],
        "status": row["status"],
        "list_price": row["list_price"],
        "beds": row["beds"],
        "baths": row["baths"],
        "sqft": row["sqft"],
        "lot_sqft": row["lot_sqft"],
        "year_built": row["year_built"],
        "property_type": row["property_type"],
        "hoa_fee_monthly": row["hoa_fee_monthly"],
        "list_date": row["list_date"],
        "open_house_at": row["open_house_at"],
        "in_price_band": row["in_band"],
        "builder_plan": row["is_builder_plan"],
        "area": _area(row, origin),
        "point": _point(row),
    }
    if row.get("days_on_market") is not None:
        item["days_on_market"] = row["days_on_market"]
    distance = _distance(row)
    if distance is not None:
        item["distance_m"] = distance
    if row.get("legacy"):
        item["data_note"] = LEGACY_NOTE
    if row.get("off_market_date"):
        item["off_market_date"] = row["off_market_date"]
    return item


def place_item(row: dict[str, Any], origin: str) -> dict[str, Any]:
    """Shape one place row. The row comes from PLACE_COLUMNS."""
    item: dict[str, Any] = {
        "type": "place",
        "id": row["id"],
        "scout_url": links.place_url(row["id"], origin),
        "name": row["name"],
        "category": row["category"],
        "category_label": row["category_label"],
        "status": row["status"],
        "address": row["address_line"],
        "city": row["city"],
        "state": row["state"],
        "website": row["website"],
        "phone": row["phone"],
        "untrusted_opening_hours": row["opening_hours"],
        "cuisine": list(row["cuisine"] or []),
        "area": _area(row, origin),
        "point": _point(row),
    }
    location = row.get("location_class")
    if location:
        # The location check (scout.core.location_check): verified, moved, suspect, unknown or reported.
        item["location_check"] = location
        if location in ("suspect", "reported"):
            item["location_note"] = (
                "Location unverified. A check or a person says that the point can be wrong."
            )
    if row["review_state"] == "unreviewed":
        item["ai_added"] = True
        item["review_note"] = "An AI added this place. A person did not check it yet."
    distance = _distance(row)
    if distance is not None:
        item["distance_m"] = distance
    return item


def event_item(row: dict[str, Any], origin: str) -> dict[str, Any]:
    """Shape one event row. The row comes from EVENT_COLUMNS. The event image URL is not in the result."""
    item: dict[str, Any] = {
        "type": "event",
        "id": row["id"],
        "scout_url": links.event_url(row["id"], origin),
        "title": row["title"],
        "category": row["category"],
        "starts_at": row["starts_at"],
        "ends_at": row["ends_at"],
        "all_day": row["all_day"],
        "time_zone": row["tz"],
        "status": row["status"],
        "untrusted_venue": row["venue_text"],
        "venue": (
            {
                "type": "place",
                "id": row["venue_place_id"],
                "scout_url": links.place_url(row["venue_place_id"], origin),
            }
            if row.get("venue_place_id")
            else None
        ),
        "source_url": row["url"],
        "area": _area(row, origin),
        "point": _point(row),
    }
    if row["review_state"] == "unreviewed":
        item["ai_added"] = True
        item["review_note"] = "An AI added this event. A person did not check it yet."
    distance = _distance(row)
    if distance is not None:
        item["distance_m"] = distance
    return item


async def decorate(call: Call, items: list[dict[str, Any]], *, include_photos: bool = False) -> None:
    """Add the marks and (on request) the photos to each record in the list."""
    pairs = [
        (i["type"], int(i["id"])) for i in items if i.get("type") in ("listing", "place", "event", "area")
    ]
    marks = await marks_for(call.conn, call.user_id, pairs)
    for item in items:
        key = (item["type"], int(item["id"]))
        item["marks"] = marks.get(key, [])
        if include_photos and item["type"] == "listing":
            item.update(await photo_block(call, int(item["id"])))

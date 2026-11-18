"""Narrow a listing scope to a named place or a box, with no map move (owner, 2026-11-17).

The listing tools of AiR and AiF take two simple arguments:
- place: a place name, for example "Daybreak" or "South Jordan".
- bbox: a box [west, south, east, north] in degrees, for example from web research.

Order of the place match:
1. An area of core.area with this name (neighborhood, district, city, township, ZIP or county).
   The listings inside the area polygon match.
2. Else the listing fields: the subdivision of the matched parcel (core.parcel), the address text, and
   the subdivision, community and neighborhood fields of the raw detail record.
A bbox narrows the listings to the box. Place and bbox together must both match.
The result says how the place matched. With no match, the tool result tells the model to find a bbox.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from psycopg import AsyncConnection

from scout.air import events, scope

#: Area kinds that a place name can match, best first.
AREA_KINDS = ("neighborhood", "district", "city", "township", "zip", "county")
MAX_PLACE = 80
#: The keys of a raw detail record that can hold the subdivision or community name.
FIELD_KEY_RE = "subdiv|communit|neighbo"
_BAD = re.compile(r"[^A-Za-z0-9 '&.\-]")

_AREA_SQL = """
SELECT a.id, a.name, a.kind
  FROM core.area a
 WHERE a.kind = ANY(%(kinds)s) AND NOT a.is_rule_area
   AND (lower(a.name) = lower(%(name)s) OR a.name ILIKE %(like)s)
 ORDER BY lower(a.name) = lower(%(name)s) DESC, array_position(%(kinds)s, a.kind), length(a.name), a.id
 LIMIT 1
"""

#: The listing-field match. l is core.listing.
FIELD_SQL = (
    "(l.address_line ILIKE %(place_like)s"
    " OR EXISTS (SELECT 1 FROM core.listing_context c JOIN core.parcel p ON p.id = c.parcel_id"
    " WHERE c.listing_id = l.id AND p.subdivision ILIKE %(place_like)s)"
    " OR EXISTS (SELECT 1 FROM core.listing_detail d JOIN raw.record r ON r.id = d.raw_record_id"
    " WHERE d.listing_id = l.id AND jsonb_path_exists(r.payload, %(place_path)s::jsonpath)))"
)

AREA_SQL = "ST_Intersects(l.geom, (SELECT a.geom FROM core.area a WHERE a.id = %(place_area)s))"
BOX_SQL = "ST_Intersects(l.geom, ST_MakeEnvelope(%(bw)s, %(bs)s, %(be)s, %(bn)s, 4326)::geography)"


class PlaceError(ValueError):
    """The bbox is not a valid box."""


@dataclass
class Narrowed:
    """Extra WHERE parts and parameters for a listing query. info goes to the model."""

    where: list[str] = field(default_factory=list)
    params: dict[str, Any] = field(default_factory=dict)
    info: dict[str, Any] = field(default_factory=dict)

    @property
    def active(self) -> bool:
        return bool(self.where)


def clean_place(value: Any) -> str:
    """Return the place name with only letters, digits, spaces and ' & . -, 80 characters or fewer."""
    text = _BAD.sub(" ", str(value or ""))
    return " ".join(text.split())[:MAX_PLACE]


def field_path(name: str) -> str:
    """Return the jsonpath that finds the name in a subdivision, community or neighborhood field.

    The name has only safe characters (clean_place). A dot is a regex wildcard, so it matches a dot too.
    """
    return (
        'strict $.** ? (@.type() == "object").keyvalue()'
        f' ? (@.key like_regex "{FIELD_KEY_RE}" flag "i" && @.value like_regex "{name}" flag "i")'
    )


async def narrow(conn: AsyncConnection, place: Any, bbox: Any) -> Narrowed:
    """Return the WHERE parts that narrow core.listing l to the place and the box."""
    out = Narrowed()
    if isinstance(bbox, list) and bbox:
        box = scope.clean_bounds(bbox)
        if box is None:
            raise PlaceError("bbox must be [west, south, east, north] in degrees, or [].")
        out.where.append(BOX_SQL)
        out.params.update(dict(zip(("bw", "bs", "be", "bn"), box, strict=True)))
        out.info["bbox"] = [round(v, 5) for v in box]
    name = clean_place(place)
    if not name:
        return out
    out.info["place"] = name
    rows = await events.fetch(conn, _AREA_SQL, {"kinds": list(AREA_KINDS), "name": name, "like": f"%{name}%"})
    if rows:
        area = rows[0]
        out.where.append(AREA_SQL)
        out.params["place_area"] = int(area["id"])
        out.info["matched_by"] = "area"
        out.info["area"] = {"id": int(area["id"]), "name": area["name"], "kind": area["kind"]}
        return out
    out.where.append(FIELD_SQL)
    out.params["place_like"] = f"%{name}%"
    out.params["place_path"] = field_path(name)
    out.info["matched_by"] = "listing_fields"
    return out


def empty_note(info: dict[str, Any]) -> str:
    """Return the note for a place filter that matched no listing."""
    if info.get("matched_by") == "listing_fields" and "bbox" not in info:
        return (
            f"No area and no listing field matches '{info.get('place')}'. Find the rough extent of the place "
            'with web_search. Then call again with bbox [west, south, east, north] and place "".'
        )
    return "No listing matches this place filter. Try a bigger bbox or scope all."

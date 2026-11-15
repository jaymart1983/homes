"""Map pins and disagreements of the Scouting plan (work package CH-9).

Design: subsystem-shared-chat.md sections 7.3 and 7.4, PLAN.md section 9.3 (map group "Notes").

Pin rule (section 7.4): an active note with a point or a link shows one pin. The pin point is, in this order:
1. the point of the note,
2. the point of the first linked listing, then place, then event (lowest id first),
3. the label point of the first linked area (lowest id first).
A note with no point and no link has no pin. A linked record with no point gives no pin point.

Disagreement rule (section 7.3, "Disagreements" filter): two persons wrote active notes with opposite
stances (likes and dislikes) on the same link. The context function of CH-0 uses the same rule.

Note text is data. This module copies it into the result as plain text and never interprets it.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from typing import Any

from psycopg import AsyncConnection

from scout.core import plan_notes as pn

# A safe upper limit for one map layer. Two persons write far fewer notes (estimate).
MAX_PINS = 5000

PIN_SQL = """
SELECT n.id AS note_id, n.title, n.author_user_id, n.client, n.origin, n.kind, n.stance,
       coalesce(p.display_name, 'user ' || n.author_user_id) AS person,
       (n.created_at AT TIME ZONE 'America/Denver')::date AS local_date,
       pin.src AS pin_source, pin.name AS pin_name,
       ST_X(pin.pt::geometry) AS lon, ST_Y(pin.pt::geometry) AS lat,
       (SELECT count(*) FROM core.scouting_note_link c WHERE c.note_id = n.id) AS link_count
  FROM core.scouting_note n
  LEFT JOIN core.plan_person p ON p.id = n.author_user_id
  CROSS JOIN LATERAL (
    SELECT c.pt, c.src, c.name
      FROM (
        SELECT n.geom AS pt, 'point'::text AS src, n.subject_name AS name, 0 AS ord, 0::bigint AS eid
         WHERE n.geom IS NOT NULL
        UNION ALL
        SELECT coalesce(x.geom, pl.geom, ev.geom, a.label_point), l.entity_type,
               coalesce(x.address_line, pl.name, ev.title, a.name),
               CASE l.entity_type WHEN 'listing' THEN 1 WHEN 'place' THEN 2 WHEN 'event' THEN 3 ELSE 4 END,
               l.entity_id
          FROM core.scouting_note_link l
          LEFT JOIN core.listing x ON l.entity_type = 'listing' AND x.id = l.entity_id
          LEFT JOIN core.place pl ON l.entity_type = 'place' AND pl.id = l.entity_id
          LEFT JOIN core.event ev ON l.entity_type = 'event' AND ev.id = l.entity_id
          LEFT JOIN core.area a ON l.entity_type = 'area' AND a.id = l.entity_id
         WHERE l.note_id = n.id
      ) c
     WHERE c.pt IS NOT NULL
     ORDER BY c.ord, c.eid
     LIMIT 1
  ) pin
 WHERE n.status = 'active' {extra}
 ORDER BY n.id
 LIMIT %(limit)s
"""


async def pin_rows(conn: AsyncConnection, note_ids: Sequence[int] | None = None) -> list[dict[str, Any]]:
    """Return one pin row for each active note with a point or a link. Give note_ids to limit the rows."""
    params: dict[str, Any] = {"limit": MAX_PINS}
    extra = ""
    if note_ids is not None:
        if not note_ids:
            return []
        extra = "AND n.id = ANY(%(ids)s)"
        params["ids"] = [int(i) for i in note_ids]
    return await pn.fetch_dicts(conn, PIN_SQL.format(extra=extra), params)  # type: ignore[arg-type]


def _iso_day(value: date | datetime | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return pn.local_day(value).isoformat()


def pin_feature(row: dict[str, Any]) -> dict[str, Any]:
    """Shape one pin row as a GeoJSON feature. The properties are plain text and numbers. No URL field."""
    return {
        "type": "Feature",
        "id": int(row["note_id"]),
        "geometry": {"type": "Point", "coordinates": [float(row["lon"]), float(row["lat"])]},
        "properties": {
            "note_id": int(row["note_id"]),
            "title": row["title"],
            "person": row["person"],
            "author_user_id": int(row["author_user_id"]),
            "client": row["client"],
            "client_label": pn.client_label(row["client"]),
            "ai_saved": row["origin"] == "ai_saved",
            "kind": row["kind"],
            "stance": row["stance"],
            "date": _iso_day(row["local_date"]),
            "pin_source": row["pin_source"],
            "pin_name": row["pin_name"],
            "link_count": int(row.get("link_count") or 0),
        },
    }


async def pins_geojson(conn: AsyncConnection) -> dict[str, Any]:
    """Return the "Plan notes" map layer: one point feature for each active note with a point or a link."""
    rows = await pin_rows(conn)
    return {"type": "FeatureCollection", "features": [pin_feature(r) for r in rows]}


async def map_points(conn: AsyncConnection, note_ids: Sequence[int]) -> dict[int, dict[str, Any]]:
    """Return the pin point of each note that has one, for "Show on map" on a card."""
    rows = await pin_rows(conn, note_ids)
    return {
        int(r["note_id"]): {"lat": float(r["lat"]), "lon": float(r["lon"]), "source": r["pin_source"]}
        for r in rows
    }


# Disagreements ----------------------------------------------------------------------------------------


def find_disagreements(
    rows: Sequence[dict[str, Any]], links: dict[int, list[dict[str, Any]]]
) -> list[dict[str, Any]]:
    """Find each link where two persons have notes with opposite stances.

    rows need id, author_user_id, stance, person and created_at. links maps a note id to its links.
    Each result names the link, the note ids of each side (newest first) and a summary from code.
    The list is sorted by the newest note of each pair, newest first.
    """
    by_link: dict[tuple[str, int], list[dict[str, Any]]] = {}
    names: dict[tuple[str, int], str | None] = {}
    for r in rows:
        if r["stance"] not in ("likes", "dislikes"):
            continue
        for lk in links.get(int(r["id"]), []):
            key = (lk["type"], int(lk["id"]))
            by_link.setdefault(key, []).append(r)
            names[key] = lk.get("name")
    out: list[tuple[datetime, dict[str, Any]]] = []
    for key, group in by_link.items():
        group = sorted(group, key=lambda r: (r["created_at"], r["id"]), reverse=True)
        likes = [r for r in group if r["stance"] == "likes"]
        dislikes = [r for r in group if r["stance"] == "dislikes"]
        like_side = [r for r in likes if any(r["author_user_id"] != d["author_user_id"] for d in dislikes)]
        dislike_side = [r for r in dislikes if any(r["author_user_id"] != x["author_user_id"] for x in likes)]
        if not like_side or not dislike_side:
            continue
        name = names[key] or f"{key[0]} {key[1]}"
        like_people = ", ".join(dict.fromkeys(r["person"] for r in like_side))
        dislike_people = ", ".join(dict.fromkeys(r["person"] for r in dislike_side))
        newest = max(r["created_at"] for r in like_side + dislike_side)
        out.append(
            (
                newest,
                {
                    "link": {"type": key[0], "id": key[1], "name": names[key]},
                    "likes_note_ids": [int(r["id"]) for r in like_side],
                    "dislikes_note_ids": [int(r["id"]) for r in dislike_side],
                    "summary": f"{like_people} likes {name}. {dislike_people} dislikes {name}.",
                },
            )
        )
    out.sort(key=lambda item: item[0], reverse=True)
    return [item[1] for item in out]


async def disagreements(conn: AsyncConnection) -> dict[str, Any]:
    """Return the disagreement pairs of all active notes, with the notes of each pair."""
    rows = await pn.fetch_dicts(
        conn,
        "SELECT n.id, n.author_user_id, n.stance, n.created_at,"
        " coalesce(p.display_name, 'user ' || n.author_user_id) AS person"
        " FROM core.scouting_note n LEFT JOIN core.plan_person p ON p.id = n.author_user_id"
        " WHERE n.status = 'active' AND n.stance IN ('likes', 'dislikes')"
        " AND EXISTS (SELECT 1 FROM core.scouting_note_link l WHERE l.note_id = n.id)",
        (),
    )
    links = await pn.note_links(conn, [int(r["id"]) for r in rows])
    pairs = find_disagreements(rows, links)
    ids = sorted({i for p in pairs for i in p["likes_note_ids"] + p["dislikes_note_ids"]})
    loaded = await pn.load_notes(conn, ids)
    all_links = await pn.note_links(conn, ids)
    notes = {i: pn.note_view(loaded[i], all_links.get(i, [])) for i in ids if i in loaded}
    return {"disagreements": pairs, "notes": notes}


__all__ = [
    "MAX_PINS",
    "disagreements",
    "find_disagreements",
    "map_points",
    "pin_feature",
    "pin_rows",
    "pins_geojson",
]

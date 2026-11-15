"""Detail data of one stored area report: parcel, official attributes and links (work package AI-8b).

Sources: subsystem-area-intel.md section 3.2, rows "Parcel GIS" and "Links", and row AI-8b.

Rules:
1. The functions read stored rows only. They send no outbound request.
2. The parcel of a report is the parcel in its summary (key parcel, value parcel_id).
3. The drawer "All official attributes" shows each stored attribute of each layer with its source.
   The attributes come from the current raw.record rows of the parcel.
4. A raw record has allowlisted attributes only (AI-2). safe_rows() applies the personal field rule
   one more time before the data leaves the server.
5. The taxing entities are information only. No code sums their rates.
6. A link is text for a person to tap. The server never fetches a link.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row

# The personal field rule of the layer catalog (AI-2). The CHECK of core.gis_layer has the same pattern.
PERSONAL_FIELD_RE = re.compile(r"owner|own_|care_|applicant|contact|phone|e_?mail|mgr", re.I)

# Link kinds of the report, in the order of the page. The kind open_houses is not a report link.
LINK_KINDS: tuple[str, ...] = ("permit_portal", "permit_report", "agendas", "general_plan", "recorder_search")

MAX_ATTRIBUTE_LAYERS = 40
MAX_ROWS_PER_LAYER = 50

_PARCEL_SQL = """
SELECT p.apn_raw AS apn, p.county_fips, p.unit, p.tax_year, p.acres::float8 AS acres, p.land_use_code,
       p.housing_units::float8 AS housing_units, p.market_value, p.land_value, p.building_value,
       p.taxable_value, p.exemption_amount, p.tax_district, p.tax_rate::float8 AS tax_rate, p.year_built,
       p.building_sqft, p.construction, p.zoning, p.zoning_class, p.zoning_code_url, p.future_land_use,
       p.subdivision, p.lot, p.block, p.legal_desc, p.last_vesting_entry, p.layer_key, p.fetched_at,
       round(p.match_distance_m::numeric, 1)::float8 AS match_distance_m,
       (SELECT c.parcel_match FROM core.listing_context c
         WHERE c.listing_id = %(listing_id)s AND c.parcel_id = p.id) AS match
  FROM core.parcel p
 WHERE p.id = %(parcel_id)s
"""

_DISTRICTS_SQL = """
SELECT name, kind, rate_info::float8 AS rate_info, layer_key
  FROM core.parcel_district WHERE parcel_id = %s
 ORDER BY kind, name, layer_key
"""

_DOCUMENTS_SQL = """
SELECT doc_ref, ref_kind, doc_type, recorded_on, link_url, layer_key
  FROM core.parcel_document WHERE parcel_id = %s
 ORDER BY recorded_on DESC NULLS LAST, doc_ref
"""

# One row for each current raw record of the parcel. The payload has the layer key and the rows.
_ATTRIBUTES_SQL = """
SELECT r.payload ->> 'layer' AS layer_key, r.payload -> 'rows' AS rows, r.source_url, r.last_seen_at,
       s.name AS source, s.attribution
  FROM raw.record r
  JOIN core.source s ON s.id = r.source_id
 WHERE r.entity_type = 'parcel' AND r.entity_id = %s AND r.is_current AND r.parse_status = 'ok'
   AND r.payload ? 'layer'
 ORDER BY r.payload ->> 'layer', r.id
 LIMIT %s
"""

_LINKS_SQL = """
SELECT a.slug AS area, a.name AS area_name, c.kind, c.url, c.search_url, c.verified
  FROM core.listing l
  JOIN core.area a ON ST_Covers(a.geom, l.geom) AND a.kind IN ('city', 'township', 'county')
  JOIN core.city_link c ON c.area_id = a.id AND c.kind = ANY (%(kinds)s)
 WHERE l.id = %(listing_id)s
 ORDER BY (a.kind = 'county'), ST_Area(a.geom), a.slug, array_position(%(kinds)s, c.kind)
"""


def safe_rows(rows: Any) -> list[dict[str, Any]]:
    """Return the attribute rows without each key that the personal field rule refuses."""
    if not isinstance(rows, list):
        return []
    out = []
    for row in rows[:MAX_ROWS_PER_LAYER]:
        if isinstance(row, dict):
            out.append({str(k): v for k, v in row.items() if not PERSONAL_FIELD_RE.search(str(k))})
    return out


def parcel_id_of(report: Mapping[str, Any]) -> int | None:
    """Return the parcel id in the summary of a report row, or None."""
    summary = report.get("summary")
    parcel = summary.get("parcel") if isinstance(summary, dict) else None
    value = parcel.get("parcel_id") if isinstance(parcel, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


async def report_links(conn: AsyncConnection, listing_id: int) -> list[dict[str, Any]]:
    """Return the city links of the listing: the city first, then the county."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(_LINKS_SQL, {"listing_id": listing_id, "kinds": list(LINK_KINDS)})
        return await cur.fetchall()


async def report_detail(conn: AsyncConnection, report: Mapping[str, Any]) -> dict[str, Any]:
    """Return the parcel, its taxing entities, its documents, the official attributes and the links."""
    listing_id = int(report["listing_id"])
    out: dict[str, Any] = {
        "report_id": report["report_id"],
        "parcel": None,
        "districts": [],
        "documents": [],
        "attributes": [],
        "links": await report_links(conn, listing_id),
    }
    parcel_id = parcel_id_of(report)
    if parcel_id is None:
        return out
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(_PARCEL_SQL, {"listing_id": listing_id, "parcel_id": parcel_id})
        parcel = await cur.fetchone()
        if parcel is None:
            return out
        out["parcel"] = parcel
        await cur.execute(_DISTRICTS_SQL, (parcel_id,))
        out["districts"] = await cur.fetchall()
        await cur.execute(_DOCUMENTS_SQL, (parcel_id,))
        out["documents"] = await cur.fetchall()
        await cur.execute(_ATTRIBUTES_SQL, (parcel_id, MAX_ATTRIBUTE_LAYERS))
        records = await cur.fetchall()
    layers: dict[str, dict[str, Any]] = {}
    for record in records:
        entry = layers.setdefault(
            record["layer_key"],
            {
                "layer_key": record["layer_key"],
                "source": record["source"],
                "attribution": record["attribution"],
                "source_url": record["source_url"],
                "seen_at": record["last_seen_at"],
                "rows": [],
            },
        )
        entry["rows"].extend(safe_rows(record["rows"]))
        entry["seen_at"] = max(entry["seen_at"], record["last_seen_at"])
    out["attributes"] = list(layers.values())
    return out

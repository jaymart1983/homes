"""Place location check (branch place-quality, 2026-11-18).

Problem: some single-source Overture places have a wrong point. Example: place 12255 "Starbucks" (dataset
Microsoft only) is at a spot with no Starbucks within 2 km. The check sorts each visible place into a class
and repairs what it can. The table core.place keeps the class (migration 1350).

Classes (column core.place.location_class):
- verified: a second source agrees on the point. The sources, in this order:
  an OpenStreetMap element 75 m or nearer (an OSM row is OSM itself), two or more Overture datasets,
  another record 75 m or nearer with a similar name from another source or dataset,
  the address point of the street address 75 m or nearer, or a Google Text Search match of the place card.
- moved: no second source, and the address point of the street address is more than 150 m (and
  MOVE_MAX_M or less) from the point. The repair moves the point to the address point.
  A moved place keeps the class while the address point stays at its point.
- suspect: no second source, and one of these signals: the Google name is only beyond 200 m
  (google-name-far, from the place card), the address points are spread far from the point
  (address-elsewhere), the ZIP code of the address is not the ZIP area of the point, or one Microsoft or
  Foursquare record with confidence below 0.9 whose address has no address point
  (address-not-found-single-source). An address that does not parse alone gives unknown.
  The map hides a suspect place by default. AiR, AiF and MCP still list it with the class.
- unknown: none of the above.
- reported: a person used "Wrong location" on the place card. The check never changes this class.

Repair rules (tests first: tests/core/test_location_check_unit.py, tests/app/test_location_check_db.py):
1. The check never changes a row with 'geom' in locked_fields or with a person status vote (status_user).
2. A move writes geom, city_area_id and field_source.geom (source location-check, trust_rank 65), one
   core.place_location_fix row with the old point and one ops.audit_log row. Overture (70) then cannot
   write the point again. OpenStreetMap (60) and a person can.
3. The class needs no hide. A class change writes location_class, location_reason and location_checked_at
   only. A second run with the same data changes nothing (idempotent).
4. The command revert puts each moved point back and removes each class that the check wrote.

Sources of the address points: the county parcels (core.parcel, core.parcel_point) hold no situs address.
The lookup step asks the UGRC Utah address points (provider arcgis-services1) and the Ada County address
points (provider arcgis-services2) for the street address of a place, through scout.egress only.
The result goes to core.place_address_check. The check itself sends no request.

When it runs:
- After each Overture release of a region (scout.connectors.overture_places_sink.release_end).
- On demand, in the worker container:
    python -m scout.core.location_check audit              # dry run: counts and samples, no write
    python -m scout.core.location_check audit --apply      # write the classes and the moves
    python -m scout.core.location_check lookup --limit 300 # address point lookups (dry run: --dry-run)
    python -m scout.core.location_check revert [--apply]   # undo the moves and the classes
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import math
import re
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

log = logging.getLogger("scout.location_check")

ACTOR = "rule:location-check"
SOURCE_SLUG = "location-check"
OSM_SLUGS = ("osm", "legacy-osm")
CLASSES = ("verified", "moved", "suspect", "unknown", "reported")
#: A second source within this distance verifies the point.
VERIFY_M = 75.0
#: An address point more than this far away moves the point.
MOVE_MIN_M = 150.0
#: An address point farther than this does not move the point. The place is then suspect.
MOVE_MAX_M = 3000.0
#: Half size of the box of an address point lookup.
LOOKUP_HALF_M = 3000.0
#: Address points of one address within this distance of each other are one location.
CLUSTER_M = 150.0
#: pg_trgm similarity of a nearby record with the same place.
NEAR_SIMILARITY = 0.6
#: A lookup is old after this many days. An error waits ERROR_RETRY_DAYS.
LOOKUP_MAX_AGE_DAYS = 180
ERROR_RETRY_DAYS = 1
SAMPLES = 10

# ---------------------------------------------------------------- address parser

_DIRS = {
    "N": "N", "NORTH": "N", "S": "S", "SOUTH": "S", "E": "E", "EAST": "E", "W": "W", "WEST": "W",
    "NE": "NE", "NW": "NW", "SE": "SE", "SW": "SW",
}  # fmt: skip
_TYPES = frozenset(
    {
        "ST", "STREET", "AVE", "AV", "AVENUE", "BLVD", "BOULEVARD", "DR", "DRIVE", "RD", "ROAD", "LN",
        "LANE", "WAY", "CIR", "CIRCLE", "CT", "COURT", "PL", "PLACE", "PLZ", "PLAZA", "PKWY", "PARKWAY",
        "HWY", "TER", "TERRACE", "TRL", "TRAIL", "LOOP", "SQ", "CV", "COVE", "XING", "CRES", "ROW",
    }
)  # fmt: skip
_UNIT_RE = re.compile(
    r"(?:#|\b(?:STE|SUITE|UNIT|APT|BLDG|BUILDING|SPC|SPACE|FL|FLOOR|FC|RM|ROOM|KIOSK|STALL)\b).*$"
)
#: The full word of a street type. A street name that is only a type word ("3031 Pkwy Blvd") uses it.
_TYPE_WORD = {
    "ST": "STREET", "AVE": "AVENUE", "AV": "AVENUE", "BLVD": "BOULEVARD", "DR": "DRIVE", "RD": "ROAD",
    "LN": "LANE", "CIR": "CIRCLE", "CT": "COURT", "PL": "PLACE", "PLZ": "PLAZA", "PKWY": "PARKWAY",
    "HWY": "HIGHWAY", "TER": "TERRACE", "TRL": "TRAIL", "SQ": "SQUARE", "CV": "COVE", "XING": "CROSSING",
    "CRES": "CRESCENT",
}  # fmt: skip
_NUMBER_RE = re.compile(r"^(\d{1,6})([A-Z]?)(?:-\d{1,6})?\s+(.+)$")
_NAME_RE = re.compile(r"^[A-Z0-9 ]{1,40}$")


@dataclass(frozen=True)
class Address:
    """A parsed street address. name is the street name with no direction and no street type."""

    number: str
    predir: str | None
    name: str
    sufdir: str | None = None
    street_type: str | None = None

    def key(self, state: str) -> str:
        return f"{self.number}|{self.predir or ''}|{self.name}|{state}"


def _segment(text: str) -> Address | None:
    """Return the address of one comma part, or None when the part is not a street address."""
    text = _UNIT_RE.sub(" ", text.upper().replace(".", " "))
    m = _NUMBER_RE.match(" ".join(text.split()))
    if not m:
        return None
    number, words = m.group(1), m.group(3).split()
    predir = sufdir = street_type = None
    # "28 South Street": a direction word before a street type only is the street name.
    if len(words) > 1 and words[0] in _DIRS and not (len(words) == 2 and words[1] in _TYPES):
        predir = _DIRS[words.pop(0)]
    if len(words) > 1 and words[-1] in _DIRS:
        sufdir = _DIRS[words.pop()]
    while len(words) > 1 and words[-1] in _TYPES:
        street_type = words.pop()
    if len(words) > 1 and words[-1] in _DIRS and sufdir is None:
        sufdir = _DIRS[words.pop()]
    if len(words) == 1 and words[0] in _TYPES:
        # "951 E Plaza Dr" and "3031 Pkwy Blvd": the street name is a type word.
        words = [_TYPE_WORD.get(words[0], words[0])]
    name = " ".join(words)
    if not name or not _NAME_RE.fullmatch(name):
        return None
    return Address(number=number, predir=predir, name=name, sufdir=sufdir, street_type=street_type)


def parse_address(line: str | None) -> tuple[str, Address | None]:
    """Return ("ok", address), ("missing", None) or ("unparseable", None). A pure function.

    The address is the first comma part that starts with a house number and a street, so a leading name
    ("Valley Fair Mall, 3601 S. 2700 W.") and a trailing unit ("28 South Street, Fc 114A") do not matter.
    A text with no house number ("Serving", "S 700 W") is unparseable.
    """
    if line is None or not line.strip():
        return "missing", None
    for part in re.sub(r"\([^)]*\)", " ", line).split(","):
        addr = _segment(part)
        if addr is not None:
            return "ok", addr
    return "unparseable", None


def state_of(state: str | None, lon: float) -> str:
    """Return UT or ID. A row with no state gets the state of its longitude (Boise is west of 114 W)."""
    if state in ("UT", "ID"):
        return state
    return "ID" if lon < -114.0 else "UT"


def layer_of(state: str) -> str:
    return "ada" if state == "ID" else "ugrc"


# ---------------------------------------------------------------- address point pick


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Return the great circle distance in meters."""
    r = 6371008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(h)))


@dataclass(frozen=True)
class PointHit:
    """One address point with the same number and street name."""

    lon: float
    lat: float
    full: str | None
    predir: str | None
    city: str | None
    zip: str | None


def _norm(text: str | None) -> str:
    return " ".join((text or "").upper().replace(".", " ").split())


def _one_place(hits: Sequence[PointHit]) -> bool:
    first = hits[0]
    return all(distance_m(first.lat, first.lon, h.lat, h.lon) <= CLUSTER_M for h in hits[1:])


def pick_address_point(
    addr: Address,
    lat: float,
    lon: float,
    city: str | None,
    postal_code: str | None,
    hits: Sequence[PointHit],
) -> tuple[str, PointHit | None, int]:
    """Return (outcome, hit, candidates). outcome: match, none or ambiguous. A pure function.

    1. A hit with another direction prefix is not the address.
    2. A hit VERIFY_M or nearer wins (the nearest).
    3. Hits that are one location (CLUSTER_M) give the nearest hit.
    4. Else the hits in the city or the ZIP code of the place, when they are one location.
    5. Else ambiguous.
    """
    n = len(hits)
    good = [
        h
        for h in hits
        if not (addr.predir and h.predir and _DIRS.get(_norm(h.predir)) not in (None, addr.predir))
    ]
    if not good:
        return "none", None, n
    good.sort(key=lambda h: distance_m(lat, lon, h.lat, h.lon))
    if distance_m(lat, lon, good[0].lat, good[0].lon) <= VERIFY_M or _one_place(good):
        return "match", good[0], n
    want_city, want_zip = _norm(city), (postal_code or "")[:5]
    local = [
        h
        for h in good
        if (want_city and _norm(h.city) == want_city) or (want_zip and (h.zip or "")[:5] == want_zip)
    ]
    if local and _one_place(local):
        return "match", local[0], n
    return "ambiguous", None, n


# ---------------------------------------------------------------- classifier


@dataclass(frozen=True)
class Evidence:
    """The location signals of one place. A pure value (tests)."""

    datasets: tuple[str, ...] = ()
    source: str = ""
    osm_link: bool = False
    osm_m: float | None = None
    nearby: bool = False
    address_status: str = "missing"
    lookup: str | None = None
    lookup_m: float | None = None
    zip_mismatch: bool = False
    #: Google signal of the place card: near, match (an old match), spot, far, none or None.
    google: str | None = None
    moved_by_check: bool = False
    confidence: float | None = None


@dataclass(frozen=True)
class Verdict:
    cls: str
    reason: str
    move: bool = False


#: Overture datasets that alone, with no address point and a low confidence, make a place suspect.
WEAK_DATASETS = frozenset({"Microsoft", "Foursquare"})
WEAK_CONFIDENCE = 0.9


def lone_weak_record(e: Evidence) -> bool:
    """True for one Microsoft or Foursquare record (confidence below 0.9) with no address point."""
    ds = set(e.datasets)
    return (
        e.lookup == "none"
        and e.source == "overture"
        and len(ds) == 1
        and ds <= WEAK_DATASETS
        and e.confidence is not None
        and e.confidence < WEAK_CONFIDENCE
    )


def classify(e: Evidence) -> Verdict:
    """Return the class of one place. A pure function. The module text gives the rules."""
    near_point = e.lookup == "match" and e.lookup_m is not None and e.lookup_m <= VERIFY_M
    if e.moved_by_check and near_point:
        return Verdict("moved", "address-point")
    if e.source in OSM_SLUGS or (e.osm_link and (e.osm_m is None or e.osm_m <= VERIFY_M)):
        return Verdict("verified", "osm")
    if len(set(e.datasets)) >= 2:
        return Verdict("verified", "overture-datasets")
    if e.nearby:
        return Verdict("verified", "nearby-record")
    if near_point:
        return Verdict("verified", "address-point")
    if e.google in ("near", "match"):
        return Verdict("verified", "google")
    far_point = e.lookup == "match" and e.lookup_m is not None and e.lookup_m > MOVE_MIN_M
    if far_point and e.lookup_m is not None and e.lookup_m <= MOVE_MAX_M:
        return Verdict("moved", "address-point", move=True)
    if e.google == "far":
        return Verdict("suspect", "google-name-far")
    if e.lookup == "ambiguous" or far_point:
        return Verdict("suspect", "address-elsewhere")
    if e.zip_mismatch:
        return Verdict("suspect", "zip-mismatch")
    if lone_weak_record(e):
        return Verdict("suspect", "address-not-found-single-source")
    if e.lookup == "match":
        return Verdict("unknown", "address-near")
    if e.google == "spot":
        return Verdict("unknown", "google-other-name")
    if e.google == "none":
        return Verdict("unknown", "google-none")
    if e.lookup == "none":
        return Verdict("unknown", "address-not-found")
    if e.address_status == "unparseable":
        # An address that does not parse alone is not a sign of a wrong point.
        return Verdict("unknown", "address-unparseable")
    if e.address_status == "missing":
        return Verdict("unknown", "no-address")
    return Verdict("unknown", "single-source")


# ---------------------------------------------------------------- repair rules


@dataclass(frozen=True)
class PlaceRow:
    id: int
    protected: bool
    location_class: str | None
    location_reason: str | None


@dataclass(frozen=True)
class Action:
    write_class: bool
    move: bool


def decide(row: PlaceRow, verdict: Verdict) -> Action:
    """Return what the repair writes for one place. A pure function.

    A protected row ('geom' locked or a person status vote) and a reported row get nothing.
    """
    if row.protected or row.location_class == "reported":
        return Action(False, False)
    changed = (row.location_class, row.location_reason) != (verdict.cls, verdict.reason)
    return Action(changed or verdict.move, verdict.move)


def google_signal(outcome: str | None, name_signal: str | None) -> str | None:
    """Return the Google signal of jobs.place_photo_match."""
    if name_signal is not None:
        return name_signal
    if outcome in ("match", "none"):
        return outcome
    return None


def dataset_label(source: str, created_by: str | None, datasets: Sequence[str]) -> str:
    if created_by == "migration:legacy" or source.startswith("legacy"):
        return "legacy"
    if source != "overture":
        return source
    return "+".join(sorted(set(datasets))) or "overture"


# ---------------------------------------------------------------- database: evidence

# The constant SQL parts of the evidence query. Values are bound.
_EVIDENCE_SQL = """
SELECT p.id, p.name, p.category, s.slug AS source, p.created_by, p.confidence,
       p.address_line, p.city, p.state, p.postal_code,
       ST_Y(p.geom::geometry) AS lat, ST_X(p.geom::geometry) AS lon,
       coalesce(p.tags -> 'overture' -> 'datasets', '[]'::jsonb) AS datasets,
       p.location_class, p.location_reason,
       ('geom' = ANY(p.locked_fields) OR p.status_user IS NOT NULL) AS protected,
       coalesce(p.field_source ->> 'geom' = %(chk)s::text, false) AS moved_by_check,
       coalesce(osm.linked, false) AS osm_link, osm.dist AS osm_m,
       nb.found IS NOT NULL AS nearby,
       ac.address_key, ac.outcome AS lookup, ST_Distance(ac.point, p.geom) AS lookup_m,
       pm.outcome AS google_outcome, pm.name_signal,
       coalesce(z.mismatch, false) AS zip_mismatch
  FROM core.place p
  JOIN core.source s ON s.id = p.source_id
  LEFT JOIN LATERAL (
    SELECT bool_or(true) AS linked,
           min(CASE WHEN jsonb_typeof(r.payload -> 'lat') = 'number'
                     AND jsonb_typeof(r.payload -> 'lon') = 'number'
                    THEN ST_Distance(p.geom, ST_SetSRID(ST_MakePoint(
                           (r.payload ->> 'lon')::float8, (r.payload ->> 'lat')::float8), 4326)::geography)
               END) AS dist
      FROM raw.record r
     WHERE r.source_id = %(osm)s AND r.is_current AND r.entity_type = 'place' AND r.entity_id = p.id
  ) osm ON true
  LEFT JOIN LATERAL (
    SELECT q.id AS found FROM core.place q
     WHERE q.id <> p.id AND q.geom IS NOT NULL
       AND ST_DWithin(q.geom, p.geom, %(verify_m)s)
       AND (q.hidden_at IS NULL OR q.hidden_by = 'rule:duplicate')
       AND public.similarity(q.name, p.name) >= %(near_sim)s
       AND (q.source_id <> p.source_id
            OR (jsonb_array_length(coalesce(q.tags -> 'overture' -> 'datasets', '[]'::jsonb)) > 0
                AND NOT EXISTS (
                  SELECT 1
                    FROM jsonb_array_elements_text(
                           coalesce(q.tags -> 'overture' -> 'datasets', '[]'::jsonb)) d(v)
                   WHERE coalesce(p.tags -> 'overture' -> 'datasets', '[]'::jsonb) @> to_jsonb(d.v))))
     LIMIT 1
  ) nb ON true
  LEFT JOIN core.place_address_check ac ON ac.place_id = p.id
  LEFT JOIN jobs.place_photo_match pm ON pm.place_id = p.id
  LEFT JOIN LATERAL (
    SELECT bool_and(left(a.name, 5) <> left(p.postal_code, 5)) AS mismatch
      FROM core.area a
     WHERE p.postal_code ~ '^[0-9]{5}' AND a.kind = 'zip' AND a.name ~ '^[0-9]{5}'
       AND ST_Intersects(a.geom, p.geom)
  ) z ON true
 WHERE p.geom IS NOT NULL AND p.hidden_at IS NULL AND p.duplicate_of IS NULL
"""
_BOX_SQL = " AND p.geom::geometry && ST_MakeEnvelope(%(x0)s, %(y0)s, %(x1)s, %(y1)s, 4326)"
_IDS_SQL = " AND p.id = ANY(%(ids)s)"


@dataclass
class Checked:
    """One place of the check with its evidence and its verdict."""

    row: dict[str, Any]
    address_status: str
    address: Address | None
    state: str
    evidence: Evidence
    verdict: Verdict
    action: Action

    @property
    def id(self) -> int:
        return int(self.row["id"])

    @property
    def label(self) -> str:
        return dataset_label(str(self.row["source"]), self.row.get("created_by"), self.evidence.datasets)


async def source_ids(conn: AsyncConnection) -> tuple[int | None, int | None]:
    """Return (osm source id, location-check source id)."""
    cur = await conn.execute("SELECT slug, id FROM core.source WHERE slug IN ('osm', %s)", (SOURCE_SLUG,))
    ids = {str(s): int(i) for s, i in await cur.fetchall()}
    return ids.get("osm"), ids.get(SOURCE_SLUG)


def evaluate(row: Mapping[str, Any]) -> Checked:
    """Return the evidence, the verdict and the action of one evidence row. A pure function."""
    status, addr = parse_address(row.get("address_line"))
    state = state_of(row.get("state"), float(row["lon"]))
    lookup = lookup_m = None
    if addr is not None and row.get("address_key") == addr.key(state):
        lookup = row.get("lookup")
        lookup_m = None if row.get("lookup_m") is None else float(row["lookup_m"])
    raw_ds = row.get("datasets") or []
    datasets = tuple(str(d) for d in raw_ds) if isinstance(raw_ds, list) else ()
    ev = Evidence(
        datasets=datasets,
        source=str(row["source"]),
        osm_link=bool(row.get("osm_link")),
        osm_m=None if row.get("osm_m") is None else float(row["osm_m"]),
        nearby=bool(row.get("nearby")),
        address_status=status,
        lookup=lookup,
        lookup_m=lookup_m,
        zip_mismatch=bool(row.get("zip_mismatch")),
        google=google_signal(row.get("google_outcome"), row.get("name_signal")),
        moved_by_check=bool(row.get("moved_by_check")),
        confidence=None if row.get("confidence") is None else float(row["confidence"]),
    )
    verdict = classify(ev)
    prow = PlaceRow(
        id=int(row["id"]),
        protected=bool(row.get("protected")),
        location_class=row.get("location_class"),
        location_reason=row.get("location_reason"),
    )
    return Checked(dict(row), status, addr, state, ev, verdict, decide(prow, verdict))


async def gather(
    conn: AsyncConnection,
    *,
    box: Sequence[float] | None = None,
    ids: Sequence[int] | None = None,
) -> list[Checked]:
    """Read the evidence of each visible place in the scope and classify it. This function writes nothing."""
    osm, chk = await source_ids(conn)
    sql = _EVIDENCE_SQL
    params: dict[str, Any] = {
        "osm": osm or -1,
        "chk": chk or -1,
        "verify_m": VERIFY_M,
        "near_sim": NEAR_SIMILARITY,
    }
    if box is not None:
        sql += _BOX_SQL
        params.update(zip(("x0", "y0", "x1", "y1"), (float(v) for v in box), strict=True))
    if ids is not None:
        sql += _IDS_SQL
        params["ids"] = [int(i) for i in ids]
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(sql + " ORDER BY p.id", params)  # type: ignore[arg-type]
    return [evaluate(r) for r in await cur.fetchall()]


# ---------------------------------------------------------------- database: repair


@dataclass
class ApplyResult:
    checked: int = 0
    classes_written: int = 0
    moved: int = 0
    protected: int = 0
    by_class: Counter[str] = field(default_factory=Counter)


_MOVE_SQL = """
WITH old AS (
  SELECT p.id, p.geom, p.field_source ->> 'geom' AS src
    FROM core.place p
   WHERE p.id = %(id)s AND p.status_user IS NULL AND NOT ('geom' = ANY(p.locked_fields))
     FOR UPDATE
), ac AS (
  SELECT point, matched_address, layer FROM core.place_address_check
   WHERE place_id = %(id)s AND outcome = 'match' AND address_key = %(key)s
)
UPDATE core.place p
   SET geom = ac.point,
       city_area_id = (SELECT a.id FROM core.area a
                        WHERE a.kind IN ('city', 'township')
                          AND ST_Intersects(a.geom::geometry, ac.point::geometry)
                        ORDER BY ST_Area(a.geom), a.id LIMIT 1),
       field_source = p.field_source || jsonb_build_object('geom', %(chk)s::int),
       location_class = 'moved', location_reason = 'address-point', location_checked_at = now(),
       updated_at = now(), updated_by = %(actor)s
  FROM old, ac
 WHERE p.id = old.id
RETURNING ST_X(old.geom::geometry), ST_Y(old.geom::geometry),
          ST_X(ac.point::geometry), ST_Y(ac.point::geometry),
          CASE WHEN old.src ~ '^[0-9]{1,5}$' THEN old.src::int END, ST_Distance(old.geom, ac.point),
          ac.matched_address, ac.layer
"""

_FIX_SQL = """
INSERT INTO core.place_location_fix (place_id, run_id, old_geom, new_geom, old_geom_source, distance_m,
                                     matched_address, layer)
VALUES (%s, %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography,
        ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography,
        %s, %s, %s, %s)
"""

_AUDIT_SQL = """
INSERT INTO ops.audit_log (actor, channel, route, table_name, row_id, action, field, old_value, new_value)
VALUES (%s, 'job', 'location-check', 'core.place', %s, 'update', %s, %s, %s)
"""

_CLASS_SQL = """
UPDATE core.place p
   SET location_class = v.c, location_reason = v.r, location_checked_at = now()
  FROM (SELECT unnest(%(ids)s::bigint[]) AS id, unnest(%(classes)s::text[]) AS c,
               unnest(%(reasons)s::text[]) AS r) v
 WHERE p.id = v.id AND p.status_user IS NULL AND NOT ('geom' = ANY(p.locked_fields))
   AND p.location_class IS DISTINCT FROM 'reported'
"""


async def _move(conn: AsyncConnection, c: Checked, chk: int, run_id: int | None, actor: str) -> bool:
    assert c.address is not None
    cur = await conn.execute(
        _MOVE_SQL, {"id": c.id, "key": c.address.key(c.state), "chk": chk, "actor": actor}
    )
    got = await cur.fetchone()
    if got is None:
        return False
    old_lon, old_lat, new_lon, new_lat, old_src, dist, matched, layer = got
    await conn.execute(
        _FIX_SQL, (c.id, run_id, old_lon, old_lat, new_lon, new_lat, old_src, float(dist), matched, layer)
    )
    await conn.execute(
        _AUDIT_SQL,
        (
            actor,
            str(c.id),
            "geom",
            Jsonb({"lon": round(old_lon, 7), "lat": round(old_lat, 7)}),
            Jsonb({"lon": round(new_lon, 7), "lat": round(new_lat, 7)}),
        ),
    )
    return True


async def apply(
    conn: AsyncConnection,
    *,
    box: Sequence[float] | None = None,
    ids: Sequence[int] | None = None,
    run_id: int | None = None,
    actor: str = ACTOR,
) -> ApplyResult:
    """Classify the places of the scope and write the result. Run it inside a transaction of the caller."""
    _, chk = await source_ids(conn)
    if chk is None:
        raise RuntimeError("The source location-check does not exist. Apply migration 1350 first.")
    checked = await gather(conn, box=box, ids=ids)
    result = ApplyResult(checked=len(checked))
    batch: dict[str, list[Any]] = {"ids": [], "classes": [], "reasons": []}
    for c in checked:
        result.by_class[c.verdict.cls] += 1
        if c.row.get("protected"):
            result.protected += 1
        if c.action.move:
            if await _move(conn, c, chk, run_id, actor):
                result.moved += 1
                result.classes_written += 1
            continue
        if c.action.write_class:
            batch["ids"].append(c.id)
            batch["classes"].append(c.verdict.cls)
            batch["reasons"].append(c.verdict.reason)
    if batch["ids"]:
        cur = await conn.execute(_CLASS_SQL, batch)
        result.classes_written += cur.rowcount or 0
    log.info(
        "Location check: %s places, %s classes written, %s points moved, %s protected.",
        result.checked,
        result.classes_written,
        result.moved,
        result.protected,
    )
    return result


async def apply_after_load(
    conn: AsyncConnection, box: Sequence[float], run_id: int | None
) -> ApplyResult | None:
    """Run the check for the box of an Overture region. A failure logs a warning and changes nothing."""
    try:
        async with conn.transaction():
            return await apply(conn, box=box, run_id=run_id)
    except Exception as exc:  # noqa: BLE001 - the load stays valid when the check fails.
        log.warning("The location check after the load failed: %s", type(exc).__name__)
        return None


@dataclass
class RevertResult:
    moves_reverted: int = 0
    moves_skipped: int = 0
    classes_cleared: int = 0


_REVERT_MOVES_SQL = """
WITH f AS (
  SELECT DISTINCT ON (f.place_id) f.id, f.place_id, f.old_geom, f.new_geom, f.old_geom_source
    FROM core.place_location_fix f
   WHERE f.reverted_at IS NULL
   ORDER BY f.place_id, f.id DESC
), t AS (
  SELECT f.*, p.geom AS cur_geom FROM f JOIN core.place p ON p.id = f.place_id
   WHERE p.status_user IS NULL AND NOT ('geom' = ANY(p.locked_fields))
     AND ST_DWithin(p.geom, f.new_geom, 1)
     FOR UPDATE OF p
)
UPDATE core.place p
   SET geom = t.old_geom,
       city_area_id = (SELECT a.id FROM core.area a
                        WHERE a.kind IN ('city', 'township')
                          AND ST_Intersects(a.geom::geometry, t.old_geom::geometry)
                        ORDER BY ST_Area(a.geom), a.id LIMIT 1),
       field_source = CASE WHEN t.old_geom_source IS NULL THEN p.field_source - 'geom'
                           ELSE p.field_source || jsonb_build_object('geom', t.old_geom_source::int) END,
       location_class = NULL, location_reason = NULL, location_checked_at = NULL,
       updated_at = now(), updated_by = %(actor)s
  FROM t
 WHERE p.id = t.place_id
RETURNING p.id, ST_X(t.cur_geom::geometry), ST_Y(t.cur_geom::geometry),
          ST_X(t.old_geom::geometry), ST_Y(t.old_geom::geometry)
"""


async def revert(conn: AsyncConnection, *, actor: str = ACTOR) -> RevertResult:
    """Put each moved point back and clear each class that the check wrote. Run it in a transaction."""
    result = RevertResult()
    cur = await conn.execute(_REVERT_MOVES_SQL, {"actor": actor})
    for pid, cur_lon, cur_lat, old_lon, old_lat in await cur.fetchall():
        result.moves_reverted += 1
        await conn.execute(
            _AUDIT_SQL,
            (
                actor,
                str(pid),
                "geom",
                Jsonb({"lon": round(cur_lon, 7), "lat": round(cur_lat, 7)}),
                Jsonb({"lon": round(old_lon, 7), "lat": round(old_lat, 7)}),
            ),
        )
    cur = await conn.execute(
        "UPDATE core.place_location_fix SET reverted_at = now(), reverted_by = %s WHERE reverted_at IS NULL",
        (actor,),
    )
    result.moves_skipped = max(0, (cur.rowcount or 0) - result.moves_reverted)
    cur = await conn.execute(
        "UPDATE core.place SET location_class = NULL, location_reason = NULL, location_checked_at = NULL"
        " WHERE location_class IN ('verified', 'moved', 'suspect', 'unknown')"
        "   AND status_user IS NULL AND NOT ('geom' = ANY(locked_fields))"
    )
    result.classes_cleared = cur.rowcount or 0
    return result


# ---------------------------------------------------------------- Google signal (place card)


async def note_google_signal(conn: AsyncConnection, place_id: int, signal: str | None) -> bool:
    """Write the class of a place from the Google signal of its card. Return True when the class changed.

    far: suspect (google-name-far), unless a second source or an address point verified the point.
    near: verified (google), when the class is empty, unknown or suspect by an earlier google-name-far.
    A protected row and a reported row stay.
    """
    if signal == "far":
        sql = (
            "UPDATE core.place SET location_class = 'suspect', location_reason = 'google-name-far',"
            " location_checked_at = now()"
            " WHERE id = %s AND status_user IS NULL AND NOT ('geom' = ANY(locked_fields))"
            "   AND (location_class IS NULL OR location_class IN ('unknown', 'suspect'))"
            "   AND location_reason IS DISTINCT FROM 'google-name-far'"
        )
    elif signal == "near":
        sql = (
            "UPDATE core.place SET location_class = 'verified', location_reason = 'google',"
            " location_checked_at = now()"
            " WHERE id = %s AND status_user IS NULL AND NOT ('geom' = ANY(locked_fields))"
            "   AND (location_class IS NULL OR location_class = 'unknown'"
            "        OR (location_class = 'suspect' AND location_reason = 'google-name-far'))"
        )
    else:
        return False
    cur = await conn.execute(sql, (place_id,))  # type: ignore[arg-type]
    return bool(cur.rowcount)


# ---------------------------------------------------------------- person report ("Wrong location")

REPORT_ROUTE = "places.location"


class LocationError(Exception):
    """A person report failed. The message is safe to show."""


async def report_wrong_location(conn: AsyncConnection, place_id: int, *, user_id: int) -> int | None:
    """Hide the place for both persons, set the person vote closed and the class reported.

    One change set (actor user:<id>, origin ui). Return the change set id, or None when nothing changed.
    """
    from scout.core import changesets as cs

    actor = cs.user_actor(user_id)
    changes: list[cs.Change] = [
        cs.Update(
            "core.place",
            {"id": place_id},
            {
                "status_user": "closed",
                "status_user_by": actor,
                "status_user_at": datetime.now(UTC).isoformat(),
                "location_class": "reported",
                "location_reason": "person",
            },
        ),
        cs.Hide("core.place", {"id": place_id}),
    ]
    try:
        result = await cs.apply(conn, actor, "ui", changes, route=REPORT_ROUTE)
    except cs.RowNotFound:
        raise LocationError("The place does not exist.") from None
    return result.id


async def last_report(conn: AsyncConnection, place_id: int) -> int | None:
    """Return the newest active change set of a "Wrong location" report of the place, or None."""
    cur = await conn.execute(
        """
        SELECT cs.id FROM ops.change_set cs
         WHERE cs.undone_at IS NULL
           AND EXISTS (SELECT 1 FROM ops.audit_log a
                        WHERE a.change_set_id = cs.id AND a.route = %s
                          AND a.table_name = 'core.place' AND a.row_id = %s)
         ORDER BY cs.id DESC LIMIT 1
        """,
        (REPORT_ROUTE, str(place_id)),
    )
    row = await cur.fetchone()
    return int(row[0]) if row else None


async def undo_report(conn: AsyncConnection, place_id: int, change_set_id: int, *, user_id: int) -> None:
    """Undo one "Wrong location" report of the place. Either person can undo it."""
    from scout.core import changesets as cs

    if await last_report(conn, place_id) != change_set_id:
        raise LocationError("No active report with this id exists for the place.")
    try:
        await cs.undo(conn, change_set_id, cs.user_actor(user_id), channel="ui", route=REPORT_ROUTE)
    except cs.ChangeSetError as exc:
        raise LocationError(str(exc)) from None


# ---------------------------------------------------------------- address point lookup (egress)


@dataclass(frozen=True)
class LookupLayer:
    key: str
    provider_key: str
    url: str
    out_fields: tuple[str, ...]
    number_field: str
    name_field: str
    number_is_text: bool


LAYERS: Mapping[str, LookupLayer] = {
    "ugrc": LookupLayer(
        key="ugrc_address_points",
        provider_key="arcgis-services1",
        url="https://services1.arcgis.com/99lidPhWCzftIe9K/arcgis/rest/services/UtahAddressPoints/FeatureServer/0",
        out_fields=(
            "OBJECTID",
            "FullAdd",
            "AddNum",
            "PrefixDir",
            "StreetName",
            "StreetType",
            "SuffixDir",
            "City",
            "ZipCode",
        ),
        number_field="AddNum",
        name_field="StreetName",
        number_is_text=True,
    ),
    "ada": LookupLayer(
        key="ada_address_points",
        provider_key="arcgis-services2",
        url="https://services2.arcgis.com/dgGjZc6xAH5m5JyP/arcgis/rest/services/Address_Points/FeatureServer/21",
        out_fields=("OBJECTID", "AddNum", "StPreDir", "StName", "StSuffix", "StPostDir", "CommName"),
        number_field="AddNum",
        name_field="StName",
        number_is_text=False,
    ),
}


def lookup_where(layer: LookupLayer, addr: Address) -> str:
    """Return the where clause of one lookup. The parser permits only digits, A to Z and spaces."""
    if not addr.number.isdigit() or not _NAME_RE.fullmatch(addr.name):
        raise ValueError("The address has characters that a where clause cannot hold.")
    number = f"'{addr.number}'" if layer.number_is_text else str(int(addr.number))
    return f"{layer.number_field}={number} AND {layer.name_field}='{addr.name}'"


def hit_of(
    layer_name: str, attributes: Mapping[str, Any], geometry: Mapping[str, Any] | None
) -> PointHit | None:
    """Return the address point of one feature, or None with no point geometry."""
    coords = (geometry or {}).get("coordinates")
    if not isinstance(coords, list | tuple) or len(coords) < 2:
        return None
    lon, lat = coords[0], coords[1]
    if not isinstance(lon, int | float) or not isinstance(lat, int | float):
        return None
    a = attributes
    if layer_name == "ugrc":
        return PointHit(
            float(lon), float(lat), a.get("FullAdd"), a.get("PrefixDir"), a.get("City"), a.get("ZipCode")
        )
    parts = [a.get("AddNum"), a.get("StPreDir"), a.get("StName"), a.get("StSuffix"), a.get("StPostDir")]
    full = " ".join(str(p) for p in parts if p not in (None, ""))
    return PointHit(float(lon), float(lat), full or None, a.get("StPreDir"), a.get("CommName"), None)


_SAVE_LOOKUP_SQL = """
INSERT INTO core.place_address_check (place_id, address_key, layer, outcome, point, matched_address,
                                      candidates, checked_at)
VALUES (%(id)s, %(key)s, %(layer)s, %(outcome)s,
        CASE WHEN %(lon)s::float8 IS NULL THEN NULL
             ELSE ST_SetSRID(ST_MakePoint(%(lon)s::float8, %(lat)s::float8), 4326)::geography END,
        %(matched)s, %(n)s, now())
ON CONFLICT (place_id) DO UPDATE
   SET address_key = EXCLUDED.address_key, layer = EXCLUDED.layer, outcome = EXCLUDED.outcome,
       point = EXCLUDED.point, matched_address = EXCLUDED.matched_address, candidates = EXCLUDED.candidates,
       checked_at = EXCLUDED.checked_at
"""


def needs_lookup(c: Checked, checked_at: datetime | None, now: datetime) -> bool:
    """Return True when a place needs an address point lookup. A pure function.

    Only a place with a parsed address and no second source needs one. A current lookup of the same
    address waits LOOKUP_MAX_AGE_DAYS, an error ERROR_RETRY_DAYS.
    """
    if c.address is None or c.row.get("protected") or c.row.get("location_class") == "reported":
        return False
    if c.verdict.cls == "verified" and c.verdict.reason != "address-point":
        return False
    if c.row.get("address_key") != c.address.key(c.state) or checked_at is None:
        return True
    age_days = (now - checked_at).total_seconds() / 86400
    if c.row.get("lookup") == "error":
        return age_days >= ERROR_RETRY_DAYS
    return age_days >= LOOKUP_MAX_AGE_DAYS


def lookup_order(c: Checked, checked_at: datetime | None) -> tuple[int, float, int]:
    """Places with no lookup first (oldest place first), then a changed address, then the oldest lookup."""
    if c.row.get("address_key") is None or checked_at is None:
        return 0, 0.0, c.id
    if c.address is not None and c.row.get("address_key") != c.address.key(c.state):
        return 1, 0.0, c.id
    return 2, checked_at.timestamp(), c.id


@dataclass
class LookupResult:
    planned: int = 0
    sent: int = 0
    outcomes: Counter[str] = field(default_factory=Counter)
    stopped: str | None = None
    #: Places that needed a lookup before this call (all of them, not only the planned ones).
    pending: int = 0
    #: Places with a stored result of this call.
    ids: list[int] = field(default_factory=list)


async def lookup_addresses(
    pool: Any, client: Any, *, limit: int, dry_run: bool = False, ids: Sequence[int] | None = None
) -> LookupResult:
    """Ask the address point layers for the street address of up to limit places.

    client is an ArcgisClient (scout.connectors.arcgis) over scout.egress. A refusal (provider off, global
    pause, budget, block) stops the lookups of that layer. The other layer goes on. Each result goes to
    core.place_address_check in its own statement, so a stopped run loses nothing (resumable).
    """
    from scout.connectors.arcgis import ArcgisLayer, envelope_around, envelope_query

    async with pool.connection() as conn:
        checked = await gather(conn, ids=ids)
        cur = await conn.execute("SELECT place_id, checked_at FROM core.place_address_check")
        when = {int(p): t for p, t in await cur.fetchall()}
    now = datetime.now(UTC)
    pending = sorted(
        (c for c in checked if needs_lookup(c, when.get(c.id), now)),
        key=lambda c: lookup_order(c, when.get(c.id)),
    )
    todo = pending[: max(0, limit)]
    result = LookupResult(planned=len(todo), pending=len(pending))
    if dry_run:
        return result
    layers = {
        name: ArcgisLayer(
            key=spec.key,
            provider_key=spec.provider_key,
            url=spec.url,
            out_fields=spec.out_fields,
            geometry_type="point",
        )
        for name, spec in LAYERS.items()
    }
    off: dict[str, str] = {}
    for c in todo:
        assert c.address is not None
        name = layer_of(c.state)
        if name in off:
            continue
        spec, layer = LAYERS[name], layers[name]
        lat, lon = float(c.row["lat"]), float(c.row["lon"])
        query = envelope_query(envelope_around(lon, lat, LOOKUP_HALF_M), where=lookup_where(spec, c.address))
        res = await client.query(layer, query)
        if res.outcome in ("off", "budget", "blocked", "denied"):
            off[name] = res.outcome
            result.stopped = ", ".join(f"{k} {v}" for k, v in sorted(off.items()))
            log.warning("The address point lookup of layer %s stopped: %s.", name, res.outcome)
            if len(off) == len(LAYERS):
                break
            continue
        result.sent += 1
        if res.outcome in ("ok", "empty"):
            hits = [h for f in res.features if (h := hit_of(name, f.attributes, f.geometry)) is not None]
            outcome, hit, n = pick_address_point(
                c.address, lat, lon, c.row.get("city"), c.row.get("postal_code"), hits
            )
        else:
            outcome, hit, n = "error", None, 0
        result.outcomes[outcome] += 1
        async with pool.connection() as conn:
            await conn.execute(
                _SAVE_LOOKUP_SQL,
                {
                    "id": c.id,
                    "key": c.address.key(c.state),
                    "layer": name,
                    "outcome": outcome,
                    "lon": hit.lon if hit else None,
                    "lat": hit.lat if hit else None,
                    "matched": (hit.full or None) if hit else None,
                    "n": min(n, 32767),
                },
            )
        result.ids.append(c.id)
    return result


# ---------------------------------------------------------------- report (dry run)


def report(checked: Sequence[Checked], *, samples: int = SAMPLES) -> str:
    """Return the text report: counts by class and dataset, by reason, the legacy and AllThePlaces rows,
    and samples of each class. A pure function."""
    lines: list[str] = []
    by_class = Counter(c.verdict.cls for c in checked)
    total = len(checked) or 1
    lines.append(f"Visible places: {len(checked)}")
    for cls in CLASSES[:4]:
        lines.append(f"  {cls:9} {by_class[cls]:6}  {100.0 * by_class[cls] / total:5.1f} %")
    prot = sum(1 for c in checked if c.row.get("protected"))
    reported = sum(1 for c in checked if c.row.get("location_class") == "reported")
    lines.append(f"  protected (locked geom or person vote, never changed): {prot}. reported: {reported}.")
    moves = sum(1 for c in checked if c.action.move)
    writes = sum(1 for c in checked if c.action.write_class)
    lines.append(f"  --apply would write {writes} classes and move {moves} points.")

    lines.append("")
    lines.append("By dataset (verified / moved / suspect / unknown / total):")
    table: dict[str, Counter[str]] = defaultdict(Counter)
    for c in checked:
        table[c.label][c.verdict.cls] += 1
    for label, cnt in sorted(table.items(), key=lambda kv: -sum(kv[1].values())):
        n = sum(cnt.values())
        lines.append(
            f"  {label[:40]:40} {cnt['verified']:6} {cnt['moved']:6} {cnt['suspect']:6}"
            f" {cnt['unknown']:6} {n:7}"
        )

    lines.append("")
    lines.append("By reason:")
    for (cls, reason), n in sorted(Counter((c.verdict.cls, c.verdict.reason) for c in checked).items()):
        lines.append(f"  {cls:9} {reason:22} {n:6}")

    def sub(title: str, rows: Sequence[Checked]) -> None:
        cnt = Counter(c.verdict.cls for c in rows)
        lines.append(f"{title}: {len(rows)} rows. " + ", ".join(f"{k} {cnt[k]}" for k in CLASSES[:4]))

    lines.append("")
    sub(
        "Legacy rows (migration:legacy)",
        [c for c in checked if c.row.get("created_by") == "migration:legacy"],
    )
    atp = [c for c in checked if "AllThePlaces" in c.evidence.datasets]
    low = [c for c in atp if c.row.get("confidence") is not None and float(c.row["confidence"]) < 0.7]
    sub("AllThePlaces rows", atp)
    sub("AllThePlaces rows with confidence below 0.7", low)

    for cls in CLASSES[:4]:
        rows = [c for c in checked if c.verdict.cls == cls]
        if not rows or samples <= 0:
            continue
        lines.append("")
        lines.append(f"Samples: {cls}")
        step = max(1, len(rows) // samples)
        for c in rows[::step][:samples]:
            conf = c.row.get("confidence")
            lines.append(
                f"  {c.id:>7} {str(c.row['name'])[:28]:28} {str(c.row['category'])[:10]:10} {c.label[:22]:22}"
                f" conf={'-' if conf is None else f'{float(conf):.2f}'} {c.verdict.reason:20}"
                f" {float(c.row['lat']):.5f},{float(c.row['lon']):.5f}"
                f" {str(c.row.get('address_line') or '')[:50]}"
            )
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- commands


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m scout.core.location_check", description="Place location check."
    )
    sub = p.add_subparsers(dest="command")
    a = sub.add_parser("audit", help="Classify each visible place. Default: dry run, no write.")
    a.add_argument("--apply", action="store_true", help="Write the classes and move the points.")
    a.add_argument("--dry-run", action="store_true", help="No write (the default).")
    a.add_argument("--samples", type=int, default=SAMPLES, help="Sample rows for each class.")
    lk = sub.add_parser("lookup", help="Address point lookups through scout.egress (arcgis-services1 and 2).")
    lk.add_argument("--limit", type=int, default=300, help="Maximum lookups of this command.")
    lk.add_argument("--dry-run", action="store_true", help="Count the lookups only. Send no request.")
    lk.add_argument("--ids", type=str, default="", help="Comma list of place ids. Default: each place.")
    rv = sub.add_parser("revert", help="Put the moved points back and clear the classes. Default: dry run.")
    rv.add_argument("--apply", action="store_true", help="Write the revert.")
    return p


async def _amain(args: argparse.Namespace) -> int:
    from psycopg_pool import AsyncConnectionPool

    from scout.jobs.config import WorkerConfigError, load_worker_settings

    try:
        settings = load_worker_settings()
    except WorkerConfigError as exc:
        log.error("%s", exc)
        return 2
    pool = AsyncConnectionPool(
        settings.conninfo("scout-location-check"),
        min_size=1,
        max_size=2,
        kwargs={"autocommit": True},
        open=False,
    )
    await pool.open(wait=True, timeout=60)
    try:
        command = args.command or "audit"
        if command == "audit":
            async with pool.connection() as conn:
                checked = await gather(conn)
                print(report(checked, samples=getattr(args, "samples", SAMPLES)), end="")
                if getattr(args, "apply", False):
                    async with conn.transaction():
                        res = await apply(conn)
                    print(f"Applied: {res.classes_written} classes written, {res.moved} points moved.")
                else:
                    print("Dry run. Nothing was written. Add --apply to write.")
            return 0
        if command == "lookup":
            from scout.connectors.arcgis import ArcgisClient, EgressArcgisHttp
            from scout.egress.budget import BudgetedClient
            from scout.egress.http import worker_egress

            http = EgressArcgisHttp(pool, BudgetedClient(pool, worker_egress(pool)), run_id=None)
            ids = [int(v) for v in args.ids.split(",") if v.strip()] or None
            res = await lookup_addresses(
                pool, ArcgisClient(http, max_pages=1), limit=args.limit, dry_run=args.dry_run, ids=ids
            )
            outcomes = ", ".join(f"{k} {v}" for k, v in sorted(res.outcomes.items())) or "none"
            print(f"Lookups planned: {res.planned}. Sent: {res.sent}. Outcomes: {outcomes}.")
            if res.stopped:
                print(f"Stopped: {res.stopped}. Check the providers arcgis-services1 and arcgis-services2.")
                return 1
            return 0
        async with pool.connection() as conn, conn.transaction(force_rollback=not args.apply):
            rv = await revert(conn)
        mode = "Reverted" if args.apply else "Dry run, would revert"
        print(
            f"{mode}: {rv.moves_reverted} moved points, {rv.classes_cleared} classes."
            f" Skipped: {rv.moves_skipped}."
        )
        return 0
    finally:
        await pool.close()


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return asyncio.run(_amain(args))


if __name__ == "__main__":
    raise SystemExit(main())

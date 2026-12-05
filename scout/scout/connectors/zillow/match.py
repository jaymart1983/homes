"""Match of a Zillow row to a listing (work package Z-01).

Owner rule: the same street address and ZIP code, or a point less than 40 m away.
research/zillow-vs-redfin.md adds a loose match: the house number and the ZIP code.

Order of the rules. The first rule with a result wins:
1. address: the same street, the same unit and the same ZIP code (address.same_address).
   Two such listings: the nearer one wins.
2. point: a listing less than POINT_MAX_M away with a compatible unit. Two guards keep a neighbor house out:
   a. Both have a house number: the numbers must be equal.
   b. The listing has no other zpid.
   Two candidates within AMBIGUOUS_M of each other at the same distance: no match.
3. loose: exactly one listing with the same house number and the same ZIP code, no other zpid and
   LOOSE_MAX_M or less away. The units must be the same, or one side has no unit
   (Zillow often gives no unit for a townhouse that Redfin gives with a unit).

decide() is pure. find_match() reads the candidates from core.listing.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from psycopg import AsyncConnection

from scout.connectors.zillow.address import (
    AddressKey,
    address_key,
    same_address,
    units_compatible,
    units_maybe_same,
)

POINT_MAX_M = 40.0
LOOSE_MAX_M = 150.0
AMBIGUOUS_M = 1.0


@dataclass(frozen=True)
class ListingCandidate:
    """One listing that can match a Zillow row."""

    listing_id: int
    address: AddressKey
    distance_m: float | None
    other_zpid: bool


@dataclass(frozen=True)
class Match:
    """The listing of a Zillow row and the rule that found it."""

    listing_id: int
    method: str
    distance_m: float | None


def _nearest(items: Sequence[ListingCandidate]) -> ListingCandidate:
    return min(items, key=lambda c: (c.distance_m is None, c.distance_m or 0.0, c.listing_id))


def decide(
    row: AddressKey, by_number: Sequence[ListingCandidate], by_point: Sequence[ListingCandidate]
) -> Match | None:
    """Return the match of a row, or None (rules in the module text)."""
    exact = [c for c in by_number if same_address(row, c.address)]
    if exact:
        best = _nearest(exact)
        return Match(best.listing_id, "address", best.distance_m)

    near = [
        c
        for c in by_point
        if c.distance_m is not None
        and c.distance_m < POINT_MAX_M
        and not c.other_zpid
        and units_compatible(row, c.address)
        and (
            row.house_number is None
            or c.address.house_number is None
            or row.house_number == c.address.house_number
        )
    ]
    if near:
        near.sort(key=lambda c: (c.distance_m or 0.0, c.listing_id))
        if len(near) > 1 and (near[1].distance_m or 0.0) - (near[0].distance_m or 0.0) < AMBIGUOUS_M:
            near = []
        else:
            return Match(near[0].listing_id, "point", near[0].distance_m)

    if row.house_number is None or row.postal_code is None:
        return None
    loose = [
        c
        for c in by_number
        if c.address.house_number == row.house_number
        and c.address.postal_code == row.postal_code
        and units_maybe_same(row, c.address)
        and not c.other_zpid
        and c.distance_m is not None
        and c.distance_m <= LOOSE_MAX_M
    ]
    if len(loose) == 1:
        return Match(loose[0].listing_id, "loose", loose[0].distance_m)
    return None


_COLUMNS = """
    l.id, l.address_line, l.unit, l.postal_code,
    CASE WHEN %(lon)s::float8 IS NULL THEN NULL
         ELSE ST_Distance(l.geom, ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography) END,
    EXISTS (SELECT 1 FROM core.listing_external_id e
             WHERE e.listing_id = l.id AND e.scheme = 'zillow' AND e.external_id <> %(zpid)s)
"""


def _candidates(rows: Sequence[tuple]) -> list[ListingCandidate]:
    return [
        ListingCandidate(
            listing_id=int(r[0]),
            address=address_key(r[1], r[2], r[3]),
            distance_m=None if r[4] is None else float(r[4]),
            other_zpid=bool(r[5]),
        )
        for r in rows
    ]


_REDFIN_ONLY = """
               AND l.id <> %(exclude)s
               AND EXISTS (SELECT 1 FROM core.listing_external_id r
                            WHERE r.listing_id = l.id AND r.scheme = 'redfin')"""


async def find_match(
    conn: AsyncConnection,
    *,
    zpid: str,
    row: AddressKey,
    lat: float | None,
    lon: float | None,
    redfin_only: bool = False,
    exclude: int = 0,
) -> Match | None:
    """Read the candidate listings and return the match, or None.

    redfin_only: use only listings with a Redfin id, and never the listing exclude.
    """
    params = {
        "zpid": zpid,
        "lat": lat,
        "lon": lon,
        "zip": row.postal_code,
        "num": row.house_number,
        "exclude": exclude,
    }
    extra = _REDFIN_ONLY if redfin_only else ""
    by_number: list[ListingCandidate] = []
    if row.house_number and row.postal_code:
        cur = await conn.execute(
            f"""
            SELECT {_COLUMNS}
              FROM core.listing l
             WHERE l.postal_code = %(zip)s
               AND upper(btrim(l.address_line)) LIKE %(num)s || ' %%'{extra}
             LIMIT 50
            """,  # noqa: S608 - _COLUMNS and extra are constants. Each value is a parameter.
            params,
        )
        by_number = _candidates(await cur.fetchall())
    by_point: list[ListingCandidate] = []
    if lat is not None and lon is not None:
        cur = await conn.execute(
            f"""
            SELECT {_COLUMNS}
              FROM core.listing l
             WHERE ST_DWithin(l.geom, ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography,
                              %(max)s){extra}
             LIMIT 20
            """,  # noqa: S608 - _COLUMNS and extra are constants. Each value is a parameter.
            params | {"max": POINT_MAX_M},
        )
        by_point = _candidates(await cur.fetchall())
    return decide(row, by_number, by_point)

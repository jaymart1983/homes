"""The listing sink of the Zillow connectors (work package Z-01).

Steps for each Zillow row, inside the data transaction of the run:
1. Area: the collection area (core.area.collect) that contains the point.
2. Resolve: the listing of the zpid (core.listing_external_id, scheme zillow), else the match rules
   of match.py. A match stores the zpid as an external id of the listing.
   2b. The zpid has a Zillow-only listing, and a Redfin listing now matches the row (Redfin lists the
   home now, and the Redfin merge did not find the Zillow-only listing): the zpid moves to the Redfin
   listing. The Zillow-only listing becomes off_market with an event. It keeps its marks and notes.
3. No match: create a Zillow-only listing only for an active row of a built home in a collection area,
   at any price (no price band since 2026-11-20). Else store the row in core.listing_zillow with a
   skip_reason.
   Owner decision: FSBO, auction, bank owned, builder spec homes and agent listings. Never an offMarket row.
   Never a builder plan (not a built house). Since 2026-11-20 the sweep reads only the owner-and-other
   search (client.py). Agent rows then come mostly from the import or a reprocess of old raw records.
4. Price: store the Zillow price in core.listing_source_price. Show the newer price (source_price.py).
5. Zillow-only listing (no Redfin id): update its columns and its status. offMarket sets off_market.
   A listing with a Redfin id keeps the Redfin status and the Redfin columns. This is also true when the
   owner-and-other search stops to return its zpid (reconcile.py, rule 1).
6. Store the state of the zpid in core.listing_zillow.

Reprocess rule (same as work package L6, merge.py): a reprocess run is not a sighting. It reads the last
raw record of each zpid, also of a zpid that left the Zillow search. Thus the sink uses the time and the
run of the raw record (raw.record.last_seen_at and last_run_id) for each last_seen_at and last_run_id.
It never moves these values back. A raw record that is not newer than the last status event of the
listing changes no status and resets no miss_count. A listing that a reprocess run creates gets the time
and the run of the raw record. Thus the reconcile step sets it off_market when the zpid left the search.

Column rules (proposal-data-first.md section 3.6, step 4): skip a column in locked_fields. Skip a column
whose field_source names a source with a better trust_rank. Each changed column writes an ops.audit_log row.

The router: work package L6 registers the listing sink of Redfin. ListingSinkRouter gives the candidates of
the Zillow connectors to ZillowListingSink and each other candidate to the earlier sink.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from scout.connectors.zillow.address import address_key, listing_unit_and_key
from scout.connectors.zillow.match import Match, find_match
from scout.connectors.zillow.rows import LISTING_KIND, SUBTYPE_LABEL, ZillowRow
from scout.ingest.connector import Candidate
from scout.ingest.sinks import EntitySink, NoSinkError, SinkResult, get_sink, register_sink, unregister_sink
from scout.ingest.source_price import ACTIVE_STATUSES, in_band, record_source_price, refresh_shown_price

if TYPE_CHECKING:
    from scout.ingest.context import RunContext

log = logging.getLogger(__name__)

SOURCE_SLUG = "realtyapi-zillow"
ACTOR = "connector:realtyapi-zillow"
LOCAL_TZ = ZoneInfo("America/Denver")
# Columns of a Zillow-only listing that a Zillow row updates (with the merge rules).
UPDATE_COLUMNS = (
    "beds",
    "baths",
    "sqft",
    "lot_sqft",
    "year_built",
    "property_type",
    "photo_count",
    "listing_office",
    "listing_kind",
)


# Event kinds that write the status of a listing.
STATUS_EVENT_KINDS = ("listed", "status_change", "off_market", "relisted", "sold")


_REPROCESS_MARK = "last_seen_at = %(seen_at)s, last_run_id = coalesce(%(run)s, last_run_id)"


@dataclass(frozen=True)
class Sighting:
    """The time and the run of one row.

    is_sighting is False in a reprocess run. at is None for "now" (a sighting).
    """

    at: datetime | None
    run_id: int | None
    is_sighting: bool


async def read_sighting(conn: AsyncConnection, ctx: RunContext, raw_id: int) -> Sighting:
    """Return the sighting of the row. A reprocess run uses the time and the run of the raw record."""
    if ctx.run_kind != "reprocess":
        return Sighting(None, ctx.run_id, True)
    cur = await conn.execute("SELECT last_seen_at, last_run_id FROM raw.record WHERE id = %s", (raw_id,))
    found = await cur.fetchone()
    if found is None:
        # No raw record: the oldest time. The row moves no time and changes no status.
        return Sighting(datetime.min.replace(tzinfo=UTC), None, False)
    return Sighting(found[0], found[1], False)


def _local_day(value: datetime | None) -> date | None:
    return value.astimezone(LOCAL_TZ).date() if value else None


def _columns(row: ZillowRow) -> dict[str, Any]:
    return {
        "beds": row.beds,
        "baths": row.baths,
        "sqft": row.sqft,
        "lot_sqft": row.lot_sqft,
        "year_built": row.year_built,
        "property_type": row.property_type,
        "photo_count": row.photo_count,
        "listing_office": row.broker or row.builder,
        "listing_kind": LISTING_KIND[row.subtype],
    }


async def _scalar(conn: AsyncConnection, query: str, params: Any) -> Any:
    cur = await conn.execute(query, params)  # type: ignore[arg-type]
    found = await cur.fetchone()
    return None if found is None else found[0]


async def collection_area(conn: AsyncConnection, lat: float, lon: float) -> int | None:
    """Return the smallest collection area that contains the point, or None."""
    return await _scalar(
        conn,
        """
        SELECT a.id FROM core.area a
          JOIN (SELECT ST_SetSRID(ST_MakePoint(%s, %s), 4326) AS g) p ON a.geom && p.g::geography
         WHERE a.collect AND ST_Intersects(a.geom::geometry, p.g)
         ORDER BY ST_Area(a.geom::geometry) LIMIT 1
        """,
        (lon, lat),
    )


async def _area_of_kind(
    conn: AsyncConnection, kinds: tuple[str, ...], lat: float, lon: float
) -> tuple | None:
    cur = await conn.execute(
        """
        SELECT a.id, a.name FROM core.area a
          JOIN (SELECT ST_SetSRID(ST_MakePoint(%s, %s), 4326) AS g) p ON a.geom && p.g::geography
         WHERE a.kind = ANY(%s) AND ST_Intersects(a.geom::geometry, p.g)
         ORDER BY ST_Area(a.geom::geometry) LIMIT 1
        """,
        (lon, lat, list(kinds)),
    )
    return await cur.fetchone()


async def _has_redfin_id(conn: AsyncConnection, listing_id: int) -> bool:
    return bool(
        await _scalar(
            conn,
            "SELECT EXISTS (SELECT 1 FROM core.listing_external_id"
            " WHERE listing_id = %s AND scheme = 'redfin')",
            (listing_id,),
        )
    )


async def _event(
    conn: AsyncConnection,
    ctx: RunContext,
    listing_id: int,
    kind: str,
    *,
    price: int | None,
    status: str,
    detail: dict[str, Any],
    raw_id: int,
) -> None:
    await conn.execute(
        """
        INSERT INTO core.listing_event
               (listing_id, at, kind, price, status, detail, source_id, run_id, raw_record_id)
        VALUES (%s, now(), %s, %s, %s, %s, %s, %s, %s)
        """,
        (listing_id, kind, price, status, Jsonb(detail), ctx.source_id, ctx.run_id, raw_id),
    )


def _json_value(value: Any) -> Any:
    """Return a value that JSON can hold. numeric columns (baths) come back as Decimal."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, date | datetime):
        return value.isoformat()
    return value


async def _audit(
    conn: AsyncConnection, listing_id: int, field: str | None, old: Any, new: Any, action: str
) -> None:
    await conn.execute(
        """
        INSERT INTO ops.audit_log (actor, channel, table_name, row_id, action, field, old_value, new_value)
        VALUES (%s, 'connector', 'core.listing', %s, %s, %s, %s, %s)
        """,
        (ACTOR, str(listing_id), action, field, Jsonb(_json_value(old)), Jsonb(_json_value(new))),
    )


class ZillowListingSink:
    """Writes one Zillow candidate (steps in the module text)."""

    async def apply(
        self, conn: AsyncConnection, ctx: RunContext, candidate: Candidate, raw_id: int
    ) -> SinkResult:
        row = ZillowRow.from_data(candidate.data)
        seen = await read_sighting(conn, ctx, raw_id)
        key = address_key(row.street_line, None, row.postal_code)
        area_id = await collection_area(conn, row.lat, row.lon) if row.has_point else None  # type: ignore[arg-type]

        listing_id: int | None = None
        method = "none"
        distance: float | None = None
        known = await conn.execute(
            """
            SELECT e.listing_id, z.match_method, z.match_distance_m
              FROM core.listing_external_id e
              LEFT JOIN core.listing_zillow z ON z.zpid = e.external_id
             WHERE e.scheme = 'zillow' AND e.external_id = %s
            """,
            (row.zpid,),
        )
        found = await known.fetchone()
        if found is not None:
            listing_id, method, distance = int(found[0]), found[1] or "address", found[2]
            if row.is_active and not await _has_redfin_id(conn, listing_id):
                # Step 2b: a Zillow-only listing that Redfin now lists. Move the zpid to the Redfin listing.
                better = await find_match(
                    conn,
                    zpid=row.zpid,
                    row=key,
                    lat=row.lat,
                    lon=row.lon,
                    redfin_only=True,
                    exclude=listing_id,
                )
                if better is not None:
                    await self._retire(conn, ctx, listing_id, better.listing_id, row, raw_id)
                    listing_id, method, distance = better.listing_id, better.method, better.distance_m
                    await self._link(conn, listing_id, row)
        else:
            match: Match | None = None
            if area_id is not None or not row.has_point:
                match = await find_match(conn, zpid=row.zpid, row=key, lat=row.lat, lon=row.lon)
            if match is not None:
                listing_id, method, distance = match.listing_id, match.method, match.distance_m
                await self._link(conn, listing_id, row)

        skip = None
        created = False
        if listing_id is None:
            skip = self._skip_reason(row, area_id)
            if skip is None:
                listing_id = await self._create(conn, ctx, row, raw_id, seen)
                method, created = "created", True
                await self._link(conn, listing_id, row)

        updated = False
        if listing_id is not None and not created:
            updated = await self._update_zillow_only(conn, ctx, listing_id, row, raw_id, seen)
        if listing_id is not None:
            await record_source_price(
                conn,
                listing_id=listing_id,
                source_id=ctx.source_id,
                price=row.price,
                price_changed_at=row.price_changed_at,
                listed_at=row.listed_at,
                is_active=row.is_active,
                run_id=seen.run_id,
                raw_record_id=raw_id,
                seen_at=seen.at,
            )
            if await refresh_shown_price(
                conn, listing_id, actor=ACTOR, run_id=ctx.run_id, raw_record_id=raw_id
            ):
                updated = True

        await conn.execute(
            """
            INSERT INTO core.listing_zillow AS z
                   (zpid, listing_id, area_id, match_method, match_distance_m, subtype, listing_status,
                    marketing_status, price, skip_reason, last_run_id, raw_record_id, last_seen_at)
            VALUES (%(zpid)s, %(listing)s, %(area)s, %(method)s, %(distance)s, %(subtype)s, %(lstatus)s,
                    %(mstatus)s, %(price)s, %(skip)s, %(run)s, %(raw)s,
                    coalesce(%(seen_at)s::timestamptz, now()))
            ON CONFLICT (zpid) DO UPDATE
               SET listing_id = excluded.listing_id, area_id = excluded.area_id,
                   match_method = excluded.match_method, match_distance_m = excluded.match_distance_m,
                   subtype = excluded.subtype, listing_status = excluded.listing_status,
                   marketing_status = excluded.marketing_status, price = excluded.price,
                   skip_reason = excluded.skip_reason,
                   last_seen_at = greatest(z.last_seen_at, excluded.last_seen_at),
                   last_run_id = greatest(z.last_run_id, excluded.last_run_id),
                   raw_record_id = excluded.raw_record_id
            """,
            {
                "zpid": row.zpid,
                "listing": listing_id,
                "area": area_id,
                "method": method if listing_id is not None else "none",
                "distance": distance,
                "subtype": row.subtype,
                "lstatus": row.listing_status,
                "mstatus": row.marketing_status,
                "price": row.price,
                "skip": skip,
                "run": seen.run_id,
                "raw": raw_id,
                "seen_at": seen.at,
            },
        )
        return SinkResult(entity_id=listing_id, created=created, updated=updated)

    # -- steps

    @staticmethod
    def _skip_reason(row: ZillowRow, area_id: int | None) -> str | None:
        if not row.is_active:
            return "off_market"
        if row.is_builder_plan:
            return "builder_plan"
        if not row.has_point:
            return "no_point"
        if area_id is None:
            return "outside_area"
        return None

    @staticmethod
    async def _link(conn: AsyncConnection, listing_id: int, row: ZillowRow) -> None:
        await conn.execute(
            """
            INSERT INTO core.listing_external_id (scheme, external_id, listing_id, portal_path)
            VALUES ('zillow', %s, %s, %s)
            ON CONFLICT (scheme, external_id) DO UPDATE SET listing_id = excluded.listing_id,
                                                           portal_path = excluded.portal_path
            """,
            (row.zpid, listing_id, row.portal_path),
        )

    @staticmethod
    async def _retire(
        conn: AsyncConnection, ctx: RunContext, old_id: int, new_id: int, row: ZillowRow, raw_id: int
    ) -> None:
        """Set a Zillow-only listing off_market, because a Redfin listing is the same home.

        The listing keeps its marks and notes. A listing with a locked status keeps its status.
        """
        cur = await conn.execute(
            "SELECT status, list_price, locked_fields FROM core.listing WHERE id = %s FOR UPDATE", (old_id,)
        )
        current = await cur.fetchone()
        if current is None or current[0] == "off_market" or "status" in (current[2] or []):
            return
        await conn.execute(
            """
            UPDATE core.listing
               SET status = 'off_market', off_market_date = %(today)s, status_detail = %(detail)s,
                   field_source = field_source || jsonb_build_object('status', %(source)s::int),
                   updated_at = now(), updated_by = %(actor)s
             WHERE id = %(id)s
            """,
            {
                "today": datetime.now(UTC).astimezone(LOCAL_TZ).date(),
                "detail": f"Zillow: same home as listing {new_id}",
                "source": ctx.source_id,
                "actor": ACTOR,
                "id": old_id,
            },
        )
        await _audit(conn, old_id, "status", current[0], "off_market", "update")
        await _event(
            conn,
            ctx,
            old_id,
            "off_market",
            price=current[1],
            status="off_market",
            detail={
                "source": SOURCE_SLUG,
                "zpid": row.zpid,
                "reason": "same_home_as_redfin_listing",
                "listing_id": new_id,
            },
            raw_id=raw_id,
        )
        log.info("A Zillow-only listing is now a Redfin listing. The sink set listing %s off_market.", old_id)

    @staticmethod
    async def _create(
        conn: AsyncConnection, ctx: RunContext, row: ZillowRow, raw_id: int, seen: Sighting
    ) -> int:
        assert row.lat is not None and row.lon is not None
        city = await _area_of_kind(conn, ("city", "township"), row.lat, row.lon)
        zip_area = await _area_of_kind(conn, ("zip",), row.lat, row.lon)
        county = await _area_of_kind(conn, ("county",), row.lat, row.lon)
        key = address_key(row.street_line, None, row.postal_code)
        unit, listing_key = listing_unit_and_key(row.street_line, row.postal_code)
        columns = _columns(row) | {
            "address_line": row.street_line,
            "unit": unit,
            "city": row.city,
            "state": row.state,
            "postal_code": key.postal_code or row.postal_code,
            "county": county[1].removesuffix(" County") if county else None,
            "list_price": row.price,
            "list_date": _local_day(row.listed_at),
            "status": "active",
            "status_detail": f"Zillow: {SUBTYPE_LABEL[row.subtype]}",
        }
        field_source = {name: ctx.source_id for name, value in columns.items() if value is not None}
        cur = await conn.execute(
            """
            INSERT INTO core.listing (
              address_line, unit, city, state, postal_code, county, address_key, geom, city_area_id,
              zip_area_id,
              status, status_detail, list_price, list_date, beds, baths, sqft, lot_sqft, year_built,
              property_type, listing_office, listing_kind, photo_count, in_band,
              source_id, last_run_id, last_seen_at, created_by, updated_by, field_source)
            VALUES (
              %(address_line)s, %(unit)s, %(city)s, %(state)s, %(postal_code)s, %(county)s, %(address_key)s,
              ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography, %(city_area)s, %(zip_area)s,
              %(status)s, %(status_detail)s, %(list_price)s, %(list_date)s, %(beds)s, %(baths)s, %(sqft)s,
              %(lot_sqft)s, %(year_built)s, %(property_type)s, %(listing_office)s, %(listing_kind)s,
              %(photo_count)s, %(in_band)s, %(source)s, %(run)s, coalesce(%(seen_at)s::timestamptz, now()),
              %(actor)s, %(actor)s, %(field_source)s)
            RETURNING id
            """,
            columns
            | {
                "address_key": listing_key,
                "lat": row.lat,
                "lon": row.lon,
                "city_area": city[0] if city else None,
                "zip_area": zip_area[0] if zip_area else None,
                "in_band": in_band(row.price),
                "source": ctx.source_id,
                "run": seen.run_id,
                "seen_at": seen.at,
                "actor": ACTOR,
                "field_source": Jsonb(field_source),
            },
        )
        new = await cur.fetchone()
        assert new is not None
        listing_id = int(new[0])
        await _event(
            conn,
            ctx,
            listing_id,
            "listed",
            price=row.price,
            status="active",
            detail={"source": SOURCE_SLUG, "zpid": row.zpid, "subtype": row.subtype},
            raw_id=raw_id,
        )
        await _audit(conn, listing_id, None, None, None, "insert")
        return listing_id

    @staticmethod
    async def _update_zillow_only(
        conn: AsyncConnection, ctx: RunContext, listing_id: int, row: ZillowRow, raw_id: int, seen: Sighting
    ) -> bool:
        """Update a listing with no Redfin id. Return True when a column or the status changed."""
        if await _has_redfin_id(conn, listing_id):
            return False
        cur = await conn.execute(
            f"""
            SELECT status, field_source, locked_fields, last_seen_at, {", ".join(UPDATE_COLUMNS)}
              FROM core.listing WHERE id = %s FOR UPDATE
            """,  # noqa: S608 - the column names are constants.
            (listing_id,),
        )
        current = await cur.fetchone()
        assert current is not None
        status, field_source, locked = current[0], dict(current[1] or {}), set(current[2] or [])
        old = dict(zip(UPDATE_COLUMNS, current[4:], strict=True))
        # The sighting columns of this write. A sighting sets the time to now and resets miss_count.
        # A reprocess run moves the time only forward. It resets miss_count only for a raw record that
        # is newer than the last sighting and newer than the last status event of the listing.
        status_open = True
        if seen.is_sighting:
            mark = "last_seen_at = now(), last_run_id = %(run)s, miss_count = 0"
        else:
            assert seen.at is not None
            status_at = await _scalar(
                conn,
                "SELECT max(at) FROM core.listing_event WHERE listing_id = %s AND kind = ANY(%s)",
                (listing_id, list(STATUS_EVENT_KINDS)),
            )
            status_open = status_at is None or seen.at > status_at
            if current[3] is not None and seen.at <= current[3]:
                mark = ""
            elif status_open:
                mark = f"{_REPROCESS_MARK}, miss_count = 0"
            else:
                mark = _REPROCESS_MARK
        mark_params = {"run": seen.run_id, "seen_at": seen.at, "id": listing_id}
        cur = await conn.execute("SELECT id, trust_rank FROM core.source")
        ranks = {int(r[0]): int(r[1]) for r in await cur.fetchall()}
        own_rank = ranks.get(ctx.source_id, 50)
        changes: dict[str, Any] = {}
        for name, value in _columns(row).items():
            if value is None or name in locked or old.get(name) == value:
                continue
            owner = field_source.get(name)
            if owner is not None and int(owner) != ctx.source_id and ranks.get(int(owner), 100) < own_rank:
                continue
            if name == "baths" and old.get(name) is not None and float(old[name]) == float(value):
                continue
            changes[name] = value

        new_status = status
        if "status" not in locked and status_open:
            if not row.is_active and status != "off_market":
                new_status = "off_market"
            elif row.is_active and status in ("off_market", "unknown"):
                new_status = "active"
        if not changes and new_status == status:
            if mark:
                await conn.execute(
                    f"UPDATE core.listing SET {mark} WHERE id = %(id)s",  # noqa: S608 - mark is a constant.
                    mark_params,
                )
            return False

        assignments = [f"{name} = %({name})s" for name in changes]
        params: dict[str, Any] = dict(changes)
        sources = {name: ctx.source_id for name in changes}
        if new_status != status:
            assignments.append("status = %(status)s")
            assignments.append("off_market_date = CASE WHEN %(status)s = 'off_market' THEN %(today)s END")
            params |= {"status": new_status, "today": datetime.now(UTC).astimezone(LOCAL_TZ).date()}
            sources["status"] = ctx.source_id
        await conn.execute(
            f"""
            UPDATE core.listing
               SET {", ".join(assignments)}, field_source = field_source || %(sources)s,
                   {mark + "," if mark else ""}
                   updated_at = now(), updated_by = %(actor)s
             WHERE id = %(id)s
            """,  # noqa: S608 - the column names come from UPDATE_COLUMNS. mark is a constant.
            params | mark_params | {"sources": Jsonb(sources), "actor": ACTOR},
        )
        for name, value in changes.items():
            await _audit(conn, listing_id, name, old.get(name), value, "update")
        if new_status != status:
            await _audit(conn, listing_id, "status", status, new_status, "update")
            kind = "off_market" if new_status == "off_market" else "relisted"
            await _event(
                conn,
                ctx,
                listing_id,
                kind,
                price=row.price,
                status=new_status,
                detail={"source": SOURCE_SLUG, "zpid": row.zpid, "marketing_status": row.marketing_status},
                raw_id=raw_id,
            )
        return True


def _as_datetime(value: Any) -> datetime | None:
    """Return a list_date of a candidate (a date or an ISO text) as a time at 00:00 UTC, or None."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    if isinstance(value, str):
        try:
            day = date.fromisoformat(value[:10])
        except ValueError:
            return None
        return datetime(day.year, day.month, day.day, tzinfo=UTC)
    return None


async def _listing_of(conn: AsyncConnection, data: Mapping[str, Any]) -> int | None:
    """Return the listing of the external id of a candidate (keys id_scheme and scheme_external_id of L5)."""
    scheme, external = data.get("id_scheme"), data.get("scheme_external_id")
    if not scheme or not external:
        return None
    return await _scalar(
        conn,
        "SELECT listing_id FROM core.listing_external_id WHERE scheme = %s AND external_id = %s",
        (str(scheme), str(external)),
    )


async def _has_other_price(conn: AsyncConnection, listing_id: int, source_id: int) -> bool:
    return bool(
        await _scalar(
            conn,
            "SELECT EXISTS (SELECT 1 FROM core.listing_source_price"
            " WHERE listing_id = %s AND source_id <> %s)",
            (listing_id, source_id),
        )
    )


class ListingSinkRouter:
    """The listing sink of the registry. It chooses the sink by the connector key of the run.

    A candidate of another connector (Redfin, L5) goes to the default sink (L6). For a listing with a
    price of another source (core.listing_source_price), the router keeps the owner rule "show the newer
    price" in these steps:
    1. It stores the price of the candidate as the price of its source (record_source_price).
    2. It writes the newer price to the listing (refresh_shown_price).
    3. If an other source has the shown price, the candidate goes to L6 with the shown price.
       L6 thus sees no price change and writes no price_change event.
    Without these steps, L6 and the Zillow sink would change the price each day.
    A listing with no price of another source goes to L6 with no change.
    """

    def __init__(self, default: EntitySink | None) -> None:
        self.default = default
        self._by_connector: dict[str, EntitySink] = {}

    def add(self, connector_key: str, sink: EntitySink) -> None:
        self._by_connector[connector_key] = sink

    async def apply(
        self, conn: AsyncConnection, ctx: RunContext, candidate: Candidate, raw_id: int
    ) -> SinkResult:
        sink = self._by_connector.get(ctx.connector_key)
        if sink is not None:
            return await sink.apply(conn, ctx, candidate, raw_id)
        if self.default is None:
            raise NoSinkError(f"No listing sink exists for the connector {ctx.connector_key!r}.")
        data = candidate.data
        listing_id = await _listing_of(conn, data)
        if listing_id is not None and await _has_other_price(conn, listing_id, ctx.source_id):
            candidate = await self._keep_newer_price(conn, ctx, listing_id, candidate, raw_id)
            return await self.default.apply(conn, ctx, candidate, raw_id)
        result = await self.default.apply(conn, ctx, candidate, raw_id)
        new_id = result.entity_id
        if listing_id is None and new_id is not None and await _has_other_price(conn, new_id, ctx.source_id):
            # L6 linked the candidate to a Zillow-only listing by its address. Store this price too.
            await self._record(conn, ctx, new_id, data, raw_id)
            await refresh_shown_price(conn, new_id, actor=ACTOR, run_id=ctx.run_id, raw_record_id=raw_id)
        return result

    @staticmethod
    async def _record(
        conn: AsyncConnection, ctx: RunContext, listing_id: int, data: Mapping[str, Any], raw_id: int
    ) -> None:
        price = data.get("list_price")
        await record_source_price(
            conn,
            listing_id=listing_id,
            source_id=ctx.source_id,
            price=price if isinstance(price, int) and not isinstance(price, bool) else None,
            price_changed_at=None,
            listed_at=_as_datetime(data.get("list_date")),
            is_active=str(data.get("status")) in ACTIVE_STATUSES,
            run_id=ctx.run_id,
            raw_record_id=raw_id,
        )

    async def _keep_newer_price(
        self, conn: AsyncConnection, ctx: RunContext, listing_id: int, candidate: Candidate, raw_id: int
    ) -> Candidate:
        await self._record(conn, ctx, listing_id, candidate.data, raw_id)
        await refresh_shown_price(conn, listing_id, actor=ACTOR, run_id=ctx.run_id, raw_record_id=raw_id)
        cur = await conn.execute(
            "SELECT list_price, (field_source ->> 'list_price')::int FROM core.listing WHERE id = %s",
            (listing_id,),
        )
        shown = await cur.fetchone()
        if shown is None or shown[0] is None or shown[1] is None or int(shown[1]) == ctx.source_id:
            return candidate
        if candidate.data.get("list_price") == shown[0]:
            return candidate
        return replace(candidate, data={**candidate.data, "list_price": int(shown[0])})


ZILLOW_SINK = ZillowListingSink()


def install_listing_sink(*connector_keys: str) -> ListingSinkRouter:
    """Put the router in the sink registry and give it the Zillow connector keys.

    The package import calls it after it imported scout.ingest.merge (L6), and each Zillow connector
    calls it again when it starts. An earlier listing sink (work package L6) stays the default of the router.
    """
    try:
        current = get_sink("listing")
    except NoSinkError:
        current = None
    if isinstance(current, ListingSinkRouter):
        router = current
    else:
        router = ListingSinkRouter(current)
        unregister_sink("listing")
        register_sink("listing", router)
    for key in connector_keys:
        router.add(key, ZILLOW_SINK)
    return router

"""Fetch and store the parcel of one listing (work package PC-4).

Steps:
1. build_source() selects the layers of the county. Salt Lake City listings also use the city layer.
2. match_parcel() of PC-2 sends the attribute query first (when the listing has an APN), then the point
   query, then the 5 m buffer query.
3. One transaction stores the result:
   - one raw.record for each parcel number that a layer returned (only the allowlisted fields),
   - one raw.record with parse_status "reject" for each layer error with an answer from the server
     (for example an ArcGIS error object with HTTP 200). An error never gives a parcel row.
   - the parcel row (core.parcel) and the match (core.listing_context), through store_match() of PC-2.
4. When the match could not finish because of an error, the transaction keeps the old match of the listing.

The caller supplies the ParcelHttp (EgressParcelHttp in the worker) and the database connection.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from psycopg import AsyncConnection

from scout.connectors.parcels.layers import LAYERS, LAYERS_BY_KEY, SLCO_PARCELS
from scout.connectors.parcels.query import ParcelQueryError
from scout.connectors.parcels.source import FetchLog, ParcelHttp, build_source
from scout.ingest.connector import RawItem
from scout.ingest.raw_store import set_parse_result, store_raw
from scout.records.apn import ApnError, normalize_apn
from scout.records.match import ListingInput, MatchMethod, MatchResult, match_parcel, store_match

log = logging.getLogger(__name__)

SOURCE_SLUGS = tuple(sorted({layer.source_slug for layer in LAYERS}))


@dataclass(frozen=True)
class ParcelOutcome:
    """Result for one listing. status is ok (a match result was stored) or error (no match result)."""

    listing_id: int
    status: str
    method: MatchMethod | None
    parcel_id: int | None
    queries: int
    errors: tuple[ParcelQueryError, ...]
    stored_errors: int
    raw_records: int


def _now() -> datetime:
    return datetime.now(UTC)


async def source_ids(conn: AsyncConnection) -> dict[str, int]:
    """Return the core.source id of each parcel source slug. Raise RuntimeError when one is missing."""
    cur = await conn.execute("SELECT slug, id FROM core.source WHERE slug = ANY(%s)", (list(SOURCE_SLUGS),))
    found = {str(slug): int(sid) for slug, sid in await cur.fetchall()}
    missing = sorted(set(SOURCE_SLUGS) - set(found))
    if missing:
        raise RuntimeError(f"The parcel sources {missing} are not in core.source. Apply migration 0360.")
    return found


def _apn_of(layer_key: str, attributes: dict[str, Any] | Any) -> str | None:
    layer = LAYERS_BY_KEY[layer_key]
    try:
        return normalize_apn(attributes.get(layer.id_field))
    except ApnError:
        return None


async def _store_features(
    conn: AsyncConnection, fetch_log: FetchLog, ids: dict[str, int], run_id: int | None
) -> dict[tuple[str, str], int]:
    """Write one raw.record for each (layer, parcel number). Return the raw id of each pair."""
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for layer, feature in fetch_log.features:
        apn = _apn_of(layer.key, feature.attributes)
        if apn is None:
            continue
        rows = grouped.setdefault((layer.key, apn), [])
        attrs = dict(feature.attributes)
        if attrs not in rows:
            rows.append(attrs)
    raw_ids: dict[tuple[str, str], int] = {}
    for (layer_key, apn), rows in grouped.items():
        layer = LAYERS_BY_KEY[layer_key]
        item = RawItem(
            external_id=f"{layer_key}:{apn}",
            payload={"layer": layer_key, "rows": rows},
            source_url=layer.url,
        )
        stored = await store_raw(conn, source_id=ids[layer.source_slug], run_id=run_id, item=item)  # type: ignore[arg-type]
        await set_parse_result(conn, stored.id, status="ok", entity_type="parcel")
        raw_ids[(layer_key, apn)] = stored.id
    return raw_ids


async def _store_errors(
    conn: AsyncConnection, fetch_log: FetchLog, ids: dict[str, int], run_id: int | None, listing_id: int
) -> int:
    """Write one raw.record with parse_status reject for each error with a server answer."""
    stored = 0
    for error in fetch_log.errors:
        if not error.response_error:
            continue
        layer = LAYERS_BY_KEY[error.layer_key]
        item = RawItem(
            external_id=f"{layer.key}:error:listing:{listing_id}",
            payload={**error.as_payload(), "listing_id": listing_id},
            source_url=layer.url,
        )
        raw = await store_raw(conn, source_id=ids[layer.source_slug], run_id=run_id, item=item)  # type: ignore[arg-type]
        await set_parse_result(conn, raw.id, status="reject", error=str(error)[:500], entity_type="parcel")
        stored += 1
    return stored


def _layer_of(result: MatchResult, county_fips: str) -> str:
    if result.parcel is not None:
        key = result.parcel.flags.get("source_layer")
        if isinstance(key, str) and key in LAYERS_BY_KEY:
            return key
    for layer in LAYERS:
        if layer.county_fips == county_fips:
            return layer.key
    return SLCO_PARCELS.key


async def fetch_listing_parcel(
    conn: AsyncConnection,
    http: ParcelHttp,
    listing: ListingInput,
    *,
    actor: str,
    in_slc: bool = False,
    run_id: int | None = None,
    clock: Callable[[], datetime] = _now,
) -> ParcelOutcome:
    """Find, match and store the parcel of one listing. The caller commits the connection."""
    if listing.listing_id is None:
        raise ValueError("The listing has no id. The parcel result cannot be stored.")
    source = build_source(listing.county_fips, http, in_slc=in_slc, clock=clock)
    result: MatchResult | None = None
    try:
        result = await match_parcel(listing, source)
    except ParcelQueryError as exc:
        log.warning("Listing %s: the parcel match stopped. %s", listing.listing_id, exc)
    fetch_log = source.log
    ids = await source_ids(conn)
    parcel_id: int | None = None
    async with conn.transaction():
        raw_ids = await _store_features(conn, fetch_log, ids, run_id)
        stored_errors = await _store_errors(conn, fetch_log, ids, run_id, listing.listing_id)
        if result is not None:
            layer_key = _layer_of(result, listing.county_fips)
            parcel_id = await store_match(
                conn,
                listing_id=listing.listing_id,
                result=result,
                source_id=ids[LAYERS_BY_KEY[layer_key].source_slug],
                actor=actor,
                run_id=run_id,
            )
            if parcel_id is not None and result.parcel is not None:
                raw_id = raw_ids.get((layer_key, result.parcel.apn_norm))
                if raw_id is not None:
                    await set_parse_result(
                        conn, raw_id, status="ok", entity_type="parcel", entity_id=parcel_id
                    )
    return ParcelOutcome(
        listing_id=listing.listing_id,
        status="ok" if result is not None else "error",
        method=None if result is None else result.method,
        parcel_id=parcel_id,
        queries=fetch_log.queries,
        errors=tuple(fetch_log.errors),
        stored_errors=stored_errors,
        raw_records=len(raw_ids),
    )

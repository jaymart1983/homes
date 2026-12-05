"""Census geocoder with a cache (work package EVT-01).

Sources: proposal-data-first.md section 7.3, research/events.md section 8 (geocoding note),
PLAN.md section 5 (row "Census geocoder") and section 6.1 (host geocoding.geo.census.gov).

Rules:
1. Each address goes to the geocoder one time only. The result goes to ops.geocode_cache
   (geocoder "census", the normalized address). A result with no match is cached too.
   A repeated address sends no request.
2. The request is one GET of the one-line address endpoint with the current benchmark. It sends no key.
3. The provider row census-geocoder has a gap of 1 s and a limit of 300 requests each day.
   The code also counts the requests of the day in the ledger before each request.
4. Only ctx.http (scout.egress) sends the request.
5. An HTTP 400 answer means that the geocoder refuses the address text. The cache gets a no-match row
   that expires after 30 days. Thus a bad address sends one request each 30 days, not one each day.
   Other errors (HTTP 4xx, HTTP 5xx, a bad JSON answer) change no cache row.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from scout.connectors.events_common import check_daily_limit, extend_pause
from scout.egress.http import EgressNetworkError
from scout.ingest.connector import TransientError
from scout.ingest.event_match import GEOCODER_KEY, address_norm, cached_point
from scout.ingest.gate import GatedHttp
from scout.ingest.provider_state import ProviderBlocked

log = logging.getLogger(__name__)

PROVIDER_KEY = "census-geocoder"
SOURCE_SLUG = "census-geocoder"
GEOCODER_URL = "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress"
BENCHMARK = "Public_AR_Current"
#: Code limit of requests each day. A setting can lower it only.
DAILY_LIMIT = 300
HTTP_TIMEOUT_S = 60.0
MAX_RESPONSE_BYTES = 1024 * 1024
MAX_ADDRESS = 300
#: Days that the no-match row of a refused address (HTTP 400) stays valid.
REFUSED_ADDRESS_DAYS = 30


@dataclass(frozen=True)
class GeocodeResult:
    """Result of one geocode. lat and lon are None when the geocoder found no match."""

    lat: float | None
    lon: float | None
    matched_address: str | None = None
    requested: bool = False

    @property
    def found(self) -> bool:
        return self.lat is not None and self.lon is not None


def parse_response(body: Any) -> GeocodeResult:
    """Return the first address match of a geocoder answer. Raise ValueError for a bad answer."""
    if not isinstance(body, Mapping) or not isinstance(body.get("result"), Mapping):
        raise ValueError("The geocoder answer has no result object.")
    matches = body["result"].get("addressMatches")
    if not isinstance(matches, list):
        raise ValueError("The geocoder answer has no address match list.")
    for match in matches:
        coords = match.get("coordinates") if isinstance(match, Mapping) else None
        if not isinstance(coords, Mapping):
            continue
        try:
            lon, lat = float(coords["x"]), float(coords["y"])
        except (KeyError, TypeError, ValueError):
            continue
        if -90 <= lat <= 90 and -180 <= lon <= 180:
            matched = match.get("matchedAddress")
            return GeocodeResult(
                lat=lat, lon=lon, matched_address=matched if isinstance(matched, str) else None
            )
    return GeocodeResult(lat=None, lon=None)


async def store_result(
    conn: AsyncConnection,
    norm: str,
    result: GeocodeResult,
    *,
    expires_days: int | None = None,
    http_status: int | None = None,
) -> None:
    """Write one result to ops.geocode_cache. A row exists only one time for each address.

    expires_days gives the row an end time. With no value, the row stays valid.
    """
    detail: dict[str, Any] = {
        "matched_address": result.matched_address,
        "benchmark": BENCHMARK,
        "found": result.found,
    }
    if http_status is not None:
        detail["http_status"] = http_status
    await conn.execute(
        """
        INSERT INTO ops.geocode_cache (geocoder, query_norm, geom, result, expires_at)
        VALUES (%s, %s, CASE WHEN %s::float8 IS NULL THEN NULL
                             ELSE ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography END, %s,
                now() + make_interval(days => %s::int))
        ON CONFLICT (geocoder, query_norm) DO UPDATE
           SET geom = EXCLUDED.geom, result = EXCLUDED.result, created_at = now(),
               expires_at = EXCLUDED.expires_at
        """,
        (GEOCODER_KEY, norm, result.lat, result.lon, result.lat, Jsonb(detail), expires_days),
    )


async def geocode(http: GatedHttp, address: str) -> GeocodeResult:
    """Return the point of an address. Use the cache first. Send one request on a cache miss.

    http must be the gate of the provider census-geocoder. Raise DailyLimitReached at the daily limit.
    Raise TransientError for a network error or an HTTP 5xx answer. Raise RuntimeError for a bad answer.
    An HTTP 400 answer gives a result with no point and a cache row for 30 days.
    """
    norm = address_norm(address)
    if norm is None:
        return GeocodeResult(lat=None, lon=None)
    async with http.pool.connection() as conn:
        hit = await cached_point(conn, address)
    if hit is False:
        return GeocodeResult(lat=None, lon=None)
    if isinstance(hit, tuple):
        return GeocodeResult(lat=hit[0], lon=hit[1])
    await check_daily_limit(http.pool, PROVIDER_KEY, DAILY_LIMIT)
    try:
        response = await http.get(
            GEOCODER_URL,
            params={"address": address[:MAX_ADDRESS], "benchmark": BENCHMARK, "format": "json"},
            headers={"Accept": "application/json"},
            timeout_s=HTTP_TIMEOUT_S,
            max_bytes=MAX_RESPONSE_BYTES,
        )
    except ProviderBlocked:
        await extend_pause(http.pool, PROVIDER_KEY)
        raise
    except EgressNetworkError as exc:
        raise TransientError(f"The geocoder request failed ({type(exc).__name__}).") from exc
    if response.status_code >= 500:
        raise TransientError(f"The geocoder answered HTTP {response.status_code}.")
    if response.status_code == 400:
        refused = GeocodeResult(lat=None, lon=None)
        async with http.pool.connection() as conn:
            await store_result(conn, norm, refused, expires_days=REFUSED_ADDRESS_DAYS, http_status=400)
        log.warning(
            "The geocoder refused one address (HTTP 400). Scout sends this address again after %s days.",
            REFUSED_ADDRESS_DAYS,
        )
        return GeocodeResult(lat=None, lon=None, requested=True)
    if response.status_code != 200:
        raise RuntimeError(f"The geocoder answered HTTP {response.status_code}. The cache did not change.")
    try:
        result = parse_response(response.json())
    except ValueError as exc:
        raise RuntimeError(f"The geocoder answer is not valid: {exc}") from exc
    async with http.pool.connection() as conn:
        await store_result(conn, norm, result)
    log.info("The geocoder %s a point for one address.", "found" if result.found else "did not find")
    return GeocodeResult(
        lat=result.lat, lon=result.lon, matched_address=result.matched_address, requested=True
    )

"""Statewide event cache of the 511 traffic APIs (work package AI-7, optional).

Design: subsystem-area-intel.md sections 3.3, 3.5, 5.2 (A2 and A3), 8.1 and row AI-7.
The feeds: udot_events.py (UDOT Traffic, Utah) and idaho511.py (511 Idaho).
Both use the same platform ("/api/v2/get/event") with different field lists.

Rules:
1. The feature is off by default. Each provider row is disabled after install (migration 1040).
   The code also sends no request when the key file is missing or empty. The result is "off".
2. The report job calls ensure_fresh() only when a report needs the feed. No regular poll.
3. A cache younger than 15 minutes gives 0 requests. The result is "cached".
4. The gap rule: one request to the host each 6 s or more ("ten calls every 60 seconds").
   A call inside the gap is refused at once. It does not wait. The result is "gap".
   The egress client also keeps the gap (jobs.provider.min_gap_ms = 6000).
5. The daily limit: jobs.provider.daily_request_budget (50) requests each day (America/Denver).
6. A per-feed lock serializes two refreshes. The second caller then reads the fresh cache.
   A caller in the same process waits with no pool connection. A caller in another process polls
   pg_try_advisory_lock. A caller that waits too long gets the result "gap" (refresh_in_progress).
7. The key goes in the query string. No log line, error text, ledger row or raw record holds the URL.
8. The field map of each feed names each documented source field. A field that is not in the map
   is dropped before any storage, also before raw.record.
9. The cache keeps road work and closures only. An event with a planned end before now is not stored.
10. The rows of the cache are core.activity_item rows with the layer key of the feed.
    A current row has last_seen_at >= core.gis_layer.last_ok_at (one transaction sets both values).
11. One bad record does not stop the feed. Each record is written in its own savepoint.
    A record that the mapping or the database refuses is counted as a reject.
12. ensure_fresh() returns a CacheResult for each failure of the database, the pool or the egress client.
    The reason of such a failure is the type name of the error only. It never holds the URL.

The module sends requests only through the egress client (ctx gate: scout.ingest.gate.GatedHttp).
It imports no HTTP client (CI check E-2).
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import time
import weakref
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol
from zoneinfo import ZoneInfo

import psycopg
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from scout.egress.allowlist import EgressDenied
from scout.egress.http import EgressBusy, EgressNetworkError
from scout.ingest.connector import RawItem
from scout.ingest.gate import EgressClient, GatedHttp
from scout.ingest.provider_state import (
    GlobalPauseOn,
    ProviderBlocked,
    ProviderDisabled,
    ProviderPaused,
    SendRefused,
    read_global_pause,
)
from scout.ingest.raw_store import set_parse_result, store_raw

log = logging.getLogger(__name__)

# Design values (subsystem-area-intel.md sections 3.5 and 8.1).
CACHE_TTL = timedelta(minutes=15)
GAP_S = 6.0
DAILY_LIMIT_DEFAULT = 50
RAW_RETENTION = timedelta(days=30)
# A row that no pull saw for this time and that no report links is deleted.
PURGE_AFTER = timedelta(days=30)
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
REQUEST_TIMEOUT_S = 30.0
MAX_POLYLINE_POINTS = 5000
LOCAL_TZ = ZoneInfo("America/Denver")
# Namespace of the feed advisory lock. The text "SCEV" in ASCII.
FEED_LOCK_NS = 0x53434556
# Wait at most this long for the lock of a refresh in another task or process.
FEED_LOCK_WAIT_S = 60.0
# Time between two tries of the advisory lock.
FEED_LOCK_POLL_S = 0.5
# A value that is nested deeper than this in a record is dropped.
MAX_VALUE_DEPTH = 16
DEFAULT_SECRETS_DIR = "/run/secrets"
SECRETS_DIR_ENV = "SCOUT_TRAFFIC_SECRETS_DIR"
_KEY_RE = re.compile(r"^[A-Za-z0-9._~-]{8,256}$")

# Source EventType -> core.activity_item.kind. Other types (accidentsAndIncidents) are not stored.
KIND_BY_EVENT_TYPE = {"roadwork": "roadwork_event", "closures": "closure"}

# Targets of a field map. "detail.<name>" puts the value into core.activity_item.detail.
# None means: the field is known and the code drops it on purpose.
CORE_TARGETS = frozenset(
    {
        "external_id",
        "name",
        "roadway",
        "description",
        "status",
        "agency",
        "starts_on",
        "ends_on",
        "event_type",
        "full_closure",
        "lat",
        "lon",
        "polyline",
    }
)
REQUIRED_TARGETS = frozenset({"external_id", "event_type", "lat", "lon"})

# Outcomes of ensure_fresh().
OUTCOMES = frozenset({"cached", "ok", "off", "gap", "budget", "blocked", "denied", "error"})
# Outcome of ensure_fresh() -> core.listing_report_layer.outcome (design section 3.2).
REPORT_OUTCOME = {
    "cached": "cached",
    "ok": "ok",
    "off": "off",
    "gap": "budget",
    "budget": "budget",
    "blocked": "blocked",
    "denied": "denied",
    "error": "error",
}


class FieldMapError(ValueError):
    """A field map is not valid."""


@dataclass(frozen=True)
class TrafficFeed:
    """One statewide 511 feed: provider, source, layer, URL, key file and field map."""

    layer_key: str
    provider_key: str
    source_slug: str
    host: str
    url: str
    key_file: str
    agency: str
    field_map: Mapping[str, str | None]
    # Box (west, south, east, north) of the state. A point outside the box is rejected.
    bbox: tuple[float, float, float, float]

    def __post_init__(self) -> None:
        validate_field_map(self.field_map)
        if not self.url.startswith(f"https://{self.host}/"):
            raise ValueError(f"The URL of the feed {self.layer_key} is not on the host {self.host}.")

    @property
    def kept_fields(self) -> list[str]:
        """Return the source fields that the code keeps (the out_fields of the layer row)."""
        return [name for name, target in self.field_map.items() if target is not None]


def validate_field_map(field_map: Mapping[str, str | None]) -> None:
    """Raise FieldMapError when a target is not known, is used two times, or a required target is missing."""
    seen: set[str] = set()
    for name, target in field_map.items():
        if not name:
            raise FieldMapError("A field map has an empty source field name.")
        if target is None:
            continue
        if target.startswith("detail."):
            if not re.fullmatch(r"detail\.[a-z][a-z0-9_]{0,40}", target):
                raise FieldMapError(f"The detail target {target!r} of {name} is not valid.")
        elif target not in CORE_TARGETS:
            raise FieldMapError(f"The target {target!r} of {name} is not known.")
        if target in seen:
            raise FieldMapError(f"The target {target!r} occurs two times in the field map.")
        seen.add(target)
    missing = REQUIRED_TARGETS - seen
    if missing:
        raise FieldMapError("The field map has no source field for: " + ", ".join(sorted(missing)) + ".")


# ---------------------------------------------------------------- keys


class KeySource(Protocol):
    """Source of the provider keys. The worker reads a key just before each refresh."""

    def key_for(self, key_file: str) -> str | None: ...


class FileKeySource:
    """Read each key from a file secret: <directory>/<secret name>.

    The default directory is /run/secrets (Docker file secrets of the worker). The variable
    SCOUT_TRAFFIC_SECRETS_DIR can give another directory. A missing, empty or bad file gives None.
    Repr shows no key.
    """

    def __init__(self, directory: str | os.PathLike[str] | None = None) -> None:
        self.directory = Path(directory or os.environ.get(SECRETS_DIR_ENV) or DEFAULT_SECRETS_DIR)

    def __repr__(self) -> str:
        return f"FileKeySource(directory={str(self.directory)!r})"

    def key_for(self, key_file: str) -> str | None:
        if not re.fullmatch(r"[a-z0-9_]{1,64}", key_file):
            return None
        try:
            text = (self.directory / key_file).read_text(encoding="utf-8").strip()
        except OSError:
            return None
        if not text:
            return None
        if not _KEY_RE.fullmatch(text):
            log.warning("The key file %s has a value with a bad form. The feed stays off.", key_file)
            return None
        return text


# ---------------------------------------------------------------- pure mapping


def decode_polyline(
    text: str, *, precision: int = 5, max_points: int = MAX_POLYLINE_POINTS
) -> list[tuple[float, float]]:
    """Decode an encoded polyline (the Google algorithm). Return (lon, lat) pairs.

    Raise ValueError for a bad string or for more than max_points points.
    """
    factor = 10**precision
    points: list[tuple[float, float]] = []
    index = lat = lon = 0
    length = len(text)
    while index < length:
        deltas: list[int] = []
        for _ in range(2):
            result = shift = 0
            while True:
                if index >= length:
                    raise ValueError("The polyline ends inside a value.")
                byte = ord(text[index]) - 63
                index += 1
                if byte < 0 or byte > 63:
                    raise ValueError("The polyline has a character outside the encoding range.")
                result |= (byte & 0x1F) << shift
                shift += 5
                if byte < 0x20:
                    break
                if shift > 35:
                    raise ValueError("The polyline has a value that is too long.")
            deltas.append(~(result >> 1) if result & 1 else result >> 1)
        lat += deltas[0]
        lon += deltas[1]
        points.append((lon / factor, lat / factor))
        if len(points) > max_points:
            raise ValueError(f"The polyline has more than {max_points} points.")
    return points


def _in_box(lon: float, lat: float, bbox: tuple[float, float, float, float]) -> bool:
    west, south, east, north = bbox
    return west <= lon <= east and south <= lat <= north


def _number(value: Any) -> float | None:
    """Return the value as a finite number. NaN, an infinite value or a bad value gives None."""
    if isinstance(value, bool) or value is None:
        return None
    number: float
    if isinstance(value, int | float):
        try:
            number = float(value)
        except OverflowError:
            return None
    elif isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return None
    else:
        return None
    return number if math.isfinite(number) else None


def _epoch(value: Any) -> datetime | None:
    """Return the time of a Unix time value (seconds). A value of 0 or less, or a bad value, gives None."""
    number = _number(value)
    if number is None or number <= 0 or number > 32503680000:  # Year 3000.
        return None
    try:
        return datetime.fromtimestamp(number, UTC)
    except (ValueError, OverflowError, OSError):
        return None


def _clean_text(text: str) -> str:
    """Remove the characters that PostgreSQL refuses in text and jsonb: U+0000 and lone surrogates."""
    if "\x00" in text:
        text = text.replace("\x00", "")
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        text = text.encode("utf-8", "replace").decode("utf-8")
    return text


def sanitize(value: Any, _depth: int = 0) -> Any:
    """Return a copy of a JSON value that PostgreSQL can store as jsonb.

    The copy has no U+0000 and no lone surrogate in a string or a key. NaN and infinite numbers become None.
    A value that is nested deeper than MAX_VALUE_DEPTH becomes None.
    """
    if isinstance(value, str):
        return _clean_text(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if value is None or isinstance(value, bool | int):
        return value
    if _depth >= MAX_VALUE_DEPTH:
        return None
    if isinstance(value, Mapping):
        return {_clean_text(str(k)): sanitize(v, _depth + 1) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [sanitize(v, _depth + 1) for v in value]
    return None


def _local_date(value: datetime | None) -> date | None:
    return None if value is None else value.astimezone(LOCAL_TZ).date()


def _text(value: Any, limit: int = 4000) -> str | None:
    if value is None:
        return None
    text = value if isinstance(value, str) else str(value)
    text = _clean_text(text).strip()
    return text[:limit] if text else None


def _bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    return None


def allowlisted(feed: TrafficFeed, record: Mapping[str, Any]) -> dict[str, Any]:
    """Return the record with the kept fields only. The raw store gets this form, never the full record."""
    keep = set(feed.kept_fields)
    return {name: sanitize(record[name]) for name in record if name in keep}


@dataclass(frozen=True)
class EventItem:
    """One mapped event: the column values of core.activity_item."""

    external_id: str
    kind: str
    title: str
    description: str | None
    status: str | None
    agency: str
    starts_on: date | None
    ends_on: date | None
    full_closure: bool | None
    geometry: dict[str, Any]
    detail: dict[str, Any] = field(default_factory=dict)


class SkipEvent(Exception):
    """The event is valid, but the cache does not keep it (type or end time). No raw record is stored."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class RejectEvent(Exception):
    """The event cannot be parsed. The raw record is kept with parse_status reject."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def map_event(feed: TrafficFeed, record: Mapping[str, Any], *, now: datetime) -> EventItem:
    """Map one source record with the field map of the feed. This is a pure function.

    Raise SkipEvent for an event that the cache does not keep. Raise RejectEvent for a bad record.
    """
    if not isinstance(record, Mapping):
        raise RejectEvent("The event is not a JSON object.")
    values: dict[str, Any] = {}
    detail: dict[str, Any] = {}
    for name, target in feed.field_map.items():
        if target is None or name not in record:
            continue
        value = record[name]
        if target.startswith("detail."):
            value = sanitize(value)
            if value is not None and value != "" and value != []:
                detail[target.removeprefix("detail.")] = value
        else:
            values[target] = value

    external_id = _text(values.get("external_id"), 64)
    if external_id is None:
        raise RejectEvent("The event has no ID.")
    event_type = _text(values.get("event_type"), 64)
    kind = KIND_BY_EVENT_TYPE.get(event_type or "")
    if kind is None:
        raise SkipEvent(f"The event type {event_type!r} is not road work or a closure.")

    ends_at = _epoch(values.get("ends_on"))
    if ends_at is not None and ends_at < now:
        raise SkipEvent("The planned end of the event is before now.")
    starts_at = _epoch(values.get("starts_on"))

    geometry = _geometry(feed, values)
    roadway = _text(values.get("roadway"), 200)
    status = _text(values.get("status"), 200)
    title = _text(values.get("name"), 300)
    if title is None:
        title = " - ".join(part for part in (roadway, status or event_type) if part) or "Road event"
    if roadway is not None:
        detail["roadway"] = roadway
    for key in ("reported", "last_updated"):
        if key in detail:
            stamp = _epoch(detail[key])
            detail[key] = stamp.isoformat() if stamp else None
    return EventItem(
        external_id=external_id,
        kind=kind,
        title=title,
        description=_text(values.get("description")),
        status=status,
        agency=_text(values.get("agency"), 200) or feed.agency,
        starts_on=_local_date(starts_at),
        ends_on=_local_date(ends_at),
        full_closure=_bool(values.get("full_closure")),
        geometry=geometry,
        detail=detail,
    )


def _geometry(feed: TrafficFeed, values: Mapping[str, Any]) -> dict[str, Any]:
    """Return a GeoJSON geometry: the decoded line, else the point.

    Raise RejectEvent when neither is valid.
    """
    encoded = values.get("polyline")
    if isinstance(encoded, str) and encoded.strip():
        try:
            line = decode_polyline(encoded.strip())
        except ValueError:
            line = []
        line = [p for p in line if _in_box(p[0], p[1], feed.bbox)]
        unique = list(dict.fromkeys(line))
        if len(unique) >= 2:
            return {"type": "LineString", "coordinates": [list(p) for p in unique]}
    lat = _number(values.get("lat"))
    lon = _number(values.get("lon"))
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise RejectEvent("The event has no valid point.")
    if not _in_box(lon, lat, feed.bbox):
        raise RejectEvent("The point of the event is outside the state box.")
    return {"type": "Point", "coordinates": [lon, lat]}


def parse_body(body: bytes) -> list[Any]:
    """Return the event list of a response body. Raise ValueError for a body that is not a JSON list."""
    try:
        data = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise ValueError("The response is not valid JSON.") from None
    if not isinstance(data, list):
        raise ValueError("The response is not a JSON list of events.")
    return data


# ---------------------------------------------------------------- cache


@dataclass(frozen=True)
class CacheResult:
    """Result of ensure_fresh(). requests_made counts the requests that left the process."""

    layer_key: str
    outcome: str
    reason: str | None = None
    requests_made: int = 0
    items: int = 0
    skipped: int = 0
    rejects: int = 0
    fetched_at: datetime | None = None
    run_id: int | None = None

    @property
    def report_outcome(self) -> str:
        """Return the value for core.listing_report_layer.outcome."""
        return REPORT_OUTCOME[self.outcome]


_COLUMNS = (
    "kind",
    "title",
    "description",
    "status",
    "agency",
    "starts_on",
    "ends_on",
    "full_closure",
    "geom",
    "detail",
)


def _upsert_sql() -> str:
    """Return the upsert of one item. A column in locked_fields keeps its value. hidden_at is not changed."""
    keep = ",\n       ".join(
        f"{c} = CASE WHEN '{c}' = ANY (a.locked_fields) THEN a.{c} ELSE EXCLUDED.{c} END" for c in _COLUMNS
    )
    # The f-string inserts only the fixed column names of _COLUMNS. Each value is a bound parameter.
    return f"""
INSERT INTO core.activity_item AS a
  (layer_key, external_id, kind, title, description, status, agency, starts_on, ends_on, full_closure,
   geom, detail, source_id, last_run_id, created_by, updated_by)
VALUES (%(layer)s, %(external_id)s, %(kind)s, %(title)s, %(description)s, %(status)s, %(agency)s,
        %(starts_on)s, %(ends_on)s, %(full_closure)s,
        ST_SetSRID(ST_GeomFromGeoJSON(%(geom)s), 4326)::geography, %(detail)s,
        %(source_id)s, %(run_id)s, %(actor)s, %(actor)s)
ON CONFLICT (layer_key, external_id) DO UPDATE SET
       {keep},
       last_seen_at = now(),
       last_run_id = EXCLUDED.last_run_id,
       updated_at = CASE WHEN (a.kind, a.title, a.description, a.status, a.agency, a.starts_on, a.ends_on,
                                a.full_closure, a.detail)
                              IS DISTINCT FROM
                              (EXCLUDED.kind, EXCLUDED.title, EXCLUDED.description, EXCLUDED.status,
                               EXCLUDED.agency, EXCLUDED.starts_on, EXCLUDED.ends_on, EXCLUDED.full_closure,
                               EXCLUDED.detail)
                              OR NOT ST_Equals(a.geom::geometry, EXCLUDED.geom::geometry)
                         THEN now() ELSE a.updated_at END,
       updated_by = EXCLUDED.updated_by
RETURNING id, (xmax = 0) AS inserted
"""  # noqa: S608


UPSERT_SQL = _upsert_sql()

# The locks of this process: pool -> layer key -> lock. A waiting task holds no pool connection.
_LOCAL_LOCKS: weakref.WeakKeyDictionary[Any, dict[str, asyncio.Lock]] = weakref.WeakKeyDictionary()


def _local_lock(pool: Any, layer_key: str) -> asyncio.Lock:
    locks = _LOCAL_LOCKS.setdefault(pool, {})
    lock = locks.get(layer_key)
    if lock is None:
        lock = locks[layer_key] = asyncio.Lock()
    return lock


class StatewideEventCache:
    """The statewide cache of one 511 feed. The report job calls ensure_fresh(), then events_near()."""

    def __init__(
        self,
        pool: AsyncConnectionPool,
        client: EgressClient | None,
        feed: TrafficFeed,
        *,
        keys: KeySource | None = None,
    ) -> None:
        self._pool = pool
        self._client = client
        self._feed = feed
        self._keys = keys or FileKeySource()

    @property
    def feed(self) -> TrafficFeed:
        return self._feed

    async def ensure_fresh(
        self, *, requested_by: str = "report", force: bool = False, now: datetime | None = None
    ) -> CacheResult:
        """Make the cache current, or say why it is not. Send at most one request.

        force=True skips the 15-minute cache check. The gap rule and the daily limit still apply.
        """
        feed = self._feed
        key = self._keys.key_for(feed.key_file)
        if key is None:
            return CacheResult(feed.layer_key, "off", "no_key")
        deadline = time.monotonic() + FEED_LOCK_WAIT_S
        local = _local_lock(self._pool, feed.layer_key)
        try:
            await asyncio.wait_for(local.acquire(), FEED_LOCK_WAIT_S)
        except TimeoutError:
            return CacheResult(feed.layer_key, "gap", "refresh_in_progress")
        try:
            return await self._refresh_with_lock(key, requested_by, force, now, deadline)
        except psycopg.Error as exc:
            # A pool timeout, a lost connection or a refused statement.
            # The text of the error can hold data. Log the type name only.
            reason = type(exc).__name__
            log.warning("The refresh of the feed %s failed in the database: %s", feed.layer_key, reason)
            return CacheResult(feed.layer_key, "error", reason)
        finally:
            local.release()

    async def _refresh_with_lock(
        self, key: str, requested_by: str, force: bool, now: datetime | None, deadline: float
    ) -> CacheResult:
        """Take the advisory lock of the feed with a poll, then refresh. The poll holds no connection."""
        feed = self._feed
        while True:
            async with self._pool.connection() as conn:
                if not conn.autocommit:
                    raise RuntimeError("The statewide event cache needs a pool with autocommit connections.")
                off = await self._switch_state(conn)
                if off is not None:
                    return off
                cur = await conn.execute(
                    "SELECT pg_try_advisory_lock(%s, hashtext(%s))", (FEED_LOCK_NS, feed.layer_key)
                )
                row = await cur.fetchone()
                if row is not None and row[0]:
                    try:
                        return await self._refresh_locked(conn, key, requested_by, force, now)
                    finally:
                        await self._unlock(conn)
            if time.monotonic() + FEED_LOCK_POLL_S > deadline:
                log.info("The feed %s has a refresh in progress in another process.", feed.layer_key)
                return CacheResult(feed.layer_key, "gap", "refresh_in_progress")
            await asyncio.sleep(FEED_LOCK_POLL_S)

    async def _unlock(self, conn: AsyncConnection) -> None:
        """Release the advisory lock. A closed connection has no lock, so its error is not a failure."""
        try:
            await conn.execute(
                "SELECT pg_advisory_unlock(%s, hashtext(%s))", (FEED_LOCK_NS, self._feed.layer_key)
            )
        except psycopg.Error as exc:
            log.warning("The feed %s did not release its lock: %s", self._feed.layer_key, type(exc).__name__)

    async def _switch_state(self, conn: AsyncConnection) -> CacheResult | None:
        """Return an "off" or "blocked" result when a switch stops the feed. Else return None."""
        feed = self._feed
        if await read_global_pause(conn):
            return CacheResult(feed.layer_key, "off", "global_pause")
        cur = conn.cursor(row_factory=dict_row)
        await cur.execute(
            """
            SELECT p.enabled, coalesce(p.paused_until > now(), false) AS paused, l.state
              FROM jobs.provider p
              LEFT JOIN core.gis_layer l ON l.key = %s AND l.provider_key = p.key
             WHERE p.key = %s
            """,
            (feed.layer_key, feed.provider_key),
        )
        row = await cur.fetchone()
        if row is None:
            return CacheResult(feed.layer_key, "off", "no_provider")
        if row["state"] is None:
            return CacheResult(feed.layer_key, "off", "no_layer")
        if row["state"] == "off":
            return CacheResult(feed.layer_key, "off", "layer_off")
        if not row["enabled"]:
            return CacheResult(feed.layer_key, "off", "provider_disabled")
        if row["paused"]:
            return CacheResult(feed.layer_key, "blocked", "provider_paused")
        return None

    async def _refresh_locked(
        self, conn: AsyncConnection, key: str, requested_by: str, force: bool, now: datetime | None
    ) -> CacheResult:
        feed = self._feed
        cur = conn.cursor(row_factory=dict_row)
        await cur.execute(
            """
            SELECT l.last_ok_at,
                   coalesce(l.last_ok_at > now() - %(ttl)s, false) AS fresh,
                   coalesce((SELECT h.next_at > clock_timestamp()
                               FROM jobs.egress_host h WHERE h.host = %(host)s),
                            false) AS in_gap,
                   coalesce(p.daily_request_budget, %(daily)s) AS daily_limit,
                   (SELECT count(*) FROM jobs.request_log r
                     WHERE r.provider_key = p.key
                       AND r.outcome NOT IN ('denied', 'paused', 'budget')
                       AND r.at >= (date_trunc('day', now() AT TIME ZONE %(tz)s) AT TIME ZONE %(tz)s)
                   ) AS sent_today,
                   (SELECT id FROM core.source WHERE slug = %(source)s) AS source_id
              FROM core.gis_layer l JOIN jobs.provider p ON p.key = l.provider_key
             WHERE l.key = %(layer)s
            """,
            {
                "ttl": CACHE_TTL,
                "host": feed.host,
                "daily": DAILY_LIMIT_DEFAULT,
                "tz": str(LOCAL_TZ),
                "source": feed.source_slug,
                "layer": feed.layer_key,
            },
        )
        state = await cur.fetchone()
        if state is None:
            return CacheResult(feed.layer_key, "off", "no_layer")
        if state["fresh"] and not force:
            return CacheResult(feed.layer_key, "cached", fetched_at=state["last_ok_at"])
        if state["in_gap"]:
            log.info("The feed %s refused a call inside the gap of %s s.", feed.layer_key, GAP_S)
            return CacheResult(feed.layer_key, "gap", "gap_rule", fetched_at=state["last_ok_at"])
        if state["sent_today"] >= state["daily_limit"]:
            return CacheResult(feed.layer_key, "budget", "daily_limit", fetched_at=state["last_ok_at"])
        if state["source_id"] is None:
            return CacheResult(feed.layer_key, "off", "no_source")
        source_id = int(state["source_id"])

        cur = await conn.execute(
            "INSERT INTO jobs.run (source_id, kind, requested_by) VALUES (%s, 'pull', %s) RETURNING id",
            (source_id, requested_by[:200] or "report"),
        )
        run_row = await cur.fetchone()
        assert run_row is not None
        run_id = int(run_row[0])
        gate = GatedHttp(self._pool, provider_key=feed.provider_key, run_id=run_id, client=self._client)
        last_ok_at = state["last_ok_at"]
        try:
            outcome, reason, body = await self._send(gate, key)
            if body is None:
                await self._record_failure(conn, run_id, outcome, reason)
                return CacheResult(
                    feed.layer_key, outcome, reason, gate.requests_made, fetched_at=last_ok_at, run_id=run_id
                )
            try:
                events = parse_body(body)
            except ValueError as exc:
                await self._record_failure(conn, run_id, "error", str(exc))
                return CacheResult(
                    feed.layer_key,
                    "error",
                    str(exc),
                    gate.requests_made,
                    fetched_at=last_ok_at,
                    run_id=run_id,
                )
            return await self._store(
                conn, run_id, source_id, events, gate.requests_made, now or datetime.now(UTC)
            )
        except Exception as exc:  # noqa: BLE001
            # Each other failure: no egress client, a pool timeout, a refused write.
            # The text of the error can hold the URL or data. Keep the type name only.
            reason = type(exc).__name__
            try:
                await self._record_failure(conn, run_id, "error", reason)
            except psycopg.Error as exc2:
                log.warning(
                    "The feed %s did not record the failure of run %s: %s",
                    feed.layer_key,
                    run_id,
                    type(exc2).__name__,
                )
            return CacheResult(
                feed.layer_key, "error", reason, gate.requests_made, fetched_at=last_ok_at, run_id=run_id
            )

    async def _send(self, gate: GatedHttp, key: str) -> tuple[str, str | None, bytes | None]:
        """Send the one request. Return (outcome, reason, body). body is None on each failure."""
        feed = self._feed
        try:
            response = await gate.get(
                feed.url,
                params={"key": key, "format": "json"},
                timeout_s=REQUEST_TIMEOUT_S,
                max_bytes=MAX_RESPONSE_BYTES,
            )
        except ProviderBlocked:
            return "blocked", "http_block", None
        except EgressBusy:
            return "gap", "gap_rule", None
        except (ProviderDisabled, GlobalPauseOn):
            return "off", "provider_disabled", None
        except ProviderPaused:
            return "blocked", "provider_paused", None
        except SendRefused as exc:
            return "off", type(exc).__name__, None
        except EgressDenied:
            return "denied", "egress_denied", None
        except EgressNetworkError as exc:
            # The text of these errors holds the host only, never the URL.
            return "error", str(exc)[:300], None
        status = int(response.status_code)
        if status == 401:
            return "error", "HTTP 401. The key is not valid.", None
        if status != 200:
            return "error", f"HTTP {status}.", None
        body = getattr(response, "content", None)
        if not isinstance(body, bytes | bytearray):
            return "error", "The response has no body.", None
        return "ok", None, bytes(body)

    async def _record_failure(
        self, conn: AsyncConnection, run_id: int, outcome: str, reason: str | None
    ) -> None:
        run_outcome = {"blocked": "blocked", "gap": "budget", "budget": "budget"}.get(outcome, "error")
        async with conn.transaction():
            await conn.execute(
                """
                UPDATE jobs.run SET finished_at = now(), outcome = %s, error = %s
                 WHERE id = %s AND finished_at IS NULL
                """,
                (run_outcome, (reason or outcome)[:500], run_id),
            )
            if outcome in ("error", "blocked"):
                await conn.execute(
                    """
                    UPDATE core.gis_layer
                       SET last_error_at = now(), fail_streak = least(fail_streak + 1, 32767)
                     WHERE key = %s
                    """,
                    (self._feed.layer_key,),
                )
        log.warning("The refresh of the feed %s ended with %s: %s", self._feed.layer_key, outcome, reason)

    async def _store(
        self,
        conn: AsyncConnection,
        run_id: int,
        source_id: int,
        events: Sequence[Any],
        requests_made: int,
        now: datetime,
    ) -> CacheResult:
        feed = self._feed
        actor = f"connector:{feed.source_slug}"
        expires = now + RAW_RETENTION
        items = skipped = rejects = created = updated = changed = 0
        seen_ids: set[str] = set()
        async with conn.transaction():
            for record in events:
                try:
                    item = map_event(feed, record, now=now)
                except SkipEvent:
                    skipped += 1
                    continue
                except RejectEvent as exc:
                    rejects += 1
                    await self._keep_reject(conn, run_id, source_id, record, expires, exc.reason)
                    continue
                except Exception as exc:  # noqa: BLE001
                    # A fault of the mapping for one record must not stop the feed.
                    rejects += 1
                    reason = f"The mapping failed: {type(exc).__name__}."
                    log.warning("The feed %s rejected one record. %s", feed.layer_key, reason)
                    await self._keep_reject(conn, run_id, source_id, record, expires, reason)
                    continue
                if item.external_id in seen_ids:
                    skipped += 1
                    continue
                seen_ids.add(item.external_id)
                try:
                    # The savepoint keeps the earlier records when the database refuses this record.
                    async with conn.transaction():
                        row_created, raw_changed = await self._write_item(
                            conn, run_id, source_id, record, item, expires, actor
                        )
                except Exception as exc:  # noqa: BLE001
                    if conn.broken:
                        raise
                    rejects += 1
                    reason = f"The database refused the record: {type(exc).__name__}."
                    log.warning("The feed %s rejected one record. %s", feed.layer_key, reason)
                    await self._keep_reject(conn, run_id, source_id, record, expires, reason)
                    continue
                items += 1
                changed += 1 if raw_changed else 0
                if row_created:
                    created += 1
                else:
                    updated += 1
            # Remove old rows that no report links. A linked row stays for the stored report.
            await conn.execute(
                """
                DELETE FROM core.activity_item a
                 WHERE a.layer_key = %s AND a.last_seen_at < now() - %s
                   AND NOT EXISTS (SELECT 1 FROM core.listing_item_link k WHERE k.activity_item_id = a.id)
                """,
                (feed.layer_key, PURGE_AFTER),
            )
            cur = await conn.execute(
                """
                UPDATE core.gis_layer SET last_ok_at = now(), fail_streak = 0
                 WHERE key = %s RETURNING last_ok_at
                """,
                (feed.layer_key,),
            )
            ok_row = await cur.fetchone()
            await conn.execute(
                """
                UPDATE jobs.run
                   SET finished_at = now(), outcome = 'ok', complete_pull = true, records_seen = %s,
                       records_changed = %s, rows_created = %s, rows_updated = %s, rejects = %s
                 WHERE id = %s
                """,
                (len(events), changed, created, updated, rejects, run_id),
            )
        log.info(
            "The feed %s has %s current events (%s skipped, %s rejected).",
            feed.layer_key,
            items,
            skipped,
            rejects,
        )
        return CacheResult(
            feed.layer_key,
            "ok",
            None,
            requests_made,
            items=items,
            skipped=skipped,
            rejects=rejects,
            fetched_at=ok_row[0] if ok_row else None,
            run_id=run_id,
        )

    async def _write_item(
        self,
        conn: AsyncConnection,
        run_id: int,
        source_id: int,
        record: Mapping[str, Any],
        item: EventItem,
        expires: datetime,
        actor: str,
    ) -> tuple[bool, bool]:
        """Write the raw record and the item. Return (the item row is new, the raw record changed)."""
        feed = self._feed
        stored = await store_raw(
            conn,
            source_id=source_id,
            run_id=run_id,
            item=RawItem(
                external_id=f"{feed.layer_key}:{item.external_id}",
                payload=allowlisted(feed, record),
            ),
            expires_at=expires,
        )
        cur = await conn.execute(
            UPSERT_SQL,
            {
                "layer": feed.layer_key,
                "external_id": item.external_id,
                "kind": item.kind,
                "title": item.title,
                "description": item.description,
                "status": item.status,
                "agency": item.agency,
                "starts_on": item.starts_on,
                "ends_on": item.ends_on,
                "full_closure": item.full_closure,
                "geom": json.dumps(item.geometry),
                "detail": Jsonb(item.detail),
                "source_id": source_id,
                "run_id": run_id,
                "actor": actor,
            },
        )
        row = await cur.fetchone()
        assert row is not None
        await set_parse_result(conn, stored.id, status="ok", entity_type="activity_item", entity_id=row[0])
        return bool(row[1]), bool(stored.created or stored.changed)

    async def _keep_reject(
        self,
        conn: AsyncConnection,
        run_id: int,
        source_id: int,
        record: Any,
        expires: datetime,
        reason: str,
    ) -> None:
        """Keep the raw record of a reject in its own savepoint.

        A failure of this write loses the raw copy only.
        """
        try:
            async with conn.transaction():
                raw_id = await self._store_reject(conn, run_id, source_id, record, expires)
                if raw_id is not None:
                    await set_parse_result(conn, raw_id, status="reject", error=reason[:500])
        except Exception as exc:  # noqa: BLE001
            if conn.broken:
                raise
            log.warning(
                "The feed %s did not keep the raw copy of a reject: %s",
                self._feed.layer_key,
                type(exc).__name__,
            )

    async def _store_reject(
        self, conn: AsyncConnection, run_id: int, source_id: int, record: Any, expires: datetime
    ) -> int | None:
        """Keep a rejected record that has an ID. A record with no ID has no stable key, so it is not kept."""
        if not isinstance(record, Mapping):
            return None
        id_field = next((n for n, t in self._feed.field_map.items() if t == "external_id"), None)
        ident = _text(record.get(id_field) if id_field else None, 64)
        if ident is None:
            return None
        stored = await store_raw(
            conn,
            source_id=source_id,
            run_id=run_id,
            item=RawItem(
                external_id=f"{self._feed.layer_key}:{ident}", payload=allowlisted(self._feed, record)
            ),
            expires_at=expires,
        )
        return stored.id


async def events_near(
    conn: AsyncConnection, layer_key: str, lon: float, lat: float, radius_m: float
) -> list[dict[str, Any]]:
    """Return the current cached events of the layer within radius_m of the point, nearest first.

    PostGIS computes the distance to the nearest part of each geometry. Hidden rows are left out.
    """
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        """
        WITH p AS (SELECT ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography AS g)
        SELECT a.id, a.external_id, a.kind, a.title, a.status, a.agency, a.starts_on, a.ends_on,
               a.full_closure, ST_Distance(a.geom, p.g)::real AS distance_m
          FROM core.activity_item a
          JOIN core.gis_layer l ON l.key = a.layer_key
          CROSS JOIN p
         WHERE a.layer_key = %(layer)s
           AND a.hidden_at IS NULL
           AND l.last_ok_at IS NOT NULL
           AND a.last_seen_at >= l.last_ok_at
           AND (a.ends_on IS NULL OR a.ends_on >= (now() AT TIME ZONE %(tz)s)::date)
           AND ST_DWithin(a.geom, p.g, %(radius)s)
         ORDER BY distance_m, a.id
        """,
        {"lon": lon, "lat": lat, "layer": layer_key, "radius": radius_m, "tz": str(LOCAL_TZ)},
    )
    return list(await cur.fetchall())

"""Event jobs with no event source: the purge and the geocode job (work package EVT-01).

events.purge (connector events-purge, daily, sends no request):
- It deletes Ticketmaster content 30 days after the event end (scout.ingest.event_match.purge_expired).
- It has no provider, so it runs also when the global pause is on or Ticketmaster is off.

events.geocode (connector events-geocode, provider census-geocoder, daily):
1. It geocodes each address that waits for a point, one time only (ops.geocode_cache):
   - the address of an add_event item in the review list (PLAN.md section 7.4),
   - the address of a current NowPlayingUtah record with no event row.
2. It decides each add_event item of the review list again with the point (PLAN.md section 7.4):
   - A point inside a collection polygon, a future date and a source URL: apply the event as
     "unreviewed" in one change set. If the same event exists, link to it and add no row.
   - A point outside each collection polygon: refuse the item.
   - No point, a past date or no source URL: the item stays in the review list for a person.
   Each decision also sets core.submission_item.result and the state of the submission.
3. The next NowPlayingUtah run stores the events at the new points.

Request errors: one address that fails (network error, HTTP 4xx or 5xx, bad answer) does not stop the job.
The job counts the failure and continues with the next address. After 5 failures in sequence the job
sends no more requests in this run, because the server is probably down. The decide step always runs.

Contract with SUB-01 (scout/contracts/event-review-item.json): the job reads core.submission_item rows with
action add_event, decision review, an open review item, no change set, an address and no point.
SUB-01 stores ParsedItem.model_dump(), so the keys lat and lon exist with the value null.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, date, datetime, time
from typing import Any, ClassVar
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from scout.connectors import census_geocoder
from scout.connectors.events_common import DailyLimitReached
from scout.connectors.nowplayingutah import location_of
from scout.core import submissions
from scout.ingest import event_match
from scout.ingest.connector import Candidate, Connector, RawItem, TransientError
from scout.ingest.context import RunContext
from scout.ingest.event_match import EventFacts
from scout.ingest.provider_state import SendRefused
from scout.ingest.registry import register_connector
from scout.jobs.kinds import register_schedule_kind

log = logging.getLogger(__name__)

PURGE_KEY = "events-purge"
PURGE_KIND = "events.purge"
GEOCODE_KEY = "events-geocode"
GEOCODE_KIND = "events.geocode"
JOB_ACTOR = "job:events.geocode"
AI_SOURCES: Mapping[str, str] = {"claude": "ai-claude", "gemini": "ai-gemini", "mcp_other": "ai-mcp-other"}
DEFAULT_TZ = "America/Denver"
#: Addresses for one run. The daily limit of the provider applies too.
MAX_ADDRESSES_PER_RUN = 300
#: Request failures in sequence that stop the requests of one run. The daily limit stays for the next run.
MAX_FAILURES_IN_SEQUENCE = 5


# ------------------------------------------------------------------ purge


@register_connector
class EventsPurgeConnector(Connector):
    """Daily purge of expired event content. It sends no request."""

    key: ClassVar[str] = PURGE_KEY
    source_slug: ClassVar[str] = event_match.TICKETMASTER
    provider_key: ClassVar[str | None] = None
    run_kind: ClassVar[str] = "enrich"
    max_duration_s: ClassVar[float] = 1800.0

    async def fetch(self, ctx: RunContext, request: Any) -> Iterable[RawItem]:
        async with ctx.http.pool.connection() as conn, conn.transaction():
            result = await event_match.purge_expired(conn)
        ctx.counters.rows_updated += result.events_deleted + result.events_stripped
        log.info(
            "The event purge deleted %s events and %s raw records, and removed the links of %s events.",
            result.events_deleted,
            result.raw_deleted,
            result.events_stripped,
        )
        return []

    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        return []


# ------------------------------------------------------------------ review list items

_REVIEW_SQL = """
SELECT si.submission_id, si.seq, si.fields, si.source_index, si.review_item_id,
       s.client, s.author_user_id, s.sources
  FROM core.submission_item si
  JOIN core.submission s ON s.id = si.submission_id
  JOIN ops.review_item ri ON ri.id = si.review_item_id
 WHERE si.action = 'add_event' AND si.decision = 'review' AND si.change_set_id IS NULL
   AND ri.state = 'open'
   AND jsonb_typeof(si.fields -> 'address') = 'string' AND length(si.fields ->> 'address') > 0
   AND NOT (jsonb_typeof(si.fields -> 'lat') = 'number' AND jsonb_typeof(si.fields -> 'lon') = 'number')
 ORDER BY si.submission_id, si.seq
"""


def _parse_time(value: Any, tz: str) -> tuple[datetime, bool] | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        if len(value) == 10:
            return datetime.combine(date.fromisoformat(value), time(0), ZoneInfo(tz)), True
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=ZoneInfo(tz))
    return moment, False


def _https(value: Any) -> str | None:
    if isinstance(value, str) and value.startswith("https://") and " " not in value and len(value) <= 2000:
        return value
    return None


def item_facts(fields: Mapping[str, Any], sources: Any, source_index: Any) -> EventFacts | None:
    """Return the event values of one add_event item, or None when they are not complete.

    The values are untrusted data from the parser. The function reads only the typed keys of the contract.
    The parser item (scout.ai.parser.ParsedItem) has no time zone key and no all-day key. A time with no
    offset is a local time of America/Denver. The two metro areas use the same clock. A date with no time
    is an all-day event.
    """
    tz = DEFAULT_TZ
    start = _parse_time(fields.get("starts_at"), tz)
    title = fields.get("title")
    if start is None or not isinstance(title, str) or not title.strip():
        return None
    starts_at, all_day = start
    end = _parse_time(fields.get("ends_at"), tz)
    ends_at = end[0] if end is not None and end[0] >= starts_at else None
    url = _https(fields.get("url"))
    if url is None and isinstance(sources, list) and isinstance(source_index, int):
        if 0 <= source_index < len(sources) and isinstance(sources[source_index], Mapping):
            url = _https(sources[source_index].get("url"))
    category = fields.get("category") if fields.get("category") in event_match.CATEGORIES else "other"
    address = " ".join(str(fields.get("address")).split())[:300]
    # The parser item has the key "venue". The key "venue_text" is the old name of the contract.
    venue = fields.get("venue") or fields.get("venue_text")
    try:
        return EventFacts(
            title=" ".join(title.split())[: event_match.MAX_TITLE],
            starts_at=starts_at,
            ends_at=ends_at,
            tz=tz,
            local_date=starts_at.astimezone(ZoneInfo(tz)).date(),
            all_day=all_day,
            category=category,
            url=url,
            venue_name=" ".join(venue.split())[:200] if isinstance(venue, str) and venue.strip() else None,
            address_text=address,
        )
    except ValueError:
        return None


async def _close_item(
    conn: AsyncConnection,
    row: Mapping[str, Any],
    *,
    decision: str,
    result: str,
    state: str,
    change_set_id: int | None = None,
) -> None:
    """Write the decision and the result code of one item. Close its review item. Set the submission state."""
    await conn.execute(
        """
        UPDATE core.submission_item SET decision = %s, result = %s, change_set_id = %s
         WHERE submission_id = %s AND seq = %s
        """,
        (decision, result, change_set_id, row["submission_id"], row["seq"]),
    )
    await conn.execute(
        """
        UPDATE ops.review_item SET state = %s, decided_by = %s, decided_at = now()
         WHERE id = %s AND state = 'open'
        """,
        (state, JOB_ACTOR, row["review_item_id"]),
    )
    await submissions.refresh_state(conn, int(row["submission_id"]))


async def decide_item(conn: AsyncConnection, row: Mapping[str, Any], sources: Mapping[int, Any]) -> str:
    """Decide one add_event item with its cached point. Return applied, linked, refused or review.

    Result codes in core.submission_item.result: applied (new event row), accepted (linked to an event
    that exists) and outside_area (refused). scout.core.submissions.refresh_state() counts applied and
    accepted as good results. Call the function inside a transaction.
    """
    facts = item_facts(row["fields"] or {}, row["sources"], row["source_index"])
    if facts is None:
        return "review"
    point = await event_match.cached_point(conn, facts.address_text)
    if not isinstance(point, tuple):
        return "review"
    lat, lon = point
    inside, city_area_id = await event_match.scope_of(conn, lat, lon)
    if not inside:
        await _close_item(conn, row, decision="refused", result="outside_area", state="rejected")
        return "refused"
    if facts.end_or_start <= datetime.now(UTC) or facts.url is None:
        return "review"
    slug = AI_SOURCES.get(row["client"], "ai-mcp-other")
    source = next((s for s in sources.values() if s.slug == slug), None)
    if source is None:
        return "review"
    actor = f"ai:{row['author_user_id']}:{row['client']}"
    cur = await conn.execute(
        """
        SELECT id FROM core.place
         WHERE category = 'venue' AND hidden_at IS NULL AND geom IS NOT NULL
           AND ST_DWithin(geom, ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography, %(r)s)
         ORDER BY ST_Distance(geom, ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography), id LIMIT 1
        """,
        {"lat": lat, "lon": lon, "r": event_match.VENUE_RADIUS_M},
    )
    venue = await cur.fetchone()
    venue_id = int(venue[0]) if venue else None
    cur = await conn.execute(
        "INSERT INTO ops.change_set (actor, origin, submission_id) VALUES (%s, 'parser', %s) RETURNING id",
        (actor, row["submission_id"]),
    )
    cs = await cur.fetchone()
    assert cs is not None
    external_id = f"submission:{row['submission_id']}:{row['seq']}"
    same = await event_match.find_same_event(
        conn, facts, lat=lat, lon=lon, venue_id=venue_id, source_id=source.id, external_id=external_id
    )
    if same is not None:
        await _close_item(
            conn, row, decision="auto", result="accepted", state="accepted", change_set_id=int(cs[0])
        )
        return "linked"
    await event_match.insert_event(
        conn,
        facts,
        lat=lat,
        lon=lon,
        venue_id=venue_id,
        city_area_id=city_area_id,
        source_id=source.id,
        run_id=None,
        actor=actor,
        route="send_to_scout",
        review_state="unreviewed",
        channel="parser",
        change_set_id=int(cs[0]),
    )
    await _close_item(
        conn, row, decision="auto", result="applied", state="accepted", change_set_id=int(cs[0])
    )
    return "applied"


# ------------------------------------------------------------------ geocode job


@register_connector
class EventsGeocodeConnector(Connector):
    """Daily geocode of waiting event addresses and the new decision of review list items."""

    key: ClassVar[str] = GEOCODE_KEY
    source_slug: ClassVar[str] = census_geocoder.SOURCE_SLUG
    provider_key: ClassVar[str | None] = census_geocoder.PROVIDER_KEY
    run_kind: ClassVar[str] = "enrich"
    max_duration_s: ClassVar[float] = 3600.0

    async def _addresses(self, ctx: RunContext) -> tuple[list[str], list[dict[str, Any]]]:
        async with ctx.http.pool.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            await cur.execute(_REVIEW_SQL)
            items = list(await cur.fetchall())
            cur2 = await conn.execute(
                """
                SELECT r.payload_text FROM raw.record r JOIN core.source s ON s.id = r.source_id
                 WHERE s.slug = %s AND r.is_current AND r.entity_id IS NULL AND r.parse_status = 'ok'
                   AND r.payload_text IS NOT NULL
                 ORDER BY r.id
                """,
                (event_match.NOWPLAYINGUTAH,),
            )
            texts = [r[0] for r in await cur2.fetchall()]
            wanted: dict[str, str] = {}
            candidates = [str(i["fields"].get("address")) for i in items]
            candidates += [a for a in (location_of(t) for t in texts) if a]
            for address in candidates:
                norm = event_match.address_norm(address)
                if norm is None or norm in wanted:
                    continue
                if await event_match.cached_point(conn, address) is None:
                    wanted[norm] = address
        return list(wanted.values())[:MAX_ADDRESSES_PER_RUN], items

    async def fetch(self, ctx: RunContext, request: Any) -> Iterable[RawItem]:
        addresses, items = await self._addresses(ctx)
        sent = failed = in_sequence = 0
        # An error that stops the requests. The job raises it after the decide step.
        stop: BaseException | None = None
        for address in addresses:
            try:
                result = await census_geocoder.geocode(ctx.http, address)
            except DailyLimitReached as exc:
                if sent == 0 and failed == 0:
                    stop = exc
                else:
                    log.warning(
                        "The geocoder reached its daily limit. The other addresses wait for the next run."
                    )
                break
            except SendRefused as exc:
                # The provider is off, paused or blocked, or the global pause is on.
                stop = exc
                break
            except (RuntimeError, TransientError) as exc:
                # The log does not show the address text and not the error text. They can hold the address.
                failed += 1
                in_sequence += 1
                log.warning(
                    "The geocoder failed for one address (%s). The job continues with the next address.",
                    type(exc).__name__,
                )
                if in_sequence >= MAX_FAILURES_IN_SEQUENCE:
                    stop = TransientError(
                        f"The geocoder failed for {MAX_FAILURES_IN_SEQUENCE} addresses in sequence. "
                        "The job sent no more requests in this run."
                    )
                    break
                continue
            in_sequence = 0
            sent += int(result.requested)
        # The decide step always runs. It sends no request. It uses the points that the cache has.
        outcomes: dict[str, int] = {}
        async with ctx.http.pool.connection() as conn:
            sources = await event_match.read_sources(conn)
            for row in items:
                async with conn.transaction():
                    outcome = await decide_item(conn, row, sources)
                outcomes[outcome] = outcomes.get(outcome, 0) + 1
                ctx.counters.rows_created += int(outcome == "applied")
        log.info(
            "The event geocode job got %s answers for %s addresses. %s requests failed. Review items: %s.",
            sent,
            len(addresses),
            failed,
            outcomes,
        )
        if stop is not None:
            raise stop
        if len(addresses) < MAX_ADDRESSES_PER_RUN and failed == 0:
            ctx.mark_complete()
        return []

    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        return []


register_schedule_kind(PURGE_KIND, PURGE_KEY)
register_schedule_kind(GEOCODE_KIND, GEOCODE_KEY)

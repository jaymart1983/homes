"""511 Idaho event feed, layer A3 idaho511_events (work package AI-7, optional).

Endpoint: https://511.idaho.gov/api/v2/get/event?key=<key>&format=json
Documentation: https://511.idaho.gov/help/endpoint/event (28 fields, read 2026-11-14).
The feed shares 26 fields with UDOT and adds Cause and FunctionalClass. It has no EventCategory,
County, Location, MPStart, MPEnd, Name, TrafficRestrictions, NumberOfTotalLanes,
NumberOfAffectedLanes or ExpectedImpact. This file thus has a separate field map.
Limit: the same as UDOT. The code keeps a gap of 6 s or more.
Key: a free developer key (owner action 3). File secret /run/secrets/idaho511_key.
The provider row "idaho-511" is disabled after install. traffic511.py holds the cache rules.
"""

from __future__ import annotations

from collections.abc import Mapping

from psycopg_pool import AsyncConnectionPool

from scout.connectors.traffic511 import KeySource, StatewideEventCache, TrafficFeed
from scout.ingest.gate import EgressClient

# Each documented field of the Idaho event endpoint, in the order of the documentation (28 fields).
IDAHO_FIELD_MAP: Mapping[str, str | None] = {
    "ID": "external_id",
    "SourceId": "detail.source_id",
    "Organization": "agency",
    "RoadwayName": "roadway",
    "DirectionOfTravel": "detail.direction",
    "Description": "description",
    "Reported": "detail.reported",
    "LastUpdated": "detail.last_updated",
    "StartDate": "starts_on",
    "PlannedEndDate": "ends_on",
    "LanesAffected": "detail.lanes_affected",
    "Latitude": "lat",
    "Longitude": "lon",
    "LatitudeSecondary": "detail.lat_secondary",
    "LongitudeSecondary": "detail.lon_secondary",
    "EventType": "event_type",
    "EventSubType": "status",
    "IsFullClosure": "full_closure",
    "Severity": "detail.severity",
    "Comment": "detail.comment",
    "EncodedPolyline": "polyline",
    "Restrictions": "detail.restrictions",
    "DetourPolyline": None,
    "DetourInstructions": "detail.detour_instructions",
    "Recurrence": "detail.recurrence",
    "RecurrenceSchedules": "detail.recurrence_schedules",
    "Cause": "detail.cause",
    "FunctionalClass": "detail.functional_class",
}

IDAHO_FEED = TrafficFeed(
    layer_key="idaho511_events",
    provider_key="idaho-511",
    source_slug="idaho-511",
    host="511.idaho.gov",
    url="https://511.idaho.gov/api/v2/get/event",
    key_file="idaho511_key",
    agency="ITD",
    field_map=IDAHO_FIELD_MAP,
    # Idaho, with a small margin.
    bbox=(-117.3, 41.9, -110.9, 49.1),
)


def idaho_cache(
    pool: AsyncConnectionPool, client: EgressClient | None, *, keys: KeySource | None = None
) -> StatewideEventCache:
    """Return the statewide cache of the Idaho feed."""
    return StatewideEventCache(pool, client, IDAHO_FEED, keys=keys)

"""UDOT Traffic event feed, layer A2 udot_events (work package AI-7, optional).

Endpoint: https://www.udottraffic.utah.gov/api/v2/get/event?key=<key>&format=json
Documentation: https://www.udottraffic.utah.gov/help/endpoint/event (36 fields, read 2026-11-14).
Limit: "Ten calls every 60 seconds" (developer page). The code keeps a gap of 6 s or more.
Key: a free developer key (owner action 3). File secret /run/secrets/udot_traffic_key.
The provider row "udot-traffic" is disabled after install. traffic511.py holds the cache rules.
"""

from __future__ import annotations

from collections.abc import Mapping

from psycopg_pool import AsyncConnectionPool

from scout.connectors.traffic511 import KeySource, StatewideEventCache, TrafficFeed
from scout.ingest.gate import EgressClient

# Each documented field of the UDOT event endpoint, in the order of the documentation.
# None: the code drops the field on purpose (DetourPolyline is a large second line).
UDOT_FIELD_MAP: Mapping[str, str | None] = {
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
    "Name": "name",
    "EventCategory": "detail.category",
    "Location": "detail.location",
    "County": "detail.county",
    "MPStart": "detail.mp_start",
    "MPEnd": "detail.mp_end",
    "TrafficRestrictions": "detail.traffic_restrictions",
    "NumberOfTotalLanes": "detail.lanes_total",
    "NumberOfAffectedLanes": "detail.lanes_affected_count",
    "ExpectedImpact": "detail.expected_impact",
}

UDOT_FEED = TrafficFeed(
    layer_key="udot_events",
    provider_key="udot-traffic",
    source_slug="udot-traffic",
    host="www.udottraffic.utah.gov",
    url="https://www.udottraffic.utah.gov/api/v2/get/event",
    key_file="udot_traffic_key",
    agency="UDOT",
    field_map=UDOT_FIELD_MAP,
    # Utah, with a small margin.
    bbox=(-114.2, 36.9, -108.9, 42.1),
)


def udot_cache(
    pool: AsyncConnectionPool, client: EgressClient | None, *, keys: KeySource | None = None
) -> StatewideEventCache:
    """Return the statewide cache of the UDOT feed."""
    return StatewideEventCache(pool, client, UDOT_FEED, keys=keys)

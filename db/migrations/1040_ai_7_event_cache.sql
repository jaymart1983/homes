-- migrate:up
-- Work package AI-7 (optional). Statewide event cache of UDOT Traffic and 511 Idaho
-- (subsystem-area-intel.md sections 3.5, 5.2 rows A2 and A3, 8.1 and row AI-7).
-- This file creates no table. It adds these rows:
-- 1. Two jobs.provider rows: udot-traffic and idaho-511. Each row is disabled after install.
--    Gap 6 s ("ten calls every 60 seconds"), 50 requests each day, path /api/v2/get/event only.
-- 2. Two core.source rows: udot-traffic and idaho-511. Raw records expire after 30 days.
-- 3. Two core.gis_layer rows: udot_events and idaho511_events (query_mode statewide_cache).
--    field_map is a copy of the field map in scout/scout/connectors/udot_events.py and idaho511.py.
--    A test compares the copy with the code.
-- The code (scout/scout/connectors/traffic511.py) also sends no request when the key file is empty.
-- AI-2 owns the other layer rows. Its seed must not change or delete these two rows.
-- 4. The AI-2 constraint gis_layer_checked_before_use permits an active statewide_cache layer.
--    The ArcGIS metadata check (scout/scout/records/gis_layer_check.py) cannot read a 511 API.
--    The check skips these layers. The unit test of AI-7 compares the field map with the code.
--    The provider switch and the key file keep each feed off until the owner turns it on.
SET LOCAL ROLE scout_owner;

ALTER TABLE core.gis_layer
  DROP CONSTRAINT gis_layer_checked_before_use,
  ADD CONSTRAINT gis_layer_checked_before_use
    CHECK (state = 'off' OR fields_checked_at IS NOT NULL OR query_mode = 'statewide_cache');
COMMENT ON CONSTRAINT gis_layer_checked_before_use ON core.gis_layer IS
  'A layer is active or stale only after the metadata check. A statewide_cache layer (AI-7) has no metadata check.';

INSERT INTO jobs.provider (key, name, enabled, egress_class, hosts, path_prefixes, min_gap_ms, daily_request_budget)
VALUES
  ('udot-traffic', 'UDOT Traffic events API (optional, free key)', false, 'open_data',
   ARRAY['www.udottraffic.utah.gov'], ARRAY['/api/v2/get/event'], 6000, 50),
  ('idaho-511', '511 Idaho events API (optional, free key)', false, 'open_data',
   ARRAY['511.idaho.gov'], ARRAY['/api/v2/get/event'], 6000, 50)
ON CONFLICT (key) DO NOTHING;

INSERT INTO core.source (slug, name, kind, provider_key, licence, attribution, terms_url,
                         storage_rule, retention_days, trust_rank)
VALUES
  ('udot-traffic', 'UDOT Traffic road events', 'api', 'udot-traffic',
   'Terms not read. Owner action 3 reads them.', 'Utah Department of Transportation, UDOT Traffic',
   'https://www.udottraffic.utah.gov/developers/doc', 'expire', 30, 60),
  ('idaho-511', '511 Idaho road events', 'api', 'idaho-511',
   'Terms not read. Owner action 3 reads them.', 'Idaho Transportation Department, 511 Idaho',
   'https://511.idaho.gov/developers/doc', 'expire', 30, 60)
ON CONFLICT (slug) DO NOTHING;

INSERT INTO core.gis_layer (key, provider_key, parts, item_table, item_kind, url, area_slugs, query_mode,
                            out_fields, field_map, state, state_note, licence_note)
VALUES
  ('udot_events', 'udot-traffic', ARRAY['activity'], 'activity_item', 'roadwork_event',
   'https://www.udottraffic.utah.gov/api/v2/get/event',
   ARRAY['ut-salt-lake-county', 'ut-lehi'], 'statewide_cache',
   '{ID,SourceId,Organization,RoadwayName,DirectionOfTravel,Description,Reported,LastUpdated,StartDate,PlannedEndDate,LanesAffected,Latitude,Longitude,LatitudeSecondary,LongitudeSecondary,EventType,EventSubType,IsFullClosure,Severity,Comment,EncodedPolyline,Restrictions,DetourInstructions,Recurrence,RecurrenceSchedules,Name,EventCategory,Location,County,MPStart,MPEnd,TrafficRestrictions,NumberOfTotalLanes,NumberOfAffectedLanes,ExpectedImpact}',
   '{"ID": "external_id", "SourceId": "detail.source_id", "Organization": "agency", "RoadwayName": "roadway", "DirectionOfTravel": "detail.direction", "Description": "description", "Reported": "detail.reported", "LastUpdated": "detail.last_updated", "StartDate": "starts_on", "PlannedEndDate": "ends_on", "LanesAffected": "detail.lanes_affected", "Latitude": "lat", "Longitude": "lon", "LatitudeSecondary": "detail.lat_secondary", "LongitudeSecondary": "detail.lon_secondary", "EventType": "event_type", "EventSubType": "status", "IsFullClosure": "full_closure", "Severity": "detail.severity", "Comment": "detail.comment", "EncodedPolyline": "polyline", "Restrictions": "detail.restrictions", "DetourPolyline": null, "DetourInstructions": "detail.detour_instructions", "Recurrence": "detail.recurrence", "RecurrenceSchedules": "detail.recurrence_schedules", "Name": "name", "EventCategory": "detail.category", "Location": "detail.location", "County": "detail.county", "MPStart": "detail.mp_start", "MPEnd": "detail.mp_end", "TrafficRestrictions": "detail.traffic_restrictions", "NumberOfTotalLanes": "detail.lanes_total", "NumberOfAffectedLanes": "detail.lanes_affected_count", "ExpectedImpact": "detail.expected_impact"}'::jsonb,
   'active', 'Optional. The provider udot-traffic stays disabled until the owner stores the key (owner action 3).',
   'UDOT Traffic API. Terms not read (owner action 3).'),
  ('idaho511_events', 'idaho-511', ARRAY['activity'], 'activity_item', 'roadwork_event',
   'https://511.idaho.gov/api/v2/get/event',
   ARRAY['id-ada-county'], 'statewide_cache',
   '{ID,SourceId,Organization,RoadwayName,DirectionOfTravel,Description,Reported,LastUpdated,StartDate,PlannedEndDate,LanesAffected,Latitude,Longitude,LatitudeSecondary,LongitudeSecondary,EventType,EventSubType,IsFullClosure,Severity,Comment,EncodedPolyline,Restrictions,DetourInstructions,Recurrence,RecurrenceSchedules,Cause,FunctionalClass}',
   '{"ID": "external_id", "SourceId": "detail.source_id", "Organization": "agency", "RoadwayName": "roadway", "DirectionOfTravel": "detail.direction", "Description": "description", "Reported": "detail.reported", "LastUpdated": "detail.last_updated", "StartDate": "starts_on", "PlannedEndDate": "ends_on", "LanesAffected": "detail.lanes_affected", "Latitude": "lat", "Longitude": "lon", "LatitudeSecondary": "detail.lat_secondary", "LongitudeSecondary": "detail.lon_secondary", "EventType": "event_type", "EventSubType": "status", "IsFullClosure": "full_closure", "Severity": "detail.severity", "Comment": "detail.comment", "EncodedPolyline": "polyline", "Restrictions": "detail.restrictions", "DetourPolyline": null, "DetourInstructions": "detail.detour_instructions", "Recurrence": "detail.recurrence", "RecurrenceSchedules": "detail.recurrence_schedules", "Cause": "detail.cause", "FunctionalClass": "detail.functional_class"}'::jsonb,
   'active', 'Optional. The provider idaho-511 stays disabled until the owner stores the key (owner action 3).',
   '511 Idaho API. Terms not read (owner action 3).')
ON CONFLICT (key) DO NOTHING;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM core.activity_item WHERE layer_key IN ('udot_events', 'idaho511_events');
DELETE FROM core.listing_report_layer WHERE layer_key IN ('udot_events', 'idaho511_events');
DELETE FROM core.gis_layer WHERE key IN ('udot_events', 'idaho511_events');
UPDATE core.gis_layer
   SET state = 'off', fields_check_note = 'Waiting for the metadata check.'
 WHERE fields_checked_at IS NULL AND state <> 'off';
ALTER TABLE core.gis_layer
  DROP CONSTRAINT gis_layer_checked_before_use,
  ADD CONSTRAINT gis_layer_checked_before_use CHECK (state = 'off' OR fields_checked_at IS NOT NULL);
DELETE FROM raw.record
 WHERE source_id IN (SELECT id FROM core.source WHERE slug IN ('udot-traffic', 'idaho-511'));
DELETE FROM core.source s
 WHERE s.slug IN ('udot-traffic', 'idaho-511')
   AND NOT EXISTS (SELECT 1 FROM jobs.run r WHERE r.source_id = s.id);
DELETE FROM jobs.provider p
 WHERE p.key IN ('udot-traffic', 'idaho-511')
   AND NOT EXISTS (SELECT 1 FROM jobs.request_log l WHERE l.provider_key = p.key)
   AND NOT EXISTS (SELECT 1 FROM core.source s WHERE s.provider_key = p.key);
RESET ROLE;

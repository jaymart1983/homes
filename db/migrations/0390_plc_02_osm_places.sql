-- migrate:up
-- Work package PLC-02. OpenStreetMap places, lifecycle tags and campgrounds
-- (proposal-data-first.md sections 7.1 and 7.2, subsystem-area-intel.md sections 5.3, 7.1 and 8.1).
--
-- This file does these steps. It creates no table.
-- 1. It adds the provider osm-overpass: host overpass-api.de, path /api/interpreter, a gap of 30 s
--    and 10 requests or fewer each day. The provider is off after install.
-- 2. It adds the source osm with the ODbL licence and the attribution text. The UI shows the text.
-- 3. It adds the weekly schedule places.osm. The schedule is off after install.
-- 4. It adds an index on raw.record. The OSM sink finds the place of an OSM element with it.
SET LOCAL ROLE scout_owner;

INSERT INTO jobs.provider (key, name, enabled, egress_class, hosts, path_prefixes, min_gap_ms,
                           daily_request_budget)
VALUES ('osm-overpass', 'OpenStreetMap Overpass API (overpass-api.de)', false, 'open_data',
        ARRAY['overpass-api.de'], ARRAY['/api/interpreter'], 30000, 10)
ON CONFLICT (key) DO NOTHING;

INSERT INTO core.source (slug, name, kind, provider_key, licence, attribution, terms_url, trust_rank)
VALUES ('osm', 'OpenStreetMap (Overpass API)', 'api', 'osm-overpass', 'ODbL 1.0',
        '© OpenStreetMap contributors', 'https://www.openstreetmap.org/copyright', 60)
ON CONFLICT (slug) DO NOTHING;

INSERT INTO jobs.schedule (kind, provider_key, area_id, params, run_interval, enabled)
VALUES ('places.osm', 'osm-overpass', NULL, '{}', interval '7 days', false)
ON CONFLICT (kind, area_id) DO NOTHING;

-- The newest raw record of a source and an external id with a canonical row. Old rows count too,
-- because a changed hash adds a new raw row with no entity until the sink runs.
CREATE INDEX raw_record_entity_link_ix ON raw.record (source_id, external_id, id DESC)
  WHERE entity_id IS NOT NULL;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP INDEX raw.raw_record_entity_link_ix;
DELETE FROM jobs.schedule WHERE kind = 'places.osm' AND area_id IS NULL;
DELETE FROM core.source s
 WHERE s.slug = 'osm'
   AND NOT EXISTS (SELECT 1 FROM raw.record r WHERE r.source_id = s.id)
   AND NOT EXISTS (SELECT 1 FROM core.place p WHERE p.source_id = s.id)
   AND NOT EXISTS (SELECT 1 FROM jobs.run j WHERE j.source_id = s.id);
DELETE FROM jobs.provider p
 WHERE p.key = 'osm-overpass'
   AND NOT EXISTS (SELECT 1 FROM jobs.request_log l WHERE l.provider_key = p.key)
   AND NOT EXISTS (SELECT 1 FROM core.source s WHERE s.provider_key = p.key);
RESET ROLE;

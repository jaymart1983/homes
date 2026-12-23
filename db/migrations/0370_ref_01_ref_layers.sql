-- migrate:up
-- Work package REF-01. Reference layer import for Utah (proposal-data-first.md section 7.5, slc.md section 10).
-- This file creates no table. P0-03 owns core.ref_layer and core.ref_feature.
-- This file does these steps:
-- 1. It adds the import columns to core.ref_layer: service URL, import extent, import time, import run,
--    feature count and note.
-- 2. It adds one provider row for each publisher. Each provider is off after install.
--    The path prefixes allow the query path of each layer of scout/data/ref_layers.yaml only.
-- 3. It adds one core.source row for each publisher, with the licence and the attribution text.
-- 4. It adds one yearly schedule row for each publisher. Each schedule is off after install.
-- The layer rows come from scout/data/ref_layers.yaml. The import job writes them.
SET LOCAL ROLE scout_owner;

-- 1. Import columns ------------------------------------------------------------------------------------

ALTER TABLE core.ref_layer
  ADD COLUMN service_url    text CHECK (service_url ~ '^https://[^/\s]+/\S*$'),
  ADD COLUMN import_extent  geography(Polygon, 4326),
  ADD COLUMN imported_at    timestamptz,
  ADD COLUMN import_run_id  bigint REFERENCES jobs.run(id) ON DELETE SET NULL,
  ADD COLUMN feature_count  int CHECK (feature_count >= 0),
  ADD COLUMN note           text;
COMMENT ON COLUMN core.ref_layer.service_url IS 'URL of the source layer, for example an ArcGIS layer URL that ends with the layer id.';
COMMENT ON COLUMN core.ref_layer.import_extent IS 'Box of the import (WGS 84). The import reads each feature that touches this box. Outside the box the layer gives no answer.';
COMMENT ON COLUMN core.ref_layer.imported_at IS 'Time of the last complete import. Null before the first complete import.';
COMMENT ON COLUMN core.ref_layer.import_run_id IS 'Run of the last complete import (jobs.run).';
COMMENT ON COLUMN core.ref_layer.feature_count IS 'Count of features after the last complete import.';
COMMENT ON COLUMN core.ref_layer.note IS 'Short note that the map shows with the layer, for example "For reference only. Not a site study."';

-- 2. Providers (one for each publisher, off after install) -------------------------------------------

INSERT INTO jobs.provider (key, name, egress_class, hosts, path_prefixes, min_gap_ms, daily_request_budget)
VALUES
  ('ref-fema', 'FEMA National Flood Hazard Layer (reference import)', 'open_data',
   ARRAY['hazards.fema.gov'],
   ARRAY['hazards.fema.gov/arcgis/rest/services/public/NFHL/MapServer/28/'],
   2000, 600),
  ('ref-ugs', 'Utah Geological Survey hazard layers (reference import)', 'open_data',
   ARRAY['services.arcgis.com'],
   ARRAY['services.arcgis.com/ZzrwjTRez6FJiOq4/arcgis/rest/services/Utah_Quaternary_Faults_20201207/FeatureServer/1/',
         'services.arcgis.com/ZzrwjTRez6FJiOq4/arcgis/rest/services/Utah_Earthquake_Hazards/FeatureServer/3/'],
   2000, 100),
  ('ref-ugrc', 'UGRC SGID liquefaction layer (reference import)', 'open_data',
   ARRAY['services1.arcgis.com'],
   ARRAY['services1.arcgis.com/99lidPhWCzftIe9K/arcgis/rest/services/Utah_Potential_Liquefaction_Wasatch_Front/FeatureServer/0/'],
   2000, 100),
  ('ref-ffsl', 'FFSL high risk wildfire boundary (reference import)', 'open_data',
   ARRAY['services.arcgis.com'],
   ARRAY['services.arcgis.com/ZzrwjTRez6FJiOq4/arcgis/rest/services/Utah_High_Risk_WUI_Properties/FeatureServer/1/'],
   2000, 100),
  ('ref-uta', 'UTA rail lines and stations (reference import)', 'open_data',
   ARRAY['maps.rideuta.com'],
   ARRAY['maps.rideuta.com/server/rest/services/Hosted/TRAX_Light_Rail_Stations/FeatureServer/0/',
         'maps.rideuta.com/server/rest/services/Hosted/FrontRunnerStations/FeatureServer/0/',
         'maps.rideuta.com/server/rest/services/Hosted/UTA_TRAX_Light_Rail_Routes/FeatureServer/0/',
         'maps.rideuta.com/server/rest/services/Hosted/FrontRunner_Centerline/FeatureServer/0/'],
   2000, 100)
ON CONFLICT (key) DO NOTHING;

-- 3. Sources (one for each publisher) -------------------------------------------------------------------
-- slc.md sections 6.1 and 10.1 give the licence facts. A null licence means that the research found no terms.

INSERT INTO core.source (slug, name, kind, provider_key, licence, attribution, terms_url, trust_rank)
VALUES
  ('ref-fema', 'FEMA National Flood Hazard Layer', 'api', 'ref-fema',
   NULL, 'FEMA National Flood Hazard Layer (NFHL)', NULL, 60),
  ('ref-ugs', 'Utah Geological Survey hazard layers', 'api', 'ref-ugs',
   'The SGID fault page states no constraints or warranties. The UGS hazard service states no licence.',
   'Utah Geological Survey, State of Utah, SGID', NULL, 60),
  ('ref-ugrc', 'UGRC Utah SGID', 'api', 'ref-ugrc',
   'Creative Commons Attribution 4.0 International. The data comes "as is".',
   'Data Sources: UGRC SGID (data modified)', 'https://gis.utah.gov/documentation/policy/license/', 60),
  ('ref-ffsl', 'Utah Division of Forestry, Fire and State Lands', 'api', 'ref-ffsl',
   'The layer comes "as is", for information and reference only.',
   'Utah Division of Forestry, Fire and State Lands (FFSL)', NULL, 60),
  ('ref-uta', 'Utah Transit Authority map services', 'api', 'ref-uta',
   NULL, 'Utah Transit Authority (UTA)', NULL, 60)
ON CONFLICT (slug) DO NOTHING;

-- 4. Yearly schedules (off after install) ---------------------------------------------------------------
-- proposal-data-first.md section 7.5: the Utah layers refresh one time each year.

INSERT INTO jobs.schedule (kind, provider_key, area_id, params, run_interval, enabled)
VALUES
  ('ref_layers.fema', 'ref-fema', NULL, '{}', interval '365 days', false),
  ('ref_layers.ugs',  'ref-ugs',  NULL, '{}', interval '365 days', false),
  ('ref_layers.ugrc', 'ref-ugrc', NULL, '{}', interval '365 days', false),
  ('ref_layers.ffsl', 'ref-ffsl', NULL, '{}', interval '365 days', false),
  ('ref_layers.uta',  'ref-uta',  NULL, '{}', interval '365 days', false)
ON CONFLICT (kind, area_id) DO NOTHING;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM jobs.schedule
 WHERE kind IN ('ref_layers.fema', 'ref_layers.ugs', 'ref_layers.ugrc', 'ref_layers.ffsl', 'ref_layers.uta')
   AND area_id IS NULL;
DELETE FROM core.source s
 WHERE s.slug IN ('ref-fema', 'ref-ugs', 'ref-ugrc', 'ref-ffsl', 'ref-uta')
   AND NOT EXISTS (SELECT 1 FROM raw.record r WHERE r.source_id = s.id)
   AND NOT EXISTS (SELECT 1 FROM core.ref_layer l WHERE l.source_id = s.id)
   AND NOT EXISTS (SELECT 1 FROM core.ref_feature f WHERE f.source_id = s.id)
   AND NOT EXISTS (SELECT 1 FROM jobs.run j WHERE j.source_id = s.id);
DELETE FROM jobs.provider p
 WHERE p.key IN ('ref-fema', 'ref-ugs', 'ref-ugrc', 'ref-ffsl', 'ref-uta')
   AND NOT EXISTS (SELECT 1 FROM jobs.request_log l WHERE l.provider_key = p.key)
   AND NOT EXISTS (SELECT 1 FROM core.source s WHERE s.provider_key = p.key)
   AND NOT EXISTS (SELECT 1 FROM jobs.schedule j WHERE j.provider_key = p.key);
ALTER TABLE core.ref_layer
  DROP COLUMN note,
  DROP COLUMN feature_count,
  DROP COLUMN import_run_id,
  DROP COLUMN imported_at,
  DROP COLUMN import_extent,
  DROP COLUMN service_url;
RESET ROLE;

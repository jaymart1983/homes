-- migrate:up
-- Work package PC-5. Hazard flags for each listing and the Idaho hazard import
-- (subsystem-property-context.md sections 2, 6.2 and 10).
-- This file creates no table. PC-1 owns core.listing_context. P0-03 owns core.ref_layer and core.ref_feature.
-- This file does these steps:
-- 1. It adds the hazard columns of the Boise area and the calculation time to core.listing_context.
-- 2. It adds one provider row for each Idaho publisher. Each provider is off after install.
--    The path prefixes allow the query path of each layer of scout/data/ref_layers_idaho.yaml only.
-- 3. It adds one core.source row for each Idaho publisher, with the licence and the attribution text.
-- 4. It adds one yearly schedule row for each Idaho publisher. Each schedule is off after install.
-- The layer rows come from scout/data/ref_layers_idaho.yaml. The import job writes them.
SET LOCAL ROLE scout_owner;

-- 1. Hazard columns -------------------------------------------------------------------------------------
-- The grants of core.listing_context (migration 0300) are table grants. They apply to the new columns.

ALTER TABLE core.listing_context
  ADD COLUMN flood_zone_subtype   text,
  ADD COLUMN flood_sfha           boolean,
  ADD COLUMN nri_tract            text CHECK (nri_tract ~ '^[0-9]{11}$'),
  ADD COLUMN nri_wildfire_rating  text CHECK (nri_wildfire_rating IN (
    'Very High', 'Relatively High', 'Relatively Moderate', 'Relatively Low', 'Very Low',
    'No Rating', 'Not Applicable', 'Insufficient Data')),
  ADD COLUMN nri_risk_rating      text CHECK (nri_risk_rating IN (
    'Very High', 'Relatively High', 'Relatively Moderate', 'Relatively Low', 'Very Low',
    'No Rating', 'Not Applicable', 'Insufficient Data')),
  ADD COLUMN nri_version          text,
  ADD COLUMN hazards_at           timestamptz,
  ADD CONSTRAINT listing_context_liquefaction_class_check
    CHECK (liquefaction_class IN ('VL', 'L', 'M', 'H'));
COMMENT ON COLUMN core.listing_context.flood_zone_subtype IS 'FEMA NFHL zone subtype (ZONE_SUBTY), for example AREA OF MINIMAL FLOOD HAZARD. Null if the zone is unknown.';
COMMENT ON COLUMN core.listing_context.flood_sfha IS 'True if the NFHL polygon is a special flood hazard area (SFHA_TF = T). Null if the zone is unknown.';
COMMENT ON COLUMN core.listing_context.nri_tract IS 'Census tract (11-digit FIPS) of the FEMA National Risk Index layer that contains the point. Boise area only. Null if no imported tract contains the point.';
COMMENT ON COLUMN core.listing_context.nri_wildfire_rating IS 'FEMA National Risk Index wildfire risk rating of the tract (WFIR_RISKR), for example Relatively High. Null if no tract.';
COMMENT ON COLUMN core.listing_context.nri_risk_rating IS 'FEMA National Risk Index overall risk rating of the tract (RISK_RATNG). Null if no tract.';
COMMENT ON COLUMN core.listing_context.nri_version IS 'National Risk Index version text of the tract row (NRI_VER), for example December 2025.';
COMMENT ON COLUMN core.listing_context.hazards_at IS 'Time of the last hazard calculation (scout/scout/records/hazards.py). Null if the hazard calculation did not run.';

-- 2. Providers (one for each publisher, off after install) -------------------------------------------

INSERT INTO jobs.provider (key, name, egress_class, hosts, path_prefixes, min_gap_ms, daily_request_budget)
VALUES
  ('ref-fema-ada', 'FEMA National Flood Hazard Layer, Ada County box (reference import)', 'open_data',
   ARRAY['hazards.fema.gov'],
   ARRAY['hazards.fema.gov/arcgis/rest/services/public/NFHL/MapServer/28/'],
   2000, 600),
  ('ref-ada', 'Ada County wildland urban interface (reference import)', 'open_data',
   ARRAY['services2.arcgis.com'],
   ARRAY['services2.arcgis.com/dgGjZc6xAH5m5JyP/arcgis/rest/services/Wildland_Urban_Fire_Interface/FeatureServer/0/'],
   2000, 100),
  ('ref-boise', 'City of Boise wildland urban interface (reference import)', 'open_data',
   ARRAY['services1.arcgis.com'],
   ARRAY['services1.arcgis.com/WHM6qC35aMtyAAlN/arcgis/rest/services/WildlandUrbanInterface/FeatureServer/0/'],
   2000, 100),
  ('ref-fema-nri', 'FEMA National Risk Index census tracts (reference import)', 'open_data',
   ARRAY['services.arcgis.com'],
   ARRAY['services.arcgis.com/XG15cJAlne2vxtgt/arcgis/rest/services/National_Risk_Index_Census_Tracts/FeatureServer/0/'],
   2000, 100),
  ('ref-usgs', 'USGS Quaternary faults, Idaho (reference import)', 'open_data',
   ARRAY['earthquake.usgs.gov'],
   ARRAY['earthquake.usgs.gov/arcgis/rest/services/haz/Qfaults/MapServer/8/'],
   2000, 100)
ON CONFLICT (key) DO NOTHING;

-- 3. Sources (one for each publisher) -------------------------------------------------------------------
-- A null licence means that the research found no terms for the layer.
-- FEMA National Risk Index terms (item 9da4eeb936544335a6db0cd7a8448a51): planning use only, no warranty.
-- A product must say that FEMA does not endorse it, and cite the data set, the version and the access date.

INSERT INTO core.source (slug, name, kind, provider_key, licence, attribution, terms_url, trust_rank)
VALUES
  ('ref-fema-ada', 'FEMA National Flood Hazard Layer (Ada County)', 'api', 'ref-fema-ada',
   NULL, 'FEMA National Flood Hazard Layer (NFHL)', NULL, 60),
  ('ref-ada', 'Ada County GIS', 'api', 'ref-ada',
   NULL, 'Ada County GIS', NULL, 60),
  ('ref-boise', 'City of Boise GIS', 'api', 'ref-boise',
   NULL, 'City of Boise', NULL, 60),
  ('ref-fema-nri', 'FEMA National Risk Index', 'api', 'ref-fema-nri',
   'FEMA terms: for planning use only, no warranty. Say that FEMA does not endorse the product. Cite the data set, the version and the access date.',
   'FEMA National Risk Index, version 1.20 (December 2025), accessed on the import date. Not endorsed by FEMA.',
   'https://fema.maps.arcgis.com/home/item.html?id=9da4eeb936544335a6db0cd7a8448a51', 60),
  ('ref-usgs', 'USGS Quaternary Fault and Fold Database', 'api', 'ref-usgs',
   NULL, 'U.S. Geological Survey Quaternary Fault and Fold Database', NULL, 60)
ON CONFLICT (slug) DO NOTHING;

-- 4. Yearly schedules (off after install) ---------------------------------------------------------------

INSERT INTO jobs.schedule (kind, provider_key, area_id, params, run_interval, enabled)
VALUES
  ('ref_layers_idaho.fema_ada', 'ref-fema-ada', NULL, '{}', interval '365 days', false),
  ('ref_layers_idaho.ada',      'ref-ada',      NULL, '{}', interval '365 days', false),
  ('ref_layers_idaho.boise',    'ref-boise',    NULL, '{}', interval '365 days', false),
  ('ref_layers_idaho.fema_nri', 'ref-fema-nri', NULL, '{}', interval '365 days', false),
  ('ref_layers_idaho.usgs',     'ref-usgs',     NULL, '{}', interval '365 days', false)
ON CONFLICT (kind, area_id) DO NOTHING;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM jobs.schedule
 WHERE kind IN ('ref_layers_idaho.fema_ada', 'ref_layers_idaho.ada', 'ref_layers_idaho.boise',
                'ref_layers_idaho.fema_nri', 'ref_layers_idaho.usgs')
   AND area_id IS NULL;
DELETE FROM core.source s
 WHERE s.slug IN ('ref-fema-ada', 'ref-ada', 'ref-boise', 'ref-fema-nri', 'ref-usgs')
   AND NOT EXISTS (SELECT 1 FROM raw.record r WHERE r.source_id = s.id)
   AND NOT EXISTS (SELECT 1 FROM core.ref_layer l WHERE l.source_id = s.id)
   AND NOT EXISTS (SELECT 1 FROM core.ref_feature f WHERE f.source_id = s.id)
   AND NOT EXISTS (SELECT 1 FROM jobs.run j WHERE j.source_id = s.id);
DELETE FROM jobs.provider p
 WHERE p.key IN ('ref-fema-ada', 'ref-ada', 'ref-boise', 'ref-fema-nri', 'ref-usgs')
   AND NOT EXISTS (SELECT 1 FROM jobs.request_log l WHERE l.provider_key = p.key)
   AND NOT EXISTS (SELECT 1 FROM core.source s WHERE s.provider_key = p.key)
   AND NOT EXISTS (SELECT 1 FROM jobs.schedule j WHERE j.provider_key = p.key);
ALTER TABLE core.listing_context
  DROP CONSTRAINT listing_context_liquefaction_class_check,
  DROP COLUMN hazards_at,
  DROP COLUMN nri_version,
  DROP COLUMN nri_risk_rating,
  DROP COLUMN nri_wildfire_rating,
  DROP COLUMN nri_tract,
  DROP COLUMN flood_sfha,
  DROP COLUMN flood_zone_subtype;
RESET ROLE;

-- migrate:up
-- Work package OPT-LAYERS (PLAN.md section 13.9, optional parts, and question Q9).
-- Five optional parts. Each part has its own provider switch. Each switch is off after install:
--
-- | Part             | Provider key      | Host                    | Result                                   |
-- |------------------|-------------------|-------------------------|------------------------------------------|
-- | Crime layer      | opt-crime-boise   | services1.arcgis.com    | core.ref_feature, layer crime_boise      |
-- | Air quality      | airnow            | www.airnowapi.org       | core.ref_feature, layer air_quality      |
-- | Weather          | nws-weather       | api.weather.gov         | core.ref_feature, layer weather_forecast |
-- | Google place IDs | google-place-ids  | places.googleapis.com   | core.place.google_place_id               |
-- | Utah DABS        | utah-dabs         | none (file import)      | core.place.alcohol_licence               |
--
-- The schedule rows are off too. The owner turns on a provider and its schedule
-- (scout/ops/runbooks/optional-layers.md).
-- The three map layers use the tables core.ref_layer and core.ref_feature of P0-03.
-- This file creates one table: jobs.google_place_lookup. No other package owns it.
SET LOCAL ROLE scout_owner;

-- 1. Providers (off after install) ------------------------------------------------------------------

-- Crime: one ArcGIS layer of the City of Boise. Only the query path of that layer.
-- A run sends 1 id request and about 6 feature requests.
INSERT INTO jobs.provider (key, name, enabled, egress_class, hosts, path_prefixes, min_gap_ms,
                           daily_request_budget)
VALUES ('opt-crime-boise', 'Boise Police Department crimes, City of Boise open data (optional crime layer)',
        false, 'open_data', ARRAY['services1.arcgis.com'],
        ARRAY['services1.arcgis.com/WHM6qC35aMtyAAlN/arcgis/rest/services/BPD_Crimes_Public/FeatureServer/0/'],
        2000, 60)
ON CONFLICT (key) DO NOTHING;

-- Air quality: the AirNow API needs a free key. The key goes only in the query value API_KEY.
-- A run sends 2 requests (one box for Utah, one box for Ada County). 24 runs each day.
INSERT INTO jobs.provider (key, name, enabled, egress_class, hosts, path_prefixes, min_gap_ms,
                           daily_request_budget)
VALUES ('airnow', 'U.S. EPA AirNow API, monitor data by box (optional air quality layer)',
        false, 'open_data', ARRAY['www.airnowapi.org'], ARRAY['/aq/data/'], 2000, 100)
ON CONFLICT (key) DO NOTHING;

-- Weather: the National Weather Service API needs no key. One request for each forecast point.
-- A run sends 6 requests. 8 runs each day.
INSERT INTO jobs.provider (key, name, enabled, egress_class, hosts, path_prefixes, min_gap_ms,
                           daily_request_budget)
VALUES ('nws-weather', 'National Weather Service API, grid forecast (optional weather layer)',
        false, 'open_data', ARRAY['api.weather.gov'], ARRAY['/gridpoints/'], 1000, 120)
ON CONFLICT (key) DO NOTHING;

-- Google place IDs: Places API (New), Text Search with the field mask "places.id" only.
-- The connector holds the field mask as a constant and a limit of requests for each run and each day.
-- A request with another field mask has a price. Thus only the search path is on the allowlist.
INSERT INTO jobs.provider (key, name, enabled, egress_class, hosts, path_prefixes, min_gap_ms,
                           daily_request_budget, monthly_request_limit)
VALUES ('google-place-ids', 'Google Places API (New), Text Search, IDs only (optional place IDs)',
        false, 'licensed_api', ARRAY['places.googleapis.com'], ARRAY['/v1/places:searchText'], 500,
        300, 6000)
ON CONFLICT (key) DO NOTHING;

-- Utah DABS: a file import. The provider row has no host. It is the switch of the import only.
INSERT INTO jobs.provider (key, name, enabled, egress_class, hosts, path_prefixes, min_gap_ms,
                           daily_request_budget)
VALUES ('utah-dabs', 'Utah DABS licence list, manual export file (no request)',
        false, 'open_data', ARRAY[]::text[], ARRAY[]::text[], 60000, 0)
ON CONFLICT (key) DO NOTHING;

-- 2. Sources ---------------------------------------------------------------------------------------

INSERT INTO core.source (slug, name, kind, provider_key, licence, attribution, terms_url, trust_rank)
VALUES
  ('opt-crime-boise', 'Boise Police Department crimes (City of Boise open data)', 'api', 'opt-crime-boise',
   'City of Boise open data. The layer page states no licence. The police moved each location to the '
   || 'nearest street centerline and removed the locations of crimes of a sexual nature.',
   'Boise Police Department, City of Boise', 'https://opendata.cityofboise.org/', 40),
  ('airnow', 'U.S. EPA AirNow', 'api', 'airnow',
   'Public data of the AirNow partner agencies. AirNow data are preliminary and are not fully verified. '
   || 'Do not use them for a regulatory decision.',
   'U.S. EPA AirNow and its partner agencies. Preliminary data, not fully verified.',
   'https://docs.airnowapi.org/faq', 40),
  ('nws-weather', 'National Weather Service forecast', 'api', 'nws-weather',
   'Public domain (U.S. Government work).', 'National Weather Service (NOAA)',
   'https://www.weather.gov/documentation/services-web-api', 40),
  ('utah-dabs', 'Utah Department of Alcoholic Beverage Services licence list', 'file', 'utah-dabs',
   'Public state record. The DABS page states no licence.',
   'Utah Department of Alcoholic Beverage Services', 'https://abs.utah.gov/licenses-permits/license-information/', 50)
ON CONFLICT (slug) DO NOTHING;

-- Google permits storage of the place ID only. The raw record of a lookup holds the ID and no other content.
INSERT INTO core.source (slug, name, kind, provider_key, licence, attribution, terms_url, storage_rule, trust_rank)
VALUES ('google-place-ids', 'Google Places API (New), place IDs', 'api', 'google-place-ids',
        'Google Maps Platform Terms of Service. Only the place ID can be stored. No other Places content '
        || 'is stored. No Places content is shown on a map that is not a Google map.',
        'Google', 'https://developers.google.com/maps/documentation/places/web-service/policies',
        'id_only', 30)
ON CONFLICT (slug) DO NOTHING;

-- 3. Schedules (off after install) -------------------------------------------------------------------
-- The DABS import has no schedule. The owner starts it with a file.

INSERT INTO jobs.schedule (kind, provider_key, area_id, params, run_interval, enabled)
VALUES
  ('optional.crime_boise',      'opt-crime-boise',  NULL, '{}', interval '1 day',   false),
  ('optional.air_quality',      'airnow',           NULL, '{}', interval '1 hour',  false),
  ('optional.weather',          'nws-weather',      NULL, '{}', interval '3 hours', false),
  ('optional.google_place_ids', 'google-place-ids', NULL, '{}', interval '1 day',   false)
ON CONFLICT (kind, area_id) DO NOTHING;

-- 4. Lookup state of the Google place IDs --------------------------------------------------------------
-- One row for each place with a lookup. The connector does not ask again for a place for 365 days.
-- Thus a place with no Google match costs one request each year, not one request each day.

CREATE TABLE jobs.google_place_lookup (
  place_id      bigint PRIMARY KEY REFERENCES core.place(id) ON DELETE CASCADE,
  outcome       text NOT NULL CHECK (outcome IN ('match', 'none', 'ambiguous')),
  looked_up_at  timestamptz NOT NULL DEFAULT now(),
  run_id        bigint REFERENCES jobs.run(id) ON DELETE SET NULL
);
ALTER TABLE jobs.google_place_lookup OWNER TO scout_owner;
CREATE INDEX google_place_lookup_at_ix ON jobs.google_place_lookup (looked_up_at);
COMMENT ON TABLE jobs.google_place_lookup IS 'Lookup state of the optional Google place IDs (OPT-LAYERS). One row for each place with a lookup. The row holds no Google content.';
COMMENT ON COLUMN jobs.google_place_lookup.place_id IS 'Place of the lookup (core.place).';
COMMENT ON COLUMN jobs.google_place_lookup.outcome IS 'Result of the last lookup: match (one result), none (no result) or ambiguous (two or more results).';
COMMENT ON COLUMN jobs.google_place_lookup.looked_up_at IS 'Time of the last lookup.';
COMMENT ON COLUMN jobs.google_place_lookup.run_id IS 'Run of the last lookup (jobs.run).';

-- query_data cannot read this table. It is operations data, like jobs.provider.
GRANT SELECT, INSERT, UPDATE, DELETE ON jobs.google_place_lookup TO scout_worker;
GRANT SELECT ON jobs.google_place_lookup TO scout_app, scout_explorer;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TABLE jobs.google_place_lookup;
DELETE FROM jobs.schedule
 WHERE kind IN ('optional.crime_boise', 'optional.air_quality', 'optional.weather', 'optional.google_place_ids')
   AND area_id IS NULL;
-- The layer rows and their features go only when the layer belongs to a source of this package.
DELETE FROM core.ref_layer l
 USING core.source s
 WHERE s.id = l.source_id AND s.slug IN ('opt-crime-boise', 'airnow', 'nws-weather');
DELETE FROM core.source s
 WHERE s.slug IN ('opt-crime-boise', 'airnow', 'nws-weather', 'google-place-ids', 'utah-dabs')
   AND NOT EXISTS (SELECT 1 FROM raw.record r WHERE r.source_id = s.id)
   AND NOT EXISTS (SELECT 1 FROM core.ref_layer l WHERE l.source_id = s.id)
   AND NOT EXISTS (SELECT 1 FROM core.ref_feature f WHERE f.source_id = s.id)
   AND NOT EXISTS (SELECT 1 FROM jobs.run j WHERE j.source_id = s.id);
DELETE FROM jobs.provider p
 WHERE p.key IN ('opt-crime-boise', 'airnow', 'nws-weather', 'google-place-ids', 'utah-dabs')
   AND NOT EXISTS (SELECT 1 FROM jobs.request_log l WHERE l.provider_key = p.key)
   AND NOT EXISTS (SELECT 1 FROM core.source s WHERE s.provider_key = p.key)
   AND NOT EXISTS (SELECT 1 FROM jobs.schedule j WHERE j.provider_key = p.key);
RESET ROLE;

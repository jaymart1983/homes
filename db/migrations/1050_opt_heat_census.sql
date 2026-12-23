-- migrate:up
-- Work package OPT-HEAT (PLAN.md section 13.9, optional part, and section 12.4 table).
-- Two optional parts. Each part is off after install:
-- 1. Census demographics for areas. The connector census-acs reads ACS 5-year values from the
--    Census Data API (api.census.gov) and writes core.area_metric rows. The provider row stays
--    disabled. The schedule row stays disabled. The owner turns on both (runbook optional-heat-census.md).
-- 2. The price heat layer of the map. The API reads core.listing and sends no outbound request.
--    The setting optional.price_heat turns it on. The value after install is false.
-- This file creates no table. It adds rows to jobs.provider, core.source, core.metric_def,
-- jobs.schedule and ops.setting.
SET LOCAL ROLE scout_owner;

-- 1. Provider and source ---------------------------------------------------------------------------

-- Class open_data. Only the path prefix /data/ of api.census.gov. The key goes in the query value
-- "key". The ledger stores the host only. A run sends about 4 requests (2 states, 2 levels).
INSERT INTO jobs.provider (key, name, egress_class, hosts, path_prefixes, min_gap_ms, daily_request_budget)
VALUES ('census-acs', 'Census Data API, ACS 5-year (optional area demographics)', 'open_data',
        ARRAY['api.census.gov'], ARRAY['/data/'], 2000, 40)
ON CONFLICT (key) DO NOTHING;

INSERT INTO core.source (slug, name, kind, provider_key, licence, attribution, terms_url, trust_rank)
VALUES ('census-acs', 'U.S. Census Bureau, American Community Survey 5-year estimates', 'api', 'census-acs',
        'Public domain (U.S. Government work)',
        'U.S. Census Bureau, American Community Survey 5-year estimates. This product uses the Census Bureau Data API but is not endorsed or certified by the Census Bureau.',
        'https://www.census.gov/data/developers/about/terms-of-service.html', 50)
ON CONFLICT (slug) DO NOTHING;

-- 2. Measures (core.metric_def) ---------------------------------------------------------------------
-- The connector scout/scout/connectors/census_acs.py holds the same keys and the ACS variables.
-- A test compares the two lists.

INSERT INTO core.metric_def (key, label, unit, source_id, definition, higher_is_better)
SELECT v.key, v.label, v.unit, s.id, v.definition, v.better
  FROM (VALUES
    ('acs_population', 'Population', 'persons',
     'Total population (ACS table B01003). Sum over the Census areas of the Scout area.', NULL::boolean),
    ('acs_households', 'Households', 'households',
     'Occupied housing units (ACS table B25003). Sum over the Census areas of the Scout area.', NULL),
    ('acs_median_age', 'Median age', 'years',
     'Median age of the population (ACS table B01002). Only for an area with one Census area.', NULL),
    ('acs_median_household_income', 'Median household income', 'USD',
     'Median household income in the past 12 months, in inflation-adjusted USD of the last year (ACS table B19013). Only for an area with one Census area.', NULL),
    ('acs_median_home_value', 'Median home value', 'USD',
     'Median value of owner-occupied housing units (ACS table B25077). Only for an area with one Census area.', NULL),
    ('acs_median_gross_rent', 'Median gross rent', 'USD',
     'Median gross rent each month (ACS table B25064). Only for an area with one Census area.', NULL),
    ('acs_median_real_estate_tax', 'Median real estate taxes', 'USD',
     'Median real estate taxes paid each year by owner-occupied units (ACS table B25103). Only for an area with one Census area.', NULL),
    ('acs_median_year_built', 'Median year built', 'year',
     'Median year when the structures were built (ACS table B25035). Only for an area with one Census area.', NULL),
    ('acs_owner_occupied_share', 'Owner-occupied homes', 'percent',
     'Owner-occupied units divided by occupied units, times 100 (ACS table B25003).', NULL),
    ('acs_bachelors_share', 'Bachelor''s degree or higher', 'percent',
     'Persons 25 years and older with a bachelor''s, master''s, professional or doctorate degree, divided by all persons 25 years and older, times 100 (ACS table B15003).', NULL),
    ('acs_households_with_children_share', 'Households with children', 'percent',
     'Households with one or more persons under 18 years, divided by all households, times 100 (ACS table B11005).', NULL),
    ('acs_mean_commute_minutes', 'Mean travel time to work', 'minutes',
     'Aggregate travel time to work divided by the workers who do not work at home (ACS tables B08013 and B08303).', false)
  ) AS v(key, label, unit, definition, better)
  CROSS JOIN core.source s
 WHERE s.slug = 'census-acs'
ON CONFLICT (key) DO NOTHING;

-- 3. Schedule (off) ---------------------------------------------------------------------------------
-- ACS 5-year data changes once each year (December). A run each 30 days finds a new year soon enough.
-- The connector reads the year from its seed file scout/scout/connectors/census_acs_geographies.yaml.
INSERT INTO jobs.schedule (kind, provider_key, area_id, params, run_interval, enabled)
VALUES ('census.acs', 'census-acs', NULL, '{}', interval '30 days', false)
ON CONFLICT (kind, area_id) DO NOTHING;

-- 4. Switch of the price heat layer (off) -------------------------------------------------------------
INSERT INTO ops.setting (key, value, updated_by)
VALUES ('optional.price_heat', 'false'::jsonb, 'migration:opt-heat')
ON CONFLICT (key) DO NOTHING;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM ops.setting WHERE key = 'optional.price_heat';
DELETE FROM jobs.schedule WHERE kind = 'census.acs' AND area_id IS NULL;
DELETE FROM core.area_metric WHERE metric_key LIKE 'acs\_%';
DELETE FROM core.metric_def WHERE key LIKE 'acs\_%';
DELETE FROM core.source s
 WHERE s.slug = 'census-acs'
   AND NOT EXISTS (SELECT 1 FROM raw.record r WHERE r.source_id = s.id)
   AND NOT EXISTS (SELECT 1 FROM jobs.run r WHERE r.source_id = s.id);
DELETE FROM jobs.provider p
 WHERE p.key = 'census-acs'
   AND NOT EXISTS (SELECT 1 FROM jobs.request_log l WHERE l.provider_key = p.key)
   AND NOT EXISTS (SELECT 1 FROM core.source s WHERE s.provider_key = p.key);
RESET ROLE;

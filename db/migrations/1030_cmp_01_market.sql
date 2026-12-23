-- migrate:up
-- Work package CMP-01. Compare view and market numbers (PLAN.md section 13.9 row CMP-01,
-- proposal-data-first.md sections 7.5 and 9.6, research/boise-compare.md sections 4 and 9).
-- This file creates no table. P0-03 owns core.metric_def, core.market_stat and core.area_metric.
-- It adds these rows:
--   1. Two provider rows. Both are disabled after install.
--      - realtor-research-files: the Realtor.com research CSV files on the public S3 host. The owner enables it.
--      - redfin-data-center: the Redfin Data Center CSV files. It stays disabled until Redfin answers
--        in writing (PLAN.md section 5, "Disabled until Redfin answers in writing").
--      No row names a Zillow host. files.zillowstatic.com is on the deny list in code (PLAN.md C30).
--   2. Five source rows: realtor-research, redfin-data-center, scout-listings (the app statistics),
--      noaa-normals and epa-aqs (the reference seed scout/db/seeds/compare_reference.sql).
--   3. Measure definitions in core.metric_def for the market numbers, the listing history and the
--      climate and air seed values. OPT-HEAT (1050) adds the acs_ measures.
--   4. Three schedule rows. Only market.app_stats is enabled. It sends no request.
SET LOCAL ROLE scout_owner;

-- 1. Providers ---------------------------------------------------------------------------------------

-- One request for each file. The county file is about 1 MB, the ZIP file about 8 MB.
-- The history file of the counties is about 104 MB (one time load). The ZIP history file is not permitted.
INSERT INTO jobs.provider (key, name, egress_class, hosts, path_prefixes, min_gap_ms, daily_request_budget,
                           monthly_request_limit)
VALUES ('realtor-research-files', 'Realtor.com research data files (market numbers)', 'open_data',
        ARRAY['econdata.s3-us-west-2.amazonaws.com'], ARRAY['/Reports/Core/'], 10000, 6, 30)
ON CONFLICT (key) DO NOTHING;

INSERT INTO jobs.provider (key, name, egress_class, hosts, path_prefixes, min_gap_ms, daily_request_budget,
                           monthly_request_limit, pause_reason)
VALUES ('redfin-data-center', 'Redfin Data Center files (market numbers, disabled)', 'open_data',
        ARRAY['redfin-public-data.s3.us-west-2.amazonaws.com'], ARRAY['/redfin_data_center/'], 10000, 8, 16,
        'Disabled until Redfin answers the data question in writing (PLAN.md section 5).')
ON CONFLICT (key) DO NOTHING;

-- 2. Sources -----------------------------------------------------------------------------------------

INSERT INTO core.source (slug, name, kind, provider_key, licence, attribution, terms_url, trust_rank)
VALUES
  ('realtor-research', 'Realtor.com Economic Research data library', 'file', 'realtor-research-files',
   NULL, 'Data: Realtor.com Economic Research (listing data). The owner confirms the attribution text on the data page.',
   'https://www.realtor.com/research/data/', 60),
  ('redfin-data-center', 'Redfin Data Center', 'file', 'redfin-data-center',
   NULL, 'Data: Redfin Data Center. Not loaded until Redfin answers in writing.',
   'https://www.redfin.com/news/data-center/', 60),
  ('scout-listings', 'Scout listing statistics (calculated)', 'import', NULL,
   NULL, 'Calculated by Scout from its own listing rows in the price band 225,000 to 1,200,000 USD.',
   NULL, 70),
  ('noaa-normals', 'NOAA NCEI climate normals 1991 to 2020', 'file', NULL,
   'Public domain (U.S. Government work)', 'Data: NOAA National Centers for Environmental Information, U.S. Climate Normals 1991 to 2020 (airport stations).',
   'https://www.ncei.noaa.gov/products/land-based-station/us-climate-normals', 50),
  ('epa-aqs', 'EPA Air Quality System annual AQI by county', 'file', NULL,
   'Public domain (U.S. Government work)', 'Data: U.S. EPA Air Quality System, annual AQI by county.',
   'https://aqs.epa.gov/aqsweb/airdata/download_files.html', 50)
ON CONFLICT (slug) DO NOTHING;

-- 3. Measures ----------------------------------------------------------------------------------------
-- The keys of the market numbers are the column names of core.market_stat.
-- The code scout/scout/core/compare.py holds the same keys. A test compares the two lists.

INSERT INTO core.metric_def (key, label, unit, source_id, definition, higher_is_better)
VALUES
  ('median_list_price', 'Median list price', 'USD', NULL,
   'Median list price of the active listings at the end of the period (core.market_stat).', NULL),
  ('median_sale_price', 'Median sale price', 'USD', NULL,
   'Median sale price of the homes sold in the period (core.market_stat).', NULL),
  ('median_price_per_sqft', 'Median price for each square foot', 'USD', NULL,
   'Median price divided by the living area. Realtor.com and Scout use the list price. Redfin uses the sale price.', NULL),
  ('homes_sold', 'Homes sold', 'homes', NULL,
   'Count of homes sold in the period (core.market_stat).', NULL),
  ('new_listings', 'New listings', 'listings', NULL,
   'Count of listings that came on the market in the period (core.market_stat).', NULL),
  ('active_listings', 'Active listings', 'listings', NULL,
   'Count of active listings (inventory) at the end of the period (core.market_stat).', NULL),
  ('months_of_supply', 'Months of supply', 'months', NULL,
   'Inventory divided by the homes sold in one month (core.market_stat).', NULL),
  ('median_days_on_market', 'Median days on market', 'days', NULL,
   'Median days on market. Each source uses its own definition. Do not mix sources in one chart.', NULL),
  ('sale_to_list_ratio', 'Sale-to-list ratio', 'ratio', NULL,
   'Average sale price divided by the list price (core.market_stat).', NULL),
  ('price_drops_share', 'Share with a price drop', 'share', NULL,
   'Share of the listings with a price drop in the period, from 0 to 1 (core.market_stat).', NULL),
  ('listing_new', 'New listings (Scout history)', 'listings', NULL,
   'Listings with a listed or relisted event in the bucket (core.listing_event).', NULL),
  ('listing_active', 'Active listings (Scout history)', 'listings', NULL,
   'Listings that are active at the end of the bucket. From the events in core.listing_event.', NULL),
  ('listing_avg_dom', 'Average days on market (Scout history)', 'days', NULL,
   'Average days since the start of the active spell, for the listings that are active at the end of the bucket.', NULL),
  ('listing_removed', 'Removed listings (Scout history)', 'listings', NULL,
   'Listings whose active spell ended in the bucket (off market, pending or sold) (core.listing_event).', NULL)
ON CONFLICT (key) DO NOTHING;

INSERT INTO core.metric_def (key, label, unit, source_id, definition, higher_is_better)
SELECT v.key, v.label, v.unit, s.id, v.definition, v.better
  FROM (VALUES
    ('noaa-normals', 'climate_annual_mean_temp_f', 'Annual mean temperature', 'F',
     'Annual mean temperature, normal 1991 to 2020, at the airport station of the area.', NULL::boolean),
    ('noaa-normals', 'climate_winter_mean_temp_f', 'Winter mean temperature', 'F',
     'Mean temperature of December to February, normal 1991 to 2020, at the airport station.', NULL),
    ('noaa-normals', 'climate_summer_mean_temp_f', 'Summer mean temperature', 'F',
     'Mean temperature of June to August, normal 1991 to 2020, at the airport station.', NULL),
    ('noaa-normals', 'climate_days_max_90f', 'Days with 90 F or more', 'days',
     'Days each year with a maximum temperature of 90 F or more, normal 1991 to 2020.', NULL),
    ('noaa-normals', 'climate_days_min_32f', 'Days with 32 F or less', 'days',
     'Days each year with a minimum temperature of 32 F or less, normal 1991 to 2020.', NULL),
    ('noaa-normals', 'climate_annual_precip_in', 'Annual precipitation', 'in',
     'Annual precipitation, normal 1991 to 2020, at the airport station.', NULL),
    ('noaa-normals', 'climate_annual_snowfall_in', 'Annual snowfall', 'in',
     'Annual snowfall, normal 1991 to 2020, at the airport station. The benches and foothills can get more snow.', NULL),
    ('epa-aqs', 'aqi_good_days', 'Days with good air', 'days',
     'Days in the year with the AQI category Good, for the county.', true),
    ('epa-aqs', 'aqi_moderate_days', 'Days with moderate air', 'days',
     'Days in the year with the AQI category Moderate, for the county.', false),
    ('epa-aqs', 'aqi_usg_days', 'Days unhealthy for sensitive groups', 'days',
     'Days in the year with the AQI category Unhealthy for Sensitive Groups, for the county.', false),
    ('epa-aqs', 'aqi_unhealthy_days', 'Days unhealthy or worse', 'days',
     'Days in the year with the AQI category Unhealthy, Very Unhealthy or Hazardous, for the county.', false),
    ('epa-aqs', 'aqi_median', 'Median AQI', 'AQI',
     'Median daily AQI of the year, for the county.', false),
    ('epa-aqs', 'aqi_max', 'Maximum AQI', 'AQI',
     'Maximum daily AQI of the year, for the county.', false)
  ) AS v(source_slug, key, label, unit, definition, better)
  JOIN core.source s ON s.slug = v.source_slug
ON CONFLICT (key) DO NOTHING;

-- 4. Schedules ---------------------------------------------------------------------------------------
-- The Realtor.com files change about one time each month (near day 4). A run each 7 days finds a new
-- month soon. A file with no change writes no new row (raw hash). The owner enables the row.
INSERT INTO jobs.schedule (kind, provider_key, area_id, params, run_interval, enabled)
VALUES ('market.realtor_files', 'realtor-research-files', NULL, '{"files": ["county"]}', interval '7 days', false)
ON CONFLICT (kind, area_id) DO NOTHING;

-- Disabled. The provider stays off until Redfin answers in writing.
INSERT INTO jobs.schedule (kind, provider_key, area_id, params, run_interval, enabled)
VALUES ('market.redfin_files', 'redfin-data-center', NULL, '{}', interval '30 days', false)
ON CONFLICT (kind, area_id) DO NOTHING;

-- The app statistics read core.listing and core.listing_event. They send no request.
-- Each day, the job writes the rows of the last complete month and of the current month.
INSERT INTO jobs.schedule (kind, provider_key, area_id, params, run_interval, enabled, next_due_at)
VALUES ('market.app_stats', NULL, NULL, '{"months": 2}', interval '1 day', true, now() + interval '10 minutes')
ON CONFLICT (kind, area_id) DO NOTHING;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM jobs.schedule WHERE kind IN ('market.realtor_files', 'market.redfin_files', 'market.app_stats')
   AND area_id IS NULL;
DELETE FROM core.area_metric m
 USING core.source s
 WHERE m.source_id = s.id AND s.slug IN ('noaa-normals', 'epa-aqs');
DELETE FROM core.market_stat m
 USING core.source s
 WHERE m.source_id = s.id AND s.slug IN ('realtor-research', 'redfin-data-center', 'scout-listings');
DELETE FROM core.metric_def
 WHERE key IN ('median_list_price', 'median_sale_price', 'median_price_per_sqft', 'homes_sold', 'new_listings',
               'active_listings', 'months_of_supply', 'median_days_on_market', 'sale_to_list_ratio',
               'price_drops_share', 'listing_new', 'listing_active', 'listing_avg_dom', 'listing_removed')
    OR key LIKE 'climate\_%' OR key LIKE 'aqi\_%';
DELETE FROM core.source s
 WHERE s.slug IN ('realtor-research', 'redfin-data-center', 'scout-listings', 'noaa-normals', 'epa-aqs')
   AND NOT EXISTS (SELECT 1 FROM raw.record r WHERE r.source_id = s.id)
   AND NOT EXISTS (SELECT 1 FROM jobs.run r WHERE r.source_id = s.id);
DELETE FROM jobs.provider p
 WHERE p.key IN ('realtor-research-files', 'redfin-data-center')
   AND NOT EXISTS (SELECT 1 FROM jobs.request_log l WHERE l.provider_key = p.key)
   AND NOT EXISTS (SELECT 1 FROM core.source s WHERE s.provider_key = p.key);
RESET ROLE;

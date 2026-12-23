-- Compare view reference values (work package CMP-01, proposal-data-first.md section 9.6, groups climate and air).
-- Values from research/boise-compare.md sections 7.2 and 7.3 (read on 2026-11-14):
--   - NOAA NCEI climate normals 1991 to 2020: Boise Air Terminal (USW00024131) for Ada County,
--     Salt Lake City Intl Airport (USW00024127) for Salt Lake County. Airport stations on the valley floor.
--   - EPA AQS annual AQI by county, files dated 2026-06-25, years 2024 and 2025.
-- The compare view shows a county value in the cards of its child areas (for example Southeast Boise),
-- with the county name in from_area.
-- Load after the area seed: psql -X -v ON_ERROR_STOP=1 -d <database> -f scout/db/seeds/compare_reference.sql
-- The seed needs no network. It is idempotent. It does not delete a row.
-- An area that is not in core.area gives no row.
BEGIN;
SET LOCAL ROLE scout_owner;

INSERT INTO core.area_metric AS m (area_id, metric_key, period_start, source_id, value)
SELECT a.id, v.metric_key, v.period_start::date, s.id, v.value
  FROM (VALUES
    -- NOAA normals 1991 to 2020. period_start is the first year of the normal period.
    ('id-ada-county',       'noaa-normals', 'climate_annual_mean_temp_f', '1991-01-01', 53.2),
    ('ut-salt-lake-county', 'noaa-normals', 'climate_annual_mean_temp_f', '1991-01-01', 54.7),
    ('id-ada-county',       'noaa-normals', 'climate_winter_mean_temp_f', '1991-01-01', 33.9),
    ('ut-salt-lake-county', 'noaa-normals', 'climate_winter_mean_temp_f', '1991-01-01', 33.4),
    ('id-ada-county',       'noaa-normals', 'climate_summer_mean_temp_f', '1991-01-01', 73.6),
    ('ut-salt-lake-county', 'noaa-normals', 'climate_summer_mean_temp_f', '1991-01-01', 77.3),
    ('id-ada-county',       'noaa-normals', 'climate_days_max_90f',       '1991-01-01', 54.9),
    ('ut-salt-lake-county', 'noaa-normals', 'climate_days_max_90f',       '1991-01-01', 62.2),
    ('id-ada-county',       'noaa-normals', 'climate_days_min_32f',       '1991-01-01', 108.2),
    ('ut-salt-lake-county', 'noaa-normals', 'climate_days_min_32f',       '1991-01-01', 111.8),
    ('id-ada-county',       'noaa-normals', 'climate_annual_precip_in',   '1991-01-01', 11.51),
    ('ut-salt-lake-county', 'noaa-normals', 'climate_annual_precip_in',   '1991-01-01', 15.52),
    ('id-ada-county',       'noaa-normals', 'climate_annual_snowfall_in', '1991-01-01', 17.6),
    ('ut-salt-lake-county', 'noaa-normals', 'climate_annual_snowfall_in', '1991-01-01', 51.9),
    -- EPA AQS, days in each AQI category. One year is not sufficient. The view shows the newest year,
    -- the trend tool can show more years when more rows exist.
    ('id-ada-county',       'epa-aqs', 'aqi_good_days',      '2025-01-01', 270),
    ('id-ada-county',       'epa-aqs', 'aqi_moderate_days',  '2025-01-01', 95),
    ('id-ada-county',       'epa-aqs', 'aqi_usg_days',       '2025-01-01', 0),
    ('id-ada-county',       'epa-aqs', 'aqi_unhealthy_days', '2025-01-01', 0),
    ('id-ada-county',       'epa-aqs', 'aqi_median',         '2025-01-01', 42),
    ('id-ada-county',       'epa-aqs', 'aqi_max',            '2025-01-01', 97),
    ('ut-salt-lake-county', 'epa-aqs', 'aqi_good_days',      '2025-01-01', 121),
    ('ut-salt-lake-county', 'epa-aqs', 'aqi_moderate_days',  '2025-01-01', 228),
    ('ut-salt-lake-county', 'epa-aqs', 'aqi_usg_days',       '2025-01-01', 15),
    ('ut-salt-lake-county', 'epa-aqs', 'aqi_unhealthy_days', '2025-01-01', 1),
    ('ut-salt-lake-county', 'epa-aqs', 'aqi_median',         '2025-01-01', 57),
    ('ut-salt-lake-county', 'epa-aqs', 'aqi_max',            '2025-01-01', 175),
    ('id-ada-county',       'epa-aqs', 'aqi_good_days',      '2024-01-01', 230),
    ('id-ada-county',       'epa-aqs', 'aqi_moderate_days',  '2024-01-01', 101),
    ('id-ada-county',       'epa-aqs', 'aqi_usg_days',       '2024-01-01', 28),
    ('id-ada-county',       'epa-aqs', 'aqi_unhealthy_days', '2024-01-01', 7),
    ('id-ada-county',       'epa-aqs', 'aqi_median',         '2024-01-01', 44),
    ('id-ada-county',       'epa-aqs', 'aqi_max',            '2024-01-01', 214),
    ('ut-salt-lake-county', 'epa-aqs', 'aqi_good_days',      '2024-01-01', 150),
    ('ut-salt-lake-county', 'epa-aqs', 'aqi_moderate_days',  '2024-01-01', 173),
    ('ut-salt-lake-county', 'epa-aqs', 'aqi_usg_days',       '2024-01-01', 38),
    ('ut-salt-lake-county', 'epa-aqs', 'aqi_unhealthy_days', '2024-01-01', 5),
    ('ut-salt-lake-county', 'epa-aqs', 'aqi_median',         '2024-01-01', 54),
    ('ut-salt-lake-county', 'epa-aqs', 'aqi_max',            '2024-01-01', 230)
  ) AS v(area_slug, source_slug, metric_key, period_start, value)
  JOIN core.area a ON a.slug = v.area_slug
  JOIN core.source s ON s.slug = v.source_slug
ON CONFLICT (area_id, metric_key, period_start, source_id) DO UPDATE
   SET value = EXCLUDED.value, loaded_at = now()
 WHERE m.value IS DISTINCT FROM EXCLUDED.value;

COMMIT;

-- migrate:up
-- Work package AI-9. Yearly import of the residential parcel points
-- (subsystem-area-intel.md sections 5.3, 6.5, 7.7 and 8.1, rows B3, B4 and B5).
--
-- AI-1 owns core.parcel_point. This file does not change it.
-- This file creates one table: jobs.parcel_point_import (the state of the import of each source).
-- This file also does these steps:
-- 1. It adds one provider row for each source. Each provider is off after install.
--    Each row allows only the paths that the import uses. The gap is 3 s for the two ArcGIS layers
--    and 10 s for the Ada County files (design section 8.1).
-- 2. It adds one core.source row for each source, with the licence and the attribution text.
-- 3. It adds one schedule row for each source. Each schedule is off after install.
--    The Salt Lake County import needs 3 or more days (80 requests or fewer each day).
--    Its interval is 12 hours, because one run reads 30 pages or fewer. The other intervals are 1 day.
--    A complete import moves next_due_at forward by 365 days (scout/scout/connectors/parcel_points.py).
SET LOCAL ROLE scout_owner;

-- 1. Providers ------------------------------------------------------------------------------------------

INSERT INTO jobs.provider (key, name, enabled, egress_class, hosts, path_prefixes, min_gap_ms,
                           daily_request_budget)
VALUES
  ('slco-res-units', 'Salt Lake County parcel layer (yearly housing unit import)', false, 'open_data',
   ARRAY['apps.saltlakecounty.gov'],
   ARRAY['apps.saltlakecounty.gov/slcogis/rest/services/Land/MapServer/1/query'],
   3000, 80),
  ('lehi-res-units', 'Lehi City parcel layer (yearly housing unit import)', false, 'open_data',
   ARRAY['services5.arcgis.com'],
   ARRAY['services5.arcgis.com/rObWD7PYeLl9jJPT/arcgis/rest/services/Parcels_for_AGOL/FeatureServer/51/query'],
   3000, 30),
  ('ada-res-units', 'Ada County Assessor files and parcel layer (yearly housing unit import)', false,
   'open_data',
   ARRAY['adacountyassessor.org', 'services2.arcgis.com'],
   ARRAY['adacountyassessor.org/public/parcelpointspublic.zip',
         'adacountyassessor.org/public/parcelCharacteristics.zip',
         'services2.arcgis.com/dgGjZc6xAH5m5JyP/arcgis/rest/services/Parcels/FeatureServer/5/query'],
   10000, 12)
ON CONFLICT (key) DO NOTHING;

-- 2. Sources --------------------------------------------------------------------------------------------

INSERT INTO core.source (slug, name, kind, provider_key, licence, attribution, terms_url, trust_rank)
VALUES
  ('slco-res-units', 'Salt Lake County parcel housing units', 'api', 'slco-res-units',
   'Assessor disclaimer: information only, no resale, no sublicense, no commercial reproduction.',
   'Salt Lake County Assessor', 'https://apps.saltlakecounty.gov/assessor/new/disclaimer.html', 40),
  ('lehi-res-units', 'Lehi City parcel unit counts', 'api', 'lehi-res-units',
   'No licence text found. Personal use only.', 'Lehi City', NULL, 40),
  ('ada-res-units', 'Ada County Assessor parcel points and residential characteristics', 'file',
   'ada-res-units', 'Assessor page: do not re-distribute this record.', 'Ada County Assessor',
   'https://adacounty.id.gov/assessor/assessor-data-analytics/ada-county-assessor-data/', 40)
ON CONFLICT (slug) DO NOTHING;

-- 3. Schedules (off after install) --------------------------------------------------------------------

INSERT INTO jobs.schedule (kind, provider_key, area_id, params, run_interval, enabled)
VALUES
  ('parcel_points.slco', 'slco-res-units', NULL, '{}', interval '12 hours', false),
  ('parcel_points.lehi', 'lehi-res-units', NULL, '{}', interval '1 day', false),
  ('parcel_points.ada',  'ada-res-units',  NULL, '{}', interval '1 day', false)
ON CONFLICT (kind, area_id) DO NOTHING;

-- 4. Import state --------------------------------------------------------------------------------------

CREATE TABLE jobs.parcel_point_import (
  source_slug        text PRIMARY KEY REFERENCES core.source(slug),
  county_fips        text NOT NULL CHECK (county_fips IN ('49035', '49049', '16001')),
  state              text NOT NULL DEFAULT 'idle' CHECK (state IN ('idle', 'running', 'held')),
  cycle_first_run_id bigint,
  cycle_started_at   timestamptz,
  cursor_value       bigint NOT NULL DEFAULT 0 CHECK (cursor_value >= 0),
  pages_done         int NOT NULL DEFAULT 0 CHECK (pages_done >= 0),
  rows_done          int NOT NULL DEFAULT 0 CHECK (rows_done >= 0),
  rows_skipped       int NOT NULL DEFAULT 0 CHECK (rows_skipped >= 0),
  hold_reason        text,
  hold_kind          text CHECK (hold_kind IN ('result', 'limit')),
  completed_at       timestamptz,
  completed_run_id   bigint,
  point_count        int CHECK (point_count >= 0),
  res_count          int CHECK (res_count >= 0),
  unit_sum           double precision CHECK (unit_sum >= 0),
  as_of              date,
  updated_at         timestamptz NOT NULL DEFAULT now(),
  CHECK ((state = 'idle') = (cycle_first_run_id IS NULL)),
  CHECK ((state = 'held') = (hold_reason IS NOT NULL)),
  CHECK ((state = 'held') = (hold_kind IS NOT NULL))
);
ALTER TABLE jobs.parcel_point_import OWNER TO scout_owner;
COMMENT ON TABLE jobs.parcel_point_import IS 'State of the yearly import of the residential parcel points, one row for each source (work package AI-9). One import (a cycle) can need many runs. Only the worker writes this table.';
COMMENT ON COLUMN jobs.parcel_point_import.source_slug IS 'Source of the points (core.source.slug): slco-res-units, lehi-res-units or ada-res-units.';
COMMENT ON COLUMN jobs.parcel_point_import.county_fips IS 'County FIPS code of the points of the source.';
COMMENT ON COLUMN jobs.parcel_point_import.state IS 'State: idle (no import in progress), running (an import is in progress) or held (the import stopped and needs a decision of the admin, see hold_kind).';
COMMENT ON COLUMN jobs.parcel_point_import.cycle_first_run_id IS 'First run of the import in progress (jobs.run.id, no foreign key). A point with an older last_run_id was not seen in this import. Null in state idle.';
COMMENT ON COLUMN jobs.parcel_point_import.cycle_started_at IS 'Start time of the import in progress, or of the last import.';
COMMENT ON COLUMN jobs.parcel_point_import.cursor_value IS 'Position of the import in progress: the last object id of the last stored page (ArcGIS layers) or the count of stored pages (files). The next run continues after it.';
COMMENT ON COLUMN jobs.parcel_point_import.pages_done IS 'Count of stored pages of the import in progress, or of the last import.';
COMMENT ON COLUMN jobs.parcel_point_import.rows_done IS 'Count of source rows that the import in progress wrote, or that the last import wrote.';
COMMENT ON COLUMN jobs.parcel_point_import.rows_skipped IS 'Count of source rows that the import did not write (no parcel number, no point, or a value that is not valid).';
COMMENT ON COLUMN jobs.parcel_point_import.hold_reason IS 'Reason for state held, written by code. Null in each other state.';
COMMENT ON COLUMN jobs.parcel_point_import.hold_kind IS 'Kind of the hold: result (the import read all pages, and a run with allow_shrink true can accept the result) or limit (the import reached its request limit before the last page, and only a run with restart true starts it again). Null in each other state.';
COMMENT ON COLUMN jobs.parcel_point_import.completed_at IS 'End time of the last complete import. Null before the first complete import.';
COMMENT ON COLUMN jobs.parcel_point_import.completed_run_id IS 'Run that completed the last import (jobs.run.id, no foreign key).';
COMMENT ON COLUMN jobs.parcel_point_import.point_count IS 'Count of points of the source after the last complete import.';
COMMENT ON COLUMN jobs.parcel_point_import.res_count IS 'Count of residential points of the source after the last complete import.';
COMMENT ON COLUMN jobs.parcel_point_import.unit_sum IS 'Sum of the housing units of the source after the last complete import.';
COMMENT ON COLUMN jobs.parcel_point_import.as_of IS 'Date of the source data of the last complete import.';
COMMENT ON COLUMN jobs.parcel_point_import.updated_at IS 'Time of the last change.';

INSERT INTO jobs.parcel_point_import (source_slug, county_fips)
VALUES ('slco-res-units', '49035'), ('lehi-res-units', '49049'), ('ada-res-units', '16001');

GRANT SELECT, INSERT, UPDATE, DELETE ON jobs.parcel_point_import TO scout_owner;
GRANT SELECT ON jobs.parcel_point_import TO scout_app;
GRANT SELECT ON jobs.parcel_point_import TO scout_explorer;
GRANT SELECT, INSERT, UPDATE ON jobs.parcel_point_import TO scout_worker;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TABLE jobs.parcel_point_import;
DELETE FROM jobs.schedule
 WHERE kind IN ('parcel_points.slco', 'parcel_points.lehi', 'parcel_points.ada') AND area_id IS NULL;
DELETE FROM core.source s
 WHERE s.slug IN ('slco-res-units', 'lehi-res-units', 'ada-res-units')
   AND NOT EXISTS (SELECT 1 FROM raw.record r WHERE r.source_id = s.id)
   AND NOT EXISTS (SELECT 1 FROM core.parcel_point p WHERE p.source_id = s.id)
   AND NOT EXISTS (SELECT 1 FROM jobs.run j WHERE j.source_id = s.id);
DELETE FROM jobs.provider p
 WHERE p.key IN ('slco-res-units', 'lehi-res-units', 'ada-res-units')
   AND NOT EXISTS (SELECT 1 FROM jobs.request_log l WHERE l.provider_key = p.key)
   AND NOT EXISTS (SELECT 1 FROM core.source s WHERE s.provider_key = p.key)
   AND NOT EXISTS (SELECT 1 FROM jobs.schedule j WHERE j.provider_key = p.key);
RESET ROLE;

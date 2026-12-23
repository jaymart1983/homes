-- migrate:up
-- Work package AI-6. Money guard of the optional Shovels permit query
-- (subsystem-area-intel.md row AI-6 and section 8.1, subsystem-property-context.md section 4.4).
--
-- 1. jobs.shovels_usage: the credit counter of the Shovels free plan, one row for each calendar month.
--    The free plan has 500 credits each month. The app stops at 400. The CHECK on the column credits is
--    the hard limit. No setting can raise it.
-- 2. The setting permits.shovels_pass_areas: the slugs of the areas with a passed test T2.
--    The install value is an empty list, so the report job sends no Shovels query.
--    The owner adds an area slug only after the test record docs/rebuild/research/shovels-test.md shows a pass.
SET LOCAL ROLE scout_owner;

CREATE TABLE jobs.shovels_usage (
  month       date PRIMARY KEY CHECK (extract(day FROM month) = 1),
  credits     int NOT NULL DEFAULT 0 CHECK (credits BETWEEN 0 AND 400),
  requests    int NOT NULL DEFAULT 0 CHECK (requests >= 0),
  refused     int NOT NULL DEFAULT 0 CHECK (refused >= 0),
  updated_at  timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE jobs.shovels_usage IS 'Credit counter of the Shovels free plan for each calendar month (America/Denver). The report job reserves credits here before each Shovels query. The limit is 400 credits each month.';
COMMENT ON COLUMN jobs.shovels_usage.month IS 'First day of the calendar month.';
COMMENT ON COLUMN jobs.shovels_usage.credits IS 'Credits that the queries of the month used or reserved. The maximum is 400.';
COMMENT ON COLUMN jobs.shovels_usage.requests IS 'Count of Shovels queries that the counter permitted in the month.';
COMMENT ON COLUMN jobs.shovels_usage.refused IS 'Count of Shovels queries that the counter refused in the month.';
COMMENT ON COLUMN jobs.shovels_usage.updated_at IS 'Time of the last change.';

-- query_data cannot read this table. It is operations data, like jobs.provider_usage.
GRANT SELECT, INSERT, UPDATE ON jobs.shovels_usage TO scout_worker;
GRANT SELECT ON jobs.shovels_usage TO scout_app, scout_explorer;

INSERT INTO ops.setting (key, value, updated_by)
VALUES ('permits.shovels_pass_areas', '[]'::jsonb, 'migration:ai-6')
ON CONFLICT (key) DO NOTHING;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM ops.setting WHERE key = 'permits.shovels_pass_areas';
DROP TABLE jobs.shovels_usage;
RESET ROLE;

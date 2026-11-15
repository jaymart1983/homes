-- Work package P0-05. Preflight checks and the import bookkeeping tables.
-- import.sql includes this file. Do not run it alone.

DO $$
DECLARE
  n bigint;
  expected bigint := current_setting('scout.expected_listings')::bigint;
  s text;
BEGIN
  IF current_database() <> 'scoutguide' THEN
    RAISE EXCEPTION 'Run the import in the database scoutguide. The current database is %.', current_database();
  END IF;
  IF to_regnamespace('legacy') IS NULL THEN
    RAISE EXCEPTION 'The schema legacy does not exist. Do db-cutover.md step 6 first.';
  END IF;
  IF to_regclass('core.listing_external_id') IS NULL OR NOT EXISTS (
       SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'core' AND table_name = 'listing' AND column_name = 'in_band') THEN
    RAISE EXCEPTION 'The migrations of P0-03 and L1 are not applied. Do db-cutover.md step 8 first.';
  END IF;
  FOREACH s IN ARRAY ARRAY['id-ada-county', 'ut-salt-lake-county', 'ut-lehi'] LOOP
    IF NOT EXISTS (SELECT 1 FROM core.area WHERE slug = s) THEN
      RAISE EXCEPTION 'The area % does not exist. Load scout/db/seeds/areas.sql first.', s;
    END IF;
  END LOOP;
  FOREACH s IN ARRAY ARRAY['legacy-redfin', 'legacy-zillow', 'legacy-osm', 'legacy-recgov', 'legacy-jsonld', 'legacy-news'] LOOP
    IF NOT EXISTS (SELECT 1 FROM core.source WHERE slug = s) THEN
      RAISE EXCEPTION 'The source % does not exist. The P0-03 migrations are not complete.', s;
    END IF;
  END LOOP;
  IF to_regclass('legacy.import_log') IS NOT NULL
     OR EXISTS (SELECT 1 FROM core.listing l JOIN core.source c ON c.id = l.source_id WHERE c.slug LIKE 'legacy-%') THEN
    RAISE EXCEPTION 'The legacy import ran before. Do not run it again. Read db-cutover.md section "If something goes wrong".';
  END IF;
  SELECT count(*) INTO n FROM legacy.listings;
  IF n <> expected THEN
    RAISE EXCEPTION 'The old table listings has % rows. The expected count is %. Stop. Check the dump and the copy step.', n, expected;
  END IF;
  RAISE NOTICE 'CHECK OK: legacy.listings has % rows, as expected.', n;
END $$;

-- One row for each old row that the import read. It shows where each old row went.
CREATE TABLE legacy.import_log (
  old_table  text   NOT NULL,
  old_id     text   NOT NULL,
  action     text   NOT NULL CHECK (action IN ('moved', 'archived')),
  reason     text   NOT NULL,
  new_table  text,
  new_id     bigint,
  detail     jsonb,
  PRIMARY KEY (old_table, old_id),
  CHECK ((action = 'moved') = (new_id IS NOT NULL))
);
COMMENT ON TABLE legacy.import_log IS 'Legacy import (P0-05): one row for each old row that the import read, with the action and the reason.';

-- One row for each old value that the import could not use. The row itself can still move.
CREATE TABLE legacy.import_field_reject (
  old_table  text NOT NULL,
  old_id     text NOT NULL,
  field      text NOT NULL,
  value      text,
  reason     text NOT NULL
);
COMMENT ON TABLE legacy.import_field_reject IS 'Legacy import (P0-05): old values that the import dropped, with the reason.';

-- A source for old campground and event rows from an unknown provider.
INSERT INTO core.source (slug, name, kind, trust_rank)
VALUES ('legacy-other', 'Legacy import: rows of other old providers', 'import', 90)
ON CONFLICT (slug) DO NOTHING;

-- One job run for the full import. Each new row points to it with last_run_id.
WITH r AS (
  INSERT INTO jobs.run (kind, requested_by, outcome, complete_pull)
  VALUES ('import', 'migration:legacy', NULL, false)
  RETURNING id
)
SELECT set_config('scout.run_id', id::text, true) AS run_id FROM r
\gset import_

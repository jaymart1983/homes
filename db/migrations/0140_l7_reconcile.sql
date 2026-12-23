-- migrate:up
-- Work package L7. Reconcile of the listing pull runs (subsystem-listings.md section 6.5).
-- This file creates jobs.run_area: one row for each collection area of a pull run, with the checks of
-- design section 6.5 and the miss counts. It adds the setting listing_miss_limit (default 2).
-- scout/scout/ingest/reconcile.py writes the rows. The Jobs page (L12) reads them.
SET LOCAL ROLE scout_owner;

CREATE TABLE jobs.run_area (
  run_id          bigint   NOT NULL REFERENCES jobs.run(id) ON DELETE CASCADE,
  area_id         int      NOT NULL REFERENCES core.area(id),
  source_id       smallint NOT NULL REFERENCES core.source(id),
  complete        boolean  NOT NULL,
  reasons         text[]   NOT NULL DEFAULT '{}'
                  CHECK (reasons <@ ARRAY['part_missing', 'part_full', 'repeated_rows', 'count_mismatch',
                                          'part_count_change', 'area_count_change', 'no_rows']::text[]),
  parts_enabled   int      NOT NULL CHECK (parts_enabled >= 0),
  parts_read      int      NOT NULL CHECK (parts_read >= 0),
  parts_full      int      NOT NULL CHECK (parts_full >= 0),
  source_rows     int      NOT NULL CHECK (source_rows >= 0),
  unique_rows     int      NOT NULL CHECK (unique_rows >= 0),
  duplicate_rows  int      NOT NULL CHECK (duplicate_rows >= 0),
  repeated_rows   int      NOT NULL CHECK (repeated_rows >= 0),
  previous_rows   int      CHECK (previous_rows >= 0),
  area_change     numeric(8,4) CHECK (area_change >= 0),
  part_rows       jsonb    NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(part_rows) = 'object'),
  misses          int      NOT NULL DEFAULT 0 CHECK (misses >= 0),
  off_market      int      NOT NULL DEFAULT 0 CHECK (off_market >= 0),
  held            int      NOT NULL DEFAULT 0 CHECK (held >= 0),
  created_at      timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (run_id, area_id),
  -- An area is complete only when no check failed.
  CONSTRAINT run_area_complete_reasons CHECK (complete = (cardinality(reasons) = 0)),
  -- Only a complete area counts a miss.
  CONSTRAINT run_area_misses_need_complete CHECK (complete OR (misses = 0 AND off_market = 0 AND held = 0))
);
CREATE INDEX run_area_last_complete_ix ON jobs.run_area (source_id, area_id, run_id DESC) WHERE complete;

COMMENT ON TABLE jobs.run_area IS 'Reconcile result of each collection area of a listing pull run (subsystem-listings.md 6.5). Only a complete area counts a miss.';
COMMENT ON COLUMN jobs.run_area.run_id IS 'Run (jobs.run).';
COMMENT ON COLUMN jobs.run_area.area_id IS 'Collection area of the search parts (core.area).';
COMMENT ON COLUMN jobs.run_area.source_id IS 'Source of the run (core.source).';
COMMENT ON COLUMN jobs.run_area.complete IS 'True only if each check passed. Only a complete area counts a miss.';
COMMENT ON COLUMN jobs.run_area.reasons IS 'Codes of the failed checks: part_missing, part_full, repeated_rows, count_mismatch, part_count_change, area_count_change, no_rows.';
COMMENT ON COLUMN jobs.run_area.parts_enabled IS 'Count of the enabled search parts of the area.';
COMMENT ON COLUMN jobs.run_area.parts_read IS 'Count of the search parts that the run read.';
COMMENT ON COLUMN jobs.run_area.parts_full IS 'Count of the full search parts (nextPage true or 900 rows or more).';
COMMENT ON COLUMN jobs.run_area.source_rows IS 'Sum of the part counts: rows that the source returned, with rows that failed the schema check.';
COMMENT ON COLUMN jobs.run_area.unique_rows IS 'Count of unique property ids of the valid rows of the area.';
COMMENT ON COLUMN jobs.run_area.duplicate_rows IS 'Count of rows that were in two or more parts of the area (duplicates between tiles).';
COMMENT ON COLUMN jobs.run_area.repeated_rows IS 'Count of rows that were two or more times in one part, for example on page 1 and page 2.';
COMMENT ON COLUMN jobs.run_area.previous_rows IS 'unique_rows of the last complete run of the area. Null if none exists.';
COMMENT ON COLUMN jobs.run_area.area_change IS 'Change of unique_rows as a share of previous_rows. Null if the area had no baseline. More than 0.30 fails the check.';
COMMENT ON COLUMN jobs.run_area.part_rows IS 'Row count of each part that the run read, as {"part id": rows}.';
COMMENT ON COLUMN jobs.run_area.misses IS 'Count of listings of the area that got a miss in this run.';
COMMENT ON COLUMN jobs.run_area.off_market IS 'Count of listings that this run set to off_market.';
COMMENT ON COLUMN jobs.run_area.held IS 'Count of listings at the miss limit that kept their status: hidden, locked, or written by a better source.';
COMMENT ON COLUMN jobs.run_area.created_at IS 'Time when the reconcile wrote the row.';

GRANT SELECT, INSERT, UPDATE, DELETE ON jobs.run_area TO scout_worker;
GRANT SELECT ON jobs.run_area TO scout_app, scout_explorer;
-- scout_readonly (query_data) reads no jobs table other than jobs.run and jobs.provider_usage (PLAN.md 4.1).

-- The miss limit of design section 6.5, rule 5. The reconcile accepts 2 or 3. Other values give 2.
INSERT INTO ops.setting (key, value, updated_by)
VALUES ('listing_miss_limit', '2'::jsonb, 'migration:0140_l7_reconcile')
ON CONFLICT (key) DO NOTHING;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM ops.setting WHERE key = 'listing_miss_limit';
DROP TABLE jobs.run_area;
RESET ROLE;

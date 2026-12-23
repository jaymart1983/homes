-- migrate:up
-- A new Saved Area drives the data pulls (owner, 2026-11-18): "If I draw a new area that area will get added
-- to the listings and layers pulls." scout.core.area_coverage adds the part of a new area that no collection
-- area covers yet as a collection area (core.area, kind custom, collect true) with its search tiles
-- (jobs.search_part). The daily listing run then reads it. A delete removes it again.
-- This file adds the coverage columns of core.saved_area.
SET LOCAL ROLE scout_owner;

ALTER TABLE core.saved_area
  ADD COLUMN coverage_area_id int REFERENCES core.area(id),
  ADD COLUMN coverage_state text NOT NULL DEFAULT 'covered'
    CHECK (coverage_state IN ('covered', 'added', 'too_large', 'over_budget', 'off')),
  ADD COLUMN coverage_searches smallint NOT NULL DEFAULT 0 CHECK (coverage_searches >= 0),
  ADD COLUMN coverage_note text CHECK (coverage_note IS NULL OR length(coverage_note) <= 300);
COMMENT ON COLUMN core.saved_area.coverage_area_id IS 'Collection area (core.area, kind custom) that this area added to the data pulls. Null when the area added none.';
COMMENT ON COLUMN core.saved_area.coverage_state IS 'Data pull coverage: covered (other collection areas cover it), added (it added a collection area), too_large, over_budget (no pull added) or off (the listing provider does not exist).';
COMMENT ON COLUMN core.saved_area.coverage_searches IS 'Listing searches a day that this area added (one search for each tile).';
COMMENT ON COLUMN core.saved_area.coverage_note IS 'Short coverage text for the person, for example why no pull was added.';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
ALTER TABLE core.saved_area
  DROP COLUMN coverage_note,
  DROP COLUMN coverage_searches,
  DROP COLUMN coverage_state,
  DROP COLUMN coverage_area_id;
RESET ROLE;

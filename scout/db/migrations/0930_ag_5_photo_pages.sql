-- migrate:up
-- Work package AG-5. Listing manifest of a run (subsystem-ai-agents.md section 4.3, PLAN.md section 13.7 row AG-5).
-- This file adds no table. It adds one column:
--   jobs.agent_run.photo_page_downloads. The manifest route cuts the photo lists of a manifest over 1 MB.
--   The route /agent/m/<token>/<listing_id> then gives the full photo list of one claimed listing.
--   This column counts these downloads (80 or fewer for each run). A refused request does not count.
-- AG-1 (0810) creates jobs.agent_run. The grants of 0810 cover the new column: scout_app can read and
-- update the table.
SET LOCAL ROLE scout_owner;

ALTER TABLE jobs.agent_run
  ADD COLUMN photo_page_downloads smallint NOT NULL DEFAULT 0 CHECK (photo_page_downloads >= 0);
COMMENT ON COLUMN jobs.agent_run.photo_page_downloads IS 'Count of listing manifest downloads (/agent/m/<token>/<listing_id>) of the run. The route refuses download 81.';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
ALTER TABLE jobs.agent_run
  DROP COLUMN photo_page_downloads;
RESET ROLE;

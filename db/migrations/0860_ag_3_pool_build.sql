-- migrate:up
-- Work package AG-3. Pool builder and code signals (subsystem-ai-agents.md sections 3.3 and 6.2,
-- PLAN.md section 13.7 row AG-3).
-- This file creates jobs.agent_pool_build. The worker writes one row at the end of each pool build.
-- The next build reads the start time of the last good build. A listing that a source first saw after
-- that time gets the reason "new". A price change after that time can give the reason "price_band".
-- Settings > AI agents can show the last build and its counts.
-- AG-1 (0810) creates core.screen_item and jobs.agent_job. The pool builder writes those tables.
SET LOCAL ROLE scout_owner;

CREATE TABLE jobs.agent_pool_build (
  id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  started_at     timestamptz NOT NULL,
  finished_at    timestamptz NOT NULL,
  requested_by   text    NOT NULL CHECK (length(requested_by) BETWEEN 1 AND 120),
  outcome        text    NOT NULL CHECK (outcome IN ('ok', 'no_search', 'detail_filter_not_valid')),
  searches       jsonb   NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(searches) = 'object'),
  items_added    int     NOT NULL DEFAULT 0 CHECK (items_added >= 0),
  items_reopened int     NOT NULL DEFAULT 0 CHECK (items_reopened >= 0),
  items_expired  int     NOT NULL DEFAULT 0 CHECK (items_expired >= 0),
  pool_size      int     NOT NULL DEFAULT 0 CHECK (pool_size >= 0),
  keys_filled    int     NOT NULL DEFAULT 0 CHECK (keys_filled >= 0),
  job_id         bigint  REFERENCES jobs.agent_job(id),
  job_created    boolean NOT NULL DEFAULT false,
  CONSTRAINT agent_pool_build_time CHECK (finished_at >= started_at),
  CONSTRAINT agent_pool_build_job CHECK (job_id IS NOT NULL OR NOT job_created)
);
CREATE INDEX agent_pool_build_ok_ix ON jobs.agent_pool_build (started_at DESC) WHERE outcome = 'ok';
COMMENT ON TABLE jobs.agent_pool_build IS 'One row for each run of the pool builder (job agents.build_pool). The worker writes it. The pool builder sends no outbound request.';
COMMENT ON COLUMN jobs.agent_pool_build.id IS 'Build id.';
COMMENT ON COLUMN jobs.agent_pool_build.started_at IS 'Start time of the build. The next build uses the start time of the last good build as the limit for new listings and price changes.';
COMMENT ON COLUMN jobs.agent_pool_build.finished_at IS 'End time of the build.';
COMMENT ON COLUMN jobs.agent_pool_build.requested_by IS 'Actor text of the requester, for example schedule or user:2.';
COMMENT ON COLUMN jobs.agent_pool_build.outcome IS 'Outcome: ok, no_search (no AI-screened search) or detail_filter_not_valid (the setting listings.detail_filter is bad, the build adds no item).';
COMMENT ON COLUMN jobs.agent_pool_build.searches IS 'Counts for each saved search id as a JSON object: items by reason, skipped listings by cause, or the error of the search.';
COMMENT ON COLUMN jobs.agent_pool_build.items_added IS 'Count of new screen items.';
COMMENT ON COLUMN jobs.agent_pool_build.items_reopened IS 'Count of screened items that went back to the pool after a price change into the filter.';
COMMENT ON COLUMN jobs.agent_pool_build.items_expired IS 'Count of pool items that expired in this build: the listing left active or coming-soon status, or a newer item replaced the item.';
COMMENT ON COLUMN jobs.agent_pool_build.pool_size IS 'Count of items in the state pool at the end of the build.';
COMMENT ON COLUMN jobs.agent_pool_build.keys_filled IS 'Count of core.listing_photo rows that got a photo_key from the file name in this build.';
COMMENT ON COLUMN jobs.agent_pool_build.job_id IS 'The open candidate_screen job after the build. Null when the pool is empty.';
COMMENT ON COLUMN jobs.agent_pool_build.job_created IS 'True if this build wrote the job. False if an open candidate job existed (log key candidate_job_open).';

-- Grants ---------------------------------------------------------------------------------------------
-- The worker writes the rows. The app and the explorer read them for Settings > AI agents.
-- scout_readonly (query_data) reads no jobs table other than jobs.run and jobs.provider_usage.
GRANT SELECT, INSERT ON jobs.agent_pool_build TO scout_worker;
GRANT SELECT ON jobs.agent_pool_build TO scout_app, scout_explorer;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TABLE jobs.agent_pool_build;
RESET ROLE;

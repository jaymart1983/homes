-- migrate:up
-- AiR cloud research, part 2 (follow-up of 1290_air_cloud.sql).
-- 1290 put air_run_id into the open-job index agent_job_open_ux. A deleted AiR run sets air_run_id to null.
-- Then two open air_research jobs with a null run collide in that index, and the delete of the run fails.
-- This file splits the index:
--   1. agent_job_open_ux: one open job for each kind and listing, for each kind other than air_research
--      (the rule of AG-1).
--   2. agent_job_air_open_ux: one open air_research job for each AiR run. A null run blocks no other job.
SET LOCAL ROLE scout_owner;

DROP INDEX jobs.agent_job_open_ux;
CREATE UNIQUE INDEX agent_job_open_ux ON jobs.agent_job (kind, coalesce(listing_id, 0))
  WHERE state IN ('queued', 'fired', 'claimed') AND kind <> 'air_research';
CREATE UNIQUE INDEX agent_job_air_open_ux ON jobs.agent_job (air_run_id)
  WHERE state IN ('queued', 'fired', 'claimed') AND kind = 'air_research';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP INDEX jobs.agent_job_air_open_ux;
DROP INDEX jobs.agent_job_open_ux;
CREATE UNIQUE INDEX agent_job_open_ux ON jobs.agent_job (kind, coalesce(listing_id, 0), coalesce(air_run_id, 0))
  WHERE state IN ('queued', 'fired', 'claimed');
RESET ROLE;

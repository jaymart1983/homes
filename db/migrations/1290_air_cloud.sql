-- migrate:up
-- AiR cloud research (follow-up of AIR-PLAN stream S3, owner request 2026-11-17).
-- A large AiR research run (photo review, listing review, area research) can run in a Claude Code cloud
-- task on the Claude plan of the owner, instead of per-token API requests. The AiR chat stays on the API.
--
-- This file does these steps:
--   1. jobs.agent_job gets the kind air_research and the column air_run_id (the AiR run of the job).
--      The open-job index agent_job_open_ux of AG-1 gets air_run_id. Thus each AiR run can have one open
--      job, and the other kinds keep one open job for each kind and listing.
--   2. jobs.agent_run gets the task air.
--   3. core.air_run gets the column backend: api (the worker runs the research) or cloud (a cloud task).
--   4. scout_app gets the column rights that the agent tools of /mcp/agent need to write the run progress.
--   5. The setting air.research_backend (auto) selects the backend of new runs (scout.air.cloud).
-- The worker fires an air_research job only when agents.paused is off, the provider anthropic-agents is on,
-- the setting agents.triggers has the key air and the token file agent_trigger_air exists
-- (runbook scout/ops/runbooks/air-cloud-agent.md).
SET LOCAL ROLE scout_owner;

-- 1. Job kind and run link ---------------------------------------------------------------------------
ALTER TABLE jobs.agent_job
  ADD COLUMN air_run_id bigint REFERENCES core.air_run(id) ON DELETE SET NULL,
  DROP CONSTRAINT agent_job_kind_check,
  ADD CONSTRAINT agent_job_kind_check
      CHECK (kind IN ('favorite_research', 'candidate_screen', 'area_research', 'air_research')),
  -- Only an air_research job links to an AiR run. A person starts it in the AiR chat or with a button.
  ADD CONSTRAINT agent_job_air_run CHECK (air_run_id IS NULL OR kind = 'air_research'),
  ADD CONSTRAINT agent_job_air_origin CHECK (kind <> 'air_research' OR origin IN ('chat', 'button'));
COMMENT ON COLUMN jobs.agent_job.kind IS 'Job kind: favorite_research (one listing), candidate_screen (the pool), area_research (one question of a person, optional part) or air_research (one AiR research run).';
COMMENT ON COLUMN jobs.agent_job.air_run_id IS 'AiR run of an air_research job (core.air_run). Null for the other kinds. Null also when the run was deleted.';
CREATE INDEX agent_job_air_run_ix ON jobs.agent_job (air_run_id) WHERE air_run_id IS NOT NULL;

DROP INDEX jobs.agent_job_open_ux;
-- One open job for each kind, listing and AiR run. The candidate jobs and the area jobs share the value 0.
CREATE UNIQUE INDEX agent_job_open_ux ON jobs.agent_job (kind, coalesce(listing_id, 0), coalesce(air_run_id, 0))
  WHERE state IN ('queued', 'fired', 'claimed');

ALTER TABLE jobs.agent_run
  DROP CONSTRAINT agent_run_task_check,
  ADD CONSTRAINT agent_run_task_check CHECK (task IN ('favorite', 'candidates', 'area', 'air'));
COMMENT ON COLUMN jobs.agent_run.task IS 'Task of the session: favorite, candidates, area or air.';

-- 2. Backend of an AiR run ---------------------------------------------------------------------------
ALTER TABLE core.air_run
  ADD COLUMN backend text NOT NULL DEFAULT 'api' CHECK (backend IN ('api', 'cloud'));
COMMENT ON COLUMN core.air_run.backend IS 'Where the research runs: api (the worker sends API requests) or cloud (a Claude Code cloud task, jobs.agent_job of the kind air_research).';

-- 3. Rights of the agent tools (role scout_app) ------------------------------------------------------
GRANT UPDATE (progress_done, progress_total, file_id, error, started_at, backend) ON core.air_run TO scout_app;
GRANT UPDATE (state, result, updated_at) ON core.air_run_item TO scout_app;

-- 4. Setting ------------------------------------------------------------------------------------------
INSERT INTO ops.setting (key, value, updated_by)
VALUES ('air.research_backend', '"auto"'::jsonb, 'migration:air-cloud')
ON CONFLICT (key) DO NOTHING;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM ops.setting WHERE key = 'air.research_backend';
REVOKE UPDATE (state, result, updated_at) ON core.air_run_item FROM scout_app;
REVOKE UPDATE (progress_done, progress_total, file_id, error, started_at, backend) ON core.air_run FROM scout_app;
ALTER TABLE core.air_run DROP COLUMN backend;
DELETE FROM jobs.agent_job_watch w USING jobs.agent_job j WHERE j.id = w.job_id AND j.kind = 'air_research';
DELETE FROM jobs.agent_run r USING jobs.agent_job j WHERE j.id = r.job_id AND j.kind = 'air_research';
DELETE FROM jobs.agent_job WHERE kind = 'air_research';
ALTER TABLE jobs.agent_run
  DROP CONSTRAINT agent_run_task_check,
  ADD CONSTRAINT agent_run_task_check CHECK (task IN ('favorite', 'candidates', 'area'));
COMMENT ON COLUMN jobs.agent_run.task IS 'Task of the session: favorite, candidates or area.';
DROP INDEX jobs.agent_job_open_ux;
CREATE UNIQUE INDEX agent_job_open_ux ON jobs.agent_job (kind, coalesce(listing_id, 0))
  WHERE state IN ('queued', 'fired', 'claimed');
DROP INDEX jobs.agent_job_air_run_ix;
ALTER TABLE jobs.agent_job
  DROP CONSTRAINT agent_job_air_origin,
  DROP CONSTRAINT agent_job_air_run,
  DROP CONSTRAINT agent_job_kind_check,
  ADD CONSTRAINT agent_job_kind_check
      CHECK (kind IN ('favorite_research', 'candidate_screen', 'area_research')),
  DROP COLUMN air_run_id;
COMMENT ON COLUMN jobs.agent_job.kind IS 'Job kind: favorite_research (one listing), candidate_screen (the pool) or area_research (one question of a person, optional part).';
RESET ROLE;

-- migrate:up
-- Work package OPT-RESEARCH (PLAN.md section 13.9, optional part, and Appendix A row C21).
-- A third cloud task for free-text area research. The part is off after install.
-- Design: docs/rebuild/design/subsystem-ai-agents.md sections 3, 4, 7 and 10 (the cloud agent design).
-- This file does these steps:
--   1. It adds the job kind area_research to jobs.agent_job and the task area to jobs.agent_run.
--      Both tables belong to AG-1 (0810). This file changes only the two value lists.
--   2. It creates core.area_research_request: the question of a person for one job.
--   3. It creates core.area_research_report: the report of the cloud agent for one request.
--   4. It adds the setting optional.area_research with the value false (the switch).
--   5. It adds a trigger. An area_research job that becomes done writes one push message for each person.
-- The worker fires an area job only when the switch is on, the setting agents.triggers has the key area
-- and the token file agent_trigger_area exists (runbook scout/ops/runbooks/optional-area-research.md).
SET LOCAL ROLE scout_owner;

-- 1. Job kind and task -------------------------------------------------------------------------------

ALTER TABLE jobs.agent_job
  DROP CONSTRAINT agent_job_kind_check,
  ADD CONSTRAINT agent_job_kind_check
      CHECK (kind IN ('favorite_research', 'candidate_screen', 'area_research')),
  -- Only a person in the Scout app starts an area research job: a button or a chat card.
  ADD CONSTRAINT agent_job_area_origin CHECK (kind <> 'area_research' OR origin IN ('button', 'chat'));
COMMENT ON COLUMN jobs.agent_job.kind IS 'Job kind: favorite_research (one listing), candidate_screen (the pool) or area_research (one question of a person, optional part).';
COMMENT ON COLUMN jobs.agent_job.listing_id IS 'Listing of a favorite_research job. Null for a candidate_screen job and for an area_research job.';

ALTER TABLE jobs.agent_run
  DROP CONSTRAINT agent_run_task_check,
  ADD CONSTRAINT agent_run_task_check CHECK (task IN ('favorite', 'candidates', 'area'));
COMMENT ON COLUMN jobs.agent_run.task IS 'Task of the session: favorite, candidates or area.';

-- 2. Requests ----------------------------------------------------------------------------------------

CREATE TABLE core.area_research_request (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  job_id        bigint NOT NULL UNIQUE REFERENCES jobs.agent_job(id),
  area_id       int    REFERENCES core.area(id),
  question      text   NOT NULL CHECK (length(question) BETWEEN 10 AND 1000),
  requested_by  int    NOT NULL REFERENCES auth.app_user(id),
  created_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX area_research_request_time_ix ON core.area_research_request (created_at DESC);
CREATE INDEX area_research_request_user_ix ON core.area_research_request (requested_by, created_at);
COMMENT ON TABLE core.area_research_request IS 'Free-text area research requests (optional part). One row for each area_research job. A person writes the question in the Scout app. No role changes or deletes a row.';
COMMENT ON COLUMN core.area_research_request.id IS 'Request id.';
COMMENT ON COLUMN core.area_research_request.job_id IS 'The area_research job of the request (jobs.agent_job). The job holds the state.';
COMMENT ON COLUMN core.area_research_request.area_id IS 'Area that the question is about (core.area). Null when the person selected no area.';
COMMENT ON COLUMN core.area_research_request.question IS 'Question of the person, 10 to 1,000 characters. The cloud agent reads it as data. Show it as plain text only.';
COMMENT ON COLUMN core.area_research_request.requested_by IS 'Person that wrote the question.';
COMMENT ON COLUMN core.area_research_request.created_at IS 'Time when the row was created. The daily limit of a person counts requests by this time.';

-- 3. Reports -----------------------------------------------------------------------------------------

CREATE TABLE core.area_research_report (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  request_id    bigint NOT NULL UNIQUE REFERENCES core.area_research_request(id),
  job_id        bigint NOT NULL UNIQUE REFERENCES jobs.agent_job(id),
  model         text   NOT NULL CHECK (length(model) BETWEEN 1 AND 100),
  items         jsonb  NOT NULL CHECK (jsonb_typeof(items) = 'array' AND jsonb_array_length(items) BETWEEN 1 AND 120),
  word_count    int    NOT NULL CHECK (word_count BETWEEN 0 AND 1200),
  source_count  int    NOT NULL CHECK (source_count BETWEEN 0 AND 40),
  created_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX area_research_report_time_ix ON core.area_research_report (created_at DESC);
COMMENT ON TABLE core.area_research_report IS 'Reports of the area research agent (optional part). One report for each request. AI text with public web sources. No role changes or deletes a report.';
COMMENT ON COLUMN core.area_research_report.id IS 'Report id.';
COMMENT ON COLUMN core.area_research_report.request_id IS 'Request that the report answers.';
COMMENT ON COLUMN core.area_research_report.job_id IS 'The area_research job that saved the report.';
COMMENT ON COLUMN core.area_research_report.model IS 'Model ID or alias that the session reported.';
COMMENT ON COLUMN core.area_research_report.items IS 'Validated item list: {key, section, type, text, refs, url, accessed, unverified_source}. Untrusted AI text. Show each text as plain text. A URL is a link only when unverified_source is false.';
COMMENT ON COLUMN core.area_research_report.word_count IS 'Count of words in the item texts, 1,200 or fewer.';
COMMENT ON COLUMN core.area_research_report.source_count IS 'Count of distinct source URLs, 40 or fewer.';
COMMENT ON COLUMN core.area_research_report.created_at IS 'Time when the agent saved the report. The daily report limit counts by this time.';

-- 4. Grants ------------------------------------------------------------------------------------------
-- The app writes the request of a person and the report of the agent tools. Both tables are append-only.
-- The worker reads the request in the fire gate. scout_explorer views both tables.
-- scout_readonly (query_data) reads both tables, as it reads core.research_report.
ALTER TABLE core.area_research_request OWNER TO scout_owner;
ALTER TABLE core.area_research_report OWNER TO scout_owner;
GRANT SELECT, INSERT ON core.area_research_request, core.area_research_report TO scout_app;
GRANT SELECT ON core.area_research_request, core.area_research_report
  TO scout_worker, scout_explorer, scout_readonly;

-- 5. Switch (off) ------------------------------------------------------------------------------------
INSERT INTO ops.setting (key, value, updated_by)
VALUES ('optional.area_research', 'false'::jsonb, 'migration:opt-research')
ON CONFLICT (key) DO NOTHING;

-- 6. "Area research ready" message for both persons --------------------------------------------------
-- SECURITY DEFINER: the role that sets the job to done (the app through the agent tools) needs no
-- read right on auth.app_user. The function reads only the id and the role of each user.
-- The message holds no question text and no report text.
CREATE FUNCTION jobs.agent_job_area_research_ready() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $fn$
DECLARE
  v_request bigint;
  v_report bigint;
  v_area text;
BEGIN
  SELECT q.id, a.name INTO v_request, v_area
    FROM core.area_research_request q LEFT JOIN core.area a ON a.id = q.area_id
   WHERE q.job_id = NEW.id;
  IF v_request IS NULL THEN
    RETURN NULL;
  END IF;
  SELECT r.id INTO v_report FROM core.area_research_report r WHERE r.job_id = NEW.id;
  INSERT INTO ops.outbox (channel, user_id, payload, dedupe_key)
  SELECT 'push', u.id,
         jsonb_build_object(
           'kind', 'area_research_ready',
           'title', 'Area research ready',
           'body', 'The area research' || coalesce(' for ' || v_area, '') || ' is ready.',
           'link', '/settings/agents/research?request=' || v_request,
           'refs', jsonb_build_object('job_id', NEW.id, 'request_id', v_request, 'report_id', v_report)),
         'area_research_ready:' || NEW.id || ':' || u.id
    FROM auth.app_user u
   WHERE u.role IN ('admin', 'member') AND u.disabled_at IS NULL
  ON CONFLICT (dedupe_key) DO NOTHING;
  RETURN NULL;
END $fn$;
COMMENT ON FUNCTION jobs.agent_job_area_research_ready() IS
  'Trigger function. An area_research job that becomes done writes one Area research ready push message for each active person.';
REVOKE ALL ON FUNCTION jobs.agent_job_area_research_ready() FROM PUBLIC;

CREATE TRIGGER agent_job_area_research_ready AFTER UPDATE OF state ON jobs.agent_job
  FOR EACH ROW
  WHEN (NEW.kind = 'area_research' AND NEW.state = 'done' AND OLD.state IS DISTINCT FROM 'done')
  EXECUTE FUNCTION jobs.agent_job_area_research_ready();

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TRIGGER agent_job_area_research_ready ON jobs.agent_job;
DROP FUNCTION jobs.agent_job_area_research_ready();
DELETE FROM ops.setting WHERE key = 'optional.area_research';
DROP TABLE core.area_research_report;
DROP TABLE core.area_research_request;
-- The area research jobs go away with the part. The old value lists refuse them.
DELETE FROM jobs.agent_job_watch w USING jobs.agent_job j WHERE j.id = w.job_id AND j.kind = 'area_research';
DELETE FROM jobs.agent_run r USING jobs.agent_job j WHERE j.id = r.job_id AND j.kind = 'area_research';
DELETE FROM jobs.agent_job WHERE kind = 'area_research';
ALTER TABLE jobs.agent_run
  DROP CONSTRAINT agent_run_task_check,
  ADD CONSTRAINT agent_run_task_check CHECK (task IN ('favorite', 'candidates'));
COMMENT ON COLUMN jobs.agent_run.task IS 'Task of the session: favorite or candidates.';
ALTER TABLE jobs.agent_job
  DROP CONSTRAINT agent_job_area_origin,
  DROP CONSTRAINT agent_job_kind_check,
  ADD CONSTRAINT agent_job_kind_check CHECK (kind IN ('favorite_research', 'candidate_screen'));
COMMENT ON COLUMN jobs.agent_job.kind IS 'Job kind: favorite_research (one listing) or candidate_screen (the pool).';
COMMENT ON COLUMN jobs.agent_job.listing_id IS 'Listing of a favorite_research job. Null for a candidate_screen job.';
RESET ROLE;

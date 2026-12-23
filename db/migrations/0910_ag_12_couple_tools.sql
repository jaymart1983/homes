-- migrate:up
-- Work package AG-12. Couple tools, favorite hook and feedback handler
-- (PLAN.md sections 7.4 and 13.7 row AG-12, subsystem-ai-agents.md sections 3.2 and 12 row AG-12).
-- This file adds no table. It adds these objects:
--   1. INSERT and UPDATE on core.finding_feedback for scout_worker. The submission processing (SUB-01)
--      runs in the worker and writes the feedback of a send_to_scout "feedback" note.
--   2. The trigger function jobs.agent_job_research_ready. When a favorite_research job becomes done,
--      it writes one "Research ready" push message to ops.outbox for each active person
--      (role admin or member). The dedupe key stops a second copy for the same job and person.
-- AG-1 (0810) creates core.finding_feedback and jobs.agent_job. P0-03 creates ops.outbox.
SET LOCAL ROLE scout_owner;

-- 1. Feedback from the submission processing.
GRANT INSERT, UPDATE ON core.finding_feedback TO scout_worker;

-- 2. "Research ready" message for both persons.
-- SECURITY DEFINER: the role that sets the job to done (the app through the agent tools) needs no
-- read right on auth.app_user. The function reads only the id and the role of each user.
CREATE FUNCTION jobs.agent_job_research_ready() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $fn$
DECLARE
  v_report bigint;
  v_address text;
BEGIN
  SELECT r.id INTO v_report FROM core.research_report r WHERE r.job_id = NEW.id;
  SELECT l.address_line INTO v_address FROM core.listing l WHERE l.id = NEW.listing_id;
  INSERT INTO ops.outbox (channel, user_id, payload, dedupe_key)
  SELECT 'push', u.id,
         jsonb_build_object(
           'kind', 'research_ready',
           'title', 'Research ready',
           'body', 'The research report for ' || coalesce(v_address, 'listing ' || NEW.listing_id) || ' is ready.',
           'link', '/l/' || NEW.listing_id || '?tab=research',
           'refs', jsonb_build_object('job_id', NEW.id, 'listing_id', NEW.listing_id, 'report_id', v_report)),
         'research_ready:' || NEW.id || ':' || u.id
    FROM auth.app_user u
   WHERE u.role IN ('admin', 'member') AND u.disabled_at IS NULL
  ON CONFLICT (dedupe_key) DO NOTHING;
  RETURN NULL;
END $fn$;
COMMENT ON FUNCTION jobs.agent_job_research_ready() IS
  'Trigger function. A favorite_research job that becomes done writes one Research ready push message for each active person.';
REVOKE ALL ON FUNCTION jobs.agent_job_research_ready() FROM PUBLIC;

CREATE TRIGGER agent_job_research_ready AFTER UPDATE OF state ON jobs.agent_job
  FOR EACH ROW
  WHEN (NEW.kind = 'favorite_research' AND NEW.state = 'done' AND OLD.state IS DISTINCT FROM 'done')
  EXECUTE FUNCTION jobs.agent_job_research_ready();

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TRIGGER agent_job_research_ready ON jobs.agent_job;
DROP FUNCTION jobs.agent_job_research_ready();
REVOKE INSERT, UPDATE ON core.finding_feedback FROM scout_worker;
RESET ROLE;

-- migrate:up
-- Work package AG-6. Agent queue and fire client (subsystem-ai-agents.md sections 3.1 to 3.3 and 10.3,
-- subsystem-shared-chat.md section 5b.3, PLAN.md sections 6.1, 8.3 and 13.7 row AG-6).
-- This file adds no table. It adds these objects:
--   1. The egress provider row anthropic-agents: host api.anthropic.com, path prefix of the /fire endpoint.
--      The row is disabled after install. The owner enables it (scout/ops/runbooks/agents-fire.md).
--   2. The setting agents.plan (ultra). The value max selects the reduced caps of PLAN.md section 8.3.
--   3. The function jobs.agents_set_pause. The worker can turn on agents.paused or agents.candidates_paused
--      with it. The worker cannot turn a pause off. The role scout_worker has no write grant on ops.setting.
--   4. A NOTIFY on the channel agent_job for each state change of jobs.agent_job (chat design 5b.3).
-- AG-1 (0810) creates jobs.agent_job and the setting agents.paused.
SET LOCAL ROLE scout_owner;

-- 1. Egress allowlist entry (PLAN.md section 6.1: worker, api.anthropic.com, class licensed_api).
-- The fire volume is about 12 to 17 each week (subsystem-ai-agents.md section 10.3). The daily budget
-- of 60 stops a defect that fires in a loop. Anthropic allows 100 fires each hour for each account.
INSERT INTO jobs.provider (key, name, hosts, path_prefixes, min_gap_ms, daily_request_budget)
VALUES ('anthropic-agents', 'Anthropic cloud task fire (AI agents)', ARRAY['api.anthropic.com'],
        ARRAY['/v1/claude_code/routines/'], 2000, 60)
ON CONFLICT (key) DO NOTHING;

-- 2. The plan of the owner. The owner changes it to max at the change of the Claude plan.
INSERT INTO ops.setting (key, value, updated_by)
VALUES ('agents.plan', '"ultra"'::jsonb, 'migration:ag-6')
ON CONFLICT (key) DO NOTHING;

-- 3. Pause switch for the worker.
CREATE FUNCTION jobs.agents_set_pause(p_key text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $fn$
BEGIN
  IF p_key IS NULL OR p_key NOT IN ('agents.paused', 'agents.candidates_paused') THEN
    RAISE EXCEPTION 'The key % is not an agent pause key.', p_key USING ERRCODE = 'invalid_parameter_value';
  END IF;
  INSERT INTO ops.setting (key, value, updated_by)
  VALUES (p_key, 'true'::jsonb, 'worker:ag-6')
  ON CONFLICT (key) DO UPDATE
     SET value = 'true'::jsonb, updated_by = 'worker:ag-6', updated_at = now();
END $fn$;
COMMENT ON FUNCTION jobs.agents_set_pause(text) IS
  'Turns on agents.paused or agents.candidates_paused. Only the worker calls it. It cannot turn a pause off.';
REVOKE ALL ON FUNCTION jobs.agents_set_pause(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION jobs.agents_set_pause(text) TO scout_worker;

-- 4. NOTIFY on each state change. The payload holds ids and states only. It holds no token and no text
-- of a listing. A NOTIFY leaves at the commit of the transaction.
CREATE FUNCTION jobs.agent_job_notify() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $fn$
BEGIN
  PERFORM pg_notify('agent_job', jsonb_build_object(
    'event', 'agent_job.state',
    'id', NEW.id,
    'kind', NEW.kind,
    'origin', NEW.origin,
    'listing_id', NEW.listing_id,
    'state', NEW.state,
    'old_state', CASE WHEN TG_OP = 'UPDATE' THEN OLD.state END,
    'attempts', NEW.attempts,
    'not_before', NEW.not_before
  )::text);
  RETURN NULL;
END $fn$;
COMMENT ON FUNCTION jobs.agent_job_notify() IS
  'Sends a NOTIFY on the channel agent_job for a new agent job and for each change of state, not_before or attempts.';
REVOKE ALL ON FUNCTION jobs.agent_job_notify() FROM PUBLIC;

CREATE TRIGGER agent_job_notify_insert AFTER INSERT ON jobs.agent_job
  FOR EACH ROW EXECUTE FUNCTION jobs.agent_job_notify();
CREATE TRIGGER agent_job_notify_update AFTER UPDATE OF state, not_before, attempts ON jobs.agent_job
  FOR EACH ROW
  WHEN (OLD.state IS DISTINCT FROM NEW.state
        OR OLD.not_before IS DISTINCT FROM NEW.not_before
        OR OLD.attempts IS DISTINCT FROM NEW.attempts)
  EXECUTE FUNCTION jobs.agent_job_notify();

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TRIGGER agent_job_notify_update ON jobs.agent_job;
DROP TRIGGER agent_job_notify_insert ON jobs.agent_job;
DROP FUNCTION jobs.agent_job_notify();
DROP FUNCTION jobs.agents_set_pause(text);
DELETE FROM ops.setting WHERE key = 'agents.plan' AND updated_by = 'migration:ag-6';
DELETE FROM jobs.provider WHERE key = 'anthropic-agents'
  AND NOT EXISTS (SELECT 1 FROM jobs.request_log WHERE provider_key = 'anthropic-agents');
RESET ROLE;

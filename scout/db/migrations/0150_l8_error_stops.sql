-- migrate:up
-- Work package L8. Error stop rules and alerts (subsystem-listings.md sections 8.1, 8.2 and 8.4,
-- PLAN.md section 6.3 checks E-5, E-6 and E-12).
--
-- This file does these steps:
-- 1. It creates jobs.provider_event: one row for each stop, pause, disable, bad request, reported failure
--    and run stop of the error rules (scout/scout/ingest/errors.py). The rule "3 pauses in 7 days" counts
--    these rows. The Jobs page (L12) and the owner read them.
-- 2. It creates ops.admin_user_ids(): the ids of the enabled admin users. The worker sends the push of an
--    alert only to these users (scout/scout/jobs/alerts.py). The worker has no right on the schema auth.
SET LOCAL ROLE scout_owner;

-- 1. Provider events ------------------------------------------------------------------------------

CREATE TABLE jobs.provider_event (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  at            timestamptz NOT NULL DEFAULT now(),
  provider_key  text REFERENCES jobs.provider(key) ON UPDATE CASCADE ON DELETE CASCADE,
  run_id        bigint REFERENCES jobs.run(id) ON DELETE SET NULL,
  kind          text NOT NULL
                CHECK (kind IN ('stop', 'pause', 'disable', 'bad_request', 'failure', 'run_stop')),
  reason_code   text NOT NULL CHECK (reason_code ~ '^[a-z][a-z0-9_]{0,47}$'),
  status_code   smallint CHECK (status_code BETWEEN 100 AND 599),
  paused_until  timestamptz,
  detail        jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(detail) = 'object'),
  -- Only a "disable" event of the ledger check (E-5) has no provider. It marks the time of the action.
  CONSTRAINT provider_event_key_needed CHECK (provider_key IS NOT NULL OR kind = 'disable')
);
CREATE INDEX provider_event_provider_ix ON jobs.provider_event (provider_key, kind, at DESC);
CREATE INDEX provider_event_at_ix ON jobs.provider_event (at);
COMMENT ON TABLE jobs.provider_event IS 'Actions of the error stop rules of each provider (subsystem-listings.md 8.2): stops, pauses, disables, bad requests, reported failures and run stops. No row holds a key or a portal image URL.';
COMMENT ON COLUMN jobs.provider_event.id IS 'Row id.';
COMMENT ON COLUMN jobs.provider_event.at IS 'Time of the event.';
COMMENT ON COLUMN jobs.provider_event.provider_key IS 'Provider of the event. Null only for the "disable all providers" action of the ledger check (E-5).';
COMMENT ON COLUMN jobs.provider_event.run_id IS 'Run of the event. Null when no run caused it.';
COMMENT ON COLUMN jobs.provider_event.kind IS 'Kind: stop (a stop rule disabled the provider), pause, disable (pause limit or ledger check), bad_request (HTTP 400 or 404), failure (reported by the connector) or run_stop.';
COMMENT ON COLUMN jobs.provider_event.reason_code IS 'Rule code, for example auth, no_credits, rate_limit, failures_sequence, failures_share, balance_mismatch, pause_limit, portal_sent, bad_request, empty_part or schema_failure.';
COMMENT ON COLUMN jobs.provider_event.status_code IS 'HTTP status of the response that caused the event. Null for a network error or a rule with no response.';
COMMENT ON COLUMN jobs.provider_event.paused_until IS 'End of the pause, for a pause event.';
COMMENT ON COLUMN jobs.provider_event.detail IS 'Details as JSON. For a bad request: the method, the path and the query parameters (no key, no portal host). For a pause: the counts of the run.';

GRANT SELECT, INSERT ON jobs.provider_event TO scout_worker;
GRANT SELECT ON jobs.provider_event TO scout_app, scout_explorer;
-- scout_readonly (query_data) reads no jobs table other than jobs.run and jobs.provider_usage (PLAN.md 4.1).

-- 2. Admin user ids for the alert push ------------------------------------------------------------

CREATE FUNCTION ops.admin_user_ids() RETURNS int[]
  LANGUAGE sql STABLE SECURITY DEFINER
  SET search_path = pg_catalog, pg_temp
AS $fn$
  SELECT coalesce(array_agg(u.id ORDER BY u.id), '{}'::int[])
    FROM auth.app_user u
   WHERE u.role = 'admin' AND u.disabled_at IS NULL
$fn$;
COMMENT ON FUNCTION ops.admin_user_ids() IS 'Returns the ids of the enabled admin users and no other column. The worker sends the push of an alert to these users.';
REVOKE ALL ON FUNCTION ops.admin_user_ids() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ops.admin_user_ids() TO scout_worker;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP FUNCTION ops.admin_user_ids();
DROP TABLE jobs.provider_event;
RESET ROLE;

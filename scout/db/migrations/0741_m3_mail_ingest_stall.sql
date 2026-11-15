-- migrate:up
-- Work package M3 (review fix): the "stalled" alert of the mail ingest job for a job that never read R2.
--
-- ops.mail_ingest_state.last_list_ok_at is NULL until the first complete list of the bucket.
-- A job with a wrong host, a provider that is off or an active pause never sets it. The new column keeps
-- the time of the first failed run after the last complete list. The job writes the alert
-- mail.ingest_stalled when that time is older than 1 hour.
SET LOCAL ROLE scout_owner;

ALTER TABLE ops.mail_ingest_state ADD COLUMN list_fail_since timestamptz;
COMMENT ON COLUMN ops.mail_ingest_state.list_fail_since IS 'Time of the first run that did not read the complete object list, after the last complete list. Null when the last run read the complete list.';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
ALTER TABLE ops.mail_ingest_state DROP COLUMN list_fail_since;
RESET ROLE;

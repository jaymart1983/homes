-- migrate:up
-- Work package L8, review fix. The failure sequence of a provider is in Postgres (subsystem-listings.md
-- section 8.2, rule "5 failures in sequence").
--
-- The rule must count the failures of more than one run. A run stops at the first request that fails
-- after its retries, so a count in the memory of one run never gets to 5.
-- scout/scout/ingest/errors.py adds 1 to jobs.provider.failure_seq for each failed attempt and each failure
-- that a connector reports. A 2xx response, a pause and a stop set it to 0.
-- jobs.provider already exists (0004_p0_03_provenance.sql). Its owner and its grants do not change.
-- scout_worker has UPDATE on the table, so it can write the new column.
SET LOCAL ROLE scout_owner;

ALTER TABLE jobs.provider
  ADD COLUMN failure_seq integer NOT NULL DEFAULT 0 CHECK (failure_seq >= 0);
COMMENT ON COLUMN jobs.provider.failure_seq IS 'Count of failed attempts in sequence (HTTP 429, 5xx, timeout, network error, or a failure that a connector reports), across runs. Five start a pause until the next day. A 2xx response, a pause and a stop set it to 0.';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
ALTER TABLE jobs.provider DROP COLUMN failure_seq;
RESET ROLE;

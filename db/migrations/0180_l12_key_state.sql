-- migrate:up
-- Work package L12. Jobs page usage panel (subsystem-listings.md sections 10.1 step 7 and 11, row L12).
--
-- The API key is a file secret of the worker container only (/run/secrets/realtyapi_key).
-- The app container does not get the key. The Jobs page thus cannot read the key file.
-- The worker reads the key file at start and each hour (scout/scout/jobs/key_state.py).
-- It writes the result in these columns of jobs.provider: the state and the last 4 characters.
-- The columns never hold more than the last 4 characters of a key.
SET LOCAL ROLE scout_owner;

ALTER TABLE jobs.provider
  ADD COLUMN key_state      text CHECK (key_state IN ('present', 'missing', 'invalid')),
  ADD COLUMN key_last4      text CHECK (key_last4 ~ '^[!-~]{4}$'),
  ADD COLUMN key_checked_at timestamptz,
  -- Only a present key has the last 4 characters.
  ADD CONSTRAINT provider_key_last4_present CHECK (key_last4 IS NULL OR key_state = 'present'),
  ADD CONSTRAINT provider_key_checked CHECK ((key_state IS NULL) = (key_checked_at IS NULL));

COMMENT ON COLUMN jobs.provider.key_state IS 'State of the API key file that the worker read: present, missing or invalid. Null means that the provider needs no key, or that the worker did not report yet.';
COMMENT ON COLUMN jobs.provider.key_last4 IS 'Last 4 characters of the API key for the Jobs page (subsystem-listings.md 10.1 step 7). Never more than 4 characters.';
COMMENT ON COLUMN jobs.provider.key_checked_at IS 'Time when the worker last read the key file of the provider.';

-- The table grants of jobs.provider (P0-03, migration 0004) cover the new columns:
-- scout_app and scout_worker read and write them, scout_explorer reads them, scout_readonly has no right.

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
ALTER TABLE jobs.provider
  DROP CONSTRAINT provider_key_checked,
  DROP CONSTRAINT provider_key_last4_present,
  DROP COLUMN key_checked_at,
  DROP COLUMN key_last4,
  DROP COLUMN key_state;
RESET ROLE;

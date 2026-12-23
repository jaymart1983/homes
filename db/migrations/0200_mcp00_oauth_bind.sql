-- migrate:up
-- Work package MCP-00. Redirect URI bind for a manual Gemini client (PLAN.md section 7.1).
-- The Google redirect URI holds the Google user ID. The admin does not know it before the first use.
-- The admin makes the client with an open bind window. The first approved /authorize request inside the
-- window stores its exact redirect URI. After that, only an exact match works. No prefix match.
-- This migration adds no table. It adds two columns to auth.oauth_client (a P0-03 table).
SET LOCAL ROLE scout_owner;

ALTER TABLE auth.oauth_client
  ADD COLUMN redirect_bind_prefix text CHECK (redirect_bind_prefix ~ '^https://[a-z0-9.-]+/'),
  ADD COLUMN redirect_bind_until timestamptz;

ALTER TABLE auth.oauth_client DROP CONSTRAINT oauth_client_redirect_uris_check;
ALTER TABLE auth.oauth_client
  ADD CONSTRAINT oauth_client_redirect_uris_check CHECK (cardinality(redirect_uris) <= 5),
  ADD CONSTRAINT oauth_client_redirect_bind_check CHECK (
    cardinality(redirect_uris) >= 1
    OR (redirect_bind_prefix IS NOT NULL AND redirect_bind_until IS NOT NULL)
  ),
  ADD CONSTRAINT oauth_client_bind_pair_check CHECK (
    (redirect_bind_prefix IS NULL) = (redirect_bind_until IS NULL)
  );

COMMENT ON COLUMN auth.oauth_client.redirect_bind_prefix IS 'URI prefix for the one-time bind of the first redirect URI. Null when no bind is open.';
COMMENT ON COLUMN auth.oauth_client.redirect_bind_until IS 'End of the bind window. After this time, no redirect URI can bind. Null when no bind is open.';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM auth.oauth_client WHERE cardinality(redirect_uris) = 0;
ALTER TABLE auth.oauth_client
  DROP CONSTRAINT oauth_client_bind_pair_check,
  DROP CONSTRAINT oauth_client_redirect_bind_check,
  DROP CONSTRAINT oauth_client_redirect_uris_check;
ALTER TABLE auth.oauth_client
  ADD CONSTRAINT oauth_client_redirect_uris_check CHECK (cardinality(redirect_uris) BETWEEN 1 AND 5);
ALTER TABLE auth.oauth_client DROP COLUMN redirect_bind_until, DROP COLUMN redirect_bind_prefix;
RESET ROLE;

-- migrate:up
-- Work package MCP-01. Full OAuth server of the MCP endpoint (PLAN.md section 7.1).
-- 1. auth.oauth_register_window: the admin opens /register for 10 minutes or less (one client by default).
-- 2. auth.oauth_client.register_window_id: the window that registered a client through /register.
-- 3. auth.oauth_token.grant_code_hash: the hash of the code that started the grant. Each token of the grant
--    (also each token from a refresh) keeps it. A used code that comes back revokes the tokens of its grant.
-- 4. auth.app_user.authorize_totp_step: the last TOTP time step that an /authorize approval used.
--    A TOTP code works for one approval only.
-- Only scout_app has a right on the new table. scout_explorer and scout_readonly have no right on auth.
SET LOCAL ROLE scout_owner;

CREATE TABLE auth.oauth_register_window (
  id           int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  opened_by    text NOT NULL CHECK (opened_by ~ '^(user:[0-9]+|cli)$'),
  opened_at    timestamptz NOT NULL DEFAULT now(),
  open_until   timestamptz NOT NULL,
  max_clients  int NOT NULL DEFAULT 1 CHECK (max_clients BETWEEN 1 AND 3),
  registered   int NOT NULL DEFAULT 0 CHECK (registered >= 0),
  closed_at    timestamptz,
  CHECK (open_until > opened_at AND open_until <= opened_at + interval '10 minutes'),
  CHECK (registered <= max_clients)
);
CREATE INDEX oauth_register_window_open_ix ON auth.oauth_register_window (open_until) WHERE closed_at IS NULL;
COMMENT ON TABLE auth.oauth_register_window IS 'Short windows in which /register accepts a Dynamic Client Registration. /register is closed outside a window.';
COMMENT ON COLUMN auth.oauth_register_window.id IS 'Row id.';
COMMENT ON COLUMN auth.oauth_register_window.opened_by IS 'Actor that opened the window: user:<id> (admin in Settings) or cli (admin command).';
COMMENT ON COLUMN auth.oauth_register_window.opened_at IS 'Time when the window opened.';
COMMENT ON COLUMN auth.oauth_register_window.open_until IS 'End of the window. The window is 10 minutes or less.';
COMMENT ON COLUMN auth.oauth_register_window.max_clients IS 'Number of registrations that the window accepts (1 to 3).';
COMMENT ON COLUMN auth.oauth_register_window.registered IS 'Number of clients that registered in the window.';
COMMENT ON COLUMN auth.oauth_register_window.closed_at IS 'Time when the admin closed the window or the last permitted client registered. Null while open.';

GRANT SELECT, INSERT, UPDATE, DELETE ON auth.oauth_register_window TO scout_app;

ALTER TABLE auth.oauth_client
  ADD COLUMN register_window_id int REFERENCES auth.oauth_register_window(id) ON DELETE SET NULL;
COMMENT ON COLUMN auth.oauth_client.register_window_id IS 'Registration window of a client that registered through /register. Null for a CIMD client or a manual client.';

ALTER TABLE auth.oauth_token ADD COLUMN grant_code_hash bytea;
CREATE INDEX oauth_token_grant_ix ON auth.oauth_token (grant_code_hash) WHERE revoked_at IS NULL;
COMMENT ON COLUMN auth.oauth_token.grant_code_hash IS 'Hash of the authorization code that started the grant. Each token of the grant keeps it. Null for a token from before MCP-01.';

ALTER TABLE auth.app_user ADD COLUMN authorize_totp_step bigint;
COMMENT ON COLUMN auth.app_user.authorize_totp_step IS 'Last TOTP time step that an OAuth approval used. An approval needs a later step, so a TOTP code works one time.';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
ALTER TABLE auth.app_user DROP COLUMN authorize_totp_step;
DROP INDEX auth.oauth_token_grant_ix;
ALTER TABLE auth.oauth_token DROP COLUMN grant_code_hash;
ALTER TABLE auth.oauth_client DROP COLUMN register_window_id;
DROP TABLE auth.oauth_register_window;
RESET ROLE;

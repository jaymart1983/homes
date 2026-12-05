-- migrate:up
-- Work package P0-03. All tables of the schema auth (proposal-data-first.md sections 8.4 and 12.1, PLAN.md 7.1).
-- Only scout_app has a right on these tables. scout_explorer and scout_readonly have no right on auth.
-- The tables store only hashes of passwords, recovery codes, session tokens, OAuth codes and OAuth tokens.
SET LOCAL ROLE scout_owner;

CREATE TABLE auth.app_user (
  id                  int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  username            text NOT NULL UNIQUE CHECK (username ~ '^[a-z0-9_.-]{1,64}$'),
  display_name        text NOT NULL CHECK (length(display_name) BETWEEN 1 AND 80),
  role                text NOT NULL CHECK (role IN ('admin', 'member', 'agent')),
  pw_hash             text,
  pw_changed_at       timestamptz,
  totp_secret_enc     bytea,
  totp_enrolled_at    timestamptz,
  last_login_at       timestamptz,
  disabled_at         timestamptz,
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  CHECK ((totp_secret_enc IS NULL) = (totp_enrolled_at IS NULL))
);
COMMENT ON TABLE auth.app_user IS 'One row for each Scout user: the two persons (admin and member) and the agent user.';
COMMENT ON COLUMN auth.app_user.id IS 'User id. Actor text uses this id, for example user:1.';
COMMENT ON COLUMN auth.app_user.username IS 'Login name in lower case.';
COMMENT ON COLUMN auth.app_user.display_name IS 'Name that the UI and the chat show for this user.';
COMMENT ON COLUMN auth.app_user.role IS 'Role: admin, member or agent. The agent role can use only the agent MCP path.';
COMMENT ON COLUMN auth.app_user.pw_hash IS 'Password hash. New hashes use Argon2. Null for a user that cannot log in with a password.';
COMMENT ON COLUMN auth.app_user.pw_changed_at IS 'Time of the last password change.';
COMMENT ON COLUMN auth.app_user.totp_secret_enc IS 'TOTP secret, encrypted with the secret store key. Null before the enroll.';
COMMENT ON COLUMN auth.app_user.totp_enrolled_at IS 'Time of the TOTP enroll. Null before the enroll.';
COMMENT ON COLUMN auth.app_user.last_login_at IS 'Time of the last successful login.';
COMMENT ON COLUMN auth.app_user.disabled_at IS 'Time when the admin disabled the user. A disabled user cannot log in.';
COMMENT ON COLUMN auth.app_user.created_at IS 'Time when the row was created.';
COMMENT ON COLUMN auth.app_user.updated_at IS 'Time of the last change to the row.';

CREATE TABLE auth.recovery_code (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id     int NOT NULL REFERENCES auth.app_user(id) ON DELETE CASCADE,
  code_hash   text NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now(),
  used_at     timestamptz
);
CREATE INDEX recovery_code_user_ix ON auth.recovery_code (user_id) WHERE used_at IS NULL;
COMMENT ON TABLE auth.recovery_code IS 'TOTP recovery codes. Each code works one time.';
COMMENT ON COLUMN auth.recovery_code.id IS 'Row id.';
COMMENT ON COLUMN auth.recovery_code.user_id IS 'User that owns the code.';
COMMENT ON COLUMN auth.recovery_code.code_hash IS 'Hash of the recovery code. The plain code is shown to the user one time only.';
COMMENT ON COLUMN auth.recovery_code.created_at IS 'Time when the code was created.';
COMMENT ON COLUMN auth.recovery_code.used_at IS 'Time when the code was used. A used code does not work again.';

CREATE TABLE auth.session (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id          int NOT NULL REFERENCES auth.app_user(id) ON DELETE CASCADE,
  token_hash       bytea NOT NULL UNIQUE,
  csrf_token_hash  bytea,
  device_label     text CHECK (length(device_label) <= 120),
  mfa_passed_at    timestamptz,
  created_at       timestamptz NOT NULL DEFAULT now(),
  last_seen_at     timestamptz NOT NULL DEFAULT now(),
  expires_at       timestamptz NOT NULL,
  revoked_at       timestamptz
);
CREATE INDEX session_user_ix ON auth.session (user_id) WHERE revoked_at IS NULL;
COMMENT ON TABLE auth.session IS 'Login sessions. The cookie holds a random token. The table holds only its hash.';
COMMENT ON COLUMN auth.session.id IS 'Session id.';
COMMENT ON COLUMN auth.session.user_id IS 'User of the session.';
COMMENT ON COLUMN auth.session.token_hash IS 'SHA-256 hash of the session token.';
COMMENT ON COLUMN auth.session.csrf_token_hash IS 'SHA-256 hash of the CSRF token of the session.';
COMMENT ON COLUMN auth.session.device_label IS 'Device label that the user sees in the session list.';
COMMENT ON COLUMN auth.session.mfa_passed_at IS 'Time when the user passed the TOTP step. Null while the session waits for TOTP.';
COMMENT ON COLUMN auth.session.created_at IS 'Time when the session started.';
COMMENT ON COLUMN auth.session.last_seen_at IS 'Time of the last request with the session.';
COMMENT ON COLUMN auth.session.expires_at IS 'Time when the session stops working.';
COMMENT ON COLUMN auth.session.revoked_at IS 'Time when the user or the admin revoked the session.';

CREATE TABLE auth.login_attempt (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  at          timestamptz NOT NULL DEFAULT now(),
  kind        text NOT NULL CHECK (kind IN ('password', 'totp', 'recovery', 'authorize', 'token', 'register')),
  user_id     int REFERENCES auth.app_user(id) ON DELETE SET NULL,
  name_hash   bytea,
  client_ip   inet,
  success     boolean NOT NULL
);
CREATE INDEX login_attempt_at_ix ON auth.login_attempt (kind, at);
COMMENT ON TABLE auth.login_attempt IS 'Login and OAuth attempts for the rate limit. A job deletes old rows.';
COMMENT ON COLUMN auth.login_attempt.id IS 'Row id.';
COMMENT ON COLUMN auth.login_attempt.at IS 'Time of the attempt.';
COMMENT ON COLUMN auth.login_attempt.kind IS 'Step of the attempt: password, totp, recovery, authorize, token or register.';
COMMENT ON COLUMN auth.login_attempt.user_id IS 'User of the attempt, if the name matched a user.';
COMMENT ON COLUMN auth.login_attempt.name_hash IS 'SHA-256 hash of the login name that was sent. The plain name is not stored.';
COMMENT ON COLUMN auth.login_attempt.client_ip IS 'Visitor address from the Cloudflare header.';
COMMENT ON COLUMN auth.login_attempt.success IS 'True if the attempt succeeded.';

CREATE TABLE auth.oauth_client (
  id                   int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  client_id            text NOT NULL UNIQUE,
  client_kind          text NOT NULL DEFAULT 'mcp_other' CHECK (client_kind IN ('claude', 'gemini', 'mcp_other', 'agent')),
  client_name          text,
  redirect_uris        text[] NOT NULL CHECK (cardinality(redirect_uris) BETWEEN 1 AND 5),
  token_auth_method    text NOT NULL CHECK (token_auth_method IN ('none', 'client_secret_post', 'client_secret_basic')),
  client_secret_enc    bytea,
  metadata_url         text CHECK (metadata_url ~ '^https://'),
  rotate_refresh       boolean NOT NULL DEFAULT true,
  created_at           timestamptz NOT NULL DEFAULT now(),
  disabled_at          timestamptz,
  CHECK ((token_auth_method = 'none') = (client_secret_enc IS NULL))
);
COMMENT ON TABLE auth.oauth_client IS 'OAuth clients of the MCP server: Claude (CIMD), Gemini (manual client) and the agent connector.';
COMMENT ON COLUMN auth.oauth_client.id IS 'Row id.';
COMMENT ON COLUMN auth.oauth_client.client_id IS 'OAuth client id. For Claude this is the CIMD document URL.';
COMMENT ON COLUMN auth.oauth_client.client_kind IS 'AI client kind. Scout sets it one time from the CIMD client id or the redirect URI, never from client_name.';
COMMENT ON COLUMN auth.oauth_client.client_name IS 'Client name that the client sent. Display text only.';
COMMENT ON COLUMN auth.oauth_client.redirect_uris IS 'Exact redirect URIs. No prefix match.';
COMMENT ON COLUMN auth.oauth_client.token_auth_method IS 'Token endpoint authentication method.';
COMMENT ON COLUMN auth.oauth_client.client_secret_enc IS 'Client secret, encrypted with the secret store key. Null for a public client.';
COMMENT ON COLUMN auth.oauth_client.metadata_url IS 'CIMD metadata URL, if the client uses a Client ID Metadata Document.';
COMMENT ON COLUMN auth.oauth_client.rotate_refresh IS 'True if each refresh gives a new refresh token. False for a Google redirect URI.';
COMMENT ON COLUMN auth.oauth_client.created_at IS 'Time of the registration.';
COMMENT ON COLUMN auth.oauth_client.disabled_at IS 'Time when the admin disabled the client.';

CREATE TABLE auth.oauth_code (
  code_hash              bytea PRIMARY KEY,
  client_id              int NOT NULL REFERENCES auth.oauth_client(id) ON DELETE CASCADE,
  user_id                int NOT NULL REFERENCES auth.app_user(id) ON DELETE CASCADE,
  redirect_uri           text NOT NULL,
  scopes                 text[] NOT NULL,
  resource               text NOT NULL,
  code_challenge         text NOT NULL,
  code_challenge_method  text NOT NULL DEFAULT 'S256' CHECK (code_challenge_method = 'S256'),
  created_at             timestamptz NOT NULL DEFAULT now(),
  expires_at             timestamptz NOT NULL,
  used_at                timestamptz,
  CHECK (scopes <@ ARRAY['scout:read', 'scout:write', 'mail:read'])
);
COMMENT ON TABLE auth.oauth_code IS 'OAuth authorization codes. Each code works one time and expires after 5 minutes (design value).';
COMMENT ON COLUMN auth.oauth_code.code_hash IS 'SHA-256 hash of the code.';
COMMENT ON COLUMN auth.oauth_code.client_id IS 'OAuth client of the code.';
COMMENT ON COLUMN auth.oauth_code.user_id IS 'User that approved the consent page.';
COMMENT ON COLUMN auth.oauth_code.redirect_uri IS 'Redirect URI of the authorization request.';
COMMENT ON COLUMN auth.oauth_code.scopes IS 'Approved scopes: scout:read, scout:write, mail:read.';
COMMENT ON COLUMN auth.oauth_code.resource IS 'Resource value of the request, for example the /mcp URL.';
COMMENT ON COLUMN auth.oauth_code.code_challenge IS 'PKCE code challenge.';
COMMENT ON COLUMN auth.oauth_code.code_challenge_method IS 'PKCE method. Only S256.';
COMMENT ON COLUMN auth.oauth_code.created_at IS 'Time when the code was issued.';
COMMENT ON COLUMN auth.oauth_code.expires_at IS 'Time when the code stops working.';
COMMENT ON COLUMN auth.oauth_code.used_at IS 'Time when the client used the code.';

CREATE TABLE auth.oauth_token (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  kind          text NOT NULL CHECK (kind IN ('access', 'refresh')),
  token_hash    bytea NOT NULL UNIQUE,
  client_id     int NOT NULL REFERENCES auth.oauth_client(id) ON DELETE CASCADE,
  user_id       int NOT NULL REFERENCES auth.app_user(id) ON DELETE CASCADE,
  scopes        text[] NOT NULL,
  resource      text NOT NULL,
  parent_id     bigint REFERENCES auth.oauth_token(id) ON DELETE SET NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  expires_at    timestamptz NOT NULL,
  last_used_at  timestamptz,
  revoked_at    timestamptz,
  CHECK (scopes <@ ARRAY['scout:read', 'scout:write', 'mail:read'])
);
CREATE INDEX oauth_token_user_ix ON auth.oauth_token (user_id, client_id) WHERE revoked_at IS NULL;
COMMENT ON TABLE auth.oauth_token IS 'OAuth access tokens (1 hour) and refresh tokens (90 days). The table holds only hashes.';
COMMENT ON COLUMN auth.oauth_token.id IS 'Row id.';
COMMENT ON COLUMN auth.oauth_token.kind IS 'Token kind: access or refresh.';
COMMENT ON COLUMN auth.oauth_token.token_hash IS 'SHA-256 hash of the token.';
COMMENT ON COLUMN auth.oauth_token.client_id IS 'OAuth client of the token.';
COMMENT ON COLUMN auth.oauth_token.user_id IS 'Scout user of the token.';
COMMENT ON COLUMN auth.oauth_token.scopes IS 'Granted scopes.';
COMMENT ON COLUMN auth.oauth_token.resource IS 'Resource URL that the token is valid for (/mcp or /mcp/agent).';
COMMENT ON COLUMN auth.oauth_token.parent_id IS 'Refresh token that gave this token. Null for a token from a code.';
COMMENT ON COLUMN auth.oauth_token.created_at IS 'Time when the token was issued.';
COMMENT ON COLUMN auth.oauth_token.expires_at IS 'Time when the token stops working.';
COMMENT ON COLUMN auth.oauth_token.last_used_at IS 'Time of the last request with the token.';
COMMENT ON COLUMN auth.oauth_token.revoked_at IS 'Time when the token was revoked.';

CREATE TABLE auth.secret (
  key         text PRIMARY KEY CHECK (key ~ '^[a-z0-9_.-]{1,64}$'),
  value_enc   bytea NOT NULL,
  updated_at  timestamptz NOT NULL DEFAULT now(),
  updated_by  text NOT NULL
);
COMMENT ON TABLE auth.secret IS 'Secret store. Each value is encrypted with the secret store key. No log shows a value.';
COMMENT ON COLUMN auth.secret.key IS 'Secret name, for example a provider key name.';
COMMENT ON COLUMN auth.secret.value_enc IS 'Encrypted secret value.';
COMMENT ON COLUMN auth.secret.updated_at IS 'Time of the last change.';
COMMENT ON COLUMN auth.secret.updated_by IS 'Actor text of the last change.';

GRANT SELECT, INSERT, UPDATE, DELETE ON
  auth.app_user, auth.recovery_code, auth.session, auth.login_attempt,
  auth.oauth_client, auth.oauth_code, auth.oauth_token, auth.secret
  TO scout_app;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TABLE auth.secret, auth.oauth_token, auth.oauth_code, auth.oauth_client,
  auth.login_attempt, auth.session, auth.recovery_code, auth.app_user;
RESET ROLE;

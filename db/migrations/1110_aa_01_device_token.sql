-- migrate:up
-- Work package AA-01. Device tokens for the Android Auto app (PLAN.md section 10 item 5 and section 12.4).
--
-- The car app has no login session. Settings makes one token for it and shows the token one time as a
-- QR code. The token has the single scope near:read. It works only on GET /api/near. Each other route
-- answers 403 (scout/scout/auth/device_tokens.py). The table holds only a keyed hash of the token.
SET LOCAL ROLE scout_owner;

CREATE TABLE auth.device_token (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id       int NOT NULL REFERENCES auth.app_user(id) ON DELETE CASCADE,
  token_hash    bytea NOT NULL UNIQUE CHECK (octet_length(token_hash) = 32),
  scope         text NOT NULL DEFAULT 'near:read' CHECK (scope = 'near:read'),
  label         text NOT NULL CHECK (length(btrim(label)) BETWEEN 1 AND 80),
  created_at    timestamptz NOT NULL DEFAULT now(),
  last_used_at  timestamptz,
  expires_at    timestamptz NOT NULL,
  revoked_at    timestamptz,
  CHECK (expires_at > created_at)
);
CREATE INDEX device_token_user_ix ON auth.device_token (user_id) WHERE revoked_at IS NULL;
COMMENT ON TABLE auth.device_token IS 'Device tokens of the Android Auto app. Each token has the scope near:read and works only on GET /api/near.';
COMMENT ON COLUMN auth.device_token.id IS 'Token id. Settings uses it to revoke the token.';
COMMENT ON COLUMN auth.device_token.user_id IS 'Person who made the token. The alert mark uses the saved searches of this person.';
COMMENT ON COLUMN auth.device_token.token_hash IS 'HMAC-SHA256 of the token with the session key. The plain token is shown one time only.';
COMMENT ON COLUMN auth.device_token.scope IS 'Scope of the token. Only near:read exists.';
COMMENT ON COLUMN auth.device_token.label IS 'Device label that the person sees in Settings.';
COMMENT ON COLUMN auth.device_token.created_at IS 'Time when the token was made.';
COMMENT ON COLUMN auth.device_token.last_used_at IS 'Time of the last request with the token. The app updates it one time each minute at most.';
COMMENT ON COLUMN auth.device_token.expires_at IS 'Time when the token stops working. One year after the create time.';
COMMENT ON COLUMN auth.device_token.revoked_at IS 'Time when the person revoked the token.';

-- Only the app reads and writes the table. The worker, the explorer and query_data have no right on auth.
GRANT SELECT, INSERT, UPDATE, DELETE ON auth.device_token TO scout_app;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TABLE auth.device_token;
RESET ROLE;

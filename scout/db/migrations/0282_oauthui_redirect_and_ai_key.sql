-- migrate:up
-- Work package OAUTH-UI (owner decisions, 2026-11-15). This migration adds no table.
--
-- This file does these steps:
-- 1. It removes the bind window rule of auth.oauth_client (migration 0200). A confidential client (with a
--    secret) can have no redirect URI. Its first approval with a Google redirect URI or a known AI app
--    callback adds the URI (scout/scout/auth/oauth_store.py). The secret and PKCE protect the code exchange.
--    The columns redirect_bind_prefix and redirect_bind_until stay. The code writes null to them.
-- 2. It creates ops.ai_service_key_enc(): the encrypted Claude API key from auth.secret, and no other value.
--    The admin sets the key in Settings, section "AI Service". The worker has no right on the schema auth.
--    The worker decrypts the value with the secret store key (SCOUT_SECRET_STORE_KEY in worker.env).
SET LOCAL ROLE scout_owner;

-- 1. Redirect URIs with no bind window ----------------------------------------------------------------

-- A public client keeps one redirect URI or more. A client with no URI must have a secret.
ALTER TABLE auth.oauth_client DROP CONSTRAINT oauth_client_redirect_bind_check;
UPDATE auth.oauth_client SET redirect_bind_prefix = NULL, redirect_bind_until = NULL
 WHERE redirect_bind_prefix IS NOT NULL OR redirect_bind_until IS NOT NULL;
ALTER TABLE auth.oauth_client
  ADD CONSTRAINT oauth_client_public_redirect_check CHECK (
    cardinality(redirect_uris) >= 1 OR token_auth_method <> 'none' OR deleted_at IS NOT NULL
  );
COMMENT ON COLUMN auth.oauth_client.redirect_uris IS 'Redirect URIs, 5 or fewer. A public client needs an exact match. A confidential client also accepts a Google redirect URI or a known AI app callback. Its first approval adds that URI here. The oldest URI goes out.';
COMMENT ON COLUMN auth.oauth_client.client_kind IS 'AI client kind. Scout sets it from the CIMD client id or the first redirect URI, never from client_name. A generic client has mcp_other until its first redirect URI.';
COMMENT ON COLUMN auth.oauth_client.redirect_bind_prefix IS 'Not used since OAUTH-UI (2026-11-15). Always null.';
COMMENT ON COLUMN auth.oauth_client.redirect_bind_until IS 'Not used since OAUTH-UI (2026-11-15). Always null.';

-- 2. Claude API key for the worker ---------------------------------------------------------------------

CREATE FUNCTION ops.ai_service_key_enc() RETURNS bytea
  LANGUAGE sql STABLE SECURITY DEFINER
  SET search_path = pg_catalog, pg_temp
AS $fn$
  SELECT s.value_enc FROM auth.secret s WHERE s.key = 'anthropic_api_key'
$fn$;
COMMENT ON FUNCTION ops.ai_service_key_enc() IS 'Returns the encrypted Claude API key (auth.secret key anthropic_api_key) and no other value. Null when the admin set no key. The worker decrypts it with the secret store key.';
REVOKE ALL ON FUNCTION ops.ai_service_key_enc() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ops.ai_service_key_enc() TO scout_worker;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP FUNCTION ops.ai_service_key_enc();
DELETE FROM auth.secret WHERE key = 'anthropic_api_key';
ALTER TABLE auth.oauth_client DROP CONSTRAINT oauth_client_public_redirect_check;
-- The old rule needs a bind window for a client with no redirect URI. Write a closed window.
UPDATE auth.oauth_client
   SET redirect_bind_prefix = 'https://oauth-redirect.googleusercontent.com/', redirect_bind_until = now()
 WHERE cardinality(redirect_uris) = 0;
ALTER TABLE auth.oauth_client
  ADD CONSTRAINT oauth_client_redirect_bind_check CHECK (
    cardinality(redirect_uris) >= 1
    OR (redirect_bind_prefix IS NOT NULL AND redirect_bind_until IS NOT NULL)
  );
COMMENT ON COLUMN auth.oauth_client.redirect_uris IS 'Exact redirect URIs. No prefix match.';
COMMENT ON COLUMN auth.oauth_client.client_kind IS 'AI client kind. Scout sets it one time from the CIMD client id or the redirect URI, never from client_name.';
COMMENT ON COLUMN auth.oauth_client.redirect_bind_prefix IS 'URI prefix for the one-time bind of the first redirect URI. Null when no bind is open.';
COMMENT ON COLUMN auth.oauth_client.redirect_bind_until IS 'End of the bind window. After this time, no redirect URI can bind. Null when no bind is open.';
RESET ROLE;

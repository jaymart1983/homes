-- migrate:up
-- Work package OAUTH-UI. The admin can delete an OAuth client in Settings "AI connections".
-- ops.mcp_call.oauth_client_id points to auth.oauth_client and scout_app cannot change ops.mcp_call.
-- Thus a delete keeps the client row (soft delete). The audit rows stay valid.
-- A deleted client has deleted_at and disabled_at, and no secret, no token and no code.
-- This migration adds no table. It adds one column and two rules to auth.oauth_client (a P0-03 table).
SET LOCAL ROLE scout_owner;

ALTER TABLE auth.oauth_client ADD COLUMN deleted_at timestamptz;
COMMENT ON COLUMN auth.oauth_client.deleted_at IS 'Time when the admin deleted the client. The row stays for the audit rows in ops.mcp_call. A deleted client cannot authenticate and shows in no list.';

-- A deleted client is always disabled. Each check of disabled_at thus refuses a deleted client too.
ALTER TABLE auth.oauth_client
  ADD CONSTRAINT oauth_client_deleted_disabled_check CHECK (deleted_at IS NULL OR disabled_at IS NOT NULL);

-- A delete erases the encrypted secret. The token method stays in the row as history.
ALTER TABLE auth.oauth_client DROP CONSTRAINT oauth_client_check;
ALTER TABLE auth.oauth_client
  ADD CONSTRAINT oauth_client_secret_check CHECK (
    (token_auth_method = 'none') = (client_secret_enc IS NULL)
    OR (deleted_at IS NOT NULL AND client_secret_enc IS NULL)
  );

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
-- A deleted client has no secret. Give it the method "none" so that the old rule holds.
-- The client stays disabled.
UPDATE auth.oauth_client SET token_auth_method = 'none'
 WHERE deleted_at IS NOT NULL AND token_auth_method <> 'none';
ALTER TABLE auth.oauth_client DROP CONSTRAINT oauth_client_secret_check;
ALTER TABLE auth.oauth_client
  ADD CONSTRAINT oauth_client_check CHECK ((token_auth_method = 'none') = (client_secret_enc IS NULL));
ALTER TABLE auth.oauth_client DROP CONSTRAINT oauth_client_deleted_disabled_check;
ALTER TABLE auth.oauth_client DROP COLUMN deleted_at;
RESET ROLE;

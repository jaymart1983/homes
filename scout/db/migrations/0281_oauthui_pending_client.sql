-- migrate:up
-- Work package OAUTH-UI. A Dynamic Client Registration makes a pending client (owner decision, 2026-11-15).
-- The admin approves or denies the pending client. A pending client cannot get a code or a token.
-- Only one pending client exists at a time.
-- The registration window is 15 minutes or less now (it was 10 minutes).
-- This migration adds no table. It changes auth.oauth_client (P0-03) and auth.oauth_register_window (MCP-01).
SET LOCAL ROLE scout_owner;

ALTER TABLE auth.oauth_client
  ADD COLUMN pending_at timestamptz,
  ADD COLUMN registered_ip inet;
COMMENT ON COLUMN auth.oauth_client.pending_at IS 'Time of a registration through /register that waits for the approval of the admin. Null for an active client. A pending client cannot get a code or a token.';
COMMENT ON COLUMN auth.oauth_client.registered_ip IS 'Client address of the registration through /register. Null for a CIMD client or a manual client.';

CREATE UNIQUE INDEX oauth_client_one_pending_ux ON auth.oauth_client ((true))
  WHERE pending_at IS NOT NULL AND deleted_at IS NULL;

ALTER TABLE auth.oauth_register_window DROP CONSTRAINT oauth_register_window_check;
ALTER TABLE auth.oauth_register_window
  ADD CONSTRAINT oauth_register_window_check
  CHECK (open_until > opened_at AND open_until <= opened_at + interval '15 minutes');
COMMENT ON TABLE auth.oauth_register_window IS 'Short windows in which /register accepts a Dynamic Client Registration. /register is closed outside a window. A registration makes a pending client.';
COMMENT ON COLUMN auth.oauth_register_window.open_until IS 'End of the window. The window is 15 minutes or less.';
COMMENT ON COLUMN auth.oauth_register_window.closed_at IS 'Time when the admin closed the window, the last permitted client registered, or the admin approved or denied a pending client. Null while open.';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
-- A pending client was never active. It has no code, no token and no audit row.
DELETE FROM auth.oauth_client WHERE pending_at IS NOT NULL;
DROP INDEX auth.oauth_client_one_pending_ux;
ALTER TABLE auth.oauth_client DROP COLUMN registered_ip, DROP COLUMN pending_at;
UPDATE auth.oauth_register_window
   SET open_until = opened_at + interval '10 minutes', closed_at = coalesce(closed_at, now())
 WHERE open_until > opened_at + interval '10 minutes';
ALTER TABLE auth.oauth_register_window DROP CONSTRAINT oauth_register_window_check;
ALTER TABLE auth.oauth_register_window
  ADD CONSTRAINT oauth_register_window_check
  CHECK (open_until > opened_at AND open_until <= opened_at + interval '10 minutes');
COMMENT ON TABLE auth.oauth_register_window IS 'Short windows in which /register accepts a Dynamic Client Registration. /register is closed outside a window.';
COMMENT ON COLUMN auth.oauth_register_window.open_until IS 'End of the window. The window is 10 minutes or less.';
COMMENT ON COLUMN auth.oauth_register_window.closed_at IS 'Time when the admin closed the window or the last permitted client registered. Null while open.';
RESET ROLE;

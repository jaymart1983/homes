-- migrate:up
-- AiR follow-ups (owner feedback 2026-11-17): Stop and Revert in the AiR thread.
--
-- 1. core.air_message.state gets the value stopped. A person stopped the reply. The worker ends the turn.
-- 2. core.air_message.hidden_at: Revert hides the last user message and each message after it.
--    A hidden message leaves the view and the model context. The row stays (soft delete).
-- 3. The app can set state, finished_at and hidden_at of a message.
SET LOCAL ROLE scout_owner;

ALTER TABLE core.air_message DROP CONSTRAINT air_message_state_check;
ALTER TABLE core.air_message
  ADD CONSTRAINT air_message_state_check CHECK (state IN ('streaming', 'done', 'failed', 'cap_reached', 'stopped'));
COMMENT ON COLUMN core.air_message.state IS 'streaming (an AiR reply in progress), done, failed, cap_reached or stopped (a person stopped the reply).';

ALTER TABLE core.air_message ADD COLUMN hidden_at timestamptz;
COMMENT ON COLUMN core.air_message.hidden_at IS 'Time when Revert hid the message. A hidden message is not in the view and not in the model context.';

GRANT UPDATE (state, finished_at, hidden_at) ON core.air_message TO scout_app;
RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
REVOKE UPDATE (state, finished_at, hidden_at) ON core.air_message FROM scout_app;
ALTER TABLE core.air_message DROP COLUMN hidden_at;
UPDATE core.air_message SET state = 'failed' WHERE state = 'stopped';
ALTER TABLE core.air_message DROP CONSTRAINT air_message_state_check;
ALTER TABLE core.air_message
  ADD CONSTRAINT air_message_state_check CHECK (state IN ('streaming', 'done', 'failed', 'cap_reached'));
COMMENT ON COLUMN core.air_message.state IS 'streaming (an AiR reply in progress), done, failed or cap_reached.';
RESET ROLE;

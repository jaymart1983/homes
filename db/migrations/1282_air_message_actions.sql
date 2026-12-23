-- migrate:up
-- AiR follow-ups round 2 (owner feedback 2026-11-17): quick-reply buttons under an AiR reply.
--
-- 1. core.air_message.actions: the buttons of the reply, [{label, reply}]. A click sends the reply text.
--    AiR asks "Quick summary, or start a File?" when a tool result is cut. The buttons give both answers.
-- 2. The worker writes the actions when it ends the turn.
SET LOCAL ROLE scout_owner;

ALTER TABLE core.air_message
  ADD COLUMN actions jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(actions) = 'array');
COMMENT ON COLUMN core.air_message.actions IS 'Quick-reply buttons of an AiR reply: [{label, reply}]. The server sets them. A click sends the reply text.';

GRANT UPDATE (actions) ON core.air_message TO scout_worker;
RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
REVOKE UPDATE (actions) ON core.air_message FROM scout_worker;
ALTER TABLE core.air_message DROP COLUMN actions;
RESET ROLE;

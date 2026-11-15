-- migrate:up
-- Work package CH-5. Settings of the AI cost control (PLAN.md section 8.1, subsystem-shared-chat.md
-- sections 4.1 and 8). This file adds no table.
--
--   1. ai.purchased_credit_active: true while the Claude Console organization holds purchased credit.
--      The chat then requests Haiku 5.5 only (scout/scout/ai/chat_budget.py).
--   2. agents.route_b_paused: true while route B of the agents must not run. Purchased credit turns it on.
--      Only the owner turns it off.
-- The app writes both rows (Settings > AI cost, scout/scout/api/settings_ai.py). The worker only reads them.
-- A bad value counts as true (fail closed).
SET LOCAL ROLE scout_owner;

INSERT INTO ops.setting (key, value, updated_by) VALUES
  ('ai.purchased_credit_active', 'false'::jsonb, 'migration:ch-5'),
  ('agents.route_b_paused', 'false'::jsonb, 'migration:ch-5')
ON CONFLICT (key) DO NOTHING;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM ops.setting
 WHERE key IN ('ai.purchased_credit_active', 'agents.route_b_paused') AND updated_by = 'migration:ch-5';
RESET ROLE;

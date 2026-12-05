-- migrate:up
-- Work package SUB-01. send_to_scout, the Scout AI parser and the submission handlers
-- (PLAN.md sections 4.4, 6.1, 7.3, 7.4 and 8.1).
--
-- P0-03 made the tables core.submission, core.submission_item, ops.review_item and ops.ai_usage
-- (0009_p0_03_write_safety.sql). This file adds no table. It does these steps:
-- 1. It adds the egress provider row "anthropic": host api.anthropic.com, path /v1/messages only,
--    class licensed_api (PLAN.md section 6.1). The row stays off after install. The owner turns it on
--    after owner action 2.7 (scout/ops/runbooks/sub01-parser.md).
-- 2. It adds two result columns that code writes: core.submission.outcome_code and
--    core.submission_item.result. Neither column holds text from an AI client.
-- 3. It adds the default settings of the submission rules and the AI caps.
SET LOCAL ROLE scout_owner;

-- 1. Egress provider row ------------------------------------------------------------------------------

INSERT INTO jobs.provider (key, name, egress_class, hosts, path_prefixes, min_gap_ms)
VALUES ('anthropic', 'Claude API (Scout AI parser and journal)', 'licensed_api',
        ARRAY['api.anthropic.com'], ARRAY['/v1/messages'], 500)
ON CONFLICT (key) DO NOTHING;

-- 2. Result columns -------------------------------------------------------------------------------------

ALTER TABLE core.submission
  ADD COLUMN outcome_code text CHECK (outcome_code ~ '^[a-z][a-z0-9_]{0,40}$');
COMMENT ON COLUMN core.submission.outcome_code IS
  'Result code of the parse, written by code. Examples: ok, parser_cap, refusal, no_tool_call, api_error.';

ALTER TABLE core.submission_item
  ADD COLUMN result text CHECK (result ~ '^[a-z][a-z0-9_]{0,40}$');
COMMENT ON COLUMN core.submission_item.result IS
  'Result code of the item, written by code. Examples: applied, review, accepted, rejected, refused_rule.';

-- The duplicate check and the rate limits read the submissions of one person by time.
CREATE INDEX submission_author_text_ix ON core.submission (author_user_id, md5(untrusted_text), created_at);

-- 3. Default settings -------------------------------------------------------------------------------------

-- Important fields go to the review list (PLAN.md section 7.4). Logical names: price and status.
INSERT INTO ops.setting (key, value, updated_by)
VALUES ('submissions.important_fields', '["price", "status"]'::jsonb, 'migration:sub-01')
ON CONFLICT (key) DO NOTHING;

-- Day of the month when the API credit of the Claude plan refreshes. The caps count from this day.
INSERT INTO ops.setting (key, value, updated_by)
VALUES ('ai.billing_cycle_day', '1'::jsonb, 'migration:sub-01')
ON CONFLICT (key) DO NOTHING;

-- True while route B of the agents is active. The caps then drop (PLAN.md section 8.1).
INSERT INTO ops.setting (key, value, updated_by)
VALUES ('ai.route_b_active', 'false'::jsonb, 'migration:sub-01')
ON CONFLICT (key) DO NOTHING;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM ops.setting
 WHERE key IN ('submissions.important_fields', 'ai.billing_cycle_day', 'ai.route_b_active')
   AND updated_by = 'migration:sub-01';
DROP INDEX core.submission_author_text_ix;
ALTER TABLE core.submission_item DROP COLUMN result;
ALTER TABLE core.submission DROP COLUMN outcome_code;
DELETE FROM jobs.provider p
 WHERE p.key = 'anthropic'
   AND NOT EXISTS (SELECT 1 FROM jobs.request_log l WHERE l.provider_key = p.key);
RESET ROLE;

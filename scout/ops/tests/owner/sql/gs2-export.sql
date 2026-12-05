-- G-S2 export (CH-11). Prints CSV of the chat rows of ops.ai_usage since a date.
-- Runbook: docs/rebuild/runbooks/tests/ch11-chat-gates.md
-- Set the billing cycle start with: -v from='2027-01-05'
\set ON_ERROR_STOP on
COPY (
  SELECT created_at, feature, model, attempt, cost_usd, first_token_ms, tool_rounds, cache_read_tokens
    FROM ops.ai_usage
   WHERE created_at >= :'from' AND feature IN ('chat', 'chat_summary')
   ORDER BY created_at
) TO STDOUT WITH (FORMAT csv, HEADER);

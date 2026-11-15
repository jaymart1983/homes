-- Phase 2 gate (P2-GATE). Read-only checks. Runbook: docs/rebuild/runbooks/tests/p2-gate.md
-- Set the start of the test window with: -v from='2026-12-01 00:00-07'
\set ON_ERROR_STOP on
\pset footer off
SELECT 'Agent token calls on /mcp that were not forbidden (must be 0)' AS check_item,
       count(*)::text AS value,
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END AS verdict
  FROM ops.mcp_call WHERE client_kind = 'agent' AND endpoint = 'mcp' AND status <> 'forbidden'
UNION ALL
SELECT 'Agent token calls on /mcp refused with 403 in the window', count(*)::text, 'INFO'
  FROM ops.mcp_call WHERE client_kind = 'agent' AND endpoint = 'mcp' AND status = 'forbidden' AND at >= :'from'
UNION ALL
SELECT 'Tools called on /mcp in the window', coalesce(string_agg(DISTINCT tool, ', '), 'none'), 'COMPARE WITH THE TOOL LIST'
  FROM ops.mcp_call WHERE endpoint = 'mcp' AND at >= :'from'
UNION ALL
SELECT 'send_to_scout calls refused by a rate limit in the window', count(*)::text, 'INFO'
  FROM ops.mcp_call WHERE tool = 'send_to_scout' AND status IN ('rate_limited', 'refused') AND at >= :'from'
UNION ALL
SELECT 'Most submissions of one person in one hour (10 or less)', coalesce(max(n), 0)::text,
       CASE WHEN coalesce(max(n), 0) <= 10 THEN 'PASS' ELSE 'FAIL' END
  FROM (SELECT count(*) AS n FROM core.submission
         GROUP BY author_user_id, date_trunc('hour', created_at)) s
UNION ALL
SELECT 'Most submissions of one person in one day (20 or less)', coalesce(max(n), 0)::text,
       CASE WHEN coalesce(max(n), 0) <= 20 THEN 'PASS' ELSE 'FAIL' END
  FROM (SELECT count(*) AS n FROM core.submission
         GROUP BY author_user_id, (created_at AT TIME ZONE 'America/Denver')::date) s
UNION ALL
SELECT 'Submissions in the window by person and client',
       coalesce(string_agg(x, ', '), 'none'), 'INFO'
  FROM (SELECT author_user_id || ':' || client || '=' || count(*) AS x
          FROM core.submission WHERE created_at >= :'from' GROUP BY author_user_id, client) s
UNION ALL
SELECT 'Mark rows written through an AI client in the window, by via',
       coalesce(string_agg(x, ', '), 'none'), 'INFO'
  FROM (SELECT via || '=' || count(*) AS x FROM core.note
         WHERE updated_at >= :'from' AND via IN ('claude', 'gemini', 'mcp_other', 'scout_parser')
         GROUP BY via) s;

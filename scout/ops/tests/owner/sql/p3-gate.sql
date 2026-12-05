-- Phase 3 gate (P3-GATE). Read-only checks. Runbook: docs/rebuild/runbooks/tests/p3-gate.md
-- Fewer than 300 requests each day for all providers (estimate), and each host on a provider list.
-- Set the number of days with: -v days=7
\set ON_ERROR_STOP on
\pset footer off
SELECT 'Most requests on one day, all providers (fewer than 300)' AS check_item,
       coalesce(max(n), 0)::text AS value,
       CASE WHEN coalesce(max(n), 0) < 300 THEN 'PASS' ELSE 'FAIL' END AS verdict
  FROM (SELECT count(*) AS n FROM jobs.request_log
         WHERE outcome NOT IN ('denied', 'budget', 'paused')
           AND at > now() - make_interval(days => :days)
         GROUP BY (at AT TIME ZONE 'America/Denver')::date) d
UNION ALL
SELECT 'Sent hosts on no provider host list (must be 0)',
       coalesce(string_agg(DISTINCT r.host, ', '), '0'),
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END
  FROM jobs.request_log r
 WHERE r.outcome <> 'denied' AND r.at > now() - make_interval(days => :days)
   AND NOT EXISTS (SELECT 1 FROM jobs.provider p WHERE r.host = ANY (p.hosts));

SELECT (at AT TIME ZONE 'America/Denver')::date AS day, coalesce(provider_key, '(none)') AS provider,
       count(*) AS requests,
       count(*) FILTER (WHERE status_code IN (403, 429)) AS blocks,
       count(*) FILTER (WHERE outcome IN ('http_error', 'network_error', 'timeout')) AS errors
  FROM jobs.request_log
 WHERE at > now() - make_interval(days => :days)
 GROUP BY 1, 2 ORDER BY 1, 2;

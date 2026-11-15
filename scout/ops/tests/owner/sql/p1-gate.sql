-- Phase 1 gate (P1-GATE). Read-only checks. Runbook: docs/rebuild/runbooks/tests/p1-gate.md
-- E-5: no request to a portal host left the worker. E-6: each host is on a provider host list.
-- Also the month spend, the projection and the counter values for the dashboard compare.
\set ON_ERROR_STOP on
\pset footer off
\set portal_re '(^|\\.)(redfin\\.com|zillow\\.com|realtor\\.com|homes\\.com|trulia\\.com|cdn-redfin\\.com|rdcpix\\.com|zillowstatic\\.com|truliacdn\\.com|move\\.com)$'
WITH month AS (
  SELECT date_trunc('month', now() AT TIME ZONE 'America/Denver')::date AS first_day,
         extract(day FROM now() AT TIME ZONE 'America/Denver')::numeric AS day_no,
         extract(day FROM (date_trunc('month', now() AT TIME ZONE 'America/Denver')
                           + interval '1 month - 1 day'))::numeric AS days
), usage AS (
  SELECT coalesce(sum(u.cost_usd), 0) AS spent, coalesce(sum(u.credits), 0) AS credits
    FROM jobs.provider_usage u, month m
   WHERE u.provider_key = 'realtyapi-redfin' AND u.month = m.first_day
)
SELECT 'E-5 portal rows that were not denied (must be 0)' AS check_item,
       count(*)::text AS value,
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END AS verdict
  FROM jobs.request_log WHERE host ~* :'portal_re' AND outcome <> 'denied'
UNION ALL
SELECT 'Portal requests refused by the deny list (information)', count(*)::text, 'INFO'
  FROM jobs.request_log WHERE host ~* :'portal_re' AND outcome = 'denied'
UNION ALL
SELECT 'E-6 sent hosts on no provider host list (must be 0)',
       coalesce(string_agg(DISTINCT r.host, ', '), '0'),
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END
  FROM jobs.request_log r
 WHERE r.outcome <> 'denied'
   AND NOT EXISTS (SELECT 1 FROM jobs.provider p WHERE r.host = ANY (p.hosts))
UNION ALL
SELECT 'RealtyAPI spend this month (USD)', round(spent, 2)::text, 'INFO' FROM usage
UNION ALL
SELECT 'RealtyAPI credits this month', credits::text, 'INFO' FROM usage
UNION ALL
SELECT 'Linear month projection (USD, 50 or less)',
       round(u.spent / m.day_no * m.days, 2)::text,
       CASE WHEN u.spent / m.day_no * m.days <= 50 THEN 'PASS' ELSE 'FAIL' END
  FROM usage u, month m
UNION ALL
SELECT 'Newest vendor balance (x-credits-remaining) and time',
       coalesce((SELECT vendor_balance || ' at ' || vendor_balance_at
                   FROM jobs.provider_usage
                  WHERE provider_key = 'realtyapi-redfin' AND vendor_balance_at IS NOT NULL
                  ORDER BY vendor_balance_at DESC LIMIT 1), 'none'),
       'COMPARE WITH THE DASHBOARD (within 2 credits)';

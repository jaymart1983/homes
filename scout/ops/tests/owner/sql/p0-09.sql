-- Phase 0 gate (P0-09). Read-only checks. Runbook: docs/rebuild/runbooks/tests/p0-09-gate.md
-- Each row gives a check, the measured value and PASS or FAIL.
-- Run it 48 hours or more after the live deploy (P0-08b).
\set ON_ERROR_STOP on
\pset footer off
SELECT 'jobs.request_log rows, all time (must be 0)' AS check_item,
       count(*)::text AS value,
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END AS verdict
  FROM jobs.request_log
UNION ALL
SELECT 'Enabled providers (must be 0)', count(*)::text,
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'FAIL' END
  FROM jobs.provider WHERE enabled
UNION ALL
SELECT 'Newest good dump in R2 (must exist)',
       coalesce(max(finished_at)::text, 'none'),
       CASE WHEN max(finished_at) IS NOT NULL THEN 'PASS' ELSE 'FAIL' END
  FROM ops.backup_log WHERE kind = 'dump' AND target = 'r2' AND outcome = 'ok'
UNION ALL
SELECT 'Newest good dump age (hours, nightly: 30 or less)',
       coalesce(round(extract(epoch FROM now() - max(finished_at)) / 3600, 1)::text, 'none'),
       CASE WHEN max(finished_at) > now() - interval '30 hours' THEN 'PASS' ELSE 'FAIL' END
  FROM ops.backup_log WHERE kind = 'dump' AND outcome = 'ok'
UNION ALL
SELECT 'Passed restore tests (1 or more)', count(*)::text,
       CASE WHEN count(*) >= 1 THEN 'PASS' ELSE 'FAIL' END
  FROM ops.backup_log WHERE kind = 'restore_test' AND outcome = 'ok'
UNION ALL
SELECT 'Backup steps with an error in the last 7 days', count(*)::text,
       CASE WHEN count(*) = 0 THEN 'PASS' ELSE 'CHECK' END
  FROM ops.backup_log WHERE outcome = 'error' AND started_at > now() - interval '7 days';

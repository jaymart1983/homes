-- migrate:up
-- Work package DB-BACKUP. The database backup job of the worker (scout/ops/runbooks/db-backup.md).
-- 1. It adds the source scout-db-backup for the runs of the job. The job sends no request.
-- 2. It adds the schedule ops.db_backup (each day, off after install). The app sets enabled and next_due_at
--    from the settings backup.enabled and backup.time (Admin > Settings > Backups).
-- 3. ops.backup_log accepts the target "worker": the backup folder of the worker job.
--    backup.sh on the host keeps the target "local".
-- The settings backup.* have no row after install. The code uses the defaults until the admin saves them.
SET LOCAL ROLE scout_owner;

INSERT INTO core.source (slug, name, kind, provider_key, attribution, trust_rank)
VALUES ('scout-db-backup', 'Scout database backup (worker job, no request)', 'import', NULL, NULL, 90)
ON CONFLICT (slug) DO NOTHING;

INSERT INTO jobs.schedule (kind, provider_key, area_id, params, run_interval, enabled)
VALUES ('ops.db_backup', NULL, NULL, '{}', interval '1 day', false)
ON CONFLICT (kind, area_id) DO NOTHING;

ALTER TABLE ops.backup_log DROP CONSTRAINT backup_log_target_check;
ALTER TABLE ops.backup_log ADD CONSTRAINT backup_log_target_check
  CHECK (target IN ('local', 'r2', 's3_mock', 'scratch', 'worker'));
COMMENT ON COLUMN ops.backup_log.target IS 'Target: local, r2, s3_mock, scratch or worker (the backup folder of the worker job).';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM ops.backup_log WHERE target = 'worker';
ALTER TABLE ops.backup_log DROP CONSTRAINT backup_log_target_check;
ALTER TABLE ops.backup_log ADD CONSTRAINT backup_log_target_check
  CHECK (target IN ('local', 'r2', 's3_mock', 'scratch'));
COMMENT ON COLUMN ops.backup_log.target IS 'Target: local, r2, s3_mock or scratch.';
DELETE FROM jobs.schedule WHERE kind = 'ops.db_backup' AND area_id IS NULL;
DELETE FROM core.source s
 WHERE s.slug = 'scout-db-backup'
   AND NOT EXISTS (SELECT 1 FROM jobs.run r WHERE r.source_id = s.id)
   AND NOT EXISTS (SELECT 1 FROM raw.record r WHERE r.source_id = s.id);
RESET ROLE;

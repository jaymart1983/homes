-- migrate:up
-- Work package DB-BACKUP. The role scout_backup for the database backup job of the worker
-- (scout/scout/jobs/db_backup.py, scout/ops/runbooks/db-backup.md).
--
-- pg_dump must read each schema: auth, core, jobs, ops, raw and public. scout_worker cannot read auth,
-- and it must not get that right for its normal work. Thus pg_dump uses this separate role:
-- - Member of pg_read_all_data: SELECT on each table and sequence, USAGE on each schema. No write right.
-- - default_transaction_read_only = on in this database, and at most 3 sessions.
-- - NOLOGIN here. The owner sets LOGIN and a password (runbook step 3). This file never sets a password.
--
-- Like 0001_p0_03_roles.sql, each statement is idempotent and the down part is "SELECT 1".
-- A superuser can run this whole file with psql (runbook step 3). dbmate runs it as scout_owner.
-- scout_owner cannot make a role or grant pg_read_all_data. For scout_owner the file only checks the role
-- and writes a notice when the role is missing. The backup job then fails with a clear error row.
DO $$
DECLARE
  db text := current_database();
  is_super boolean;
BEGIN
  SELECT rolsuper INTO is_super FROM pg_roles WHERE rolname = current_user;
  IF is_super THEN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'scout_backup') THEN
      CREATE ROLE scout_backup NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
        CONNECTION LIMIT 3;
    END IF;
    GRANT pg_read_all_data TO scout_backup;
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO scout_backup', db);
    EXECUTE format('ALTER ROLE scout_backup IN DATABASE %I SET default_transaction_read_only = on', db);
  ELSIF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'scout_backup') THEN
    RAISE NOTICE 'The role scout_backup does not exist. A superuser must run 1120_db_backup_role.sql (scout/ops/runbooks/db-backup.md, step 3).';
  END IF;
END $$;

-- migrate:down
-- Roles are global to the cluster. The down step keeps the role.
SELECT 1;

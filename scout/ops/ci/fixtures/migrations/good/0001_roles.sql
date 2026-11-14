-- migrate:up
-- Fixture: create the five roles. Roles are global, so this file skips a role that exists.
DO $$
DECLARE r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['scout_owner', 'scout_app', 'scout_worker', 'scout_explorer', 'scout_readonly'] LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('CREATE ROLE %I NOLOGIN', r);
    END IF;
  END LOOP;
END $$;

-- migrate:down
SELECT 1;

-- migrate:up
-- Work package P0-03. Roles, extensions and database grants (PLAN.md sections 4.1 and 12.2).
--
-- Each statement in this file is idempotent. A superuser can run the up part of this file
-- with psql before the first dbmate run (PLAN.md section 12.2 step 5). dbmate then runs the
-- file again as scout_owner. The privileged steps run only for a superuser. For other users
-- the file checks that the roles exist and stops with an error if a role is missing.
--
-- The five roles have NOLOGIN here. The cutover runbook sets LOGIN and a password for each
-- role that connects. This file never sets a password.
DO $$
DECLARE
  r text;
  is_super boolean;
  can_create_role boolean;
  db text := current_database();
BEGIN
  SELECT rolsuper, rolsuper OR rolcreaterole
    INTO is_super, can_create_role
    FROM pg_roles WHERE rolname = current_user;

  FOREACH r IN ARRAY ARRAY['scout_owner', 'scout_app', 'scout_worker', 'scout_explorer', 'scout_readonly'] LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      IF can_create_role THEN
        EXECUTE format('CREATE ROLE %I NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS', r);
      ELSE
        RAISE EXCEPTION 'The role % does not exist. A superuser must run 0001_p0_03_roles.sql first.', r;
      END IF;
    END IF;
  END LOOP;

  IF is_super THEN
    -- scout_owner runs dbmate in production. It needs CREATE on the database for the schemas
    -- and CREATE on the schema public for the dbmate ledger table.
    EXECUTE format('GRANT CONNECT, CREATE ON DATABASE %I TO scout_owner', db);
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO scout_app, scout_worker, scout_explorer, scout_readonly', db);
    GRANT CREATE ON SCHEMA public TO scout_owner;

    -- scout_readonly serves the SQL console and the MCP tool query_data (PLAN.md section 4.1).
    EXECUTE format('ALTER ROLE scout_readonly IN DATABASE %I SET statement_timeout = %L', db, '5s');
    EXECUTE format('ALTER ROLE scout_readonly IN DATABASE %I SET default_transaction_read_only = on', db);
    -- The explorer runs one short statement for each request.
    EXECUTE format('ALTER ROLE scout_explorer IN DATABASE %I SET statement_timeout = %L', db, '15s');
    -- The Procrastinate tables and functions are in the schema jobs (0011_p0_03_procrastinate.sql).
    -- The Procrastinate client uses names with no schema. These two roles find them through search_path.
    EXECUTE format('ALTER ROLE scout_app IN DATABASE %I SET search_path = public, jobs', db);
    EXECUTE format('ALTER ROLE scout_worker IN DATABASE %I SET search_path = public, jobs', db);

    CREATE EXTENSION IF NOT EXISTS postgis WITH SCHEMA public;
    CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;
  ELSE
    RAISE NOTICE 'The current user is not a superuser. The file skips the role settings and the extensions.';
    IF NOT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'postgis')
       OR NOT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm') THEN
      RAISE EXCEPTION 'The extensions postgis and pg_trgm must exist. A superuser must run 0001_p0_03_roles.sql first.';
    END IF;
    IF NOT has_database_privilege('scout_owner', db, 'CREATE') THEN
      RAISE EXCEPTION 'scout_owner has no CREATE privilege on the database %. A superuser must run 0001_p0_03_roles.sql first.', db;
    END IF;
  END IF;
END $$;

-- migrate:down
-- Roles are global to the cluster. Other databases can use them. The down step keeps them.
SELECT 1;

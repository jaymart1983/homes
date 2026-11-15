-- Work package P0-05. Database cutover, PLAN.md section 12.2 step 6.
--
-- Run this file as the cluster superuser in the database scoutguide, after pg_restore put the
-- named old tables into the schema public of scoutguide (db-cutover.md step 6).
-- The file moves the old tables into the schema legacy and gives them to scout_owner.
-- Only scout_owner can read legacy. The explorer, the app, the worker and query_data cannot.
-- The tables secrets and api_tokens never enter scoutguide. The file stops if it finds them.
--
-- Usage: psql -X -v ON_ERROR_STOP=1 -d scoutguide -f legacy_schema.sql
\set ON_ERROR_STOP on

BEGIN;

DO $$
DECLARE
  t text;
  missing text[] := '{}';
BEGIN
  IF current_database() <> 'scoutguide' THEN
    RAISE EXCEPTION 'Run this file in the database scoutguide. The current database is %.', current_database();
  END IF;
  IF NOT (SELECT rolsuper FROM pg_roles WHERE rolname = current_user) THEN
    RAISE EXCEPTION 'Run this file as the cluster superuser. The current user is %.', current_user;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'scout_owner') THEN
    RAISE EXCEPTION 'The role scout_owner does not exist. Do db-cutover.md step 5 first.';
  END IF;
  IF EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'legacy') THEN
    RAISE EXCEPTION 'The schema legacy exists. This step ran before. Do not run it again.';
  END IF;
  FOREACH t IN ARRAY ARRAY['listings', 'listing_snapshots', 'campgrounds', 'events', 'news_items',
                           'locations', 'users', 'roles', 'app_settings'] LOOP
    IF to_regclass(format('public.%I', t)) IS NULL THEN
      missing := missing || t;
    END IF;
  END LOOP;
  IF cardinality(missing) > 0 THEN
    RAISE EXCEPTION 'These old tables are not in public of scoutguide: %. Do the pg_restore of step 6 first.', missing;
  END IF;
  IF to_regclass('public.secrets') IS NOT NULL OR to_regclass('public.api_tokens') IS NOT NULL THEN
    RAISE EXCEPTION 'The table secrets or api_tokens is in scoutguide. These tables must never enter scoutguide. Drop them and restore without them.';
  END IF;
END $$;

CREATE SCHEMA legacy AUTHORIZATION scout_owner;
REVOKE ALL ON SCHEMA legacy FROM PUBLIC;
COMMENT ON SCHEMA legacy IS 'Copy of the old Scout tables for the legacy import (PLAN.md section 12.2). Only scout_owner can read it. Drop it after the row-count check.';

DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['listings', 'listing_snapshots', 'campgrounds', 'events', 'news_items',
                           'locations', 'users', 'roles', 'app_settings'] LOOP
    EXECUTE format('ALTER TABLE public.%I SET SCHEMA legacy', t);
    -- The owner change also moves the owned sequences to scout_owner.
    EXECUTE format('ALTER TABLE legacy.%I OWNER TO scout_owner', t);
    EXECUTE format('REVOKE ALL ON legacy.%I FROM PUBLIC', t);
  END LOOP;
END $$;

-- Checks. Each failure stops the transaction, and nothing changes.
DO $$
DECLARE
  r text;
  n int;
BEGIN
  FOREACH r IN ARRAY ARRAY['scout_app', 'scout_worker', 'scout_explorer', 'scout_readonly'] LOOP
    IF has_schema_privilege(r, 'legacy', 'USAGE') THEN
      RAISE EXCEPTION 'CHECK FAILED: the role % can use the schema legacy.', r;
    END IF;
  END LOOP;
  SELECT count(*) INTO n
    FROM pg_class c JOIN pg_namespace s ON s.oid = c.relnamespace
   WHERE s.nspname = 'legacy' AND c.relkind IN ('r', 'S', 'v', 'm', 'p')
     AND pg_get_userbyid(c.relowner) <> 'scout_owner';
  IF n > 0 THEN
    RAISE EXCEPTION 'CHECK FAILED: % objects in legacy have an owner other than scout_owner.', n;
  END IF;
  SELECT count(*) INTO n
    FROM pg_class c JOIN pg_namespace s ON s.oid = c.relnamespace
   WHERE s.nspname = 'public' AND c.relkind IN ('r', 'p')
     AND c.relname NOT IN ('spatial_ref_sys')
     AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype = 'e');
  IF n > 0 THEN
    RAISE EXCEPTION 'CHECK FAILED: % old tables stay in public of scoutguide. Restore only the named tables.', n;
  END IF;
  RAISE NOTICE 'CHECK OK: the schema legacy holds the old tables. Only scout_owner can read it.';
END $$;

SELECT 'legacy.' || c.relname AS legacy_table, c.reltuples::bigint AS estimated_rows
  FROM pg_class c JOIN pg_namespace s ON s.oid = c.relnamespace
 WHERE s.nspname = 'legacy' AND c.relkind = 'r'
 ORDER BY 1;

COMMIT;

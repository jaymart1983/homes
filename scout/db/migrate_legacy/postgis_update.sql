-- Work package P0-05. Database cutover, PLAN.md section 12.2 step 7.
--
-- Run this file as the cluster superuser in each database that has PostGIS, after the db
-- service runs the image postgis/postgis:16-3.6. The file updates each PostGIS extension to the
-- default version of the new image. Then it checks postgis_full_version().
-- A database with no PostGIS extension gets no change.
--
-- Usage: psql -X -v ON_ERROR_STOP=1 -d <database> -f postgis_update.sql
\set ON_ERROR_STOP on

DO $$
DECLARE
  e record;
  v text;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'postgis') THEN
    RAISE NOTICE 'The database % has no PostGIS extension. No change.', current_database();
    RETURN;
  END IF;
  -- postgis first. The other PostGIS extensions depend on it.
  FOR e IN
    SELECT extname FROM pg_extension
     WHERE extname IN ('postgis', 'postgis_raster', 'postgis_sfcgal', 'postgis_topology', 'postgis_tiger_geocoder')
     ORDER BY extname <> 'postgis', extname
  LOOP
    EXECUTE format('ALTER EXTENSION %I UPDATE', e.extname);
  END LOOP;

  FOR e IN
    SELECT x.extname, x.extversion, a.default_version
      FROM pg_extension x JOIN pg_available_extensions a ON a.name = x.extname
     WHERE x.extname LIKE 'postgis%'
  LOOP
    IF e.extversion <> e.default_version THEN
      RAISE EXCEPTION 'CHECK FAILED: the extension % has version % in %. The image has version %.',
        e.extname, e.extversion, current_database(), e.default_version;
    END IF;
  END LOOP;

  EXECUTE 'SELECT public.postgis_full_version()' INTO v;
  IF v ILIKE '%need upgrade%' OR v ILIKE '%procs from%' THEN
    RAISE EXCEPTION 'CHECK FAILED: postgis_full_version() in % reports an incomplete upgrade: %', current_database(), v;
  END IF;
  RAISE NOTICE 'CHECK OK: PostGIS in % is up to date: %', current_database(), v;
END $$;

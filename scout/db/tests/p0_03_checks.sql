-- Database checks of work package P0-03 (PLAN.md section 13.2).
-- scout/ops/ci/migrations.sh runs each file in scout/db/tests/ after the last migration, as the superuser.
-- Each check raises an error on a failure. The file rolls back each test row at the end.
\set ON_ERROR_STOP on
BEGIN;

-- Helper: run a statement and fail if the statement does not fail.
CREATE FUNCTION pg_temp.expect_error(p_sql text, p_label text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  BEGIN
    EXECUTE p_sql;
  EXCEPTION WHEN OTHERS THEN
    RETURN;
  END;
  RAISE EXCEPTION 'Check failed: % (the statement did not fail)', p_label;
END $$;
GRANT EXECUTE ON FUNCTION pg_temp.expect_error(text, text) TO PUBLIC;

-- 1. Each P0-03 table exists.
DO $$
DECLARE
  t text;
  missing text[] := '{}';
BEGIN
  FOREACH t IN ARRAY ARRAY[
    'auth.app_user', 'auth.recovery_code', 'auth.session', 'auth.login_attempt',
    'auth.oauth_client', 'auth.oauth_code', 'auth.oauth_token', 'auth.secret',
    'core.source', 'jobs.run', 'raw.record', 'jobs.request_log', 'ops.audit_log', 'ops.mcp_call',
    'core.area', 'core.area_external_id', 'core.listing', 'core.listing_event',
    'core.place', 'core.place_category', 'core.event', 'core.news_item', 'core.note',
    'core.ref_layer', 'core.ref_feature', 'core.metric_def', 'core.market_stat', 'core.area_metric',
    'ops.change_set', 'ops.review_item', 'core.submission', 'core.submission_item',
    'jobs.provider', 'jobs.schedule', 'ops.notification', 'ops.push_subscription', 'ops.outbox',
    'ops.setting', 'ops.backup_log', 'ops.home_ip_log', 'ops.geocode_cache', 'ops.table_meta', 'ops.ai_usage',
    'jobs.procrastinate_workers', 'jobs.procrastinate_jobs', 'jobs.procrastinate_periodic_defers',
    'jobs.procrastinate_events'] LOOP
    IF to_regclass(t) IS NULL THEN
      missing := missing || t;
    END IF;
  END LOOP;
  IF cardinality(missing) > 0 THEN
    RAISE EXCEPTION 'Check failed: these tables do not exist: %', missing;
  END IF;
END $$;

-- 2. Column rules of section 4.4 and of subsystem-shared-chat.md 5.3.
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM information_schema.columns
             WHERE table_schema = 'core' AND table_name = 'note' AND column_name IN ('body', 'url')) THEN
    RAISE EXCEPTION 'Check failed: core.note has a body column or a url column.';
  END IF;
  IF EXISTS (SELECT 1 FROM information_schema.columns
             WHERE table_schema = 'ops' AND table_name = 'mcp_call'
               AND column_name NOT IN ('id', 'at', 'user_id', 'oauth_client_id', 'client_kind', 'endpoint',
                                       'tool', 'status', 'error_code', 'duration_ms', 'result_bytes', 'result_rows')) THEN
    RAISE EXCEPTION 'Check failed: ops.mcp_call has a column that is not in the approved list (no free-text argument column).';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                 WHERE table_schema = 'ops' AND table_name = 'audit_log' AND column_name = 'change_set_id') THEN
    RAISE EXCEPTION 'Check failed: ops.audit_log has no change_set_id column.';
  END IF;
  IF (SELECT is_generated FROM information_schema.columns
      WHERE table_schema = 'core' AND table_name = 'place' AND column_name = 'status') <> 'ALWAYS' THEN
    RAISE EXCEPTION 'Check failed: core.place.status is not a generated column.';
  END IF;
END $$;

-- 3. Role settings and the schema auth.
DO $$
DECLARE
  cfg text[];
BEGIN
  SELECT s.setconfig INTO cfg FROM pg_db_role_setting s
    JOIN pg_roles r ON r.oid = s.setrole
    JOIN pg_database d ON d.oid = s.setdatabase
   WHERE r.rolname = 'scout_readonly' AND d.datname = current_database();
  IF NOT ('statement_timeout=5s' = ANY (cfg)) OR NOT ('default_transaction_read_only=on' = ANY (cfg)) THEN
    RAISE EXCEPTION 'Check failed: scout_readonly has no 5 s statement time limit or no read-only default (%).', cfg;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname LIKE 'scout\_%' AND (rolsuper OR rolbypassrls OR rolcreaterole)) THEN
    RAISE EXCEPTION 'Check failed: a scout role is a superuser, can bypass RLS or can create roles.';
  END IF;
END $$;

SET ROLE scout_explorer;
SELECT pg_temp.expect_error('SELECT 1 FROM auth.app_user', 'scout_explorer reads auth.app_user');
SELECT pg_temp.expect_error('SELECT p256dh FROM ops.push_subscription', 'scout_explorer reads the push keys');
SELECT pg_temp.expect_error('UPDATE raw.record SET is_current = false', 'scout_explorer changes raw.record');
SELECT pg_temp.expect_error('DELETE FROM ops.audit_log', 'scout_explorer deletes audit rows');
SELECT count(device_label) FROM ops.push_subscription;
SELECT count(*) FROM core.listing;
RESET ROLE;

SET ROLE scout_readonly;
SELECT pg_temp.expect_error('SELECT 1 FROM auth.app_user', 'scout_readonly reads auth.app_user');
SELECT pg_temp.expect_error('SELECT 1 FROM raw.record', 'scout_readonly reads raw.record');
SELECT pg_temp.expect_error('SELECT 1 FROM ops.push_subscription', 'scout_readonly reads ops.push_subscription');
SELECT pg_temp.expect_error('SELECT 1 FROM ops.setting', 'scout_readonly reads ops.setting');
SELECT pg_temp.expect_error('SELECT 1 FROM core.submission', 'scout_readonly reads core.submission');
SELECT pg_temp.expect_error('SELECT 1 FROM jobs.procrastinate_jobs', 'scout_readonly reads the Procrastinate tables');
SELECT count(*) FROM core.listing, jobs.run, ops.audit_log, ops.mcp_call;
RESET ROLE;

SET ROLE scout_worker;
SELECT pg_temp.expect_error('SELECT 1 FROM auth.app_user', 'scout_worker reads auth.app_user');
RESET ROLE;

-- 4. Test rows.
INSERT INTO auth.app_user (username, display_name, role) VALUES ('p003-test', 'Test person', 'member');

INSERT INTO core.area (slug, name, kind, region, geom, source_id, created_by, updated_by)
SELECT 'p003-test-area', 'Test area', 'custom', 'utah',
       ST_Multi(ST_GeomFromText('POLYGON((-111.9 40.7,-111.8 40.7,-111.8 40.8,-111.9 40.8,-111.9 40.7))', 4326))::geography,
       id, 'migration:test', 'migration:test'
  FROM core.source WHERE slug = 'user';

DO $$
BEGIN
  IF NOT (SELECT ST_Covers(geom, label_point) FROM core.area WHERE slug = 'p003-test-area') THEN
    RAISE EXCEPTION 'Check failed: core.area.label_point is not inside the polygon.';
  END IF;
END $$;

-- 5. core.place.status: the 7 fixture cases of subsystem-area-intel.md AI-1, and geom_m.
CREATE TEMP TABLE status_case (name text, s_user text, s_osm text, s_ov text, fsq date, expected text);
INSERT INTO status_case VALUES
  ('user closed over Overture open', 'closed', NULL,   'open',               NULL, 'closed'),
  ('OSM closed over Overture open',  NULL,     'closed', 'open',             NULL, 'closed'),
  ('Overture permanently_closed',    NULL,     NULL,   'permanently_closed', NULL, 'closed'),
  ('temporarily_closed gives open',  NULL,     NULL,   'temporarily_closed', NULL, 'open'),
  ('gone with OSM open gives open',  NULL,     'open', 'gone',               NULL, 'open'),
  ('gone alone gives unknown',       NULL,     NULL,   'gone',               NULL, 'unknown'),
  ('no votes gives unknown',         NULL,     NULL,   NULL,                 NULL, 'unknown');

INSERT INTO core.place (category, name, geom, status_user, status_user_by, status_osm, status_overture,
                        fsq_date_closed, source_id, created_by, updated_by)
SELECT 'restaurant', 'p003 ' || c.name, ST_SetSRID(ST_MakePoint(-111.89, 40.76), 4326)::geography,
       c.s_user, CASE WHEN c.s_user IS NOT NULL THEN 'user:1' END, c.s_osm, c.s_ov, c.fsq,
       s.id, 'migration:test', 'migration:test'
  FROM status_case c CROSS JOIN core.source s WHERE s.slug = 'user';

DO $$
DECLARE
  bad text;
BEGIN
  SELECT string_agg(c.name || ' gave ' || p.status, '; ') INTO bad
    FROM status_case c JOIN core.place p ON p.name = 'p003 ' || c.name
   WHERE p.status <> c.expected;
  IF bad IS NOT NULL THEN
    RAISE EXCEPTION 'Check failed: core.place.status: %', bad;
  END IF;
  IF EXISTS (SELECT 1 FROM core.place WHERE name LIKE 'p003 %' AND (geom_m IS NULL OR ST_SRID(geom_m) <> 5070)) THEN
    RAISE EXCEPTION 'Check failed: core.place.geom_m is not filled for an inserted place.';
  END IF;
END $$;

-- 6. Marks: rating on a listing only, and the target must exist.
INSERT INTO core.listing (address_line, address_key, geom, status, source_id, created_by, updated_by)
SELECT '1 Test St', '1 test st|84101', ST_SetSRID(ST_MakePoint(-111.89, 40.76), 4326)::geography, 'unknown',
       id, 'migration:test', 'migration:test'
  FROM core.source WHERE slug = 'legacy-redfin';

INSERT INTO core.note (entity_type, entity_id, author_user_id, via, rating, is_favorite)
SELECT 'listing', (SELECT id FROM core.listing WHERE address_key = '1 test st|84101'), id, 'ui', 4, true
  FROM auth.app_user WHERE username = 'p003-test';

SELECT pg_temp.expect_error(format(
  'INSERT INTO core.note (entity_type, entity_id, author_user_id, via, rating) VALUES (%L, %s, %s, %L, 3)',
  'place', (SELECT min(id) FROM core.place WHERE name LIKE 'p003 %'),
  (SELECT id FROM auth.app_user WHERE username = 'p003-test'), 'ui'), 'a rating mark on a place');
SELECT pg_temp.expect_error(format(
  'INSERT INTO core.note (entity_type, entity_id, author_user_id, via, is_favorite) VALUES (%L, %s, %s, %L, true)',
  'listing', -1, (SELECT id FROM auth.app_user WHERE username = 'p003-test'), 'ui'), 'a mark on a listing that does not exist');

-- 7. Submissions: sources with https only, 10 or fewer.
INSERT INTO core.submission (author_user_id, client, untrusted_text, sources)
SELECT id, 'gemini', 'The school near the park is very good.',
       '[{"url": "https://example.org/a", "title": "A", "accessed": "2026-11-14"}]'
  FROM auth.app_user WHERE username = 'p003-test';
SELECT pg_temp.expect_error(format(
  'INSERT INTO core.submission (author_user_id, client, untrusted_text, sources) VALUES (%s, %L, %L, %L)',
  (SELECT id FROM auth.app_user WHERE username = 'p003-test'), 'claude', 'x',
  '[{"url": "http://example.org/a"}]'), 'a source with an http URL');
SELECT pg_temp.expect_error(format(
  'INSERT INTO core.submission (author_user_id, client, untrusted_text, sources) VALUES (%s, %L, %L, %L)',
  (SELECT id FROM auth.app_user WHERE username = 'p003-test'), 'claude', 'x',
  '[{"title": "no url"}]'), 'a source with no URL');
SELECT pg_temp.expect_error(format(
  'INSERT INTO core.submission (author_user_id, client, untrusted_text, sources) VALUES (%s, %L, %L, %L)',
  (SELECT id FROM auth.app_user WHERE username = 'p003-test'), 'claude', 'x',
  (SELECT jsonb_agg(jsonb_build_object('url', 'https://example.org/' || g)) FROM generate_series(1, 11) g)),
  'a submission with 11 sources');
SELECT pg_temp.expect_error(format(
  'INSERT INTO core.submission (author_user_id, client, untrusted_text) VALUES (%s, %L, %L)',
  (SELECT id FROM auth.app_user WHERE username = 'p003-test'), 'claude', repeat('x', 4001)),
  'a submission text with 4,001 characters');

-- 8. The audit log stores no value of a table that scout_readonly cannot read.
SELECT pg_temp.expect_error(
  $q$INSERT INTO ops.audit_log (actor, channel, table_name, row_id, action, field, old_value, new_value)
     VALUES ('user:1', 'ui', 'auth.app_user', '1', 'update', 'pw_hash', '"a"', '"b"')$q$,
  'an audit row with a value of auth.app_user');
DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['ops.push_subscription', 'ops.setting', 'core.submission',
                           'core.submission_item', 'raw.record'] LOOP
    PERFORM pg_temp.expect_error(format(
      $q$INSERT INTO ops.audit_log (actor, channel, table_name, row_id, action, field, old_value, new_value)
         VALUES ('user:1', 'ui', %L, '1', 'update', 'secret', NULL, '"b"')$q$, t),
      'an audit row with a value of ' || t);
  END LOOP;
END $$;
-- A row without a value is allowed for these tables. A row with a value is allowed for other tables.
INSERT INTO ops.audit_log (actor, channel, table_name, row_id, action, field)
  VALUES ('user:1', 'ui', 'ops.push_subscription', '1', 'delete', NULL);
INSERT INTO ops.audit_log (actor, channel, table_name, row_id, action, field, old_value, new_value)
  VALUES ('user:1', 'ui', 'ops.settings_extra', '1', 'update', 'x', '"a"', '"b"'),
         ('user:1', 'ui', 'core.submission_note', '1', 'update', 'x', '"a"', '"b"'),
         ('user:1', 'ui', 'core.listing', '1', 'update', 'price', '1', '2');

-- 9. Procrastinate: objects in the schema jobs, function search_path, and a defer as scout_app.
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE c.relname LIKE 'procrastinate\_%' AND n.nspname <> 'jobs') THEN
    RAISE EXCEPTION 'Check failed: a Procrastinate relation is outside the schema jobs.';
  END IF;
  IF EXISTS (SELECT 1 FROM pg_proc p WHERE p.proname LIKE 'procrastinate\_%'
               AND (p.pronamespace <> 'jobs'::regnamespace
                    OR NOT ('search_path=jobs, public' = ANY (coalesce(p.proconfig, '{}'))))) THEN
    RAISE EXCEPTION 'Check failed: a Procrastinate function is outside the schema jobs or has no search_path setting.';
  END IF;
END $$;

SET ROLE scout_app;
SET LOCAL search_path TO public, jobs;
SELECT procrastinate_defer_jobs_v1(ARRAY[
  ROW('default', 'p003.test', 0, NULL, NULL, '{}'::jsonb, NULL)::procrastinate_job_to_defer_v1]);
RESET search_path;
RESET ROLE;
DO $$
BEGIN
  IF (SELECT count(*) FROM jobs.procrastinate_events e JOIN jobs.procrastinate_jobs j ON j.id = e.job_id
       WHERE j.task_name = 'p003.test' AND e.type = 'deferred') <> 1 THEN
    RAISE EXCEPTION 'Check failed: the defer as scout_app did not write one deferred event.';
  END IF;
END $$;

SET ROLE scout_worker;
SET LOCAL search_path TO public, jobs;
SELECT id FROM procrastinate_fetch_job_v2(ARRAY['default']::varchar[], (SELECT worker_id FROM procrastinate_register_worker_v1()));
RESET search_path;
RESET ROLE;

ROLLBACK;
\echo 'P0-03 database checks passed.'

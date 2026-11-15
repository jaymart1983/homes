-- Database checks of work package CH-0 (PLAN.md section 13.4, subsystem-shared-chat.md sections 5.2 and 5.3).
-- scout/ops/ci/migrations.sh runs each file in scout/db/tests/ after the last migration, as the superuser.
-- Each check raises an error on a failure. The file rolls back each test row at the end.
\set ON_ERROR_STOP on
BEGIN;

-- Run p_sql. The statement must fail. If p_hint is not null, the error hint must be equal to p_hint.
CREATE FUNCTION pg_temp.ch0_expect_error(p_sql text, p_label text, p_hint text DEFAULT NULL)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE
  got_hint text;
BEGIN
  BEGIN
    EXECUTE p_sql;
  EXCEPTION WHEN OTHERS THEN
    GET STACKED DIAGNOSTICS got_hint = PG_EXCEPTION_HINT;
    IF p_hint IS NOT NULL AND got_hint IS DISTINCT FROM p_hint THEN
      RAISE EXCEPTION 'Check failed: % (the hint is "%", not "%")', p_label, got_hint, p_hint;
    END IF;
    RETURN;
  END;
  RAISE EXCEPTION 'Check failed: % (the statement did not fail)', p_label;
END $$;

-- 1. The tables and the person view exist.
DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['core.note_topic', 'core.scouting_note', 'core.scouting_note_link', 'core.plan_person'] LOOP
    IF to_regclass(t) IS NULL THEN
      RAISE EXCEPTION 'Check failed: % does not exist.', t;
    END IF;
  END LOOP;
END $$;

-- 2. core.note has no body column and no url column (subsystem-shared-chat.md 5.3).
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM information_schema.columns
             WHERE table_schema = 'core' AND table_name = 'note' AND column_name IN ('body', 'url')) THEN
    RAISE EXCEPTION 'Check failed: core.note has a body column or a url column.';
  END IF;
END $$;

-- 3. core.scouting_note has no source_message_id and no thread_id. Work package CH-1 adds them.
--    After the CH-1 migration (core.chat_message exists), scout/db/tests/ch_1_chat.sql checks them.
DO $$
BEGIN
  IF to_regclass('core.chat_message') IS NULL
     AND EXISTS (SELECT 1 FROM information_schema.columns
                 WHERE table_schema = 'core' AND table_name = 'scouting_note'
                   AND column_name IN ('source_message_id', 'thread_id')) THEN
    RAISE EXCEPTION 'Check failed: core.scouting_note has a CH-1 column.';
  END IF;
END $$;

-- 4. The 20 topic keys of subsystem-shared-chat.md 5.2 exist.
DO $$
DECLARE
  n int;
BEGIN
  SELECT count(*) INTO n FROM core.note_topic WHERE key IN (
    'schools', 'commute', 'safety', 'noise', 'price', 'taxes', 'hoa', 'walkability', 'food_drink', 'outdoors',
    'transit', 'healthcare', 'shopping', 'weather', 'neighbors', 'house_layout', 'house_condition', 'yard',
    'views', 'other');
  IF n <> 20 THEN
    RAISE EXCEPTION 'Check failed: % of the 20 topic keys exist.', n;
  END IF;
END $$;

-- Test rows. They are rolled back at the end.
INSERT INTO auth.app_user (username, display_name, role) VALUES
  ('ch0-a', 'Jason', 'admin'), ('ch0-b', 'Anna', 'member'), ('ch0-agent', 'Agent', 'agent');
INSERT INTO core.source (slug, name, kind) VALUES ('ch0-test', 'CH-0 test rows', 'import');
INSERT INTO core.area (slug, name, kind, region, geom, source_id, created_by, updated_by)
SELECT 'ch0-area', 'CH-0 Test Area', 'city', 'utah',
       ST_Multi(ST_MakeEnvelope(-111.90, 40.60, -111.80, 40.70, 4326))::geography, id, 'test', 'test'
  FROM core.source WHERE slug = 'ch0-test';
INSERT INTO core.listing (address_line, address_key, geom, status, source_id, created_by, updated_by)
SELECT '1 Ch0 Test St', '1 ch0 test st', ST_SetSRID(ST_MakePoint(-111.85, 40.65), 4326)::geography, 'active',
       id, 'test', 'test'
  FROM core.source WHERE slug = 'ch0-test';

CREATE TEMP TABLE ch0_ids AS
SELECT (SELECT id FROM auth.app_user WHERE username = 'ch0-a') AS a,
       (SELECT id FROM auth.app_user WHERE username = 'ch0-b') AS b,
       (SELECT id FROM auth.app_user WHERE username = 'ch0-agent') AS agent,
       (SELECT id FROM core.area WHERE slug = 'ch0-area') AS area,
       (SELECT id FROM core.listing WHERE address_key = '1 ch0 test st') AS listing;
GRANT SELECT ON ch0_ids TO scout_app, scout_worker, scout_readonly;

-- 5. The person view lists the two persons and not the agent user.
DO $$
DECLARE
  ids ch0_ids;
BEGIN
  SELECT * INTO ids FROM ch0_ids;
  IF NOT EXISTS (SELECT 1 FROM core.plan_person WHERE id = ids.a AND display_name = 'Jason')
     OR NOT EXISTS (SELECT 1 FROM core.plan_person WHERE id = ids.b)
     OR EXISTS (SELECT 1 FROM core.plan_person WHERE id = ids.agent) THEN
    RAISE EXCEPTION 'Check failed: core.plan_person must list each admin and member, and no agent.';
  END IF;
END $$;

-- The checks below run as scout_app, so they also prove the grants of the app role.
SET LOCAL ROLE scout_app;

-- 6. The topic trigger refuses an unknown topic.
SELECT pg_temp.ch0_expect_error(format(
  $s$INSERT INTO core.scouting_note (author_user_id, client, origin, title, topics)
     VALUES (%s, 'ui', 'typed', 'Unknown topic', '{schools,no_such_topic}')$s$, (SELECT a FROM ch0_ids)),
  'an unknown topic is refused', 'unknown_topic');

-- 7. A known topic is accepted. The link trigger accepts an existing record and refuses a missing record.
INSERT INTO core.scouting_note (author_user_id, client, origin, title, topics)
SELECT a, 'ui', 'typed', 'CH-0 base note', '{schools}' FROM ch0_ids;
CREATE TEMP TABLE ch0_note AS SELECT max(id) AS id FROM core.scouting_note;
INSERT INTO core.scouting_note_link (note_id, entity_type, entity_id)
SELECT (SELECT id FROM ch0_note), 'listing', listing FROM ch0_ids;
INSERT INTO core.scouting_note_link (note_id, entity_type, entity_id)
SELECT (SELECT id FROM ch0_note), 'area', area FROM ch0_ids;
SELECT pg_temp.ch0_expect_error(format(
  $s$INSERT INTO core.scouting_note_link (note_id, entity_type, entity_id) VALUES (%s, 'listing', -1)$s$,
  (SELECT id FROM ch0_note)), 'a link to a missing listing is refused', 'link_not_found');
SELECT pg_temp.ch0_expect_error(format(
  $s$INSERT INTO core.scouting_note_link (note_id, entity_type, entity_id) VALUES (%s, 'place', -1)$s$,
  (SELECT id FROM ch0_note)), 'a link to a missing place is refused', 'link_not_found');
SELECT pg_temp.ch0_expect_error(format(
  $s$INSERT INTO core.scouting_note_link (note_id, entity_type, entity_id) VALUES (%s, 'event', -1)$s$,
  (SELECT id FROM ch0_note)), 'a link to a missing event is refused', 'link_not_found');
SELECT pg_temp.ch0_expect_error(format(
  $s$INSERT INTO core.scouting_note_link (note_id, entity_type, entity_id) VALUES (%s, 'area', -1)$s$,
  (SELECT id FROM ch0_note)), 'a link to a missing area is refused', 'link_not_found');
SELECT pg_temp.ch0_expect_error(format(
  $s$INSERT INTO core.scouting_note_link (note_id, entity_type, entity_id) VALUES (%s, 'news_item', 1)$s$,
  (SELECT id FROM ch0_note)), 'a link to an unknown record type is refused');

-- 8. A replace by a different author is refused. A replace by the author marks the old note superseded.
SELECT pg_temp.ch0_expect_error(format(
  $s$INSERT INTO core.scouting_note (author_user_id, client, origin, title, replaces_note_id)
     VALUES (%s, 'gemini', 'ai_saved', 'Replace by B', %s)$s$, (SELECT b FROM ch0_ids), (SELECT id FROM ch0_note)),
  'a replace by a different author is refused', 'not_author');
INSERT INTO core.scouting_note (author_user_id, client, origin, title, replaces_note_id)
SELECT a, 'ui', 'typed', 'CH-0 base note, new view', (SELECT id FROM ch0_note) FROM ch0_ids;
DO $$
BEGIN
  IF (SELECT status FROM core.scouting_note WHERE id = (SELECT id FROM ch0_note)) <> 'superseded' THEN
    RAISE EXCEPTION 'Check failed: a replace must mark the old note superseded.';
  END IF;
END $$;
SELECT pg_temp.ch0_expect_error(format(
  $s$INSERT INTO core.scouting_note (author_user_id, client, origin, title, replaces_note_id)
     VALUES (%s, 'ui', 'typed', 'Second replace', %s)$s$, (SELECT a FROM ch0_ids), (SELECT id FROM ch0_note)),
  'a replace of a superseded note is refused', 'not_active');

-- 9. A pinned_message note without pinned_text is refused. A typed note with pinned_text is refused.
SELECT pg_temp.ch0_expect_error(format(
  $s$INSERT INTO core.scouting_note (author_user_id, client, origin, title)
     VALUES (%s, 'scout_chat', 'pinned_message', 'Pin without text')$s$, (SELECT a FROM ch0_ids)),
  'a pinned_message note without pinned_text is refused');
SELECT pg_temp.ch0_expect_error(format(
  $s$INSERT INTO core.scouting_note (author_user_id, client, origin, title, pinned_text)
     VALUES (%s, 'ui', 'typed', 'Typed with pin text', 'x')$s$, (SELECT a FROM ch0_ids)),
  'a typed note with pinned_text is refused');
INSERT INTO core.scouting_note (author_user_id, client, origin, title, pinned_text)
SELECT a, 'scout_chat', 'pinned_message', 'A pinned reply', 'The full reply text.' FROM ch0_ids;

-- 10. The client key: mcp_other is accepted. A key with capitals or spaces is refused.
INSERT INTO core.scouting_note (author_user_id, client, origin, title)
SELECT b, 'mcp_other', 'ai_saved', 'From a later MCP client' FROM ch0_ids;
SELECT pg_temp.ch0_expect_error(format(
  $s$INSERT INTO core.scouting_note (author_user_id, client, origin, title)
     VALUES (%s, 'Bad Client', 'ai_saved', 'Bad client key')$s$, (SELECT b FROM ch0_ids)),
  'a bad client key is refused');

-- 11. The note kinds session_summary and feedback exist (PLAN.md CH-0 delta). An unknown kind is refused.
INSERT INTO core.scouting_note (author_user_id, client, origin, kind, title, body)
SELECT b, 'gemini', 'ai_saved', 'session_summary', 'Conversation summary', repeat('s ', 2000) FROM ch0_ids;
INSERT INTO core.scouting_note (author_user_id, client, origin, kind, title)
SELECT b, 'gemini', 'ai_saved', 'feedback', 'The photo finding was wrong' FROM ch0_ids;
SELECT pg_temp.ch0_expect_error(format(
  $s$INSERT INTO core.scouting_note (author_user_id, client, origin, kind, title)
     VALUES (%s, 'ui', 'typed', 'rumor', 'Unknown kind')$s$, (SELECT a FROM ch0_ids)),
  'an unknown kind is refused');
SELECT pg_temp.ch0_expect_error(format(
  $s$INSERT INTO core.scouting_note (author_user_id, client, origin, title, body)
     VALUES (%s, 'ui', 'typed', 'Long body', repeat('b', 1001))$s$, (SELECT a FROM ch0_ids)),
  'a body over 1,000 characters is refused for an opinion note');
-- A session_summary note must have origin ai_saved. A typed or pinned summary is refused.
SELECT pg_temp.ch0_expect_error(format(
  $s$INSERT INTO core.scouting_note (author_user_id, client, origin, kind, title)
     VALUES (%s, 'ui', 'typed', 'session_summary', 'Typed summary')$s$, (SELECT a FROM ch0_ids)),
  'a typed session_summary note is refused');
SELECT pg_temp.ch0_expect_error(format(
  $s$INSERT INTO core.scouting_note (author_user_id, client, origin, kind, title, pinned_text)
     VALUES (%s, 'scout_chat', 'pinned_message', 'session_summary', 'Pinned summary', 'x')$s$,
  (SELECT a FROM ch0_ids)),
  'a pinned session_summary note is refused');

-- 12. Link limit: 12 links for each note. Link 13 is refused.
INSERT INTO core.listing (address_line, address_key, geom, status, source_id, created_by, updated_by)
SELECT g || ' Ch0 Link St', g || ' ch0 link st', ST_SetSRID(ST_MakePoint(-111.85, 40.65), 4326)::geography,
       'active', (SELECT id FROM core.source WHERE slug = 'ch0-test'), 'test', 'test'
  FROM generate_series(1, 13) g;
INSERT INTO core.scouting_note (author_user_id, client, origin, title)
SELECT a, 'ui', 'typed', 'Many links' FROM ch0_ids;
CREATE TEMP TABLE ch0_many AS SELECT max(id) AS id FROM core.scouting_note;
INSERT INTO core.scouting_note_link (note_id, entity_type, entity_id)
SELECT (SELECT m.id FROM ch0_many m), 'listing', l.id FROM core.listing l
 WHERE l.address_key LIKE '% ch0 link st' ORDER BY l.id LIMIT 12;
SELECT pg_temp.ch0_expect_error(format(
  $s$INSERT INTO core.scouting_note_link (note_id, entity_type, entity_id)
     SELECT %s, 'listing', max(id) FROM core.listing WHERE address_key LIKE '%% ch0 link st'$s$,
  (SELECT id FROM ch0_many)), 'link 13 of a note is refused', 'too_many_links');

-- 13. Daily limits. Person B has 3 AI-saved notes so far (mcp_other, the session summary and the feedback).
--     The session summary does not count. AI-saved note 21 of a day is refused.
INSERT INTO core.scouting_note (author_user_id, client, origin, title)
SELECT b, 'gemini', 'ai_saved', 'AI note ' || g FROM ch0_ids, generate_series(1, 18) g;
DO $$
BEGIN
  IF (SELECT count(*) FROM core.scouting_note
       WHERE author_user_id = (SELECT b FROM ch0_ids) AND origin = 'ai_saved' AND kind <> 'session_summary') <> 20 THEN
    RAISE EXCEPTION 'Check failed: person B must have 20 AI-saved notes before the limit check.';
  END IF;
END $$;
SELECT pg_temp.ch0_expect_error(format(
  $s$INSERT INTO core.scouting_note (author_user_id, client, origin, title)
     VALUES (%s, 'claude', 'ai_saved', 'AI note 21')$s$, (SELECT b FROM ch0_ids)),
  'AI-saved note 21 of a day is refused', 'daily_limit');
-- A typed note and a pin as note 21 and 22 of the day are accepted.
INSERT INTO core.scouting_note (author_user_id, client, origin, title)
SELECT b, 'ui', 'typed', 'Typed note 21' FROM ch0_ids;
INSERT INTO core.scouting_note (author_user_id, client, origin, title, pinned_text)
SELECT b, 'scout_chat', 'pinned_message', 'Pin 22', 'Reply text' FROM ch0_ids;
-- Typed or pinned note 101 is refused. Person B has 2 typed and pinned notes so far.
INSERT INTO core.scouting_note (author_user_id, client, origin, title)
SELECT b, 'ui', 'typed', 'Typed ' || g FROM ch0_ids, generate_series(1, 98) g;
SELECT pg_temp.ch0_expect_error(format(
  $s$INSERT INTO core.scouting_note (author_user_id, client, origin, title, pinned_text)
     VALUES (%s, 'scout_chat', 'pinned_message', 'Pin 101', 'x')$s$, (SELECT b FROM ch0_ids)),
  'typed or pinned note 101 of a day is refused', 'daily_limit');
-- A note of yesterday does not count.
RESET ROLE;
UPDATE core.scouting_note SET created_at = now() - interval '2 days'
 WHERE id = (SELECT max(id) FROM core.scouting_note WHERE author_user_id = (SELECT b FROM ch0_ids) AND origin = 'typed');
SET LOCAL ROLE scout_app;
INSERT INTO core.scouting_note (author_user_id, client, origin, title)
SELECT b, 'ui', 'typed', 'Typed after the move' FROM ch0_ids;

-- 14. The author, the client, the origin and the replaced note cannot change.
SELECT pg_temp.ch0_expect_error(format(
  $s$UPDATE core.scouting_note SET author_user_id = %s WHERE id = %s$s$,
  (SELECT b FROM ch0_ids), (SELECT id FROM ch0_many)), 'a change of the author is refused', 'immutable');
SELECT pg_temp.ch0_expect_error(format(
  $s$UPDATE core.scouting_note SET origin = 'ai_saved' WHERE id = %s$s$, (SELECT id FROM ch0_many)),
  'a change of the origin is refused', 'immutable');

-- 15. Archive sets archived_at. A restore clears it.
UPDATE core.scouting_note SET status = 'archived', archived_by = 'user:1' WHERE id = (SELECT id FROM ch0_many);
DO $$
BEGIN
  IF (SELECT archived_at FROM core.scouting_note WHERE id = (SELECT id FROM ch0_many)) IS NULL THEN
    RAISE EXCEPTION 'Check failed: an archive must set archived_at.';
  END IF;
END $$;
UPDATE core.scouting_note SET status = 'active' WHERE id = (SELECT id FROM ch0_many);
DO $$
BEGIN
  IF (SELECT archived_at IS NOT NULL OR archived_by IS NOT NULL FROM core.scouting_note
       WHERE id = (SELECT id FROM ch0_many)) THEN
    RAISE EXCEPTION 'Check failed: a restore must clear archived_at and archived_by.';
  END IF;
END $$;

-- 16. The full-text column finds the subject name.
DO $$
BEGIN
  INSERT INTO core.scouting_note (author_user_id, client, origin, title, subject_kind, subject_name)
  SELECT a, 'ui', 'typed', 'Good school', 'school', 'Oakwood Elementary' FROM ch0_ids;
  IF NOT EXISTS (SELECT 1 FROM core.scouting_note WHERE search @@ plainto_tsquery('english', 'oakwood')) THEN
    RAISE EXCEPTION 'Check failed: the search column must contain the subject name.';
  END IF;
END $$;

-- 17. scout_worker can read the person view and write notes. scout_readonly can read notes and cannot write.
RESET ROLE;
SET LOCAL ROLE scout_worker;
DO $$
BEGIN
  PERFORM count(*) FROM core.plan_person;
  INSERT INTO core.scouting_note (author_user_id, client, origin, kind, title)
  SELECT a, 'claude', 'ai_saved', 'session_summary', 'Worker summary' FROM ch0_ids;
END $$;
RESET ROLE;
SET LOCAL ROLE scout_readonly;
DO $$
BEGIN
  PERFORM count(*) FROM core.scouting_note;
  PERFORM count(*) FROM core.scouting_note_link;
  PERFORM count(*) FROM core.note_topic;
END $$;
SELECT pg_temp.ch0_expect_error(format(
  $s$INSERT INTO core.scouting_note (author_user_id, client, origin, title) VALUES (%s, 'ui', 'typed', 'x')$s$,
  (SELECT a FROM ch0_ids)), 'scout_readonly cannot write a note');
SELECT pg_temp.ch0_expect_error('SELECT count(*) FROM core.plan_person', 'scout_readonly cannot read the person view');
RESET ROLE;

\echo CH-0 database checks passed.
ROLLBACK;

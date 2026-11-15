-- Database checks of work package CH-1 (PLAN.md section 13.7 row CH-1, subsystem-shared-chat.md 5.1 and 11).
-- scout/ops/ci/migrations.sh runs each file in scout/db/tests/ after the last migration, as the superuser.
-- Each check raises an error on a failure. The file rolls back each test row at the end.
\set ON_ERROR_STOP on
BEGIN;

-- Run p_sql. The statement must fail. If p_state is not null, the SQLSTATE must be equal to p_state.
-- If p_hint is not null, the error hint must be equal to p_hint.
CREATE FUNCTION pg_temp.ch1_expect_error(p_sql text, p_label text, p_state text DEFAULT NULL, p_hint text DEFAULT NULL)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE
  got_state text;
  got_hint text;
BEGIN
  BEGIN
    EXECUTE p_sql;
  EXCEPTION WHEN OTHERS THEN
    GET STACKED DIAGNOSTICS got_state = RETURNED_SQLSTATE, got_hint = PG_EXCEPTION_HINT;
    IF p_state IS NOT NULL AND got_state <> p_state THEN
      RAISE EXCEPTION 'Check failed: % (the SQLSTATE is %, not %: %)', p_label, got_state, p_state, SQLERRM;
    END IF;
    IF p_hint IS NOT NULL AND got_hint IS DISTINCT FROM p_hint THEN
      RAISE EXCEPTION 'Check failed: % (the hint is "%", not "%")', p_label, got_hint, p_hint;
    END IF;
    RETURN;
  END;
  RAISE EXCEPTION 'Check failed: % (the statement did not fail)', p_label;
END $$;

CREATE FUNCTION pg_temp.ch1_expect_ok(p_sql text, p_label text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  EXECUTE p_sql;
EXCEPTION WHEN OTHERS THEN
  RAISE EXCEPTION 'Check failed: % (%)', p_label, SQLERRM;
END $$;

-- 1. The tables of section 5.1 exist. Each has a comment on the table and on each column. The owner is scout_owner.
--    ops.ai_usage (P0-03) and jobs.agent_job_watch (AG-1) are checked here too, because CH-1 changes them.
DO $$
DECLARE
  t text;
  missing text;
BEGIN
  FOREACH t IN ARRAY ARRAY['core.chat_thread', 'core.chat_message', 'core.chat_read', 'ops.ai_usage',
                           'jobs.agent_job_watch', 'core.scouting_note'] LOOP
    IF to_regclass(t) IS NULL THEN
      RAISE EXCEPTION 'Check failed: the table % does not exist.', t;
    END IF;
    IF coalesce(obj_description(t::regclass, 'pg_class'), '') = '' THEN
      RAISE EXCEPTION 'Check failed: the table % has no comment.', t;
    END IF;
    SELECT string_agg(a.attname, ', ') INTO missing
      FROM pg_attribute a
     WHERE a.attrelid = t::regclass AND a.attnum > 0 AND NOT a.attisdropped
       AND coalesce(col_description(a.attrelid, a.attnum), '') = '';
    IF missing IS NOT NULL THEN
      RAISE EXCEPTION 'Check failed: the columns % of % have no comment.', missing, t;
    END IF;
    IF pg_get_userbyid((SELECT relowner FROM pg_class WHERE oid = t::regclass)) <> 'scout_owner' THEN
      RAISE EXCEPTION 'Check failed: the owner of % is not scout_owner.', t;
    END IF;
  END LOOP;
END $$;

-- 2. The columns of AG-1 (origin, params, the watch table) and of CH-1 exist with their types.
DO $$
DECLARE
  r record;
BEGIN
  FOR r IN SELECT * FROM (VALUES
    ('jobs', 'agent_job', 'origin', 'text'), ('jobs', 'agent_job', 'params', 'jsonb'),
    ('jobs', 'agent_job_watch', 'thread_id', 'bigint'), ('jobs', 'agent_job_watch', 'message_id', 'bigint'),
    ('core', 'chat_thread', 'kind', 'text'), ('core', 'chat_thread', 'ai_mode', 'text'),
    ('core', 'chat_thread', 'digest_sent', 'jsonb'), ('core', 'chat_message', 'client_msg_id', 'uuid'),
    ('core', 'chat_message', 'search', 'tsvector'), ('core', 'chat_message', 'job_id', 'bigint'),
    ('core', 'chat_read', 'last_read_id', 'bigint'),
    ('core', 'scouting_note', 'source_message_id', 'bigint'), ('core', 'scouting_note', 'thread_id', 'bigint'))
    AS v(sch, tab, col, typ) LOOP
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                    WHERE table_schema = r.sch AND table_name = r.tab AND column_name = r.col
                      AND data_type = r.typ) THEN
      RAISE EXCEPTION 'Check failed: %.%.% with the type % does not exist.', r.sch, r.tab, r.col, r.typ;
    END IF;
  END LOOP;
END $$;

-- 3. The foreign keys of the chat links exist.
DO $$
DECLARE
  r record;
BEGIN
  FOR r IN SELECT * FROM (VALUES
    ('core.scouting_note', 'source_message_id', 'core.chat_message'),
    ('core.scouting_note', 'thread_id', 'core.chat_thread'),
    ('jobs.agent_job_watch', 'thread_id', 'core.chat_thread'),
    ('jobs.agent_job_watch', 'message_id', 'core.chat_message'),
    ('ops.ai_usage', 'message_id', 'core.chat_message'),
    ('core.chat_message', 'thread_id', 'core.chat_thread'),
    ('core.chat_message', 'job_id', 'jobs.agent_job'),
    ('core.chat_read', 'last_read_id', 'core.chat_message'))
    AS v(tab, col, ref) LOOP
    IF NOT EXISTS (
      SELECT 1 FROM pg_constraint c
       WHERE c.contype = 'f' AND c.conrelid = r.tab::regclass AND c.confrelid = r.ref::regclass
         AND (SELECT attnum FROM pg_attribute WHERE attrelid = c.conrelid AND attname = r.col) = ANY (c.conkey)) THEN
      RAISE EXCEPTION 'Check failed: %.% has no foreign key to %.', r.tab, r.col, r.ref;
    END IF;
  END LOOP;
END $$;

-- 4. The journal thread exists once. It has the kind journal, no creator and the AI mode off.
DO $$
DECLARE
  n int;
BEGIN
  SELECT count(*) INTO n FROM core.chat_thread
   WHERE kind = 'journal' AND title = 'Scouting journal' AND created_by IS NULL AND ai_mode = 'off';
  IF n <> 1 THEN
    RAISE EXCEPTION 'Check failed: % journal threads exist. Exactly 1 must exist.', n;
  END IF;
END $$;
SELECT pg_temp.ch1_expect_error(
  $q$INSERT INTO core.chat_thread (title, kind, ai_mode) VALUES ('Second journal', 'journal', 'off')$q$,
  'a second journal thread is refused', '23505');

-- Fixture rows: two persons.
INSERT INTO auth.app_user (username, display_name, role) VALUES
  ('ch1-a', 'Person A', 'admin'), ('ch1-b', 'Person B', 'member');
CREATE TEMP TABLE ch1_ids AS
SELECT (SELECT id FROM auth.app_user WHERE username = 'ch1-a') AS a,
       (SELECT id FROM auth.app_user WHERE username = 'ch1-b') AS b,
       (SELECT id FROM core.chat_thread WHERE kind = 'journal') AS journal;
GRANT SELECT ON ch1_ids TO scout_app, scout_worker, scout_explorer;

-- 5. Thread rules. A chat thread needs a creator. A subject has a type and an id together.
SET LOCAL ROLE scout_app;
SELECT pg_temp.ch1_expect_error(
  $q$INSERT INTO core.chat_thread (title) VALUES ('No creator')$q$,
  'a chat thread without created_by is refused', '23514');
SELECT pg_temp.ch1_expect_error(format(
  $q$INSERT INTO core.chat_thread (title, created_by, entity_type) VALUES ('Half subject', %s, 'area')$q$,
  (SELECT a FROM ch1_ids)), 'a subject type without an id is refused', '23514');
SELECT pg_temp.ch1_expect_error(format(
  $q$INSERT INTO core.chat_thread (title, created_by) VALUES (repeat('x', 81), %s)$q$,
  (SELECT a FROM ch1_ids)), 'a title over 80 characters is refused', '23514');
SELECT pg_temp.ch1_expect_error(format(
  $q$INSERT INTO core.chat_thread (title, created_by, kind) VALUES ('Bad kind', %s, 'private')$q$,
  (SELECT a FROM ch1_ids)), 'an unknown thread kind is refused', '23514');
INSERT INTO core.chat_thread (title, created_by) SELECT 'CH-1 thread', a FROM ch1_ids;
INSERT INTO core.chat_thread (title, created_by) SELECT 'CH-1 other thread', b FROM ch1_ids;
RESET ROLE;
DO $$
BEGIN
  IF (SELECT ai_mode FROM core.chat_thread WHERE title = 'CH-1 thread') <> 'mention'
     OR (SELECT kind FROM core.chat_thread WHERE title = 'CH-1 thread') <> 'chat' THEN
    RAISE EXCEPTION 'Check failed: a new thread must have the kind chat and the AI mode mention.';
  END IF;
END $$;
CREATE TEMP TABLE ch1_threads AS
SELECT (SELECT id FROM core.chat_thread WHERE title = 'CH-1 thread') AS t1,
       (SELECT id FROM core.chat_thread WHERE title = 'CH-1 other thread') AS t2;
GRANT SELECT ON ch1_threads TO scout_app, scout_worker, scout_explorer;

-- 6. Acceptance: a person message without author_user_id is refused.
SET LOCAL ROLE scout_app;
SELECT pg_temp.ch1_expect_error(format(
  $q$INSERT INTO core.chat_message (thread_id, author_kind, body) VALUES (%s, 'person', 'No author')$q$,
  (SELECT t1 FROM ch1_threads)), 'a person message without author_user_id is refused', '23514');
SELECT pg_temp.ch1_expect_error(format(
  $q$INSERT INTO core.chat_message (thread_id, author_kind, author_user_id, body) VALUES (%s, 'ai', %s, 'x')$q$,
  (SELECT t1 FROM ch1_threads), (SELECT a FROM ch1_ids)), 'an AI message with author_user_id is refused', '23514');

-- 7. Acceptance: a second insert with the same client_msg_id is refused.
INSERT INTO core.chat_message (thread_id, author_kind, author_user_id, body, asks_ai, client_msg_id)
SELECT t1, 'person', a, 'What about the Millcreek one? @scout', true, '0b5d8e64-2a8c-4f42-9a5e-4c6b8f1d2e01'
  FROM ch1_threads, ch1_ids;
SELECT pg_temp.ch1_expect_error(format(
  $q$INSERT INTO core.chat_message (thread_id, author_kind, author_user_id, body, client_msg_id)
     VALUES (%s, 'person', %s, 'Double send', '0b5d8e64-2a8c-4f42-9a5e-4c6b8f1d2e01')$q$,
  (SELECT t1 FROM ch1_threads), (SELECT a FROM ch1_ids)),
  'a second insert with the same client_msg_id is refused', '23505');

-- 8. Message rules of section 4.2 to 4.4.
SELECT pg_temp.ch1_expect_error(format(
  $q$INSERT INTO core.chat_message (thread_id, author_kind, author_user_id, body) VALUES (%s, 'person', %s, repeat('x', 8001))$q$,
  (SELECT t1 FROM ch1_threads), (SELECT a FROM ch1_ids)), 'a person message over 8,000 characters is refused', '23514');
SELECT pg_temp.ch1_expect_error(format(
  $q$INSERT INTO core.chat_message (thread_id, author_kind, model, body) VALUES (%s, 'ai', 'claude-sonnet-5-5', repeat('x', 16001))$q$,
  (SELECT t1 FROM ch1_threads)), 'an AI message over 16,000 characters is refused', '23514');
SELECT pg_temp.ch1_expect_error(format(
  $q$INSERT INTO core.chat_message (thread_id, author_kind, body, asks_ai) VALUES (%s, 'ai', 'x', true)$q$,
  (SELECT t1 FROM ch1_threads)), 'an AI message that asks the AI is refused', '23514');
SELECT pg_temp.ch1_expect_error(format(
  $q$INSERT INTO core.chat_message (thread_id, author_kind, author_user_id, kind, body, proposal, proposal_state)
     VALUES (%s, 'person', %s, 'proposal', 'x', '{"tool": "write_note"}', 'open')$q$,
  (SELECT t1 FROM ch1_threads), (SELECT a FROM ch1_ids)), 'a person message of the kind proposal is refused', '23514');
SELECT pg_temp.ch1_expect_error(format(
  $q$INSERT INTO core.chat_message (thread_id, author_kind, kind, body) VALUES (%s, 'ai', 'proposal', 'x')$q$,
  (SELECT t1 FROM ch1_threads)), 'a proposal message without a proposal is refused', '23514');
SELECT pg_temp.ch1_expect_error(format(
  $q$INSERT INTO core.chat_message (thread_id, author_kind, body, refs) VALUES (%s, 'ai', 'x', '{}')$q$,
  (SELECT t1 FROM ch1_threads)), 'refs that is not a JSON list is refused', '23514');
SELECT pg_temp.ch1_expect_error(format(
  $q$INSERT INTO core.chat_message (thread_id, author_kind, body, state) VALUES (%s, 'ai', 'x', 'lost')$q$,
  (SELECT t1 FROM ch1_threads)), 'an unknown message state is refused', '23514');
SELECT pg_temp.ch1_expect_error(
  $q$INSERT INTO core.chat_message (thread_id, author_kind, body) VALUES (-1, 'ai', 'x')$q$,
  'a message in a missing thread is refused', '23503');
INSERT INTO core.chat_message (thread_id, author_kind, kind, body, proposal, proposal_state, model)
SELECT t1, 'ai', 'proposal', 'Save this note?', '{"tool": "write_note", "args": {}}', 'open', 'claude-sonnet-5-5'
  FROM ch1_threads;
INSERT INTO core.chat_message (thread_id, author_kind, body, model, state)
SELECT t1, 'ai', 'It is 0.4 miles from the station.', 'claude-sonnet-5-5', 'streaming' FROM ch1_threads;
INSERT INTO core.chat_message (thread_id, author_kind, author_user_id, body)
SELECT t2, 'person', b, 'A message in the other thread' FROM ch1_threads, ch1_ids;
RESET ROLE;
CREATE TEMP TABLE ch1_msgs AS
SELECT (SELECT id FROM core.chat_message WHERE body LIKE 'What about the Millcreek one?%') AS m_person,
       (SELECT id FROM core.chat_message WHERE body = 'It is 0.4 miles from the station.') AS m_ai,
       (SELECT id FROM core.chat_message WHERE body = 'A message in the other thread') AS m_other;
GRANT SELECT ON ch1_msgs TO scout_app, scout_worker, scout_explorer;

-- 9. A reply must be in the same thread as its target.
SET LOCAL ROLE scout_app;
SELECT pg_temp.ch1_expect_error(format(
  $q$INSERT INTO core.chat_message (thread_id, author_kind, author_user_id, body, reply_to_id)
     VALUES (%s, 'person', %s, 'Cross-thread reply', %s)$q$,
  (SELECT t1 FROM ch1_threads), (SELECT a FROM ch1_ids), (SELECT m_other FROM ch1_msgs)),
  'a reply to a message of another thread is refused', '23503');
SELECT pg_temp.ch1_expect_ok(format(
  $q$INSERT INTO core.chat_message (thread_id, author_kind, author_user_id, body, reply_to_id)
     VALUES (%s, 'person', %s, 'Same-thread reply', %s)$q$,
  (SELECT t1 FROM ch1_threads), (SELECT b FROM ch1_ids), (SELECT m_ai FROM ch1_msgs)),
  'a reply in the same thread is accepted');

-- 10. The author fields of a message never change. A person can edit the body (CH-2 checks the author).
SELECT pg_temp.ch1_expect_error(format(
  $q$UPDATE core.chat_message SET author_user_id = %s WHERE id = %s$q$,
  (SELECT b FROM ch1_ids), (SELECT m_person FROM ch1_msgs)), 'a change of the message author is refused', '23514', 'immutable');
SELECT pg_temp.ch1_expect_error(format(
  $q$UPDATE core.chat_message SET thread_id = %s WHERE id = %s$q$,
  (SELECT t2 FROM ch1_threads), (SELECT m_person FROM ch1_msgs)), 'a move of a message to another thread is refused', '23514', 'immutable');
SELECT pg_temp.ch1_expect_ok(format(
  $q$UPDATE core.chat_message SET body = 'What about the Millcreek one, @scout?', edited_at = now() WHERE id = %s$q$,
  (SELECT m_person FROM ch1_msgs)), 'an edit of the body is accepted');
RESET ROLE;
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM core.chat_message, ch1_msgs
                  WHERE id = m_person AND search @@ to_tsquery('english', 'millcreek')) THEN
    RAISE EXCEPTION 'Check failed: the search column does not find the edited body.';
  END IF;
END $$;

-- 11. The worker writes AI replies and the thread summary. It cannot rename a thread.
SET LOCAL ROLE scout_worker;
SELECT pg_temp.ch1_expect_ok(format(
  $q$UPDATE core.chat_message SET body = body || ' Done.', state = 'done' WHERE id = %s$q$,
  (SELECT m_ai FROM ch1_msgs)), 'the worker can finish an AI message');
SELECT pg_temp.ch1_expect_ok(format(
  $q$UPDATE core.chat_thread SET summary = 'Short summary', summary_upto_id = %s, last_message_at = now() WHERE id = %s$q$,
  (SELECT m_ai FROM ch1_msgs), (SELECT t1 FROM ch1_threads)), 'the worker can write the thread summary');
SELECT pg_temp.ch1_expect_error(format(
  $q$UPDATE core.chat_thread SET title = 'Renamed by the worker' WHERE id = %s$q$,
  (SELECT t1 FROM ch1_threads)), 'the worker cannot rename a thread', '42501');
SELECT pg_temp.ch1_expect_ok(format(
  $q$INSERT INTO core.chat_message (thread_id, author_kind, body, model) VALUES (%s, 'ai', 'Journal entry of the day.', 'claude-sonnet-5-5')$q$,
  (SELECT journal FROM ch1_ids)), 'the worker can post in the journal thread');
RESET ROLE;

-- 12. Read marks. One row for each thread and person. The last read message must be in the same thread.
SET LOCAL ROLE scout_app;
INSERT INTO core.chat_read (thread_id, user_id, last_read_id) SELECT t1, a, m_ai FROM ch1_threads, ch1_ids, ch1_msgs;
SELECT pg_temp.ch1_expect_error(format(
  $q$INSERT INTO core.chat_read (thread_id, user_id, last_read_id) VALUES (%s, %s, %s)$q$,
  (SELECT t1 FROM ch1_threads), (SELECT a FROM ch1_ids), (SELECT m_ai FROM ch1_msgs)),
  'a second read mark for one thread and person is refused', '23505');
SELECT pg_temp.ch1_expect_error(format(
  $q$INSERT INTO core.chat_read (thread_id, user_id, last_read_id) VALUES (%s, %s, %s)$q$,
  (SELECT t1 FROM ch1_threads), (SELECT b FROM ch1_ids), (SELECT m_other FROM ch1_msgs)),
  'a read mark on a message of another thread is refused', '23503');
RESET ROLE;

-- 13. Pins: core.scouting_note.source_message_id and thread_id (CH-2 writes them).
SET LOCAL ROLE scout_app;
SELECT pg_temp.ch1_expect_error(format(
  $q$INSERT INTO core.scouting_note (author_user_id, client, origin, title, pinned_text, source_message_id)
     VALUES (%s, 'scout_chat', 'pinned_message', 'Pin with no thread', 'x', %s)$q$,
  (SELECT a FROM ch1_ids), (SELECT m_ai FROM ch1_msgs)), 'a pin with a message and no thread is refused', '23514');
SELECT pg_temp.ch1_expect_error(format(
  $q$INSERT INTO core.scouting_note (author_user_id, client, origin, title, pinned_text, source_message_id, thread_id)
     VALUES (%s, 'scout_chat', 'pinned_message', 'Pin in the wrong thread', 'x', %s, %s)$q$,
  (SELECT a FROM ch1_ids), (SELECT m_ai FROM ch1_msgs), (SELECT t2 FROM ch1_threads)),
  'a pin with a thread that is not the thread of the message is refused', '23503');
SELECT pg_temp.ch1_expect_error(format(
  $q$INSERT INTO core.scouting_note (author_user_id, client, origin, title, source_message_id, thread_id)
     VALUES (%s, 'ui', 'typed', 'Typed with a message', %s, %s)$q$,
  (SELECT a FROM ch1_ids), (SELECT m_ai FROM ch1_msgs), (SELECT t1 FROM ch1_threads)),
  'a typed note with a source message is refused', '23514');
SELECT pg_temp.ch1_expect_error(format(
  $q$INSERT INTO core.scouting_note (author_user_id, client, origin, title, pinned_text, source_message_id, thread_id)
     VALUES (%s, 'scout_chat', 'pinned_message', 'Pin of a missing message', 'x', -1, %s)$q$,
  (SELECT a FROM ch1_ids), (SELECT t1 FROM ch1_threads)), 'a pin of a missing message is refused', '23503');
INSERT INTO core.scouting_note (author_user_id, client, origin, title, pinned_text, source_message_id, thread_id)
SELECT a, 'scout_chat', 'pinned_message', 'Station distance', 'It is 0.4 miles from the station. Done.', m_ai, t1
  FROM ch1_ids, ch1_msgs, ch1_threads;
-- A note from the Scout chat AI can name its thread without a source message.
INSERT INTO core.scouting_note (author_user_id, client, origin, title, thread_id)
SELECT a, 'scout_chat', 'ai_saved', 'Saved in a thread', t1 FROM ch1_ids, ch1_threads;
SELECT pg_temp.ch1_expect_error(format(
  $q$UPDATE core.scouting_note SET source_message_id = %s WHERE title = 'Station distance'$q$,
  (SELECT m_person FROM ch1_msgs)), 'a change of the source message of a note is refused', '23514', 'immutable');
SELECT pg_temp.ch1_expect_error(format(
  $q$UPDATE core.scouting_note SET thread_id = %s WHERE title = 'Saved in a thread'$q$,
  (SELECT t2 FROM ch1_threads)), 'a change of the thread of a note is refused', '23514', 'immutable');
SELECT pg_temp.ch1_expect_ok(
  $q$UPDATE core.scouting_note SET status = 'archived' WHERE title = 'Station distance'$q$,
  'an archive of a pinned note is accepted');
RESET ROLE;

-- 14. Job watches and usage rows now point to real chat rows.
INSERT INTO jobs.agent_job (kind, requested_by, origin) VALUES ('candidate_screen', 'user:1', 'chat');
SELECT pg_temp.ch1_expect_error(format(
  $q$INSERT INTO jobs.agent_job_watch (job_id, thread_id, message_id, created_by)
     VALUES ((SELECT max(id) FROM jobs.agent_job), %s, -1, %s)$q$,
  (SELECT t1 FROM ch1_threads), (SELECT a FROM ch1_ids)), 'a watch with a missing message is refused', '23503');
SELECT pg_temp.ch1_expect_error(format(
  $q$INSERT INTO jobs.agent_job_watch (job_id, thread_id, message_id, created_by)
     VALUES ((SELECT max(id) FROM jobs.agent_job), %s, %s, %s)$q$,
  (SELECT t2 FROM ch1_threads), (SELECT m_ai FROM ch1_msgs), (SELECT a FROM ch1_ids)),
  'a watch with a message of another thread is refused', '23503');
SELECT pg_temp.ch1_expect_ok(format(
  $q$INSERT INTO core.chat_message (thread_id, author_kind, kind, body, job_id)
     VALUES (%s, 'system', 'job_status', 'Queued', (SELECT max(id) FROM jobs.agent_job))$q$,
  (SELECT t1 FROM ch1_threads)), 'a job_status message with a job is accepted');
SELECT pg_temp.ch1_expect_error(format(
  $q$INSERT INTO core.chat_message (thread_id, author_kind, body, job_id)
     VALUES (%s, 'ai', 'Text with a job', (SELECT max(id) FROM jobs.agent_job))$q$,
  (SELECT t1 FROM ch1_threads)), 'a text message with a job is refused', '23514');
SELECT pg_temp.ch1_expect_ok(format(
  $q$INSERT INTO jobs.agent_job_watch (job_id, thread_id, message_id, created_by)
     VALUES ((SELECT max(id) FROM jobs.agent_job), %s, (SELECT max(id) FROM core.chat_message WHERE kind = 'job_status'), %s)$q$,
  (SELECT t1 FROM ch1_threads), (SELECT a FROM ch1_ids)), 'a watch on a real job_status message is accepted');
SELECT pg_temp.ch1_expect_error(
  $q$INSERT INTO ops.ai_usage (feature, message_id, model, input_tokens, cache_write_tokens, cache_read_tokens,
                              output_tokens, cost_usd)
     VALUES ('chat', -1, 'claude-sonnet-5-5', 1, 0, 0, 1, 0)$q$,
  'a usage row with a missing message is refused', '23503');
SELECT pg_temp.ch1_expect_ok(format(
  $q$INSERT INTO ops.ai_usage (feature, message_id, model, input_tokens, cache_write_tokens, cache_read_tokens,
                              output_tokens, cost_usd)
     VALUES ('chat', %s, 'claude-sonnet-5-5', 1, 0, 0, 1, 0)$q$,
  (SELECT m_ai FROM ch1_msgs)), 'a usage row with a real message is accepted');

-- 15. Grants. No role deletes a chat row. scout_readonly reads no chat table. scout_explorer only reads.
DO $$
DECLARE
  r record;
  got boolean;
BEGIN
  FOR r IN SELECT * FROM (VALUES
    ('scout_app', 'core.chat_thread', 'SELECT', true), ('scout_app', 'core.chat_thread', 'INSERT', true),
    ('scout_app', 'core.chat_thread', 'UPDATE', true), ('scout_app', 'core.chat_thread', 'DELETE', false),
    ('scout_app', 'core.chat_message', 'INSERT', true), ('scout_app', 'core.chat_message', 'DELETE', false),
    ('scout_app', 'core.chat_read', 'UPDATE', true), ('scout_app', 'core.chat_read', 'DELETE', false),
    ('scout_worker', 'core.chat_thread', 'INSERT', false), ('scout_worker', 'core.chat_thread', 'DELETE', false),
    ('scout_worker', 'core.chat_message', 'INSERT', true), ('scout_worker', 'core.chat_message', 'UPDATE', true),
    ('scout_worker', 'core.chat_message', 'DELETE', false), ('scout_worker', 'core.chat_read', 'SELECT', true),
    ('scout_worker', 'core.chat_read', 'INSERT', false),
    ('scout_explorer', 'core.chat_thread', 'SELECT', true), ('scout_explorer', 'core.chat_thread', 'UPDATE', false),
    ('scout_explorer', 'core.chat_message', 'SELECT', true), ('scout_explorer', 'core.chat_message', 'UPDATE', false),
    ('scout_explorer', 'core.chat_message', 'INSERT', false), ('scout_explorer', 'core.chat_read', 'SELECT', true),
    ('scout_readonly', 'core.chat_thread', 'SELECT', false), ('scout_readonly', 'core.chat_message', 'SELECT', false),
    ('scout_readonly', 'core.chat_read', 'SELECT', false))
    AS v(role, tab, priv, expect) LOOP
    IF r.priv IN ('UPDATE', 'SELECT', 'INSERT') THEN
      got := has_any_column_privilege(r.role, r.tab, r.priv);
    ELSE
      got := has_table_privilege(r.role, r.tab, r.priv);
    END IF;
    IF got <> r.expect THEN
      RAISE EXCEPTION 'Check failed: % has % on % is %, not %.', r.role, r.priv, r.tab, got, r.expect;
    END IF;
  END LOOP;
END $$;

\echo CH-1 database checks passed.
ROLLBACK;

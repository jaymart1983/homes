-- Database checks of work package AG-1 (PLAN.md section 13.7, subsystem-ai-agents.md section 12).
-- scout/ops/ci/migrations.sh runs each file in scout/db/tests/ after the migrations and the seeds,
-- as the superuser. Each check raises an error on a failure. The file rolls back each test row.
-- The test rows use one saved search (core.saved_search, UI-01). 0811 adds the foreign keys to it.
\set ON_ERROR_STOP on
BEGIN;

CREATE FUNCTION pg_temp.ag1_expect_error(p_sql text, p_label text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  BEGIN
    EXECUTE p_sql;
  EXCEPTION WHEN OTHERS THEN
    RETURN;
  END;
  RAISE EXCEPTION 'Check failed: % (the statement did not fail)', p_label;
END $$;

CREATE FUNCTION pg_temp.ag1_expect_fk(p_sql text, p_label text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  BEGIN
    EXECUTE p_sql;
  EXCEPTION WHEN foreign_key_violation THEN
    RETURN;
  END;
  RAISE EXCEPTION 'Check failed: % (the statement did not fail with a foreign key error)', p_label;
END $$;

CREATE FUNCTION pg_temp.ag1_expect_ok(p_sql text, p_label text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  EXECUTE p_sql;
EXCEPTION WHEN OTHERS THEN
  RAISE EXCEPTION 'Check failed: % (%)', p_label, SQLERRM;
END $$;

-- 1. Each AG-1 table exists and has a comment on the table and on each column.
DO $$
DECLARE
  t text;
  missing text;
BEGIN
  FOREACH t IN ARRAY ARRAY['jobs.agent_job', 'jobs.agent_run', 'jobs.agent_job_watch', 'core.photo_criterion',
                           'core.screen_item', 'core.photo_finding', 'core.candidate', 'core.research_report',
                           'core.finding_feedback'] LOOP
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

-- 2. The columns of the chat delta and the photo columns exist.
DO $$
DECLARE
  r record;
BEGIN
  FOR r IN SELECT * FROM (VALUES
    ('jobs', 'agent_job', 'origin', 'text'), ('jobs', 'agent_job', 'params', 'jsonb'),
    ('core', 'listing_photo', 'photo_key', 'text'), ('core', 'listing_photo', 'room_tag', 'text'))
    AS v(sch, tab, col, typ) LOOP
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                    WHERE table_schema = r.sch AND table_name = r.tab AND column_name = r.col
                      AND data_type = r.typ) THEN
      RAISE EXCEPTION 'Check failed: %.%.% with the type % does not exist.', r.sch, r.tab, r.col, r.typ;
    END IF;
  END LOOP;
END $$;

-- 3. The source row ai-agent exists. The role agent is a valid user role. Other roles are refused.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM core.source WHERE slug = 'ai-agent' AND kind = 'ai') THEN
    RAISE EXCEPTION 'Check failed: the source ai-agent (kind ai) does not exist.';
  END IF;
END $$;
SELECT pg_temp.ag1_expect_ok(
  $q$INSERT INTO auth.app_user (username, display_name, role) VALUES ('ag1-agent', 'Scout Agent', 'agent')$q$,
  'auth.app_user accepts the role agent');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO auth.app_user (username, display_name, role) VALUES ('ag1-robot', 'Robot', 'robot')$q$,
  'auth.app_user refuses an unknown role');

-- 4. The setting agents.paused exists and is on after install.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM ops.setting WHERE key = 'agents.paused' AND value = 'true'::jsonb) THEN
    RAISE EXCEPTION 'Check failed: the setting agents.paused is missing or is not true.';
  END IF;
END $$;

-- Test rows -------------------------------------------------------------------------------------------

INSERT INTO auth.app_user (username, display_name, role) VALUES ('ag1-person', 'AG1 person', 'member');
INSERT INTO core.saved_search (user_id, name, filters, created_via)
SELECT id, 'ag1 search', '{}', 'ui' FROM auth.app_user WHERE username = 'ag1-person';
INSERT INTO core.listing (address_line, address_key, geom, status, list_price, source_id, created_by, updated_by)
SELECT 'ag1 row ' || n, 'ag1 row ' || n || '|84101', 'SRID=4326;POINT(-111.9 40.7)', 'active', 500000,
       (SELECT id FROM core.source WHERE slug = 'legacy-redfin'), 'migration:legacy', 'migration:legacy'
  FROM generate_series(1, 3) AS n;
CREATE TEMP TABLE ag1_ids AS
SELECT (SELECT id FROM core.listing WHERE address_line = 'ag1 row 1') AS l1,
       (SELECT id FROM core.listing WHERE address_line = 'ag1 row 2') AS l2,
       (SELECT id FROM core.listing WHERE address_line = 'ag1 row 3') AS l3,
       (SELECT id FROM auth.app_user WHERE username = 'ag1-person') AS u1,
       (SELECT s.id FROM core.saved_search s JOIN auth.app_user u ON u.id = s.user_id
         WHERE u.username = 'ag1-person' AND s.name = 'ag1 search') AS s1;

-- 5. The open-job unique index refuses a second open job for one listing.
INSERT INTO jobs.agent_job (kind, listing_id, requested_by)
SELECT 'favorite_research', l1, 'user:' || u1 FROM ag1_ids;
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO jobs.agent_job (kind, listing_id, requested_by, origin)
     SELECT 'favorite_research', l1, 'user:2', 'chat' FROM ag1_ids$q$,
  'A second open favorite_research job for one listing is refused');
UPDATE jobs.agent_job SET state = 'fired', fired_at = now() WHERE listing_id = (SELECT l1 FROM ag1_ids);
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO jobs.agent_job (kind, listing_id, requested_by) SELECT 'favorite_research', l1, 'user:2' FROM ag1_ids$q$,
  'A second job is refused while the first job is fired');
UPDATE jobs.agent_job
   SET state = 'claimed', claimed_at = now(), lease_until = now() + interval '2 hours',
       claim_token_hash = sha256('ag1 claim token'::bytea)
 WHERE listing_id = (SELECT l1 FROM ag1_ids);
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO jobs.agent_job (kind, listing_id, requested_by) SELECT 'favorite_research', l1, 'user:2' FROM ag1_ids$q$,
  'A second job is refused while the first job is claimed');
SELECT pg_temp.ag1_expect_ok(
  $q$INSERT INTO jobs.agent_job (kind, listing_id, requested_by) SELECT 'favorite_research', l2, 'user:2' FROM ag1_ids$q$,
  'An open job for a different listing is accepted');
UPDATE jobs.agent_job SET state = 'done', finished_at = now() WHERE listing_id = (SELECT l1 FROM ag1_ids);
SELECT pg_temp.ag1_expect_ok(
  $q$INSERT INTO jobs.agent_job (kind, listing_id, requested_by, origin)
     SELECT 'favorite_research', l1, 'user:2', 'button' FROM ag1_ids$q$,
  'A new job for a listing is accepted after the first job is done');
SELECT pg_temp.ag1_expect_ok(
  $q$INSERT INTO jobs.agent_job (kind, requested_by, origin, params)
     VALUES ('candidate_screen', 'schedule', 'schedule', '{"search_id": 1, "reason": "new"}')$q$,
  'A candidate_screen job without a listing is accepted');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO jobs.agent_job (kind, requested_by, origin) VALUES ('candidate_screen', 'user:1', 'chat')$q$,
  'A second open candidate_screen job is refused');

-- 6. The row checks of jobs.agent_job.
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO jobs.agent_job (kind, requested_by) VALUES ('favorite_research', 'user:1')$q$,
  'A favorite_research job without a listing is refused');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO jobs.agent_job (kind, listing_id, requested_by, origin, state, finished_at)
     SELECT 'candidate_screen', l3, 'schedule', 'schedule', 'cancelled', now() FROM ag1_ids$q$,
  'A candidate_screen job with a listing is refused');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO jobs.agent_job (kind, requested_by, state, finished_at)
     VALUES ('candidate_screen', 'schedule', 'cancelled', now())$q$,
  'A candidate_screen job with the default origin favorite is refused');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO jobs.agent_job (kind, listing_id, requested_by, origin) SELECT 'favorite_research', l3, 'user:1', 'robot' FROM ag1_ids$q$,
  'An unknown origin is refused');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO jobs.agent_job (kind, listing_id, requested_by, params) SELECT 'favorite_research', l3, 'user:1', '[1]' FROM ag1_ids$q$,
  'params that is not a JSON object is refused');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO jobs.agent_job (kind, listing_id, requested_by, state) SELECT 'favorite_research', l3, 'user:1', 'claimed' FROM ag1_ids$q$,
  'A claimed job without a lease and a claim token hash is refused');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO jobs.agent_job (kind, listing_id, requested_by, state) SELECT 'favorite_research', l3, 'user:1', 'fired' FROM ag1_ids$q$,
  'A fired job without fired_at is refused');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO jobs.agent_job (kind, listing_id, requested_by, state) SELECT 'favorite_research', l3, 'user:1', 'done' FROM ag1_ids$q$,
  'A done job without finished_at is refused');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO jobs.agent_job (kind, listing_id, requested_by, state, finished_at)
     SELECT 'favorite_research', l3, 'user:1', 'failed', now() FROM ag1_ids$q$,
  'A failed job without an error text is refused');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO jobs.agent_job (kind, listing_id, requested_by, finished_at) SELECT 'favorite_research', l3, 'user:1', now() FROM ag1_ids$q$,
  'An open job with finished_at is refused');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO jobs.agent_job (kind, listing_id, requested_by, state, claimed_at, lease_until, claim_token_hash)
     SELECT 'favorite_research', l3, 'user:1', 'claimed', now(), now(), '\x01'::bytea FROM ag1_ids$q$,
  'A claim token hash that is not 32 bytes is refused');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO jobs.agent_job (kind, listing_id, requested_by, session_url) SELECT 'favorite_research', l3, 'user:1', 'http://x' FROM ag1_ids$q$,
  'A session URL that is not https is refused');

-- 7. jobs.agent_run and core.screen_item.
INSERT INTO jobs.agent_run (job_id, task, criteria)
SELECT id, 'candidates', '{"searches": []}' FROM jobs.agent_job WHERE kind = 'candidate_screen';
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO jobs.agent_run (job_id, task, agent_note)
     SELECT id, 'candidates', repeat('x', 501) FROM jobs.agent_job WHERE kind = 'candidate_screen'$q$,
  'An agent note over 500 characters is refused');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO jobs.agent_run (job_id, task, outcome) SELECT id, 'candidates', 'ok' FROM jobs.agent_job WHERE kind = 'candidate_screen'$q$,
  'A run with an outcome and no finished_at is refused');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO jobs.agent_run (job_id, task, items_claimed, items_done)
     SELECT id, 'candidates', 2, 3 FROM jobs.agent_job WHERE kind = 'candidate_screen'$q$,
  'A run with more items done than claimed is refused');

INSERT INTO core.screen_item (listing_id, saved_search_id, criteria_version, photo_set, had_text, reason)
SELECT l1, s1, 1, 'set-a', true, 'new' FROM ag1_ids;
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO core.screen_item (listing_id, saved_search_id, criteria_version, photo_set, had_text, reason)
     SELECT l1, s1, 1, 'set-a', true, 'manual' FROM ag1_ids$q$,
  'A second screen item for the same listing, search, version, photo set and text state is refused');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO core.screen_item (listing_id, saved_search_id, criteria_version, photo_set, had_text, reason, state)
     SELECT l2, s1, 1, 'set-a', true, 'new', 'claimed' FROM ag1_ids$q$,
  'A claimed screen item without a run is refused');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO core.screen_item (listing_id, saved_search_id, criteria_version, photo_set, had_text, reason, result)
     SELECT l2, s1, 1, 'set-a', true, 'new', 'match' FROM ag1_ids$q$,
  'A pool item with a result is refused');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO core.screen_item (listing_id, saved_search_id, criteria_version, photo_set, had_text, reason, state)
     SELECT l2, s1, 1, 'set-a', true, 'new', 'expired' FROM ag1_ids$q$,
  'An expired item without expired_at is refused');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO core.screen_item (listing_id, saved_search_id, criteria_version, photo_set, had_text, reason)
     SELECT l2, s1, 1, 'set-a', true, 'old' FROM ag1_ids$q$,
  'An unknown reason is refused');

-- 8. core.photo_criterion and core.photo_finding.
INSERT INTO core.photo_criterion (saved_search_id, key, label, definition, importance, where_visible,
                                  source_id, created_by, updated_by)
VALUES ((SELECT s1 FROM ag1_ids), 'living_room_large_windows', 'Big living-room windows',
        'The main living room has windows that cover about half of one wall or more.', 'must', 'interior',
        (SELECT id FROM core.source WHERE slug = 'user'), 'user:1', 'user:1');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO core.photo_criterion (saved_search_id, key, label, definition, importance, where_visible, source_id, created_by, updated_by)
     VALUES ((SELECT s1 FROM ag1_ids), 'living_room_large_windows', 'Again', 'Again.', 'nice', 'any', (SELECT id FROM core.source WHERE slug = 'user'), 'user:1', 'user:1')$q$,
  'A second criterion with the same key in one search is refused');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO core.photo_criterion (saved_search_id, key, label, definition, importance, where_visible, source_id, created_by, updated_by)
     VALUES ((SELECT s1 FROM ag1_ids), 'long_label', repeat('x', 61), 'Text.', 'nice', 'any', (SELECT id FROM core.source WHERE slug = 'user'), 'user:1', 'user:1')$q$,
  'A label over 60 characters is refused');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO core.photo_criterion (saved_search_id, key, label, definition, importance, where_visible, source_id, created_by, updated_by)
     VALUES ((SELECT s1 FROM ag1_ids), 'long_definition', 'Label', repeat('x', 401), 'nice', 'any', (SELECT id FROM core.source WHERE slug = 'user'), 'user:1', 'user:1')$q$,
  'A definition over 400 characters is refused');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO core.photo_criterion (saved_search_id, key, label, definition, importance, where_visible, weight, source_id, created_by, updated_by)
     VALUES ((SELECT s1 FROM ag1_ids), 'heavy', 'Label', 'Text.', 'nice', 'any', 6, (SELECT id FROM core.source WHERE slug = 'user'), 'user:1', 'user:1')$q$,
  'A weight over 5 is refused');

CREATE TEMP TABLE ag1_run AS
SELECT (SELECT id FROM jobs.agent_run LIMIT 1) AS run_id,
       (SELECT id FROM core.photo_criterion WHERE key = 'living_room_large_windows') AS crit_id;
SELECT pg_temp.ag1_expect_ok(
  $q$INSERT INTO core.photo_finding (listing_id, criterion_id, run_id, stage, model, criteria_version, photo_set,
                                    verdict, confidence, evidence, reason, source)
     SELECT a.l1, r.crit_id, r.run_id, 'screen', 'claude-haiku-5-5', 1, 'set-a', 'yes', 'high',
            '[{"photo_key": "2196291_11_4", "seq": 3}]', 'Floor-to-ceiling windows on the west wall.', 'photo'
       FROM ag1_ids a, ag1_run r$q$,
  'A valid finding is accepted');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO core.photo_finding (listing_id, criterion_id, run_id, stage, model, photo_set, verdict, confidence, reason, source)
     SELECT a.l1, r.crit_id, r.run_id, 'screen', 'claude-haiku-5-5', 'set-a', 'unclear', 'low',
            trim(repeat('word ', 26)), 'photo' FROM ag1_ids a, ag1_run r$q$,
  'A reason over 25 words is refused');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO core.photo_finding (listing_id, criterion_id, run_id, stage, model, photo_set, verdict, confidence, evidence, reason, source)
     SELECT a.l1, r.crit_id, r.run_id, 'screen', 'claude-haiku-5-5', 'set-a', 'yes', 'high',
            '[{"seq": 1}, {"seq": 2}, {"seq": 3}, {"seq": 4}]', 'Four photos.', 'photo' FROM ag1_ids a, ag1_run r$q$,
  'More than 3 evidence items are refused');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO core.photo_finding (listing_id, criterion_id, run_id, stage, model, photo_set, verdict, confidence, reason, source)
     SELECT a.l1, r.crit_id, r.run_id, 'screen', 'claude-haiku-5-5', 'set-a', 'no', 'high', 'No windows.', 'photo'
       FROM ag1_ids a, ag1_run r$q$,
  'A yes or no verdict from a photo without evidence is refused');
SELECT pg_temp.ag1_expect_ok(
  $q$INSERT INTO core.photo_finding (listing_id, criterion_id, run_id, stage, model, photo_set, verdict, confidence, reason, source)
     SELECT a.l1, r.crit_id, r.run_id, 'screen', 'claude-haiku-5-5', 'set-a', 'yes', 'medium',
            'The text says "wall of windows".', 'text' FROM ag1_ids a, ag1_run r$q$,
  'A yes verdict from the text without a photo is accepted');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO core.photo_finding (listing_id, criterion_id, run_id, stage, model, photo_set, verdict, confidence, reason, source)
     SELECT a.l1, r.crit_id, r.run_id, 'screen', 'claude-haiku-5-5', 'set-a', 'unclear', 'certain', 'Text.', 'photo'
       FROM ag1_ids a, ag1_run r$q$,
  'An unknown confidence word is refused');

-- 9. core.candidate.
INSERT INTO core.candidate (listing_id, saved_search_id, score, first_reviewed_at, last_reviewed_at)
SELECT l1, s1, 5, now(), now() FROM ag1_ids;
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO core.candidate (listing_id, saved_search_id, score, first_reviewed_at, last_reviewed_at)
     SELECT l1, s1, 3, now(), now() FROM ag1_ids$q$,
  'A second candidate row for one listing and search is refused');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO core.candidate (listing_id, saved_search_id, score, first_reviewed_at, last_reviewed_at, decided_by)
     SELECT l2, s1, 3, now(), now(), 'user:1' FROM ag1_ids$q$,
  'decided_by without decided_at is refused');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO core.candidate (listing_id, saved_search_id, score, first_reviewed_at, last_reviewed_at)
     SELECT l2, s1, 3, now(), now() - interval '1 day' FROM ag1_ids$q$,
  'last_reviewed_at before first_reviewed_at is refused');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO core.candidate (listing_id, saved_search_id, score, first_reviewed_at, last_reviewed_at, state)
     SELECT l2, s1, 3, now(), now(), 'later' FROM ag1_ids$q$,
  'An unknown candidate state is refused');

-- 9b. The foreign keys to core.saved_search (0811). An unknown search is refused.
--     The delete of a search with criteria, pool items or candidates is refused. The rows stay.
SELECT pg_temp.ag1_expect_fk(
  $q$INSERT INTO core.photo_criterion (saved_search_id, key, label, definition, importance, where_visible, source_id, created_by, updated_by)
     VALUES ((SELECT max(id) + 1000 FROM core.saved_search), 'orphan', 'Label', 'Text.', 'nice', 'any',
             (SELECT id FROM core.source WHERE slug = 'user'), 'user:1', 'user:1')$q$,
  'A criterion with an unknown saved_search_id is refused');
SELECT pg_temp.ag1_expect_fk(
  $q$INSERT INTO core.screen_item (listing_id, saved_search_id, criteria_version, photo_set, had_text, reason)
     SELECT l3, (SELECT max(id) + 1000 FROM core.saved_search), 1, 'set-a', true, 'new' FROM ag1_ids$q$,
  'A screen item with an unknown saved_search_id is refused');
SELECT pg_temp.ag1_expect_fk(
  $q$INSERT INTO core.candidate (listing_id, saved_search_id, score, first_reviewed_at, last_reviewed_at)
     SELECT l3, (SELECT max(id) + 1000 FROM core.saved_search), 3, now(), now() FROM ag1_ids$q$,
  'A candidate with an unknown saved_search_id is refused');
SELECT pg_temp.ag1_expect_fk(
  $q$DELETE FROM core.saved_search WHERE id = (SELECT s1 FROM ag1_ids)$q$,
  'The delete of a saved search with agent rows is refused');
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM core.saved_search WHERE id = (SELECT s1 FROM ag1_ids))
     OR NOT EXISTS (SELECT 1 FROM core.photo_criterion WHERE saved_search_id = (SELECT s1 FROM ag1_ids))
     OR NOT EXISTS (SELECT 1 FROM core.candidate WHERE saved_search_id = (SELECT s1 FROM ag1_ids)) THEN
    RAISE EXCEPTION 'Check failed: the saved search and its agent rows must stay after a refused delete';
  END IF;
  IF (SELECT count(*) FROM pg_constraint
       WHERE contype = 'f' AND confrelid = 'core.saved_search'::regclass AND confdeltype = 'a'
         AND conrelid IN ('core.photo_criterion'::regclass, 'core.screen_item'::regclass,
                          'core.candidate'::regclass)) <> 3 THEN
    RAISE EXCEPTION 'Check failed: each AG-1 table needs one foreign key to core.saved_search with no ON DELETE action';
  END IF;
END $$;

-- 10. core.research_report.
INSERT INTO core.research_report (listing_id, job_id, model, photo_set, items, word_count, source_count)
SELECT j.listing_id, j.id, 'claude-opus-5-5', 'set-a', '[]', 900, 12
  FROM jobs.agent_job j WHERE j.listing_id = (SELECT l1 FROM ag1_ids) AND j.state = 'done';
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO core.research_report (listing_id, job_id, model, photo_set, items, word_count, source_count)
     SELECT j.listing_id, j.id, 'claude-opus-5-5', 'set-a', '[]', 100, 1
       FROM jobs.agent_job j WHERE j.listing_id = (SELECT l1 FROM ag1_ids) AND j.state = 'done'$q$,
  'A second report for one job is refused');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO core.research_report (listing_id, job_id, model, photo_set, items, word_count, source_count)
     SELECT j.listing_id, j.id, 'claude-opus-5-5', 'set-a', '[]', 1801, 1
       FROM jobs.agent_job j WHERE j.listing_id = (SELECT l2 FROM ag1_ids)$q$,
  'A report over 1,800 words is refused');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO core.research_report (listing_id, job_id, model, photo_set, items, word_count, source_count)
     SELECT j.listing_id, j.id, 'claude-opus-5-5', 'set-a', '[]', 100, 61
       FROM jobs.agent_job j WHERE j.listing_id = (SELECT l2 FROM ag1_ids)$q$,
  'A report with more than 60 sources is refused');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO core.research_report (listing_id, job_id, model, photo_set, items, word_count, source_count)
     SELECT j.listing_id, j.id, 'claude-opus-5-5', 'set-a', '{}', 100, 1
       FROM jobs.agent_job j WHERE j.listing_id = (SELECT l2 FROM ag1_ids)$q$,
  'Report items that are not a JSON list are refused');

-- 11. core.finding_feedback.
SELECT pg_temp.ag1_expect_ok(
  $q$INSERT INTO core.finding_feedback (finding_id, user_id, verdict, note)
     SELECT (SELECT min(id) FROM core.photo_finding), u1, 'wrong', 'The windows are small.' FROM ag1_ids$q$,
  'Feedback on a finding is accepted');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO core.finding_feedback (finding_id, user_id, verdict)
     SELECT (SELECT min(id) FROM core.photo_finding), u1, 'correct' FROM ag1_ids$q$,
  'A second feedback row of one person on one finding is refused');
SELECT pg_temp.ag1_expect_ok(
  $q$INSERT INTO core.finding_feedback (report_id, item_key, user_id, verdict, via)
     SELECT (SELECT min(id) FROM core.research_report), 'summary.1', u1, 'wrong', 'gemini' FROM ag1_ids$q$,
  'Feedback on a report item is accepted');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO core.finding_feedback (user_id, verdict) SELECT u1, 'wrong' FROM ag1_ids$q$,
  'Feedback without a target is refused');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO core.finding_feedback (finding_id, report_id, item_key, user_id, verdict)
     SELECT (SELECT min(id) FROM core.photo_finding), (SELECT min(id) FROM core.research_report), 'x', u1, 'wrong'
       FROM ag1_ids$q$,
  'Feedback with two targets is refused');
SELECT pg_temp.ag1_expect_error(
  $q$INSERT INTO core.finding_feedback (report_id, user_id, verdict)
     SELECT (SELECT min(id) FROM core.research_report), u1, 'wrong' FROM ag1_ids$q$,
  'Feedback on a report without an item key is refused');

-- 12. jobs.agent_job_watch. CH-1 added the foreign keys to the chat tables. AIR-PLAN S1 (1200) removed the
--     chat columns thread_id and message_id. The primary key is then (job_id, created_by).
CREATE TEMP TABLE ag1_watch (t bigint, m1 bigint, m2 bigint);
DO $$
DECLARE
  t bigint;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                  WHERE table_schema = 'jobs' AND table_name = 'agent_job_watch' AND column_name = 'thread_id') THEN
    NULL;
  ELSIF to_regclass('core.chat_message') IS NULL THEN
    INSERT INTO ag1_watch VALUES (7, 70, 71);
  ELSE
    EXECUTE $q$INSERT INTO core.chat_thread (title, created_by) SELECT 'ag1 thread', u1 FROM ag1_ids RETURNING id$q$
      INTO t;
    EXECUTE $q$INSERT INTO core.chat_message (thread_id, author_kind, kind, body)
               VALUES ($1, 'system', 'job_status', 'ag1 watch 1'), ($1, 'system', 'job_status', 'ag1 watch 2')$q$
      USING t;
    EXECUTE $q$INSERT INTO ag1_watch
               SELECT $1, min(id), max(id) FROM core.chat_message WHERE thread_id = $1$q$ USING t;
  END IF;
END $$;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM ag1_watch) THEN
    EXECUTE $q$INSERT INTO jobs.agent_job_watch (job_id, thread_id, message_id, created_by)
      SELECT (SELECT id FROM jobs.agent_job WHERE kind = 'candidate_screen'), t, m1, u1 FROM ag1_ids, ag1_watch$q$;
    PERFORM pg_temp.ag1_expect_error(
      $q$INSERT INTO jobs.agent_job_watch (job_id, thread_id, message_id, created_by)
         SELECT (SELECT id FROM jobs.agent_job WHERE kind = 'candidate_screen'), t, m2, u1 FROM ag1_ids, ag1_watch$q$,
      'A second watch of one thread on one job is refused');
  ELSE
    EXECUTE $q$INSERT INTO jobs.agent_job_watch (job_id, created_by)
      SELECT (SELECT id FROM jobs.agent_job WHERE kind = 'candidate_screen'), u1 FROM ag1_ids$q$;
    PERFORM pg_temp.ag1_expect_error(
      $q$INSERT INTO jobs.agent_job_watch (job_id, created_by)
         SELECT (SELECT id FROM jobs.agent_job WHERE kind = 'candidate_screen'), u1 FROM ag1_ids$q$,
      'A second watch of one person on one job is refused');
  END IF;
END $$;

-- 13. Grants. The app roles cannot change or delete a finding. No role deletes agent results.
--     scout_readonly reads the result tables only. No role other than the owner has a right on auth.
DO $$
DECLARE
  r record;
BEGIN
  FOR r IN SELECT * FROM (VALUES
    ('scout_app', 'core.photo_finding', 'UPDATE', false),
    ('scout_app', 'core.photo_finding', 'DELETE', false),
    ('scout_worker', 'core.photo_finding', 'UPDATE', false),
    ('scout_explorer', 'core.photo_finding', 'UPDATE', false),
    ('scout_app', 'core.photo_finding', 'INSERT', true),
    ('scout_app', 'core.candidate', 'DELETE', false),
    ('scout_app', 'core.candidate', 'UPDATE', true),
    ('scout_app', 'core.research_report', 'UPDATE', false),
    ('scout_app', 'core.research_report', 'DELETE', false),
    ('scout_app', 'jobs.agent_job', 'DELETE', false),
    ('scout_app', 'jobs.agent_job', 'UPDATE', true),
    ('scout_worker', 'jobs.agent_job', 'UPDATE', true),
    ('scout_worker', 'jobs.agent_job', 'DELETE', false),
    ('scout_worker', 'core.screen_item', 'INSERT', true),
    ('scout_app', 'core.photo_criterion', 'DELETE', false),
    ('scout_app', 'core.finding_feedback', 'DELETE', true),
    ('scout_explorer', 'jobs.agent_job', 'UPDATE', false),
    ('scout_explorer', 'jobs.agent_job', 'SELECT', true),
    ('scout_readonly', 'core.candidate', 'SELECT', true),
    ('scout_readonly', 'core.research_report', 'SELECT', true),
    ('scout_readonly', 'core.photo_criterion', 'SELECT', true),
    ('scout_readonly', 'core.photo_finding', 'SELECT', true),
    ('scout_readonly', 'core.screen_item', 'SELECT', false),
    ('scout_readonly', 'core.finding_feedback', 'SELECT', false),
    ('scout_readonly', 'jobs.agent_job', 'SELECT', false),
    ('scout_readonly', 'jobs.agent_run', 'SELECT', false),
    ('scout_readonly', 'jobs.agent_job_watch', 'SELECT', false))
    AS v(role, tab, priv, expected) LOOP
    IF has_table_privilege(r.role, r.tab, r.priv) IS DISTINCT FROM r.expected THEN
      RAISE EXCEPTION 'Check failed: has_table_privilege(%, %, %) is not %.', r.role, r.tab, r.priv, r.expected;
    END IF;
  END LOOP;
END $$;

ROLLBACK;
\echo 'AG-1 database checks passed.'

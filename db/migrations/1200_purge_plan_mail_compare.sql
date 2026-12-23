-- migrate:up
-- AIR-PLAN stream S1 (owner decisions of 2026-11-17): remove the Scouting plan, the old shared chat, the
-- journal, the preference profile, the mail and Compare. The data goes with no export (decision D4).
-- The coordinator runs ops.db_backup before the deploy.
--
-- 1. The cross-table ties of the chat on tables that stay:
--    - jobs.agent_job: the trigger agent_job_z_chat_event (0960).
--    - jobs.agent_job_watch: the foreign keys of 0840 and the chat columns thread_id and message_id
--      (decision D2: the agent stack stays, only its chat ties go).
--    - ops.ai_usage: the foreign key ai_usage_message_fk, the index ai_usage_message_ix (0840) and the
--      UPDATE grant of 0970. The column message_id (P0-03) stays.
-- 2. The tables of the chat, the journal, the preference profile, the plan notes, the mail and Compare.
--    One DROP statement removes them together. Their triggers, indexes and sequences go with them.
--    No CASCADE: an unknown dependency stops the migration.
-- 3. The trigger functions and the event function of these tables.
-- 4. core.area.compare_default (CMP-01), a column of the Compare view.
-- 5. Rows: the settings, the schedules and the providers of the removed parts, the pending mail
--    rows of ops.outbox, and the open review items that have no handler now.
--    The channel value 'mail' stays (AIR-PLAN S4 uses it).
--    core.metric_def and core.area_metric stay (heat and Census). core.source rows stay (provenance).
--    core.submission and core.submission_item stay (decision D1).

SET LOCAL ROLE scout_owner;

-- 1. Cross-table ties ---------------------------------------------------------------------------------

DROP TRIGGER IF EXISTS agent_job_z_chat_event ON jobs.agent_job;

ALTER TABLE jobs.agent_job_watch
  DROP CONSTRAINT IF EXISTS agent_job_watch_same_thread_fk,
  DROP CONSTRAINT IF EXISTS agent_job_watch_message_fk,
  DROP CONSTRAINT IF EXISTS agent_job_watch_thread_fk;
-- Each row names a chat thread. Without the thread the row has no use.
DELETE FROM jobs.agent_job_watch;
ALTER TABLE jobs.agent_job_watch
  DROP COLUMN thread_id,
  DROP COLUMN message_id;
ALTER TABLE jobs.agent_job_watch ADD PRIMARY KEY (job_id, created_by);
COMMENT ON TABLE jobs.agent_job_watch IS 'Persons that watch an agent job. The chat columns are gone (AIR-PLAN S1, 1200). No code writes this table now. A later change of the agent stack can drop it.';

ALTER TABLE ops.ai_usage DROP CONSTRAINT IF EXISTS ai_usage_message_fk;
DROP INDEX IF EXISTS ops.ai_usage_message_ix;
REVOKE UPDATE (message_id, first_token_ms) ON ops.ai_usage FROM scout_worker;

-- 2. Tables -------------------------------------------------------------------------------------------

DROP TABLE
  -- Old shared chat (CH-1, CH-3, CH-4, CH-10).
  ops.chat_push_held,
  ops.chat_push_window,
  ops.chat_push_cursor,
  core.chat_turn,
  ops.chat_event,
  ops.chat_delta,
  ops.chat_presence,
  core.chat_read,
  -- Journal and preference profile (JRN-01).
  core.journal_entry,
  core.preference_item,
  -- Scouting plan notes (CH-0). 0840 added chat columns to core.scouting_note.
  core.scouting_note_link,
  core.scouting_note,
  core.note_topic,
  core.chat_message,
  core.chat_thread,
  -- Mail (M1 to M10).
  core.mail_link,
  core.mail_alert_item,
  ops.mail_alert_state,
  ops.mail_ai_keyword,
  ops.mail_ai_policy,
  ops.mail_image_sender,
  ops.mail_send,
  ops.mail_ingest_state,
  ops.mail_alert_sender,
  ops.mail_ingest,
  ops.mail_accounts,
  -- Compare (CMP-01).
  core.market_stat;

-- 3. Functions ----------------------------------------------------------------------------------------

DROP FUNCTION IF EXISTS jobs.agent_job_chat_event();
DROP FUNCTION IF EXISTS core.chat_message_event();
DROP FUNCTION IF EXISTS core.chat_read_event();
DROP FUNCTION IF EXISTS core.chat_message_update_check();
DROP FUNCTION IF EXISTS core.scouting_note_event();
DROP FUNCTION IF EXISTS core.scouting_note_chat_link_check();
DROP FUNCTION IF EXISTS core.scouting_note_insert_check();
DROP FUNCTION IF EXISTS core.scouting_note_supersede();
DROP FUNCTION IF EXISTS core.scouting_note_update_check();
DROP FUNCTION IF EXISTS core.scouting_note_topic_check();
DROP FUNCTION IF EXISTS core.scouting_note_link_check();
DROP FUNCTION IF EXISTS core.preference_item_lock_check();
DROP FUNCTION IF EXISTS ops.chat_delta_notify();
DROP FUNCTION IF EXISTS ops.chat_event_emit(text, text, bigint, bigint, integer, bigint, bigint);

-- 4. Columns ------------------------------------------------------------------------------------------

ALTER TABLE core.area DROP COLUMN IF EXISTS compare_default;

-- 5. Rows ---------------------------------------------------------------------------------------------

DELETE FROM ops.setting
 WHERE key LIKE 'mail.%' OR key LIKE 'chat.%' OR key LIKE 'journal.%' OR key LIKE 'compare.%'
    OR key = 'submissions.important_fields';

-- Old runs keep their history. Remove their link to the schedule first (run_schedule_id_fkey).
UPDATE jobs.run SET schedule_id = NULL
 WHERE schedule_id IN (SELECT id FROM jobs.schedule
                        WHERE kind LIKE 'market.%' OR kind LIKE 'mail.%' OR kind LIKE 'journal.%');
DELETE FROM jobs.schedule WHERE kind LIKE 'market.%' OR kind LIKE 'mail.%' OR kind LIKE 'journal.%';

-- A provider row stays when a ledger row or a source row names it. It is disabled.
UPDATE jobs.provider SET enabled = false
 WHERE key IN ('r2-mail-inbound', 'realtor-research-files', 'redfin-data-center');
UPDATE core.source SET provider_key = NULL
 WHERE provider_key IN ('r2-mail-inbound', 'realtor-research-files', 'redfin-data-center');
DELETE FROM jobs.provider p
 WHERE p.key IN ('r2-mail-inbound', 'realtor-research-files', 'redfin-data-center')
   AND NOT EXISTS (SELECT 1 FROM jobs.request_log r WHERE r.provider_key = p.key)
   AND NOT EXISTS (SELECT 1 FROM jobs.provider_usage u WHERE u.provider_key = p.key)
   AND NOT EXISTS (SELECT 1 FROM jobs.schedule s WHERE s.provider_key = p.key)
   AND NOT EXISTS (SELECT 1 FROM jobs.search_part sp WHERE sp.provider_key = p.key)
   AND NOT EXISTS (SELECT 1 FROM core.gis_layer g WHERE g.provider_key = p.key);

DELETE FROM ops.outbox WHERE channel = 'mail' AND state IN ('pending', 'failed');

-- No handler exists now for these open review items (the parser handlers and the preference profile).
UPDATE ops.review_item SET state = 'expired'
 WHERE state = 'open'
   AND (kind = 'preference_conflict'
        OR refs ->> 'handler' IN ('submission_item', 'submission_research', 'submission_research_manual'));

RESET ROLE;

-- migrate:down
-- The purge cannot be undone. The data is gone. Restore the backup of ops.db_backup to go back.
DO $$
BEGIN
  RAISE EXCEPTION 'Migration 1200 cannot be rolled back. Restore the database backup.';
END
$$;

-- migrate:up
-- Work package CH-10. Push rules of the shared chat
-- (subsystem-shared-chat.md sections 6 and 11 row CH-10, PLAN.md section 13.7 row CH-10).
-- This file creates ops.chat_push_cursor and ops.chat_push_window.
--
-- How the push rules work (scout/scout/jobs/push_rules.py, worker maintenance loop):
--   1. The worker reads the new rows of ops.chat_event after the cursor. The cursor makes each event count
--      one time.
--   2. The worker applies the rules of section 6 and writes ops.outbox rows (channel push).
--   3. ops.chat_push_window holds the last push of each person for each thread (window: 2 minutes) and for
--      the Scouting notes (window: 1 hour). A second event in an open window gives no second push.
-- The tables hold ids, counts and times only. They hold no message text.
SET LOCAL ROLE scout_owner;

-- Cursor ------------------------------------------------------------------------------------------------

CREATE TABLE ops.chat_push_cursor (
  id               boolean PRIMARY KEY DEFAULT true CHECK (id),
  last_event_id    bigint NOT NULL DEFAULT 0 CHECK (last_event_id >= 0),
  jobs_seen_until  timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE ops.chat_push_cursor IS 'One row. It holds the position of the push rules in ops.chat_event and in the finished agent jobs. The worker locks the row during one rule step, so two workers cannot apply the rules at the same time.';
COMMENT ON COLUMN ops.chat_push_cursor.id IS 'Always true. The table holds one row only.';
COMMENT ON COLUMN ops.chat_push_cursor.last_event_id IS 'Id of the last ops.chat_event row that the push rules read.';
COMMENT ON COLUMN ops.chat_push_cursor.jobs_seen_until IS 'The push rules read each agent job that finished after this time, minus a small overlap.';
COMMENT ON COLUMN ops.chat_push_cursor.updated_at IS 'Time of the last rule step that moved the cursor.';

-- The rules start at the newest event. Events from before this migration give no push.
INSERT INTO ops.chat_push_cursor (last_event_id)
SELECT coalesce(max(id), 0) FROM ops.chat_event;

-- Windows -----------------------------------------------------------------------------------------------

CREATE TABLE ops.chat_push_window (
  user_id        int    NOT NULL REFERENCES auth.app_user(id) ON DELETE CASCADE,
  scope          text   NOT NULL CHECK (scope ~ '^(thread:[1-9][0-9]{0,17}|notes)$'),
  window_start   timestamptz NOT NULL,
  event_count    int    NOT NULL CHECK (event_count >= 1),
  carried_count  int    NOT NULL DEFAULT 0 CHECK (carried_count >= 0),
  last_ref_id    bigint NOT NULL,
  dedupe_prefix  text   NOT NULL CHECK (length(dedupe_prefix) BETWEEN 1 AND 200),
  updated_at     timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (user_id, scope)
);
COMMENT ON TABLE ops.chat_push_window IS 'The last push window of each person for each chat thread and for the Scouting notes. More events in an open window give no second push. Ids, counts and times only, no text.';
COMMENT ON COLUMN ops.chat_push_window.user_id IS 'Person that gets the push.';
COMMENT ON COLUMN ops.chat_push_window.scope IS 'Subject of the window: thread:<thread id> or notes.';
COMMENT ON COLUMN ops.chat_push_window.window_start IS 'Start of the window. Thread: the time of the first event of the push. Notes: the time of the push.';
COMMENT ON COLUMN ops.chat_push_window.event_count IS 'Count of events that the push of this window stands for.';
COMMENT ON COLUMN ops.chat_push_window.carried_count IS 'Notes only: count of notes that came in the open window. The next push after the window carries this count.';
COMMENT ON COLUMN ops.chat_push_window.last_ref_id IS 'Id of the newest record of the window: a chat message id or a Scouting note id.';
COMMENT ON COLUMN ops.chat_push_window.dedupe_prefix IS 'Prefix of the ops.outbox dedupe keys of the push of this window.';
COMMENT ON COLUMN ops.chat_push_window.updated_at IS 'Time of the last change of the row.';

-- Grants ------------------------------------------------------------------------------------------------
-- Only the worker writes the two tables. scout_readonly gets none of them (operations data).
-- Thus no row in readonly-tables.txt.

GRANT SELECT, UPDATE ON ops.chat_push_cursor TO scout_worker;
GRANT SELECT ON ops.chat_push_cursor TO scout_app, scout_explorer;

GRANT SELECT, INSERT, UPDATE, DELETE ON ops.chat_push_window TO scout_worker;
GRANT SELECT ON ops.chat_push_window TO scout_app, scout_explorer;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TABLE ops.chat_push_window, ops.chat_push_cursor;
RESET ROLE;

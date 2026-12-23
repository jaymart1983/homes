-- migrate:up
-- Work package CH-10. Held chat pushes (review fix, 2026-11-15).
-- This file creates ops.chat_push_held.
--
-- Why: an open event stream (ops.chat_presence) does not prove that the person sees the thread.
-- A browser tab can keep the stream open while the tab is hidden. The push rules thus do not drop a message
-- event for a present person. They hold it in this table and check it again in each later step:
--   1. The person reads the message: the step deletes the row. No push.
--   2. The connection ends, or the message is 2 minutes old and still unread: the step sends the push.
-- The table holds ids and times only. It holds no message text.
SET LOCAL ROLE scout_owner;

CREATE TABLE ops.chat_push_held (
  user_id     int    NOT NULL REFERENCES auth.app_user(id) ON DELETE CASCADE,
  message_id  bigint NOT NULL REFERENCES core.chat_message(id) ON DELETE CASCADE,
  thread_id   bigint NOT NULL REFERENCES core.chat_thread(id) ON DELETE CASCADE,
  event_at    timestamptz NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (user_id, message_id)
);
CREATE INDEX chat_push_held_thread_idx ON ops.chat_push_held (thread_id);
COMMENT ON TABLE ops.chat_push_held IS 'Chat message events that the push rules hold for a person with an open connection to the thread. The rules send the push when the connection ends or after 2 minutes, if the person did not read the message. Ids and times only, no text.';
COMMENT ON COLUMN ops.chat_push_held.user_id IS 'Person that can get the push.';
COMMENT ON COLUMN ops.chat_push_held.message_id IS 'Chat message of the held event.';
COMMENT ON COLUMN ops.chat_push_held.thread_id IS 'Thread of the message.';
COMMENT ON COLUMN ops.chat_push_held.event_at IS 'Time of the ops.chat_event row of the message. The 2-minute limit starts at this time.';
COMMENT ON COLUMN ops.chat_push_held.created_at IS 'Time when the push rules held the event first.';

-- Only the worker writes the table. scout_readonly gets nothing (operations data). Thus no row in
-- readonly-tables.txt.
GRANT SELECT, INSERT, UPDATE, DELETE ON ops.chat_push_held TO scout_worker;
GRANT SELECT ON ops.chat_push_held TO scout_app, scout_explorer;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TABLE ops.chat_push_held;
RESET ROLE;

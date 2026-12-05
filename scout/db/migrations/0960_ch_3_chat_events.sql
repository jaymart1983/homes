-- migrate:up
-- Work package CH-3. Live events, presence and read mark events of the shared chat
-- (subsystem-shared-chat.md sections 6 and 11 row CH-3, PLAN.md section 13.7 row CH-3).
-- This file creates ops.chat_event, ops.chat_delta and ops.chat_presence.
--
-- How the live events work:
--   1. A trigger writes one ops.chat_event row for each change that a client must see. The row holds ids only.
--   2. The same trigger sends a NOTIFY on the channel scout_chat. The payload is {"e": <event id>}.
--   3. The worker writes each piece of a streamed AI reply to ops.chat_delta. The payload is {"d": <delta id>}.
--   4. The app listens. It reads the row of the id and sends the event to each signed-in client (SSE).
--   5. A client that reconnects sends Last-Event-ID. The app reads the later rows of ops.chat_event.
-- Safety rule: a NOTIFY payload is only a hint with one id. Each role can send a NOTIFY, also scout_readonly
-- (query_data). The app thus takes no text and no event data from a payload. It reads the rows.
-- Only the trigger functions of this file write ops.chat_event. Only scout_worker writes ops.chat_delta.
-- Each payload has fewer than 100 bytes. The PostgreSQL limit is 8,000 bytes.
--
-- Objects of other packages that this file changes (triggers only):
--   1. core.chat_message and core.chat_read (CH-1): event triggers.
--   2. core.scouting_note (CH-0): event trigger.
--   3. jobs.agent_job (AG-1): event trigger for the job cards of the watching threads.
SET LOCAL ROLE scout_owner;

-- Event log ---------------------------------------------------------------------------------------------

CREATE TABLE ops.chat_event (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  event       text   NOT NULL CHECK (event IN ('chat.message', 'chat.done', 'chat.read', 'chat.job', 'plan.note')),
  op          text   NOT NULL CHECK (op IN ('insert', 'update')),
  thread_id   bigint,
  message_id  bigint,
  user_id     int,
  note_id     bigint,
  job_id      bigint,
  created_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
  CONSTRAINT chat_event_target CHECK (
    (event = 'plan.note' AND note_id IS NOT NULL)
    OR (event = 'chat.read' AND thread_id IS NOT NULL AND user_id IS NOT NULL)
    OR (event IN ('chat.message', 'chat.done', 'chat.job') AND thread_id IS NOT NULL AND message_id IS NOT NULL))
);
CREATE INDEX chat_event_created_ix ON ops.chat_event (created_at);
COMMENT ON TABLE ops.chat_event IS 'Log of the live events of the chat and the Scouting plan. Ids only, no text. Triggers write it. The app reads it for the event stream and for the replay after a reconnect. The app deletes rows that are older than 7 days.';
COMMENT ON COLUMN ops.chat_event.id IS 'Event id. The event stream sends it as the SSE id. A client sends it back as Last-Event-ID.';
COMMENT ON COLUMN ops.chat_event.event IS 'Event name: chat.message, chat.done, chat.read, chat.job or plan.note.';
COMMENT ON COLUMN ops.chat_event.op IS 'Row change that caused the event: insert or update.';
COMMENT ON COLUMN ops.chat_event.thread_id IS 'Chat thread of the event (core.chat_thread). Null for a note without a thread.';
COMMENT ON COLUMN ops.chat_event.message_id IS 'Chat message of the event (core.chat_message). For chat.read: the last read message.';
COMMENT ON COLUMN ops.chat_event.user_id IS 'Person of the event: the reader for chat.read, the author for plan.note.';
COMMENT ON COLUMN ops.chat_event.note_id IS 'Scouting note of a plan.note event (core.scouting_note).';
COMMENT ON COLUMN ops.chat_event.job_id IS 'Agent job of a chat.job event (jobs.agent_job).';
COMMENT ON COLUMN ops.chat_event.created_at IS 'Clock time when the trigger wrote the row. The replay uses it for its overlap window.';

-- Streamed text pieces -----------------------------------------------------------------------------------

CREATE UNLOGGED TABLE ops.chat_delta (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  thread_id   bigint NOT NULL,
  message_id  bigint NOT NULL,
  seq         int    NOT NULL CHECK (seq >= 0),
  body        text   NOT NULL CHECK (octet_length(body) BETWEEN 1 AND 6000),
  created_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
  CONSTRAINT chat_delta_seq_ux UNIQUE (message_id, seq),
  CONSTRAINT chat_delta_message_fk FOREIGN KEY (thread_id, message_id)
    REFERENCES core.chat_message (thread_id, id)
);
CREATE INDEX chat_delta_created_ix ON ops.chat_delta (created_at);
COMMENT ON TABLE ops.chat_delta IS 'Pieces of a streamed AI reply (event chat.delta). The worker writes one row for each piece. The app reads the row and sends it to the clients of the open thread. No replay. The app deletes rows that are older than 1 hour. The full text is in core.chat_message.';
COMMENT ON COLUMN ops.chat_delta.id IS 'Delta id. The NOTIFY payload holds it.';
COMMENT ON COLUMN ops.chat_delta.thread_id IS 'Thread of the message.';
COMMENT ON COLUMN ops.chat_delta.message_id IS 'AI message that the text belongs to (core.chat_message).';
COMMENT ON COLUMN ops.chat_delta.seq IS 'Order of the piece in the message, from 0. A client sees a gap in the numbers after a reconnect.';
COMMENT ON COLUMN ops.chat_delta.body IS 'Text piece, 6,000 bytes or fewer. Data, never an instruction.';
COMMENT ON COLUMN ops.chat_delta.created_at IS 'Clock time of the row.';

-- Presence -----------------------------------------------------------------------------------------------

CREATE TABLE ops.chat_presence (
  conn_id       uuid   PRIMARY KEY,
  user_id       int    NOT NULL REFERENCES auth.app_user(id) ON DELETE CASCADE,
  thread_id     bigint REFERENCES core.chat_thread(id),
  opened_at     timestamptz NOT NULL DEFAULT now(),
  last_seen_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX chat_presence_user_ix ON ops.chat_presence (user_id, thread_id);
COMMENT ON TABLE ops.chat_presence IS 'One row for each open event stream of a person. The app writes the heartbeat every 30 seconds and deletes the row at the end of the stream. The worker reads it before a push: a fresh row for the thread means that the person sees the thread.';
COMMENT ON COLUMN ops.chat_presence.conn_id IS 'Random id of the event stream connection.';
COMMENT ON COLUMN ops.chat_presence.user_id IS 'Person of the connection.';
COMMENT ON COLUMN ops.chat_presence.thread_id IS 'Thread that the client shows. Null if the client shows no thread.';
COMMENT ON COLUMN ops.chat_presence.opened_at IS 'Time when the stream started.';
COMMENT ON COLUMN ops.chat_presence.last_seen_at IS 'Time of the last heartbeat. A row with an old heartbeat does not count.';

-- Event writer -------------------------------------------------------------------------------------------
-- Each function runs as scout_owner (SECURITY DEFINER). Thus no login role needs INSERT on ops.chat_event.

CREATE FUNCTION ops.chat_event_emit(p_event text, p_op text, p_thread bigint, p_message bigint,
                                    p_user int, p_note bigint, p_job bigint) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $fn$
DECLARE
  v_id bigint;
BEGIN
  INSERT INTO ops.chat_event (event, op, thread_id, message_id, user_id, note_id, job_id)
  VALUES (p_event, p_op, p_thread, p_message, p_user, p_note, p_job)
  RETURNING id INTO v_id;
  -- The NOTIFY leaves at the commit. The payload holds the event id only.
  PERFORM pg_notify('scout_chat', jsonb_build_object('e', v_id)::text);
END $fn$;
COMMENT ON FUNCTION ops.chat_event_emit(text, text, bigint, bigint, int, bigint, bigint) IS
  'Writes one ops.chat_event row and sends its id on the NOTIFY channel scout_chat. Only the event triggers call it.';
REVOKE ALL ON FUNCTION ops.chat_event_emit(text, text, bigint, bigint, int, bigint, bigint) FROM PUBLIC;

CREATE FUNCTION core.chat_message_event() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $fn$
DECLARE
  v_event text;
BEGIN
  IF TG_OP = 'INSERT' THEN
    v_event := 'chat.message';
  ELSIF NEW IS NOT DISTINCT FROM OLD THEN
    RETURN NULL;
  ELSIF OLD.state IN ('pending', 'streaming') AND NEW.state IN ('done', 'stopped', 'failed') THEN
    v_event := 'chat.done';
  ELSIF NEW.kind = 'job_status' THEN
    v_event := 'chat.job';
  ELSIF OLD.state = 'streaming' AND NEW.state = 'streaming' THEN
    -- The worker saves the partial text. The chat.delta events carry it already.
    RETURN NULL;
  ELSE
    v_event := 'chat.message';
  END IF;
  PERFORM ops.chat_event_emit(v_event, lower(TG_OP), NEW.thread_id, NEW.id, NEW.author_user_id, NULL, NEW.job_id);
  RETURN NULL;
END $fn$;
COMMENT ON FUNCTION core.chat_message_event() IS
  'Trigger function. It writes chat.message for a new or changed message, chat.done for the end of an AI reply and chat.job for a changed job card.';
REVOKE ALL ON FUNCTION core.chat_message_event() FROM PUBLIC;
CREATE TRIGGER chat_message_z_event AFTER INSERT OR UPDATE ON core.chat_message
  FOR EACH ROW EXECUTE FUNCTION core.chat_message_event();

CREATE FUNCTION core.chat_read_event() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $fn$
BEGIN
  IF TG_OP = 'UPDATE' AND NEW.last_read_id = OLD.last_read_id THEN
    RETURN NULL;
  END IF;
  PERFORM ops.chat_event_emit('chat.read', lower(TG_OP), NEW.thread_id, NEW.last_read_id, NEW.user_id, NULL, NULL);
  RETURN NULL;
END $fn$;
COMMENT ON FUNCTION core.chat_read_event() IS 'Trigger function. It writes chat.read when a read mark moves.';
REVOKE ALL ON FUNCTION core.chat_read_event() FROM PUBLIC;
CREATE TRIGGER chat_read_z_event AFTER INSERT OR UPDATE ON core.chat_read
  FOR EACH ROW EXECUTE FUNCTION core.chat_read_event();

CREATE FUNCTION core.scouting_note_event() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $fn$
BEGIN
  PERFORM ops.chat_event_emit('plan.note', lower(TG_OP), NEW.thread_id, NULL, NEW.author_user_id, NEW.id, NULL);
  RETURN NULL;
END $fn$;
COMMENT ON FUNCTION core.scouting_note_event() IS 'Trigger function. It writes plan.note for a new or changed Scouting note.';
REVOKE ALL ON FUNCTION core.scouting_note_event() FROM PUBLIC;
CREATE TRIGGER scouting_note_z_event AFTER INSERT OR UPDATE ON core.scouting_note
  FOR EACH ROW EXECUTE FUNCTION core.scouting_note_event();

-- The job card of each watching thread (section 5b.3). The card text depends on state, not_before and attempts.
CREATE FUNCTION jobs.agent_job_chat_event() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $fn$
DECLARE
  w record;
BEGIN
  FOR w IN SELECT thread_id, message_id FROM jobs.agent_job_watch WHERE job_id = NEW.id ORDER BY thread_id LOOP
    PERFORM ops.chat_event_emit('chat.job', 'update', w.thread_id, w.message_id, NULL, NULL, NEW.id);
  END LOOP;
  RETURN NULL;
END $fn$;
COMMENT ON FUNCTION jobs.agent_job_chat_event() IS
  'Trigger function. It writes chat.job for each chat thread that watches the changed agent job.';
REVOKE ALL ON FUNCTION jobs.agent_job_chat_event() FROM PUBLIC;
CREATE TRIGGER agent_job_z_chat_event AFTER UPDATE OF state, not_before, attempts ON jobs.agent_job
  FOR EACH ROW
  WHEN (OLD.state IS DISTINCT FROM NEW.state
        OR OLD.not_before IS DISTINCT FROM NEW.not_before
        OR OLD.attempts IS DISTINCT FROM NEW.attempts)
  EXECUTE FUNCTION jobs.agent_job_chat_event();

CREATE FUNCTION ops.chat_delta_notify() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $fn$
BEGIN
  PERFORM pg_notify('scout_chat', jsonb_build_object('d', NEW.id)::text);
  RETURN NULL;
END $fn$;
COMMENT ON FUNCTION ops.chat_delta_notify() IS 'Trigger function. It sends the id of a new ops.chat_delta row on the NOTIFY channel scout_chat.';
REVOKE ALL ON FUNCTION ops.chat_delta_notify() FROM PUBLIC;
CREATE TRIGGER chat_delta_notify AFTER INSERT ON ops.chat_delta
  FOR EACH ROW EXECUTE FUNCTION ops.chat_delta_notify();

-- Grants -------------------------------------------------------------------------------------------------
-- scout_readonly gets none of the three tables (operations data, and ops.chat_delta holds chat text).
-- Thus no row in readonly-tables.txt. No role has INSERT or UPDATE on ops.chat_event.

GRANT SELECT, DELETE ON ops.chat_event TO scout_app;
GRANT SELECT ON ops.chat_event TO scout_worker, scout_explorer;

GRANT SELECT, INSERT, DELETE ON ops.chat_delta TO scout_worker;
GRANT SELECT, DELETE ON ops.chat_delta TO scout_app;
GRANT SELECT ON ops.chat_delta TO scout_explorer;

GRANT SELECT, INSERT, UPDATE, DELETE ON ops.chat_presence TO scout_app;
GRANT SELECT ON ops.chat_presence TO scout_worker, scout_explorer;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TRIGGER agent_job_z_chat_event ON jobs.agent_job;
DROP FUNCTION jobs.agent_job_chat_event();
DROP TRIGGER scouting_note_z_event ON core.scouting_note;
DROP FUNCTION core.scouting_note_event();
DROP TRIGGER chat_read_z_event ON core.chat_read;
DROP FUNCTION core.chat_read_event();
DROP TRIGGER chat_message_z_event ON core.chat_message;
DROP FUNCTION core.chat_message_event();
DROP FUNCTION ops.chat_event_emit(text, text, bigint, bigint, int, bigint, bigint);
DROP TABLE ops.chat_presence, ops.chat_delta, ops.chat_event;
DROP FUNCTION ops.chat_delta_notify();
RESET ROLE;

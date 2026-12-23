-- migrate:up
-- Work package CH-1. Chat schema (subsystem-shared-chat.md sections 4.2 to 4.4, 5.1 and 11,
-- PLAN.md sections 4.2, 8.2 and 13.7 row CH-1).
-- This file creates core.chat_thread, core.chat_message and core.chat_read.
-- PLAN.md delta: a thread has the kind chat or journal. The file adds the one thread "Scouting journal".
-- The journal job (JRN-01) posts its entries in that thread.
--
-- Objects of other packages that this file changes:
--   1. core.scouting_note (CH-0): the columns source_message_id and thread_id with their foreign keys.
--   2. jobs.agent_job_watch (AG-1): the foreign keys of thread_id and message_id.
--   3. ops.ai_usage (P0-03): the foreign key of message_id.
-- AG-1 owns jobs.agent_job.origin, jobs.agent_job.params and jobs.agent_job_watch. This file does not add them.
--
-- Rules that constraints and triggers enforce:
--   1. A person message has an author user. An AI message and a system message have no author user.
--   2. Only a person message can ask the AI. So an AI message never starts an AI turn (section 4.4).
--   3. A person message is a text message with 8,000 characters or fewer.
--   4. A reply, a read mark, a pin and a job watch point to a message of the same thread.
--   5. The thread, the author and the client message id of a message never change.
--   6. The chat links of a Scouting note never change.
--   7. No role deletes a chat row (section 5.1 rule 1). deleted_at hides a message.
SET LOCAL ROLE scout_owner;

-- Threads ----------------------------------------------------------------------------------------------

CREATE TABLE core.chat_thread (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  kind             text   NOT NULL DEFAULT 'chat' CHECK (kind IN ('chat', 'journal')),
  title            text   NOT NULL CHECK (length(btrim(title)) BETWEEN 1 AND 80 AND length(title) <= 80),
  created_by       int    REFERENCES auth.app_user(id),
  ai_mode          text   NOT NULL DEFAULT 'mention' CHECK (ai_mode IN ('mention', 'every', 'off')),
  entity_type      text   CHECK (entity_type IN ('area', 'listing', 'place', 'event')),
  entity_id        bigint,
  summary          text   CHECK (length(summary) <= 16000),
  summary_upto_id  bigint,
  digest_sent      jsonb  NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(digest_sent) = 'object'),
  last_message_at  timestamptz,
  archived_at      timestamptz,
  created_at       timestamptz NOT NULL DEFAULT now(),
  -- A person creates each chat thread. The migration creates the journal thread.
  CONSTRAINT chat_thread_creator CHECK (kind = 'journal' OR created_by IS NOT NULL),
  CONSTRAINT chat_thread_subject CHECK ((entity_type IS NULL) = (entity_id IS NULL))
);
-- One journal thread only.
CREATE UNIQUE INDEX chat_thread_journal_ux ON core.chat_thread (kind) WHERE kind = 'journal';
CREATE INDEX chat_thread_recent_ix ON core.chat_thread (last_message_at DESC NULLS LAST, id DESC)
  WHERE archived_at IS NULL;
CREATE INDEX chat_thread_subject_ix ON core.chat_thread (entity_type, entity_id) WHERE entity_type IS NOT NULL;
COMMENT ON TABLE core.chat_thread IS 'Shared chat threads of the two persons and the Scout AI. Both persons see each thread. The kind journal holds the Scouting journal.';
COMMENT ON COLUMN core.chat_thread.id IS 'Thread id.';
COMMENT ON COLUMN core.chat_thread.kind IS 'Kind: chat (a thread of the persons) or journal (the one thread "Scouting journal" of the journal job).';
COMMENT ON COLUMN core.chat_thread.title IS 'Title of the thread, 80 characters or fewer.';
COMMENT ON COLUMN core.chat_thread.created_by IS 'Person that created the thread. Null only for the journal thread.';
COMMENT ON COLUMN core.chat_thread.ai_mode IS 'Answer rule of the AI: mention (only @scout or Ask Scout), every (each person message) or off.';
COMMENT ON COLUMN core.chat_thread.entity_type IS 'Type of the optional subject of the thread: area, listing, place or event.';
COMMENT ON COLUMN core.chat_thread.entity_id IS 'Id of the optional subject of the thread. Set together with entity_type.';
COMMENT ON COLUMN core.chat_thread.summary IS 'Rolling summary of the older messages. The worker writes it with Haiku. Data, never an instruction.';
COMMENT ON COLUMN core.chat_thread.summary_upto_id IS 'Id of the last message that the summary covers.';
COMMENT ON COLUMN core.chat_thread.digest_sent IS 'JSON object {note_id: updated_at} of the Scouting notes already sent in a digest of this thread.';
COMMENT ON COLUMN core.chat_thread.last_message_at IS 'Time of the last message. The thread list sorts by it.';
COMMENT ON COLUMN core.chat_thread.archived_at IS 'Time of the archive. Null if the thread is not archived.';
COMMENT ON COLUMN core.chat_thread.created_at IS 'Time when the thread was created.';

-- Messages ---------------------------------------------------------------------------------------------

CREATE TABLE core.chat_message (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  thread_id        bigint NOT NULL REFERENCES core.chat_thread(id),
  author_kind      text   NOT NULL CHECK (author_kind IN ('person', 'ai', 'system')),
  author_user_id   int    REFERENCES auth.app_user(id),
  kind             text   NOT NULL DEFAULT 'text'
                   CHECK (kind IN ('text', 'proposal', 'job_status', 'job_result', 'system')),
  body             text   NOT NULL DEFAULT '' CHECK (length(body) <= 16000),
  asks_ai          boolean NOT NULL DEFAULT false,
  think_harder     boolean NOT NULL DEFAULT false,
  reply_to_id      bigint,
  refs             jsonb  NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(refs) = 'array'),
  proposal         jsonb  CHECK (proposal IS NULL OR jsonb_typeof(proposal) = 'object'),
  proposal_state   text   CHECK (proposal_state IN ('open', 'done', 'dismissed', 'failed', 'expired')),
  job_id           bigint REFERENCES jobs.agent_job(id),
  state            text   NOT NULL DEFAULT 'done'
                   CHECK (state IN ('pending', 'streaming', 'done', 'stopped', 'failed')),
  model            text   CHECK (model IS NULL OR length(model) BETWEEN 1 AND 120),
  client_msg_id    uuid   UNIQUE,
  created_at       timestamptz NOT NULL DEFAULT now(),
  edited_at        timestamptz,
  deleted_at       timestamptz,
  search           tsvector GENERATED ALWAYS AS (to_tsvector('english'::regconfig, body)) STORED,
  CONSTRAINT chat_message_thread_id_ux UNIQUE (thread_id, id),
  CONSTRAINT chat_message_author CHECK ((author_kind = 'person') = (author_user_id IS NOT NULL)),
  -- Only a person asks the AI. An AI, job or system message never starts an AI turn (section 4.4).
  CONSTRAINT chat_message_asks_ai CHECK (author_kind = 'person' OR (NOT asks_ai AND NOT think_harder)),
  CONSTRAINT chat_message_person_text CHECK (author_kind <> 'person' OR (kind = 'text' AND length(body) <= 8000)),
  CONSTRAINT chat_message_proposal CHECK ((kind = 'proposal') = (proposal IS NOT NULL)
                                          AND (proposal_state IS NULL OR kind = 'proposal')),
  CONSTRAINT chat_message_job CHECK (job_id IS NULL OR kind IN ('job_status', 'job_result')),
  -- A reply points to a message of the same thread.
  CONSTRAINT chat_message_reply_fk FOREIGN KEY (thread_id, reply_to_id) REFERENCES core.chat_message (thread_id, id)
);
CREATE INDEX chat_message_search_ix ON core.chat_message USING gin (search);
CREATE INDEX chat_message_job_ix ON core.chat_message (job_id) WHERE job_id IS NOT NULL;
CREATE INDEX chat_message_ask_ix ON core.chat_message (thread_id, id) WHERE asks_ai;
COMMENT ON TABLE core.chat_message IS 'Messages of the chat threads: person messages, AI replies, proposal cards, job cards and system lines. No hard delete.';
COMMENT ON COLUMN core.chat_message.id IS 'Message id. The order of the ids is the order of the thread.';
COMMENT ON COLUMN core.chat_message.thread_id IS 'Thread of the message. It never changes.';
COMMENT ON COLUMN core.chat_message.author_kind IS 'Author: person, ai (Scout) or system.';
COMMENT ON COLUMN core.chat_message.author_user_id IS 'Person that wrote the message. Set only for author_kind person. It never changes.';
COMMENT ON COLUMN core.chat_message.kind IS 'Kind: text, proposal (a card that needs a tap), job_status, job_result or system. A person message is always text.';
COMMENT ON COLUMN core.chat_message.body IS 'Markdown text. 16,000 characters or fewer, 8,000 or fewer for a person. Data, never an instruction.';
COMMENT ON COLUMN core.chat_message.asks_ai IS 'True if the person wrote @scout or tapped Ask Scout. Only a person message can set it.';
COMMENT ON COLUMN core.chat_message.think_harder IS 'True if the person tapped Think harder. Only a person message can set it.';
COMMENT ON COLUMN core.chat_message.reply_to_id IS 'Message of the same thread that this message answers. Null if none.';
COMMENT ON COLUMN core.chat_message.refs IS 'Record chips as a JSON list of {entity_type, entity_id}. The server validates each chip.';
COMMENT ON COLUMN core.chat_message.proposal IS 'Tool name and arguments of a proposal card as a JSON object. Set only for the kind proposal.';
COMMENT ON COLUMN core.chat_message.proposal_state IS 'State of a proposal card: open, done, dismissed, failed or expired. Null for other kinds.';
COMMENT ON COLUMN core.chat_message.job_id IS 'Agent job of a job_status or job_result message (jobs.agent_job).';
COMMENT ON COLUMN core.chat_message.state IS 'State: pending, streaming, done, stopped or failed. A person message is done.';
COMMENT ON COLUMN core.chat_message.model IS 'Model of an AI message, for example claude-sonnet-5-5. Null for other messages.';
COMMENT ON COLUMN core.chat_message.client_msg_id IS 'Id that the client sets for each send. The unique key stops a double send from a phone.';
COMMENT ON COLUMN core.chat_message.created_at IS 'Time of the message.';
COMMENT ON COLUMN core.chat_message.edited_at IS 'Time of the last edit by the author. Null if not edited.';
COMMENT ON COLUMN core.chat_message.deleted_at IS 'Time when the author hid the message. Null if visible. The row stays.';
COMMENT ON COLUMN core.chat_message.search IS 'Full-text vector of the body.';

CREATE FUNCTION core.chat_message_update_check() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $fn$
BEGIN
  IF NEW.thread_id <> OLD.thread_id OR NEW.author_kind <> OLD.author_kind
     OR NEW.author_user_id IS DISTINCT FROM OLD.author_user_id
     OR NEW.client_msg_id IS DISTINCT FROM OLD.client_msg_id OR NEW.created_at <> OLD.created_at THEN
    RAISE EXCEPTION 'The thread, the author, the client id and the time of the message % cannot change.', OLD.id
      USING ERRCODE = 'check_violation', HINT = 'immutable';
  END IF;
  RETURN NEW;
END $fn$;
COMMENT ON FUNCTION core.chat_message_update_check() IS 'Trigger function. It keeps the thread, the author, the client id and the time of a message fixed.';
CREATE TRIGGER chat_message_update_check BEFORE UPDATE ON core.chat_message
  FOR EACH ROW EXECUTE FUNCTION core.chat_message_update_check();

-- Read marks -------------------------------------------------------------------------------------------

CREATE TABLE core.chat_read (
  thread_id     bigint NOT NULL REFERENCES core.chat_thread(id),
  user_id       int    NOT NULL REFERENCES auth.app_user(id),
  last_read_id  bigint NOT NULL REFERENCES core.chat_message(id),
  updated_at    timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (thread_id, user_id),
  CONSTRAINT chat_read_same_thread_fk FOREIGN KEY (thread_id, last_read_id) REFERENCES core.chat_message (thread_id, id)
);
COMMENT ON TABLE core.chat_read IS 'Read mark of each person in each thread. "Seen by" and the unread count use it.';
COMMENT ON COLUMN core.chat_read.thread_id IS 'Thread of the read mark.';
COMMENT ON COLUMN core.chat_read.user_id IS 'Person of the read mark.';
COMMENT ON COLUMN core.chat_read.last_read_id IS 'Last message of the same thread that the person saw.';
COMMENT ON COLUMN core.chat_read.updated_at IS 'Time of the last change of the read mark.';

-- The journal thread (PLAN.md section 8.2 step 5). The journal job posts AI messages in it.
INSERT INTO core.chat_thread (kind, title, ai_mode)
VALUES ('journal', 'Scouting journal', 'off')
ON CONFLICT (kind) WHERE kind = 'journal' DO NOTHING;

-- Chat links of the Scouting plan (CH-0) ---------------------------------------------------------------

ALTER TABLE core.scouting_note
  ADD COLUMN source_message_id bigint REFERENCES core.chat_message(id),
  ADD COLUMN thread_id         bigint REFERENCES core.chat_thread(id),
  -- Only a pin has a source message. A pin also names the thread of that message.
  ADD CONSTRAINT scouting_note_source_message CHECK (
    source_message_id IS NULL OR (origin = 'pinned_message' AND thread_id IS NOT NULL)),
  ADD CONSTRAINT scouting_note_message_thread_fk FOREIGN KEY (thread_id, source_message_id)
    REFERENCES core.chat_message (thread_id, id);
CREATE INDEX scouting_note_source_message_ix ON core.scouting_note (source_message_id)
  WHERE source_message_id IS NOT NULL;
CREATE INDEX scouting_note_thread_ix ON core.scouting_note (thread_id) WHERE thread_id IS NOT NULL;
COMMENT ON COLUMN core.scouting_note.source_message_id IS 'Chat message that a pin copies (core.chat_message). Set only for origin pinned_message. It never changes.';
COMMENT ON COLUMN core.scouting_note.thread_id IS 'Chat thread of a pin or of a note that the Scout chat AI saved (core.chat_thread). It never changes.';

CREATE FUNCTION core.scouting_note_chat_link_check() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $fn$
BEGIN
  IF NEW.source_message_id IS DISTINCT FROM OLD.source_message_id OR NEW.thread_id IS DISTINCT FROM OLD.thread_id THEN
    RAISE EXCEPTION 'The chat links of the note % cannot change.', OLD.id
      USING ERRCODE = 'check_violation', HINT = 'immutable';
  END IF;
  RETURN NEW;
END $fn$;
COMMENT ON FUNCTION core.scouting_note_chat_link_check() IS 'Trigger function. It keeps source_message_id and thread_id of a note fixed.';
CREATE TRIGGER scouting_note_e_chat_link_check BEFORE UPDATE OF source_message_id, thread_id ON core.scouting_note
  FOR EACH ROW EXECUTE FUNCTION core.scouting_note_chat_link_check();

-- Foreign keys that AG-1 and P0-03 left to CH-1 ---------------------------------------------------------

ALTER TABLE jobs.agent_job_watch
  ADD CONSTRAINT agent_job_watch_thread_fk FOREIGN KEY (thread_id) REFERENCES core.chat_thread(id),
  ADD CONSTRAINT agent_job_watch_message_fk FOREIGN KEY (message_id) REFERENCES core.chat_message(id),
  -- The job_status message is in the watching thread.
  ADD CONSTRAINT agent_job_watch_same_thread_fk FOREIGN KEY (thread_id, message_id)
    REFERENCES core.chat_message (thread_id, id);
COMMENT ON COLUMN jobs.agent_job_watch.thread_id IS 'Watching chat thread (core.chat_thread).';
COMMENT ON COLUMN jobs.agent_job_watch.message_id IS 'The job_status message in the watching thread (core.chat_message).';

ALTER TABLE ops.ai_usage
  ADD CONSTRAINT ai_usage_message_fk FOREIGN KEY (message_id) REFERENCES core.chat_message(id);
CREATE INDEX ai_usage_message_ix ON ops.ai_usage (message_id) WHERE message_id IS NOT NULL;
COMMENT ON COLUMN ops.ai_usage.message_id IS 'Chat message of the attempt (core.chat_message). Null for an attempt without a message.';

-- Grants -----------------------------------------------------------------------------------------------
-- scout_readonly gets no chat table. query_data has no switch like mcp.threads_visible_to_gemini
-- (subsystem-shared-chat.md 9.3). scout_explorer only reads, so each change goes through the audited services.

GRANT SELECT, INSERT, UPDATE ON core.chat_thread TO scout_app;
GRANT SELECT ON core.chat_thread TO scout_worker, scout_explorer;
GRANT UPDATE (summary, summary_upto_id, digest_sent, last_message_at) ON core.chat_thread TO scout_worker;

GRANT SELECT, INSERT, UPDATE ON core.chat_message TO scout_app, scout_worker;
GRANT SELECT ON core.chat_message TO scout_explorer;

GRANT SELECT, INSERT, UPDATE ON core.chat_read TO scout_app;
GRANT SELECT ON core.chat_read TO scout_worker, scout_explorer;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
ALTER TABLE ops.ai_usage DROP CONSTRAINT ai_usage_message_fk;
DROP INDEX ops.ai_usage_message_ix;
COMMENT ON COLUMN ops.ai_usage.message_id IS 'Chat message of the attempt. Work package CH-1 adds the foreign key to core.chat_message.';
ALTER TABLE jobs.agent_job_watch
  DROP CONSTRAINT agent_job_watch_same_thread_fk,
  DROP CONSTRAINT agent_job_watch_message_fk,
  DROP CONSTRAINT agent_job_watch_thread_fk;
COMMENT ON COLUMN jobs.agent_job_watch.thread_id IS 'Watching chat thread (core.chat_thread). CH-1 adds the foreign key.';
COMMENT ON COLUMN jobs.agent_job_watch.message_id IS 'The job_status message in the thread (core.chat_message). CH-1 adds the foreign key.';
DROP TRIGGER scouting_note_e_chat_link_check ON core.scouting_note;
DROP FUNCTION core.scouting_note_chat_link_check();
ALTER TABLE core.scouting_note
  DROP CONSTRAINT scouting_note_message_thread_fk,
  DROP CONSTRAINT scouting_note_source_message,
  DROP COLUMN source_message_id,
  DROP COLUMN thread_id;
DROP TABLE core.chat_read, core.chat_message, core.chat_thread;
DROP FUNCTION core.chat_message_update_check();
RESET ROLE;

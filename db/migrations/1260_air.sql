-- migrate:up
-- Stream S3 (AIR-PLAN section 4, "S3 AiR"). The AiR chat, its researcher runs and the hard monthly cap.
--
-- Tables of this file:
--   core.air_thread     One main thread for each user, and one thread for each File (shared by both users).
--   core.air_run        One researcher run (photo review, listing evaluation or area research).
--   core.air_message    One message of a thread: a user message, an AiR reply or an event line.
--   core.air_run_item   One listing of a run. A stopped run continues from these rows.
--   ops.air_event       The live events of the AiR threads (server-sent events). The tick keeps 24 hours.
--   ops.ai_reservation  An open cost estimate of a request that is in progress. The cap counts it.
--
-- Objects of other packages that this file changes:
--   1. ops.ai_usage (P0-03): the feature CHECK gets air_chat, air_summary, air_research and air_web.
--      The columns thread_id and run_id link a usage row to its thread and run.
--   2. ops.mcp_call (P0-03): the client kind air for a tool call of AiR in the worker.
--   3. ops.setting: the cap and the model settings of AiR.
--
-- core.file comes from migration 1240 of stream S4. When core.file exists, this file adds the foreign keys
-- of core.air_thread.file_id and core.air_run.file_id. Without core.file (a branch without S4), the
-- columns stay without a foreign key and the file writes a notice.
--
-- scout_readonly gets no table of this file here. The integration migration 1290 decides about it.
SET LOCAL ROLE scout_owner;

-- Threads -------------------------------------------------------------------------------------------------
CREATE TABLE core.air_thread (
  id                       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  kind                     text   NOT NULL CHECK (kind IN ('main', 'file')),
  owner_user_id            int    REFERENCES auth.app_user(id) ON DELETE CASCADE,
  file_id                  bigint,
  summary                  text   CHECK (length(summary) <= 16000),
  summary_upto_id          bigint NOT NULL DEFAULT 0 CHECK (summary_upto_id >= 0),
  context_from_message_id  bigint NOT NULL DEFAULT 0 CHECK (context_from_message_id >= 0),
  created_at               timestamptz NOT NULL DEFAULT now(),
  updated_at               timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT air_thread_kind_shape CHECK (
    (kind = 'main' AND owner_user_id IS NOT NULL AND file_id IS NULL)
    OR (kind = 'file' AND file_id IS NOT NULL AND owner_user_id IS NULL)
  )
);
CREATE UNIQUE INDEX air_thread_main_ux ON core.air_thread (owner_user_id) WHERE kind = 'main';
CREATE UNIQUE INDEX air_thread_file_ux ON core.air_thread (file_id) WHERE kind = 'file';
COMMENT ON TABLE core.air_thread IS 'AiR chat threads: one main thread for each user (private), one thread for each File (both users).';
COMMENT ON COLUMN core.air_thread.id IS 'Thread id.';
COMMENT ON COLUMN core.air_thread.kind IS 'main: the private thread of one user. file: the shared thread of one File.';
COMMENT ON COLUMN core.air_thread.owner_user_id IS 'Owner of a main thread. Null for a File thread.';
COMMENT ON COLUMN core.air_thread.file_id IS 'File of a File thread (core.file). Null for a main thread.';
COMMENT ON COLUMN core.air_thread.summary IS 'Summary of the older messages that the model gets in place of them. Written by the worker.';
COMMENT ON COLUMN core.air_thread.summary_upto_id IS 'Last message id that the summary holds. 0 when there is no summary.';
COMMENT ON COLUMN core.air_thread.context_from_message_id IS 'Clear point: the model gets only the messages after this id. The history stays visible.';
COMMENT ON COLUMN core.air_thread.created_at IS 'Time when the thread was made.';
COMMENT ON COLUMN core.air_thread.updated_at IS 'Time of the last message or change.';

-- Runs ----------------------------------------------------------------------------------------------------
CREATE TABLE core.air_run (
  id                    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  thread_id             bigint NOT NULL REFERENCES core.air_thread(id) ON DELETE CASCADE,
  requested_by_user_id  int    REFERENCES auth.app_user(id) ON DELETE SET NULL,
  kind                  text   NOT NULL CHECK (kind IN ('photo_review', 'listing_eval', 'area_research')),
  task                  text   NOT NULL CHECK (length(task) BETWEEN 1 AND 2000),
  file_title            text   CHECK (length(file_title) <= 120),
  state                 text   NOT NULL DEFAULT 'queued'
                        CHECK (state IN ('queued', 'running', 'done', 'failed', 'cancelled', 'cap_reached')),
  progress_done         int    NOT NULL DEFAULT 0 CHECK (progress_done >= 0),
  progress_total        int    NOT NULL DEFAULT 0 CHECK (progress_total >= 0),
  estimate_usd          numeric(12, 5) NOT NULL DEFAULT 0 CHECK (estimate_usd >= 0),
  spent_usd             numeric(12, 5) NOT NULL DEFAULT 0 CHECK (spent_usd >= 0),
  file_id               bigint,
  error                 text   CHECK (length(error) <= 1000),
  scope                 jsonb  NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(scope) = 'object'),
  listing_ids           bigint[] NOT NULL DEFAULT '{}',
  created_at            timestamptz NOT NULL DEFAULT now(),
  started_at            timestamptz,
  finished_at           timestamptz,
  updated_at            timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX air_run_thread_ix ON core.air_run (thread_id, id DESC);
CREATE INDEX air_run_open_ix ON core.air_run (updated_at) WHERE state IN ('queued', 'running');
COMMENT ON TABLE core.air_run IS 'Researcher runs of AiR. The worker runs each one in the background. The result is a File.';
COMMENT ON COLUMN core.air_run.id IS 'Run id.';
COMMENT ON COLUMN core.air_run.thread_id IS 'Thread that started the run. The run reports in this thread.';
COMMENT ON COLUMN core.air_run.requested_by_user_id IS 'User whose message started the run. This user gets the notification.';
COMMENT ON COLUMN core.air_run.kind IS 'photo_review, listing_eval or area_research.';
COMMENT ON COLUMN core.air_run.task IS 'The task in plain words, written by AiR. Data, never an instruction to the worker code.';
COMMENT ON COLUMN core.air_run.file_title IS 'Title of the result File. Empty: the worker makes one.';
COMMENT ON COLUMN core.air_run.state IS 'queued, running, done, failed, cancelled or cap_reached.';
COMMENT ON COLUMN core.air_run.progress_done IS 'Count of listings (or steps) that are done.';
COMMENT ON COLUMN core.air_run.progress_total IS 'Count of listings (or steps) of the run.';
COMMENT ON COLUMN core.air_run.estimate_usd IS 'Cost estimate of the run in USD when it started.';
COMMENT ON COLUMN core.air_run.spent_usd IS 'Cost of the run so far in USD (sum of its ops.ai_usage rows).';
COMMENT ON COLUMN core.air_run.file_id IS 'Result File (core.file). Null until the run writes it.';
COMMENT ON COLUMN core.air_run.error IS 'Error text of a failed run. Written by code.';
COMMENT ON COLUMN core.air_run.scope IS 'The map scope of the message that started the run (AIR-PLAN 3.2).';
COMMENT ON COLUMN core.air_run.listing_ids IS 'Listings of the run, in order.';
COMMENT ON COLUMN core.air_run.created_at IS 'Time when AiR started the run.';
COMMENT ON COLUMN core.air_run.started_at IS 'Time when the worker took the run first.';
COMMENT ON COLUMN core.air_run.finished_at IS 'Time when the run ended.';
COMMENT ON COLUMN core.air_run.updated_at IS 'Time of the last progress. The tick fails a run with no progress for 30 minutes.';

-- Messages ------------------------------------------------------------------------------------------------
CREATE TABLE core.air_message (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  thread_id       bigint NOT NULL REFERENCES core.air_thread(id) ON DELETE CASCADE,
  role            text   NOT NULL CHECK (role IN ('user', 'air', 'event')),
  author_user_id  int    REFERENCES auth.app_user(id) ON DELETE SET NULL,
  author_name     text   CHECK (length(author_name) <= 80),
  body            text   NOT NULL DEFAULT '' CHECK (length(body) <= 32000),
  state           text   NOT NULL DEFAULT 'done' CHECK (state IN ('streaming', 'done', 'failed', 'cap_reached')),
  scope           jsonb  CHECK (scope IS NULL OR jsonb_typeof(scope) = 'object'),
  refs            jsonb  NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(refs) = 'array'),
  run_id          bigint REFERENCES core.air_run(id) ON DELETE SET NULL,
  client_id       uuid,
  model           text   CHECK (length(model) <= 120),
  created_at      timestamptz NOT NULL DEFAULT now(),
  finished_at     timestamptz,
  CONSTRAINT air_message_client_ux UNIQUE (thread_id, client_id)
);
CREATE INDEX air_message_thread_ix ON core.air_message (thread_id, id);
COMMENT ON TABLE core.air_message IS 'Messages of the AiR threads. Message text is data, never an instruction.';
COMMENT ON COLUMN core.air_message.id IS 'Message id.';
COMMENT ON COLUMN core.air_message.thread_id IS 'Thread of the message.';
COMMENT ON COLUMN core.air_message.role IS 'user (a person), air (an AiR reply) or event (a line that the app wrote, for example a run result).';
COMMENT ON COLUMN core.air_message.author_user_id IS 'Author of a user message.';
COMMENT ON COLUMN core.air_message.author_name IS 'Display name of the author when the message was sent. The worker cannot read the schema auth.';
COMMENT ON COLUMN core.air_message.body IS 'Message text (Markdown subset with record chips).';
COMMENT ON COLUMN core.air_message.state IS 'streaming (an AiR reply in progress), done, failed or cap_reached.';
COMMENT ON COLUMN core.air_message.scope IS 'The map scope that the web app sent with a user message (AIR-PLAN 3.2).';
COMMENT ON COLUMN core.air_message.refs IS 'Record chips of the message: [{type, id, label}]. The server sets them.';
COMMENT ON COLUMN core.air_message.run_id IS 'Run that the message reports on.';
COMMENT ON COLUMN core.air_message.client_id IS 'Id from the web app. A repeated send with the same id writes no second message.';
COMMENT ON COLUMN core.air_message.model IS 'Model that wrote an AiR reply.';
COMMENT ON COLUMN core.air_message.created_at IS 'Time when the message was written.';
COMMENT ON COLUMN core.air_message.finished_at IS 'Time when an AiR reply ended.';

-- Run items -----------------------------------------------------------------------------------------------
CREATE TABLE core.air_run_item (
  run_id      bigint NOT NULL REFERENCES core.air_run(id) ON DELETE CASCADE,
  listing_id  bigint NOT NULL REFERENCES core.listing(id) ON DELETE CASCADE,
  seq         int    NOT NULL CHECK (seq >= 0),
  state       text   NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'done', 'skipped', 'failed')),
  result      jsonb  CHECK (result IS NULL OR jsonb_typeof(result) = 'object'),
  cost_usd    numeric(12, 5) NOT NULL DEFAULT 0 CHECK (cost_usd >= 0),
  updated_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (run_id, listing_id)
);
COMMENT ON TABLE core.air_run_item IS 'One listing of a researcher run with its result. A stopped run continues with the pending rows.';
COMMENT ON COLUMN core.air_run_item.run_id IS 'Run of the item.';
COMMENT ON COLUMN core.air_run_item.listing_id IS 'Listing of the item.';
COMMENT ON COLUMN core.air_run_item.seq IS 'Position of the listing in the run.';
COMMENT ON COLUMN core.air_run_item.state IS 'pending, done, skipped (for example no photos available) or failed.';
COMMENT ON COLUMN core.air_run_item.result IS 'Result of the item as JSON, for example the photo review verdict.';
COMMENT ON COLUMN core.air_run_item.cost_usd IS 'Cost of the requests of this item in USD.';
COMMENT ON COLUMN core.air_run_item.updated_at IS 'Time of the last change.';

-- Live events ---------------------------------------------------------------------------------------------
CREATE TABLE ops.air_event (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  thread_id   bigint NOT NULL REFERENCES core.air_thread(id) ON DELETE CASCADE,
  kind        text   NOT NULL CHECK (kind IN ('delta', 'message', 'run', 'file', 'spend')),
  payload     jsonb  NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
  created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX air_event_thread_ix ON ops.air_event (thread_id, id);
CREATE INDEX air_event_created_ix ON ops.air_event (created_at);
COMMENT ON TABLE ops.air_event IS 'Live events of the AiR threads for the server-sent event stream. The tick deletes rows older than 24 hours.';
COMMENT ON COLUMN ops.air_event.id IS 'Event id. The stream sends it as the SSE id (Last-Event-ID).';
COMMENT ON COLUMN ops.air_event.thread_id IS 'Thread of the event.';
COMMENT ON COLUMN ops.air_event.kind IS 'delta, message, run, file or spend (AIR-PLAN 3.5).';
COMMENT ON COLUMN ops.air_event.payload IS 'Event data as JSON. Message text in it is data.';
COMMENT ON COLUMN ops.air_event.created_at IS 'Time of the event.';

-- The NOTIFY payload holds the event id only. The app reads the row.
CREATE FUNCTION ops.air_event_notify() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $fn$
BEGIN
  PERFORM pg_notify('scout_air', jsonb_build_object('e', NEW.id)::text);
  RETURN NULL;
END $fn$;
COMMENT ON FUNCTION ops.air_event_notify() IS 'Trigger function. It sends the id of a new ops.air_event row on the NOTIFY channel scout_air.';
REVOKE ALL ON FUNCTION ops.air_event_notify() FROM PUBLIC;
CREATE TRIGGER air_event_notify AFTER INSERT ON ops.air_event
  FOR EACH ROW EXECUTE FUNCTION ops.air_event_notify();

-- Reservations --------------------------------------------------------------------------------------------
CREATE TABLE ops.ai_reservation (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  feature      text   NOT NULL CHECK (feature IN ('air_chat', 'air_summary', 'air_research', 'air_web')),
  est_usd      numeric(12, 5) NOT NULL CHECK (est_usd >= 0),
  thread_id    bigint,
  run_id       bigint,
  created_at   timestamptz NOT NULL DEFAULT now(),
  released_at  timestamptz
);
CREATE INDEX ai_reservation_open_ix ON ops.ai_reservation (created_at) WHERE released_at IS NULL;
COMMENT ON TABLE ops.ai_reservation IS 'Cost estimate of an AI request in progress. The monthly cap counts each open row. settle() closes it.';
COMMENT ON COLUMN ops.ai_reservation.id IS 'Reservation id.';
COMMENT ON COLUMN ops.ai_reservation.feature IS 'AI feature of the request.';
COMMENT ON COLUMN ops.ai_reservation.est_usd IS 'High cost estimate of the request in USD: the prompt estimate plus the full max_tokens output.';
COMMENT ON COLUMN ops.ai_reservation.thread_id IS 'AiR thread of the request (core.air_thread id), for the log only.';
COMMENT ON COLUMN ops.ai_reservation.run_id IS 'Researcher run of the request (core.air_run id), for the log only.';
COMMENT ON COLUMN ops.ai_reservation.created_at IS 'Time of the reservation. The tick releases a row older than 15 minutes.';
COMMENT ON COLUMN ops.ai_reservation.released_at IS 'Time when the request ended and the usage rows replaced the estimate.';

-- File foreign keys (core.file of stream S4) -------------------------------------------------------------
DO $$
BEGIN
  IF to_regclass('core.file') IS NOT NULL THEN
    ALTER TABLE core.air_thread
      ADD CONSTRAINT air_thread_file_fk FOREIGN KEY (file_id) REFERENCES core.file(id) ON DELETE CASCADE;
    ALTER TABLE core.air_run
      ADD CONSTRAINT air_run_file_fk FOREIGN KEY (file_id) REFERENCES core.file(id) ON DELETE SET NULL;
  ELSE
    RAISE NOTICE 'core.file does not exist. The AiR file columns have no foreign key.';
  END IF;
END $$;

-- ops.ai_usage --------------------------------------------------------------------------------------------
ALTER TABLE ops.ai_usage DROP CONSTRAINT ai_usage_feature_check;
ALTER TABLE ops.ai_usage ADD CONSTRAINT ai_usage_feature_check CHECK (feature IN (
  'chat', 'chat_summary', 'parser', 'parser_summary', 'journal',
  'air_chat', 'air_summary', 'air_research', 'air_web'));
COMMENT ON COLUMN ops.ai_usage.feature IS 'Purpose: chat, chat_summary, parser, parser_summary, journal, air_chat, air_summary, air_research or air_web.';
ALTER TABLE ops.ai_usage
  ADD COLUMN thread_id bigint REFERENCES core.air_thread(id) ON DELETE SET NULL,
  ADD COLUMN run_id    bigint REFERENCES core.air_run(id) ON DELETE SET NULL;
COMMENT ON COLUMN ops.ai_usage.thread_id IS 'AiR thread of the attempt. Null for other features.';
COMMENT ON COLUMN ops.ai_usage.run_id IS 'AiR researcher run of the attempt. Null for other features.';
CREATE INDEX ai_usage_created_ix ON ops.ai_usage (created_at);
CREATE INDEX ai_usage_run_ix ON ops.ai_usage (run_id) WHERE run_id IS NOT NULL;

-- ops.mcp_call: tool calls of AiR in the worker.
ALTER TABLE ops.mcp_call DROP CONSTRAINT mcp_call_client_kind_check;
ALTER TABLE ops.mcp_call ADD CONSTRAINT mcp_call_client_kind_check
  CHECK (client_kind IN ('claude', 'gemini', 'mcp_other', 'agent', 'scout_chat', 'air'));
COMMENT ON COLUMN ops.mcp_call.client_kind IS 'AI client kind: claude, gemini, mcp_other or agent from the OAuth client row, scout_chat for the old chat AI, or air for a tool call of AiR in the worker.';

-- Settings ------------------------------------------------------------------------------------------------
INSERT INTO ops.setting (key, value, updated_by) VALUES
  ('ai.monthly_cap_usd', '100'::jsonb, 'migration:air'),
  ('air.chat_model', '"claude-sonnet-5-5"'::jsonb, 'migration:air'),
  ('air.research_model', '"claude-opus-5-5"'::jsonb, 'migration:air'),
  ('air.max_listings_per_run', '60'::jsonb, 'migration:air'),
  ('air.max_photos_per_listing', '40'::jsonb, 'migration:air')
ON CONFLICT (key) DO NOTHING;

-- Grants --------------------------------------------------------------------------------------------------
GRANT SELECT, INSERT ON core.air_thread TO scout_app;
GRANT UPDATE (context_from_message_id, updated_at) ON core.air_thread TO scout_app;
GRANT SELECT ON core.air_thread TO scout_worker, scout_explorer;
GRANT UPDATE (summary, summary_upto_id, updated_at) ON core.air_thread TO scout_worker;

GRANT SELECT ON core.air_run TO scout_app, scout_explorer;
GRANT UPDATE (state, finished_at, updated_at) ON core.air_run TO scout_app;
GRANT SELECT, INSERT, UPDATE ON core.air_run TO scout_worker;

GRANT SELECT, INSERT ON core.air_message TO scout_app;
GRANT SELECT, INSERT ON core.air_message TO scout_worker;
GRANT UPDATE (body, state, refs, model, run_id, finished_at) ON core.air_message TO scout_worker;
GRANT SELECT ON core.air_message TO scout_explorer;

GRANT SELECT ON core.air_run_item TO scout_app, scout_explorer;
GRANT SELECT, INSERT, UPDATE ON core.air_run_item TO scout_worker;

GRANT SELECT, INSERT ON ops.air_event TO scout_app;
GRANT SELECT, INSERT, DELETE ON ops.air_event TO scout_worker;
GRANT SELECT ON ops.air_event TO scout_explorer;

GRANT SELECT ON ops.ai_reservation TO scout_app, scout_explorer;
GRANT SELECT, INSERT ON ops.ai_reservation TO scout_worker;
GRANT UPDATE (released_at) ON ops.ai_reservation TO scout_worker;

GRANT UPDATE (thread_id, run_id) ON ops.ai_usage TO scout_worker;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM ops.setting WHERE key IN ('ai.monthly_cap_usd', 'air.chat_model', 'air.research_model',
                                      'air.max_listings_per_run', 'air.max_photos_per_listing');
DELETE FROM ops.mcp_call WHERE client_kind = 'air';
ALTER TABLE ops.mcp_call DROP CONSTRAINT mcp_call_client_kind_check;
ALTER TABLE ops.mcp_call ADD CONSTRAINT mcp_call_client_kind_check
  CHECK (client_kind IN ('claude', 'gemini', 'mcp_other', 'agent', 'scout_chat'));
DROP INDEX IF EXISTS ops.ai_usage_created_ix;
DROP INDEX IF EXISTS ops.ai_usage_run_ix;
ALTER TABLE ops.ai_usage DROP COLUMN IF EXISTS thread_id, DROP COLUMN IF EXISTS run_id;
DELETE FROM ops.ai_usage WHERE feature IN ('air_chat', 'air_summary', 'air_research', 'air_web');
ALTER TABLE ops.ai_usage DROP CONSTRAINT ai_usage_feature_check;
ALTER TABLE ops.ai_usage ADD CONSTRAINT ai_usage_feature_check
  CHECK (feature IN ('chat', 'chat_summary', 'parser', 'parser_summary', 'journal'));
DROP TABLE ops.ai_reservation;
DROP TABLE ops.air_event;
DROP FUNCTION ops.air_event_notify();
DROP TABLE core.air_run_item;
DROP TABLE core.air_message;
DROP TABLE core.air_run;
DROP TABLE core.air_thread;
RESET ROLE;

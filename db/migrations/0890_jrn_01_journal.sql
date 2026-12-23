-- migrate:up
-- Work package JRN-01. Scouting journal and preference profile (PLAN.md sections 4.5, 8.1, 8.2 and
-- 13.7 row JRN-01).
-- This file creates core.journal_entry and core.preference_item.
--
-- Other rows that this file adds:
--   1. The egress provider row anthropic-api: host api.anthropic.com, path prefix /v1/messages.
--      The row is disabled after install. The owner enables it (scout/ops/runbooks/journal.md).
--   2. The settings journal.paused, ai.billing_cycle_day and ai.route_b_active. scout/scout/ai/budget.py
--      reads the two ai settings for the caps of each billing cycle.
--
-- Rules that constraints and triggers enforce:
--   1. One done entry for each kind and period. A second run for the same period adds nothing.
--   2. A failed entry has an error text. A done entry has a model and a usage row.
--   3. A preference statement has 200 characters or fewer. The topic is a key of core.note_topic.
--   4. The journal job (role scout_worker) never changes an item that a person locked.
SET LOCAL ROLE scout_owner;

-- Journal entries ----------------------------------------------------------------------------------------

CREATE TABLE core.journal_entry (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  kind          text   NOT NULL DEFAULT 'daily' CHECK (kind IN ('daily', 'weekly')),
  period_key    text   NOT NULL CHECK (period_key ~ '^[0-9]{4}-([0-9]{2}-[0-9]{2}|W[0-9]{2})$'),
  period_start  timestamptz NOT NULL,
  period_end    timestamptz NOT NULL,
  state         text   NOT NULL CHECK (state IN ('done', 'failed')),
  model         text   CHECK (model IS NULL OR length(model) BETWEEN 1 AND 120),
  summary       jsonb  NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(summary) = 'object'),
  inputs        jsonb  NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(inputs) = 'object'),
  stats         jsonb  NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(stats) = 'object'),
  message_id    bigint REFERENCES core.chat_message(id),
  usage_id      bigint REFERENCES ops.ai_usage(id),
  error         text   CHECK (length(error) <= 1000),
  created_at    timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT journal_entry_period CHECK (period_end >= period_start),
  CONSTRAINT journal_entry_error CHECK ((state = 'failed') = (error IS NOT NULL)),
  CONSTRAINT journal_entry_done CHECK (state <> 'done' OR (model IS NOT NULL AND usage_id IS NOT NULL))
);
-- One done entry for each kind and period (PLAN.md 13.7 JRN-01: a second run adds nothing).
CREATE UNIQUE INDEX journal_entry_done_ux ON core.journal_entry (kind, period_key) WHERE state = 'done';
CREATE INDEX journal_entry_recent_ix ON core.journal_entry (kind, period_end DESC) WHERE state = 'done';
CREATE INDEX journal_entry_key_ix ON core.journal_entry (kind, period_key, created_at);
COMMENT ON TABLE core.journal_entry IS 'Entries of the Scouting journal. The journal job writes one entry for each day with new inputs and one week in review each Sunday.';
COMMENT ON COLUMN core.journal_entry.id IS 'Entry id.';
COMMENT ON COLUMN core.journal_entry.kind IS 'Kind: daily (the entry of one day) or weekly (the week in review).';
COMMENT ON COLUMN core.journal_entry.period_key IS 'Period of the entry: the local date YYYY-MM-DD for daily, the ISO week YYYY-Www for weekly.';
COMMENT ON COLUMN core.journal_entry.period_start IS 'Start of the input window (included).';
COMMENT ON COLUMN core.journal_entry.period_end IS 'End of the input window (not included). The next daily entry starts here.';
COMMENT ON COLUMN core.journal_entry.state IS 'State: done or failed. A failed entry holds the error and no summary.';
COMMENT ON COLUMN core.journal_entry.model IS 'Model that wrote the entry, from the response. Null for a failed entry without a response.';
COMMENT ON COLUMN core.journal_entry.summary IS 'JSON object with the lists likes, dislikes, signals and open_questions. Each item has person_user_id (null for both persons), text and evidence ids. AI text, data only.';
COMMENT ON COLUMN core.journal_entry.inputs IS 'JSON object with the evidence ids of the input (submission:<id>, note:<id>, mark:<id>, entry:<id>) and the input counts.';
COMMENT ON COLUMN core.journal_entry.stats IS 'JSON object with the counts of the validation and of the profile changes, and the usage row ids.';
COMMENT ON COLUMN core.journal_entry.message_id IS 'The post of the entry in the thread "Scouting journal" (core.chat_message).';
COMMENT ON COLUMN core.journal_entry.usage_id IS 'AI usage row of the attempt that served the entry (ops.ai_usage).';
COMMENT ON COLUMN core.journal_entry.error IS 'Error text of a failed entry. Written by code. Null for a done entry.';
COMMENT ON COLUMN core.journal_entry.created_at IS 'Time when the job wrote the entry.';

-- Preference profile -------------------------------------------------------------------------------------

CREATE TABLE core.preference_item (
  id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  person_user_id    int    REFERENCES auth.app_user(id),
  topic             text   NOT NULL REFERENCES core.note_topic(key),
  statement         text   NOT NULL CHECK (length(btrim(statement)) BETWEEN 1 AND 200 AND length(statement) <= 200),
  polarity          text   NOT NULL CHECK (polarity IN ('likes', 'dislikes', 'must', 'avoid')),
  strength          smallint NOT NULL DEFAULT 1 CHECK (strength BETWEEN 1 AND 3),
  evidence          jsonb  NOT NULL DEFAULT '[]' CHECK (
                      jsonb_typeof(evidence) = 'array' AND jsonb_array_length(evidence) <= 50),
  first_seen_at     timestamptz NOT NULL DEFAULT now(),
  last_seen_at      timestamptz NOT NULL DEFAULT now(),
  status            text   NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'superseded', 'rejected')),
  superseded_by_id  bigint REFERENCES core.preference_item(id),
  locked_by_person  boolean NOT NULL DEFAULT false,
  journal_entry_id  bigint REFERENCES core.journal_entry(id),
  created_by        text   NOT NULL,
  updated_by        text   NOT NULL,
  created_at        timestamptz NOT NULL DEFAULT now(),
  updated_at        timestamptz NOT NULL DEFAULT now(),
  hidden_at         timestamptz,
  hidden_by         text,
  CONSTRAINT preference_item_seen CHECK (last_seen_at >= first_seen_at),
  CONSTRAINT preference_item_superseded CHECK (superseded_by_id IS NULL OR status = 'superseded'),
  CONSTRAINT preference_item_hidden_by CHECK ((hidden_at IS NULL) = (hidden_by IS NULL))
);
CREATE INDEX preference_item_active_ix ON core.preference_item (topic, person_user_id)
  WHERE status = 'active' AND hidden_at IS NULL;
CREATE INDEX preference_item_entry_ix ON core.preference_item (journal_entry_id) WHERE journal_entry_id IS NOT NULL;
COMMENT ON TABLE core.preference_item IS 'Preference profile of the couple. The profile is the set of active rows that are not hidden. The journal job adds and changes rows. A person can edit, lock or reject each row.';
COMMENT ON COLUMN core.preference_item.id IS 'Item id.';
COMMENT ON COLUMN core.preference_item.person_user_id IS 'Person of the preference. Null means both persons.';
COMMENT ON COLUMN core.preference_item.topic IS 'Topic key of core.note_topic.';
COMMENT ON COLUMN core.preference_item.statement IS 'The preference as one short statement, 200 characters or fewer. AI text or person text, data only.';
COMMENT ON COLUMN core.preference_item.polarity IS 'Polarity: likes, dislikes, must or avoid.';
COMMENT ON COLUMN core.preference_item.strength IS 'Strength from 1 (weak) to 3 (strong).';
COMMENT ON COLUMN core.preference_item.evidence IS 'JSON list of the evidence ids (submission:<id>, note:<id>, mark:<id>), 50 or fewer, newest last.';
COMMENT ON COLUMN core.preference_item.first_seen_at IS 'Time when the journal first saw the preference.';
COMMENT ON COLUMN core.preference_item.last_seen_at IS 'Time of the last journal run that found new evidence for the preference.';
COMMENT ON COLUMN core.preference_item.status IS 'State: active, superseded (a newer item replaces it) or rejected (a person rejected it).';
COMMENT ON COLUMN core.preference_item.superseded_by_id IS 'Newer item that replaces this item. Set only for status superseded.';
COMMENT ON COLUMN core.preference_item.locked_by_person IS 'True if a person locked the item. The journal job never changes a locked item. A conflict becomes a review item.';
COMMENT ON COLUMN core.preference_item.journal_entry_id IS 'Journal entry that added the item. Null for an item that a person added.';
COMMENT ON COLUMN core.preference_item.created_by IS 'Actor text of the insert, for example journal:12 or user:1.';
COMMENT ON COLUMN core.preference_item.updated_by IS 'Actor text of the last change.';
COMMENT ON COLUMN core.preference_item.created_at IS 'Time when the row was created.';
COMMENT ON COLUMN core.preference_item.updated_at IS 'Time of the last change.';
COMMENT ON COLUMN core.preference_item.hidden_at IS 'Time when an undo hid the row. Null if visible.';
COMMENT ON COLUMN core.preference_item.hidden_by IS 'Actor text of the hide. Null if visible.';

-- The journal job never changes a locked item (PLAN.md section 4.5). The job runs as scout_worker.
-- A person changes a locked item through the app (scout_app).
CREATE FUNCTION core.preference_item_lock_check() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $fn$
BEGIN
  IF OLD.locked_by_person AND current_user = 'scout_worker' THEN
    RAISE EXCEPTION 'The preference item % is locked by a person. The journal job cannot change it.', OLD.id
      USING ERRCODE = 'check_violation', HINT = 'locked';
  END IF;
  NEW.updated_at := now();
  RETURN NEW;
END $fn$;
COMMENT ON FUNCTION core.preference_item_lock_check() IS 'Trigger function. It refuses each change of a locked preference item by scout_worker and sets updated_at.';
CREATE TRIGGER preference_item_lock_check BEFORE UPDATE ON core.preference_item
  FOR EACH ROW EXECUTE FUNCTION core.preference_item_lock_check();

-- Egress provider row (PLAN.md section 6.1: worker, api.anthropic.com, class licensed_api) ---------------
-- About 1 journal request each day, plus the parser and the chat later. The daily budget of 300 stops a
-- defect that sends in a loop.
INSERT INTO jobs.provider (key, name, egress_class, hosts, path_prefixes, min_gap_ms, daily_request_budget)
VALUES ('anthropic-api', 'Anthropic Messages API (Scout AI)', 'licensed_api', ARRAY['api.anthropic.com'],
        ARRAY['/v1/messages'], 500, 300)
ON CONFLICT (key) DO NOTHING;

-- Settings ------------------------------------------------------------------------------------------------
INSERT INTO ops.setting (key, value, updated_by) VALUES
  ('journal.paused', 'false'::jsonb, 'migration:jrn-01'),
  ('ai.billing_cycle_day', '1'::jsonb, 'migration:jrn-01'),
  ('ai.route_b_active', 'false'::jsonb, 'migration:jrn-01')
ON CONFLICT (key) DO NOTHING;

-- Grants ----------------------------------------------------------------------------------------------------
-- The worker writes the journal. The app reads it. JRN-02 changes profile items through the app.
-- scout_explorer only reads, so each change goes through the services.

GRANT SELECT, INSERT, UPDATE ON core.journal_entry TO scout_worker;
GRANT SELECT ON core.journal_entry TO scout_app, scout_explorer, scout_readonly;

GRANT SELECT, INSERT, UPDATE ON core.preference_item TO scout_app, scout_worker;
GRANT SELECT ON core.preference_item TO scout_explorer, scout_readonly;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM ops.setting WHERE key IN ('journal.paused', 'ai.billing_cycle_day', 'ai.route_b_active')
  AND updated_by = 'migration:jrn-01';
DELETE FROM jobs.provider WHERE key = 'anthropic-api'
  AND NOT EXISTS (SELECT 1 FROM jobs.request_log WHERE provider_key = 'anthropic-api');
DROP TABLE core.preference_item, core.journal_entry;
DROP FUNCTION core.preference_item_lock_check();
RESET ROLE;

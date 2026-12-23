-- migrate:up
-- AiR follow-ups round 4 (owner, 2026-11-17): AiR and AiF favorite listings. Each favorite says who set it.
-- core.note keeps one row for each person and record. AiR and AiF get their own rows with no person:
--   1. core.note.actor: user (a person, author_user_id is set), air or aif (author_user_id is null).
--   2. One row for each AI actor and record (a partial unique index).
--   3. core.note.via gets the value air (the AiR tools).
SET LOCAL ROLE scout_owner;

ALTER TABLE core.note ADD COLUMN actor text NOT NULL DEFAULT 'user' CHECK (actor IN ('user', 'air', 'aif'));
COMMENT ON COLUMN core.note.actor IS 'Who owns the marks: user (the person author_user_id), air (AiR) or aif (AiF, the File assistant).';

ALTER TABLE core.note ALTER COLUMN author_user_id DROP NOT NULL;
ALTER TABLE core.note
  ADD CONSTRAINT note_actor_person CHECK ((actor = 'user') = (author_user_id IS NOT NULL));
COMMENT ON COLUMN core.note.author_user_id IS 'Person that owns the marks. Null for a row of AiR or AiF (actor air or aif).';

CREATE UNIQUE INDEX note_one_row_per_ai ON core.note (entity_type, entity_id, actor) WHERE author_user_id IS NULL;

ALTER TABLE core.note DROP CONSTRAINT note_via_check;
ALTER TABLE core.note
  ADD CONSTRAINT note_via_check
  CHECK (via IN ('ui', 'claude', 'gemini', 'mcp_other', 'scout_parser', 'migration', 'air'));
COMMENT ON COLUMN core.note.via IS 'Channel of the last change: ui, claude, gemini, mcp_other, scout_parser, migration or air (the AiR tools).';

-- 4. The live event kind marks: AiR or AiF changed a favorite. The map then loads the marks again.
ALTER TABLE ops.air_event DROP CONSTRAINT air_event_kind_check;
ALTER TABLE ops.air_event
  ADD CONSTRAINT air_event_kind_check
  CHECK (kind IN ('delta', 'message', 'run', 'file', 'spend', 'area', 'marks'));
COMMENT ON COLUMN ops.air_event.kind IS 'delta, message, run, file, spend, area or marks (AIR-PLAN 3.5). area: AiR or AiF saved a Saved Area. marks: AiR or AiF changed a favorite.';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM ops.air_event WHERE kind = 'marks';
ALTER TABLE ops.air_event DROP CONSTRAINT air_event_kind_check;
ALTER TABLE ops.air_event
  ADD CONSTRAINT air_event_kind_check CHECK (kind IN ('delta', 'message', 'run', 'file', 'spend', 'area'));
DELETE FROM core.note WHERE actor <> 'user';
UPDATE core.note SET via = 'mcp_other' WHERE via = 'air';
ALTER TABLE core.note DROP CONSTRAINT note_via_check;
ALTER TABLE core.note
  ADD CONSTRAINT note_via_check CHECK (via IN ('ui', 'claude', 'gemini', 'mcp_other', 'scout_parser', 'migration'));
DROP INDEX core.note_one_row_per_ai;
ALTER TABLE core.note DROP CONSTRAINT note_actor_person;
ALTER TABLE core.note ALTER COLUMN author_user_id SET NOT NULL;
ALTER TABLE core.note DROP COLUMN actor;
RESET ROLE;

-- migrate:up
-- Work package P0-03. Marks of each person on one record (PLAN.md section 4.2, subsystem-shared-chat.md 5.3).
-- core.note keeps only marks and tags. It has no body column and no url column.
-- Text notes belong to the Scouting plan of work package CH-0.
-- A rating mark is allowed on a listing only (owner decision: no place ratings).
SET LOCAL ROLE scout_owner;

CREATE TABLE core.note (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  entity_type     text NOT NULL CHECK (entity_type IN ('listing', 'place', 'event', 'area', 'news_item')),
  entity_id       bigint NOT NULL,
  author_user_id  int NOT NULL REFERENCES auth.app_user(id),
  via             text NOT NULL CHECK (via IN ('ui', 'claude', 'gemini', 'mcp_other', 'scout_parser', 'migration')),
  rating          smallint CHECK (rating BETWEEN 1 AND 5),
  is_favorite     boolean NOT NULL DEFAULT false,
  visited         boolean NOT NULL DEFAULT false,
  want_to_go      boolean NOT NULL DEFAULT false,
  dismissed       boolean NOT NULL DEFAULT false,
  tags            text[] NOT NULL DEFAULT '{}',
  created_at      timestamptz NOT NULL DEFAULT now(),
  updated_at      timestamptz NOT NULL DEFAULT now(),
  deleted_at      timestamptz,
  CONSTRAINT note_rating_listing_only CHECK (rating IS NULL OR entity_type = 'listing'),
  CONSTRAINT note_one_row_per_person UNIQUE (entity_type, entity_id, author_user_id)
);
CREATE INDEX note_entity_ix ON core.note (entity_type, entity_id) WHERE deleted_at IS NULL;
CREATE INDEX note_favorite_ix ON core.note (author_user_id, entity_type) WHERE is_favorite AND deleted_at IS NULL;
COMMENT ON TABLE core.note IS 'Marks of one person on one record: favorite, rating, visited, want to go, not for us and tags. A connector never writes this table.';
COMMENT ON COLUMN core.note.id IS 'Row id.';
COMMENT ON COLUMN core.note.entity_type IS 'Type of the marked record: listing, place, event, area or news_item.';
COMMENT ON COLUMN core.note.entity_id IS 'Id of the marked record. A trigger refuses an id that does not exist.';
COMMENT ON COLUMN core.note.author_user_id IS 'Person that owns the marks.';
COMMENT ON COLUMN core.note.via IS 'Channel of the last change: ui, claude, gemini, mcp_other, scout_parser or migration.';
COMMENT ON COLUMN core.note.rating IS 'Rating from 1 to 5. Allowed on a listing only.';
COMMENT ON COLUMN core.note.is_favorite IS 'True if the person marked the record as a favorite.';
COMMENT ON COLUMN core.note.visited IS 'True if the person visited the record.';
COMMENT ON COLUMN core.note.want_to_go IS 'True if the person wants to go.';
COMMENT ON COLUMN core.note.dismissed IS 'True if the person marked the record as "not for us".';
COMMENT ON COLUMN core.note.tags IS 'Tags of the person.';
COMMENT ON COLUMN core.note.created_at IS 'Time when the row was created.';
COMMENT ON COLUMN core.note.updated_at IS 'Time of the last change.';
COMMENT ON COLUMN core.note.deleted_at IS 'Time when the person removed all marks. The row stays for the undo.';

-- Refuse a mark whose target row does not exist (proposal-data-first.md section 3.5).
CREATE FUNCTION core.note_target_check() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $fn$
DECLARE
  found boolean;
BEGIN
  CASE NEW.entity_type
    WHEN 'listing'   THEN SELECT EXISTS (SELECT 1 FROM core.listing   WHERE id = NEW.entity_id) INTO found;
    WHEN 'place'     THEN SELECT EXISTS (SELECT 1 FROM core.place     WHERE id = NEW.entity_id) INTO found;
    WHEN 'event'     THEN SELECT EXISTS (SELECT 1 FROM core.event     WHERE id = NEW.entity_id) INTO found;
    WHEN 'area'      THEN SELECT EXISTS (SELECT 1 FROM core.area      WHERE id = NEW.entity_id) INTO found;
    WHEN 'news_item' THEN SELECT EXISTS (SELECT 1 FROM core.news_item WHERE id = NEW.entity_id) INTO found;
    ELSE found := false;
  END CASE;
  IF NOT found THEN
    RAISE EXCEPTION 'The % with id % does not exist. The mark is refused.', NEW.entity_type, NEW.entity_id
      USING ERRCODE = 'foreign_key_violation';
  END IF;
  RETURN NEW;
END $fn$;
COMMENT ON FUNCTION core.note_target_check() IS 'Trigger function. It refuses a mark on a record that does not exist.';
CREATE TRIGGER note_target_check BEFORE INSERT OR UPDATE OF entity_type, entity_id ON core.note
  FOR EACH ROW EXECUTE FUNCTION core.note_target_check();

GRANT SELECT, INSERT, UPDATE ON core.note TO scout_app, scout_worker, scout_explorer;
GRANT SELECT ON core.note TO scout_readonly;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TABLE core.note;
DROP FUNCTION core.note_target_check();
RESET ROLE;

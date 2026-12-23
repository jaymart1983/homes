-- migrate:up
-- Work package AG-1, review fix. Foreign keys from the agent tables to core.saved_search (UI-01).
-- UI-01 creates core.saved_search in 0090, before 0810. Thus AG-1 adds the foreign keys here.
-- The keys have no ON DELETE action (NO ACTION). Criteria, findings, pool items and candidates must stay.
-- Thus the database refuses the delete of a saved search that has one of these rows.
-- scout.core.saved_search.delete_search() changes that refusal into an error for the person.
-- A delete of a saved search is rare. Thus no new index supports the key check of a delete.
-- The trigger core.photo_criterion_guard (AG-2) counts active criteria for the 3-search limit.
-- With these keys, no orphan criterion can stay after a search delete.
-- The key from core.criteria_version (AG-2) belongs to AG-2.
SET LOCAL ROLE scout_owner;

-- A row with an unknown search is an orphan. No release has such a row.
-- The check stops the migration with a clear message if one exists.
DO $$
DECLARE
  v_orphans bigint;
BEGIN
  SELECT (SELECT count(*) FROM core.photo_criterion c
           WHERE NOT EXISTS (SELECT 1 FROM core.saved_search s WHERE s.id = c.saved_search_id))
       + (SELECT count(*) FROM core.screen_item i
           WHERE NOT EXISTS (SELECT 1 FROM core.saved_search s WHERE s.id = i.saved_search_id))
       + (SELECT count(*) FROM core.candidate d
           WHERE NOT EXISTS (SELECT 1 FROM core.saved_search s WHERE s.id = d.saved_search_id))
    INTO v_orphans;
  IF v_orphans > 0 THEN
    RAISE EXCEPTION 'AG-1: % agent row(s) refer to a saved search that does not exist. Fix these rows first.',
      v_orphans;
  END IF;
END $$;

ALTER TABLE core.photo_criterion
  ADD CONSTRAINT photo_criterion_saved_search_fk
  FOREIGN KEY (saved_search_id) REFERENCES core.saved_search(id);
ALTER TABLE core.screen_item
  ADD CONSTRAINT screen_item_saved_search_fk
  FOREIGN KEY (saved_search_id) REFERENCES core.saved_search(id);
ALTER TABLE core.candidate
  ADD CONSTRAINT candidate_saved_search_fk
  FOREIGN KEY (saved_search_id) REFERENCES core.saved_search(id);

COMMENT ON COLUMN core.photo_criterion.saved_search_id IS 'Saved search of the criterion (core.saved_search). The database refuses the delete of a search that has a criterion.';
COMMENT ON COLUMN core.screen_item.saved_search_id IS 'AI-screened saved search (core.saved_search). The database refuses the delete of a search that has a pool item.';
COMMENT ON COLUMN core.candidate.saved_search_id IS 'Saved search of the candidate (core.saved_search). The database refuses the delete of a search that has a candidate.';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;

ALTER TABLE core.candidate DROP CONSTRAINT candidate_saved_search_fk;
ALTER TABLE core.screen_item DROP CONSTRAINT screen_item_saved_search_fk;
ALTER TABLE core.photo_criterion DROP CONSTRAINT photo_criterion_saved_search_fk;

COMMENT ON COLUMN core.photo_criterion.saved_search_id IS 'Saved search of the criterion (core.saved_search). The package that creates core.saved_search adds the foreign key.';
COMMENT ON COLUMN core.screen_item.saved_search_id IS 'AI-screened saved search (core.saved_search). The package that creates core.saved_search adds the foreign key.';
COMMENT ON COLUMN core.candidate.saved_search_id IS 'Saved search of the candidate (core.saved_search). The package that creates core.saved_search adds the foreign key.';

RESET ROLE;

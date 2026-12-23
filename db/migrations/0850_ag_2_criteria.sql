-- migrate:up
-- Work package AG-2. Criteria service and editor (subsystem-ai-agents.md sections 5.1 and 5.3,
-- PLAN.md section 13.7 row AG-2).
--
-- The design keeps criteria_version on core.saved_search. That table belongs to UI-01 and does not exist
-- yet. This file keeps the version in its own small table core.criteria_version, one row for each saved search.
-- When UI-01 creates core.saved_search, UI-01 adds the foreign key from saved_search_id.
--
-- One trigger on core.photo_criterion enforces the rules for each writer (the criteria service, an explorer
-- edit and the undo of a change set):
--   1. A criterion stays in its saved search.
--   2. A saved search has 8 or fewer live criteria. A live criterion is active and not hidden.
--   3. 3 or fewer saved searches have live criteria (AI-screened searches).
--   4. A change of a screening column increases the criteria version of the search by 1.
--      One transaction increases the version one time only. A change of sort only does not change it.
-- The version never decreases. An undo of a change is a new change, so it also increases the version.
SET LOCAL ROLE scout_owner;

CREATE TABLE core.criteria_version (
  saved_search_id bigint PRIMARY KEY,
  version         int    NOT NULL DEFAULT 1 CHECK (version >= 1),
  version_xact    xid8,
  changed_at      timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE core.criteria_version IS 'Criteria version of each AI-screened saved search. Only the trigger of core.photo_criterion writes it. The version never decreases.';
COMMENT ON COLUMN core.criteria_version.saved_search_id IS 'Saved search (core.saved_search). The package that creates core.saved_search adds the foreign key.';
COMMENT ON COLUMN core.criteria_version.version IS 'Criteria version. Each transaction that changes a screening column of a criterion increases it by 1. A search with no row has version 1.';
COMMENT ON COLUMN core.criteria_version.version_xact IS 'Transaction of the last increase. The trigger uses it to increase the version one time in each transaction.';
COMMENT ON COLUMN core.criteria_version.changed_at IS 'Time of the last increase.';

CREATE FUNCTION core.photo_criterion_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $fn$
DECLARE
  v_live     boolean := NEW.active AND NEW.hidden_at IS NULL;
  v_was_live boolean := false;
  v_count    int;
BEGIN
  IF TG_OP = 'UPDATE' THEN
    IF NEW.saved_search_id IS DISTINCT FROM OLD.saved_search_id THEN
      RAISE EXCEPTION 'A photo criterion cannot move to another saved search.'
        USING ERRCODE = 'check_violation', CONSTRAINT = 'photo_criterion_search_fixed';
    END IF;
    -- A change of sort or of a provenance column only does not change the screen.
    IF (NEW.key, NEW.label, NEW.definition, NEW.importance, NEW.weight, NEW.where_visible,
        NEW.not_evidence, NEW.keywords, NEW.photo_tags, NEW.active, NEW.hidden_at)
       IS NOT DISTINCT FROM
       (OLD.key, OLD.label, OLD.definition, OLD.importance, OLD.weight, OLD.where_visible,
        OLD.not_evidence, OLD.keywords, OLD.photo_tags, OLD.active, OLD.hidden_at) THEN
      RETURN NEW;
    END IF;
    v_was_live := OLD.active AND OLD.hidden_at IS NULL;
  END IF;

  -- One lock for all criteria changes. The two count checks then see the rows of each finished change.
  PERFORM pg_advisory_xact_lock(hashtextextended('core.photo_criterion', 0));

  IF v_live AND NOT v_was_live THEN
    SELECT count(*) INTO v_count
      FROM core.photo_criterion
     WHERE saved_search_id = NEW.saved_search_id AND active AND hidden_at IS NULL AND id <> NEW.id;
    IF v_count >= 8 THEN
      RAISE EXCEPTION 'A saved search can have 8 active photo criteria or fewer. Remove a criterion first.'
        USING ERRCODE = 'check_violation', CONSTRAINT = 'photo_criterion_active_limit';
    END IF;
    IF v_count = 0 THEN
      SELECT count(DISTINCT saved_search_id) INTO v_count
        FROM core.photo_criterion
       WHERE active AND hidden_at IS NULL AND saved_search_id <> NEW.saved_search_id;
      IF v_count >= 3 THEN
        RAISE EXCEPTION 'Only 3 saved searches can have active photo criteria. Remove the criteria of another search first.'
          USING ERRCODE = 'check_violation', CONSTRAINT = 'photo_criterion_search_limit';
      END IF;
    END IF;
  END IF;

  INSERT INTO core.criteria_version (saved_search_id) VALUES (NEW.saved_search_id)
  ON CONFLICT (saved_search_id) DO NOTHING;
  UPDATE core.criteria_version
     SET version = version + 1, version_xact = pg_current_xact_id(), changed_at = now()
   WHERE saved_search_id = NEW.saved_search_id
     AND version_xact IS DISTINCT FROM pg_current_xact_id();
  RETURN NEW;
END $fn$;
REVOKE ALL ON FUNCTION core.photo_criterion_guard() FROM PUBLIC;
COMMENT ON FUNCTION core.photo_criterion_guard() IS 'Trigger of core.photo_criterion: the search of a criterion is fixed, 8 live criteria for each search, 3 searches with live criteria, and the criteria version increase.';

CREATE TRIGGER photo_criterion_guard
  BEFORE INSERT OR UPDATE ON core.photo_criterion
  FOR EACH ROW EXECUTE FUNCTION core.photo_criterion_guard();

-- Grants ---------------------------------------------------------------------------------------------
-- Only the trigger (owner scout_owner) writes core.criteria_version. Each role can read it.
GRANT SELECT ON core.criteria_version TO scout_app, scout_worker, scout_explorer, scout_readonly;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TRIGGER photo_criterion_guard ON core.photo_criterion;
DROP FUNCTION core.photo_criterion_guard();
DROP TABLE core.criteria_version;
RESET ROLE;

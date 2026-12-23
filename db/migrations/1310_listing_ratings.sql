-- migrate:up
-- Listing ratings (owner, 2026-11-18): a thumb up or a thumb down with a level from 1 (mild) to 5 (strong).
-- The ratings replace "Favorite", "Not for us" and the old star rating of the listing panel.
-- This file does these steps:
--   1. core.note.rating gets a new meaning on a listing: 1 to 5 is up (level 1 to 5), -1 to -5 is down.
--      0 is not allowed. Null is no rating. A rating stays allowed on a listing only.
--   2. It moves the old marks of each listing row (persons, AiR and AiF) to the new scale:
--      - a favorite gives up level 3 (rating 3). AiR and AiF rows keep their actor.
--      - "not for us" gives down level 3 (rating -3).
--      - a row with an old star rating and no favorite and no "not for us":
--        5 stars give up 3, 4 stars give up 1, 3 stars give no rating, 2 stars give down 1, 1 star gives down 3.
--   3. A trigger keeps is_favorite and dismissed in step with the rating of a listing row:
--      is_favorite is true for an up rating, dismissed is true for a down rating.
--      A write that changes only is_favorite or dismissed (an old tool, a send_to_scout item or an undo) sets
--      the rating: a new favorite gives up 3, a new "not for us" gives down 3, and clearing both clears the rating.
--      The research hooks, the feed and the agent tools read is_favorite and dismissed as before.
-- The migration prints the counts of the moved rows with RAISE NOTICE. The local test database has no rows.
SET LOCAL ROLE scout_owner;

ALTER TABLE core.note DROP CONSTRAINT note_rating_check;

DO $$
DECLARE
  fav_n int;
  dis_n int;
  star_n int;
BEGIN
  SELECT count(*) FILTER (WHERE is_favorite),
         count(*) FILTER (WHERE dismissed AND NOT is_favorite),
         count(*) FILTER (WHERE rating IS NOT NULL AND NOT is_favorite AND NOT dismissed)
    INTO fav_n, dis_n, star_n
    FROM core.note WHERE entity_type = 'listing';
  UPDATE core.note
     SET rating = CASE
                    WHEN is_favorite THEN 3
                    WHEN dismissed THEN -3
                    WHEN rating = 5 THEN 3
                    WHEN rating = 4 THEN 1
                    WHEN rating = 2 THEN -1
                    WHEN rating = 1 THEN -3
                  END
   WHERE entity_type = 'listing' AND (is_favorite OR dismissed OR rating IS NOT NULL);
  UPDATE core.note
     SET is_favorite = coalesce(rating > 0, false), dismissed = coalesce(rating < 0, false)
   WHERE entity_type = 'listing'
     AND (is_favorite IS DISTINCT FROM coalesce(rating > 0, false)
          OR dismissed IS DISTINCT FROM coalesce(rating < 0, false));
  RAISE NOTICE '1310 listing ratings: % favorites to up 3, % "not for us" to down 3, % star ratings moved.',
    fav_n, dis_n, star_n;
END $$;

ALTER TABLE core.note
  ADD CONSTRAINT note_rating_check CHECK (rating BETWEEN -5 AND 5 AND rating <> 0);
COMMENT ON COLUMN core.note.rating IS
  'Rating of a listing: 1 to 5 is a thumb up (level 1 mild to 5 strong), -1 to -5 is a thumb down. Null: no rating. Allowed on a listing only.';
COMMENT ON COLUMN core.note.is_favorite IS
  'True if the person marked the record as a favorite. On a listing a trigger keeps it equal to rating > 0.';
COMMENT ON COLUMN core.note.dismissed IS
  'True if the person marked the record as "not for us". On a listing a trigger keeps it equal to rating < 0.';

CREATE FUNCTION core.note_rating_sync() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $fn$
BEGIN
  IF NEW.entity_type <> 'listing' THEN
    RETURN NEW;
  END IF;
  IF TG_OP = 'UPDATE' AND NEW.rating IS NOT DISTINCT FROM OLD.rating
     AND (NEW.is_favorite IS DISTINCT FROM OLD.is_favorite OR NEW.dismissed IS DISTINCT FROM OLD.dismissed) THEN
    -- Only the old flags changed. The flags set the rating.
    IF NEW.is_favorite AND NEW.is_favorite IS DISTINCT FROM OLD.is_favorite THEN
      NEW.rating := CASE WHEN OLD.rating > 0 THEN OLD.rating ELSE 3 END;
    ELSIF NEW.dismissed AND NEW.dismissed IS DISTINCT FROM OLD.dismissed THEN
      NEW.rating := CASE WHEN OLD.rating < 0 THEN OLD.rating ELSE -3 END;
    ELSIF NOT NEW.is_favorite AND NOT NEW.dismissed THEN
      NEW.rating := NULL;
    END IF;
  ELSIF TG_OP = 'INSERT' AND NEW.rating IS NULL THEN
    NEW.rating := CASE WHEN NEW.is_favorite THEN 3 WHEN NEW.dismissed THEN -3 END;
  END IF;
  NEW.is_favorite := coalesce(NEW.rating > 0, false);
  NEW.dismissed := coalesce(NEW.rating < 0, false);
  RETURN NEW;
END $fn$;
COMMENT ON FUNCTION core.note_rating_sync() IS
  'Trigger function. On a listing row it keeps is_favorite (rating > 0) and dismissed (rating < 0) in step with the rating.';
CREATE TRIGGER note_rating_sync BEFORE INSERT OR UPDATE ON core.note
  FOR EACH ROW EXECUTE FUNCTION core.note_rating_sync();

RESET ROLE;

-- migrate:down
-- The down step keeps the favorites and the "not for us" marks. It clears each rating, because the old
-- star scale has no thumb down. The old star ratings do not come back.
SET LOCAL ROLE scout_owner;
DROP TRIGGER note_rating_sync ON core.note;
DROP FUNCTION core.note_rating_sync();
ALTER TABLE core.note DROP CONSTRAINT note_rating_check;
UPDATE core.note SET rating = NULL WHERE rating IS NOT NULL;
ALTER TABLE core.note ADD CONSTRAINT note_rating_check CHECK (rating BETWEEN 1 AND 5);
COMMENT ON COLUMN core.note.rating IS 'Rating from 1 to 5. Allowed on a listing only.';
COMMENT ON COLUMN core.note.is_favorite IS 'True if the person marked the record as a favorite.';
COMMENT ON COLUMN core.note.dismissed IS 'True if the person marked the record as "not for us".';
RESET ROLE;

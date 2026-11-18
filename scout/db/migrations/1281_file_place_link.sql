-- migrate:up
-- AiR follow-ups (owner feedback 2026-11-17): "Add to Files" on places and areas.
--
-- A File can link to a place (a campground or another place of core.place) or to an area of core.area
-- (a neighborhood, a city or a ZIP). The map finds the File of the record and shows "Open" in place of "Add".
-- The links have no foreign key, like saved_area_id. A deleted record leaves the File as it is.
SET LOCAL ROLE scout_owner;

ALTER TABLE core.file ADD COLUMN place_id bigint, ADD COLUMN area_id bigint;
COMMENT ON COLUMN core.file.place_id IS 'Place of the File (core.place, for example a campground). No foreign key.';
COMMENT ON COLUMN core.file.area_id IS 'Area of the File (core.area, for example a neighborhood). No foreign key.';
CREATE INDEX file_place_ix ON core.file (place_id) WHERE place_id IS NOT NULL;
CREATE INDEX file_area_ix ON core.file (area_id) WHERE area_id IS NOT NULL;
CREATE INDEX file_saved_area_ix ON core.file (saved_area_id) WHERE saved_area_id IS NOT NULL;
RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP INDEX core.file_saved_area_ix;
DROP INDEX core.file_area_ix;
DROP INDEX core.file_place_ix;
ALTER TABLE core.file DROP COLUMN area_id, DROP COLUMN place_id;
RESET ROLE;

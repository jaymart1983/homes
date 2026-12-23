-- migrate:up
-- AiR follow-ups round 4 (owner, 2026-11-17): AiR and AiF save a Saved Area from research.
-- Example: "research Daybreak". AiF finds the community boundary on the web and saves the area "Daybreak".
-- This file does these steps:
--   1. It adds the sources air and aif to core.saved_area.source.
--   2. It adds core.saved_area.note: how AiR or AiF found the boundary.
--   3. It lets the worker (the AiR tools) add and change areas.
--   4. It adds the live event kind area. The map then shows a new area with no reload.
SET LOCAL ROLE scout_owner;

ALTER TABLE core.saved_area DROP CONSTRAINT saved_area_source_check;
ALTER TABLE core.saved_area
  ADD CONSTRAINT saved_area_source_check CHECK (source IN ('bounds', 'drawn', 'seed', 'air', 'aif'));
COMMENT ON COLUMN core.saved_area.source IS 'Origin of the polygon: bounds (a saved map view), drawn (a polygon that a person drew), seed (a migration row), air or aif (AiR or AiF saved it from research).';

ALTER TABLE core.saved_area ADD COLUMN note text CHECK (note IS NULL OR length(note) <= 1000);
COMMENT ON COLUMN core.saved_area.note IS 'How AiR or AiF found the boundary, for example "County GIS polygon" with the source URL. Null for an area of a person.';

GRANT INSERT, UPDATE ON core.saved_area TO scout_worker;

ALTER TABLE ops.air_event DROP CONSTRAINT air_event_kind_check;
ALTER TABLE ops.air_event
  ADD CONSTRAINT air_event_kind_check CHECK (kind IN ('delta', 'message', 'run', 'file', 'spend', 'area'));
COMMENT ON COLUMN ops.air_event.kind IS 'delta, message, run, file, spend or area (AIR-PLAN 3.5). area: AiR or AiF saved a Saved Area.';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM ops.air_event WHERE kind = 'area';
ALTER TABLE ops.air_event DROP CONSTRAINT air_event_kind_check;
ALTER TABLE ops.air_event
  ADD CONSTRAINT air_event_kind_check CHECK (kind IN ('delta', 'message', 'run', 'file', 'spend'));
REVOKE INSERT, UPDATE ON core.saved_area FROM scout_worker;
ALTER TABLE core.saved_area DROP COLUMN note;
UPDATE core.saved_area SET source = 'drawn' WHERE source IN ('air', 'aif');
ALTER TABLE core.saved_area DROP CONSTRAINT saved_area_source_check;
ALTER TABLE core.saved_area ADD CONSTRAINT saved_area_source_check CHECK (source IN ('bounds', 'drawn', 'seed'));
RESET ROLE;

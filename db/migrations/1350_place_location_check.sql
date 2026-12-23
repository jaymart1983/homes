-- migrate:up
-- Place location check (branch place-quality, 2026-11-18). Some single-source Overture places have a wrong
-- point (example: place 12255 "Starbucks", no Starbucks within 2 km of the point).
--
-- This file adds:
-- 1. Three columns on core.place: the location class, its reason code and the time of the check.
--    The class does not hide a row. The map hides the class suspect by default. AiR, AiF and MCP read it.
-- 2. The source location-check (trust_rank 65). A moved point gets field_source.geom = this source.
--    Overture (70) then cannot write the point again. OpenStreetMap (60) and a person (10) still can.
-- 3. core.place_location_fix: the history of each moved point. The command revert restores the old point.
-- 4. core.place_address_check: the cached result of the address point lookup of a place
--    (UGRC Utah address points or Ada County address points). The parcels hold no situs address.
-- 5. jobs.place_photo_match.name_signal: what the Google Text Search of the place card said about the
--    name. No Google coordinate is stored.
--
-- Runbook: scout/ops/runbooks/place-location-check.md.
SET LOCAL ROLE scout_owner;

-- 1. Columns on core.place ----------------------------------------------------------------------------------
ALTER TABLE core.place
  ADD COLUMN location_class text
    CHECK (location_class IN ('verified', 'moved', 'suspect', 'unknown', 'reported')),
  ADD COLUMN location_reason text CHECK (location_reason ~ '^[a-z0-9-]{1,40}$'),
  ADD COLUMN location_checked_at timestamptz;
CREATE INDEX place_location_class_ix ON core.place (location_class) WHERE location_class IN ('suspect', 'moved');
COMMENT ON COLUMN core.place.location_class IS 'Result of the location check: verified (a second source agrees), moved (the point moved to the address point), suspect (single source and a signal that the point is wrong), unknown, or reported (a person reported a wrong location). The map hides suspect by default. Null: not checked.';
COMMENT ON COLUMN core.place.location_reason IS 'Reason code of location_class, for example osm, overture-datasets, nearby-record, address-point, google-name-far, address-unparseable or person.';
COMMENT ON COLUMN core.place.location_checked_at IS 'Time when the location check last wrote location_class.';

-- 2. Source ----------------------------------------------------------------------------------------------
INSERT INTO core.source (slug, name, kind, licence, attribution, trust_rank)
VALUES ('location-check', 'Scout location check (address points)', 'import',
        'CC BY 4.0 (UGRC address points), Ada County address points', 'UGRC SGID, Ada County', 65)
ON CONFLICT (slug) DO NOTHING;

-- 3. History of the moved points --------------------------------------------------------------------------
CREATE TABLE core.place_location_fix (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  place_id         bigint NOT NULL REFERENCES core.place(id) ON DELETE CASCADE,
  run_id           bigint REFERENCES jobs.run(id),
  old_geom         geography(Point, 4326) NOT NULL,
  new_geom         geography(Point, 4326) NOT NULL,
  old_geom_source  smallint REFERENCES core.source(id),
  distance_m       real NOT NULL CHECK (distance_m >= 0),
  matched_address  text,
  layer            text NOT NULL CHECK (layer IN ('ugrc', 'ada')),
  created_at       timestamptz NOT NULL DEFAULT now(),
  reverted_at      timestamptz,
  reverted_by      text,
  CHECK ((reverted_at IS NULL) = (reverted_by IS NULL))
);
ALTER TABLE core.place_location_fix OWNER TO scout_owner;
CREATE INDEX place_location_fix_place_ix ON core.place_location_fix (place_id, id DESC);
COMMENT ON TABLE core.place_location_fix IS 'History of each place point that the location check moved to an address point. The revert command restores old_geom.';
COMMENT ON COLUMN core.place_location_fix.id IS 'Row id.';
COMMENT ON COLUMN core.place_location_fix.place_id IS 'Place (core.place).';
COMMENT ON COLUMN core.place_location_fix.run_id IS 'Run of the location check (jobs.run). Null for a command with no run.';
COMMENT ON COLUMN core.place_location_fix.old_geom IS 'Point before the move.';
COMMENT ON COLUMN core.place_location_fix.new_geom IS 'Point after the move: the address point.';
COMMENT ON COLUMN core.place_location_fix.old_geom_source IS 'field_source.geom before the move (core.source).';
COMMENT ON COLUMN core.place_location_fix.distance_m IS 'Distance from the old point to the new point in meters.';
COMMENT ON COLUMN core.place_location_fix.matched_address IS 'Full address of the address point.';
COMMENT ON COLUMN core.place_location_fix.layer IS 'Address point layer: ugrc (Utah) or ada (Ada County).';
COMMENT ON COLUMN core.place_location_fix.created_at IS 'Time of the move.';
COMMENT ON COLUMN core.place_location_fix.reverted_at IS 'Time of the revert. Null while the move is active.';
COMMENT ON COLUMN core.place_location_fix.reverted_by IS 'Actor text of the revert.';

GRANT SELECT, INSERT, UPDATE ON core.place_location_fix TO scout_worker;
GRANT SELECT ON core.place_location_fix TO scout_app, scout_explorer, scout_readonly;

-- 4. Address point lookups ------------------------------------------------------------------------------
CREATE TABLE core.place_address_check (
  place_id         bigint PRIMARY KEY REFERENCES core.place(id) ON DELETE CASCADE,
  address_key      text NOT NULL CHECK (address_key ~ '^[A-Z0-9| ]{3,120}$'),
  layer            text NOT NULL CHECK (layer IN ('ugrc', 'ada')),
  outcome          text NOT NULL CHECK (outcome IN ('match', 'none', 'ambiguous', 'error')),
  point            geography(Point, 4326),
  matched_address  text,
  candidates       smallint NOT NULL DEFAULT 0 CHECK (candidates >= 0),
  checked_at       timestamptz NOT NULL DEFAULT now(),
  CHECK ((outcome = 'match') = (point IS NOT NULL))
);
ALTER TABLE core.place_address_check OWNER TO scout_owner;
CREATE INDEX place_address_check_at_ix ON core.place_address_check (checked_at);
COMMENT ON TABLE core.place_address_check IS 'Last address point lookup of a place: the address point of its street address, from UGRC (Utah) or Ada County. The location check reads it.';
COMMENT ON COLUMN core.place_address_check.place_id IS 'Place (core.place).';
COMMENT ON COLUMN core.place_address_check.address_key IS 'Normalized address of the lookup: number|direction|street|state. A new address of the place gives a new lookup.';
COMMENT ON COLUMN core.place_address_check.layer IS 'Address point layer: ugrc (Utah) or ada (Ada County).';
COMMENT ON COLUMN core.place_address_check.outcome IS 'match (one address point), none, ambiguous (points far apart with no city match) or error.';
COMMENT ON COLUMN core.place_address_check.point IS 'The address point of a match (WGS 84).';
COMMENT ON COLUMN core.place_address_check.matched_address IS 'Full address of the matched address point.';
COMMENT ON COLUMN core.place_address_check.candidates IS 'Count of address points with the same number and street near the place.';
COMMENT ON COLUMN core.place_address_check.checked_at IS 'Time of the lookup.';

GRANT SELECT, INSERT, UPDATE, DELETE ON core.place_address_check TO scout_worker;
GRANT SELECT ON core.place_address_check TO scout_app, scout_explorer, scout_readonly;

-- 5. Google name signal -----------------------------------------------------------------------------------
ALTER TABLE jobs.place_photo_match
  ADD COLUMN name_signal text CHECK (name_signal IN ('near', 'spot', 'far'));
COMMENT ON COLUMN jobs.place_photo_match.name_signal IS 'Name signal of the last Text Search: near (a similar name within 200 m), spot (another name at the same spot), far (the same name only beyond 200 m) or null. No Google coordinate is stored.';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
ALTER TABLE jobs.place_photo_match DROP COLUMN name_signal;
DROP TABLE core.place_address_check;
DROP TABLE core.place_location_fix;
UPDATE core.place p SET field_source = p.field_source - 'geom'
  FROM core.source s
 WHERE s.slug = 'location-check' AND p.field_source ->> 'geom' = s.id::text;
DELETE FROM core.source s
 WHERE s.slug = 'location-check'
   AND NOT EXISTS (SELECT 1 FROM core.place p WHERE p.source_id = s.id)
   AND NOT EXISTS (SELECT 1 FROM jobs.run j WHERE j.source_id = s.id);
DROP INDEX core.place_location_class_ix;
ALTER TABLE core.place DROP COLUMN location_checked_at, DROP COLUMN location_reason, DROP COLUMN location_class;
RESET ROLE;

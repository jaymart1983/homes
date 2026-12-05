-- migrate:up
-- Work package AI-13. Place loader change of subsystem-area-intel.md sections 6.6 and 7.3.
-- PostgreSQL sets core.place.rule_area_id by point-in-polygon on the core.area rows with
-- is_rule_area = true. No other area row can become the rule area of a place.
-- A trigger does the work, so each loader (Overture, OSM, legacy import, explorer) gets the same value.
-- P0-04 seeds the 4 rule-area rows. This file adds core.rule_area_part, a lookup copy of the
-- rule-area polygons in small parts. A test with the full county polygons took about 0.4 s for each point.
SET LOCAL ROLE scout_owner;

-- Lookup parts --------------------------------------------------------------------------------------------

CREATE TABLE core.rule_area_part (
  area_id  int  NOT NULL REFERENCES core.area(id) ON DELETE CASCADE,
  part_no  int  NOT NULL CHECK (part_no >= 1),
  geom     geometry(Polygon, 4326) NOT NULL,
  PRIMARY KEY (area_id, part_no)
);
CREATE INDEX rule_area_part_gix ON core.rule_area_part USING gist (geom);
COMMENT ON TABLE core.rule_area_part IS 'Lookup copy of each active rule-area polygon (core.area, is_rule_area true) in parts of 128 points or fewer. Triggers on core.area keep it current. Do not edit it.';
COMMENT ON COLUMN core.rule_area_part.area_id IS 'Rule area (core.area) of the part.';
COMMENT ON COLUMN core.rule_area_part.part_no IS 'Number of the part in its rule area, from 1.';
COMMENT ON COLUMN core.rule_area_part.geom IS 'Part of the rule-area polygon (WGS 84, planar coordinates as in the area seed).';
GRANT SELECT ON core.rule_area_part TO scout_app, scout_worker, scout_explorer;

-- Write the parts of one area again. An area that is not an active rule area gets no part.
CREATE FUNCTION core.rule_area_part_refresh(p_area_id int) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public AS $fn$
  DELETE FROM core.rule_area_part WHERE area_id = p_area_id;
  INSERT INTO core.rule_area_part (area_id, part_no, geom)
  SELECT a.id, row_number() OVER (), s.geom
    FROM core.area a
   CROSS JOIN LATERAL ST_Subdivide(a.geom::geometry, 128) AS s(geom)
   WHERE a.id = p_area_id AND a.is_rule_area AND a.hidden_at IS NULL;
$fn$;
COMMENT ON FUNCTION core.rule_area_part_refresh(int) IS
  'Writes the lookup parts (core.rule_area_part) of one area again (AI-13).';
REVOKE ALL ON FUNCTION core.rule_area_part_refresh(int) FROM PUBLIC;

-- The rule area of one point. The rule areas do not overlap. The area seed keeps a gap of about
-- 0.5 m between Salt Lake City and the other Salt Lake County cities. A point in that gap gets the
-- nearest rule area within 1 m. A point farther away from all rule areas gets NULL.
CREATE FUNCTION core.place_rule_area(p_geom geography) RETURNS int
LANGUAGE sql STABLE PARALLEL SAFE SET search_path = pg_catalog, public AS $fn$
  SELECT COALESCE(
    (SELECT r.area_id FROM core.rule_area_part r
      WHERE ST_Covers(r.geom, p_geom::geometry)
      ORDER BY r.area_id LIMIT 1),
    (SELECT r.area_id FROM core.rule_area_part r
      WHERE r.geom && ST_Expand(p_geom::geometry, 0.00002)
        AND ST_DWithin(r.geom::geography, p_geom, 1.0)
      ORDER BY ST_Distance(r.geom::geography, p_geom), r.area_id LIMIT 1))
$fn$;
COMMENT ON FUNCTION core.place_rule_area(geography) IS
  'Returns the id of the rule area (core.area, is_rule_area true) that contains the point. Returns NULL outside all rule areas (AI-13).';
REVOKE ALL ON FUNCTION core.place_rule_area(geography) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.place_rule_area(geography) TO scout_app, scout_worker, scout_explorer;

-- Fill the parts and the column for the rows that exist before this migration.
SELECT core.rule_area_part_refresh(id) FROM core.area WHERE is_rule_area;
UPDATE core.place p SET rule_area_id = c.rid
  FROM (SELECT id, core.place_rule_area(geom) AS rid FROM core.place) c
 WHERE p.id = c.id AND p.rule_area_id IS DISTINCT FROM c.rid;

-- Place trigger -------------------------------------------------------------------------------------------

-- Row trigger on core.place. It replaces each value that a loader or a person sends.
CREATE FUNCTION core.place_set_rule_area() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $fn$
BEGIN
  -- An update that changes neither the point nor the rule area keeps the stored value.
  IF TG_OP = 'UPDATE'
     AND ST_AsEWKB(NEW.geom::geometry) IS NOT DISTINCT FROM ST_AsEWKB(OLD.geom::geometry)
     AND NEW.rule_area_id IS NOT DISTINCT FROM OLD.rule_area_id THEN
    RETURN NEW;
  END IF;
  NEW.rule_area_id := core.place_rule_area(NEW.geom);
  RETURN NEW;
END $fn$;
COMMENT ON FUNCTION core.place_set_rule_area() IS
  'Trigger function. Sets core.place.rule_area_id from the point. A loader cannot set another value (AI-13).';
REVOKE ALL ON FUNCTION core.place_set_rule_area() FROM PUBLIC;

CREATE TRIGGER place_set_rule_area BEFORE INSERT OR UPDATE OF geom, rule_area_id ON core.place
  FOR EACH ROW EXECUTE FUNCTION core.place_set_rule_area();

-- Area triggers -------------------------------------------------------------------------------------------

-- Row trigger on core.area. When a rule area gets a new polygon, or a row becomes a rule area or stops
-- being one, the function writes its parts again. Then the places near the old and the new polygon
-- get their rule area again.
-- The function runs as scout_owner, so a role that can change core.area needs no other privilege.
CREATE FUNCTION core.area_sync_place_rule_area() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $fn$
BEGIN
  PERFORM core.rule_area_part_refresh(NEW.id);
  UPDATE core.place p SET rule_area_id = c.rid
    FROM (SELECT q.id, core.place_rule_area(q.geom) AS rid
            FROM core.place q
           WHERE q.geom && NEW.geom
              OR (TG_OP = 'UPDATE' AND (q.geom && OLD.geom OR q.rule_area_id = OLD.id))) c
   WHERE p.id = c.id AND p.rule_area_id IS DISTINCT FROM c.rid;
  RETURN NULL;
END $fn$;
COMMENT ON FUNCTION core.area_sync_place_rule_area() IS
  'Trigger function. Writes the parts of a changed rule area and sets core.place.rule_area_id again for the places near it (AI-13).';
REVOKE ALL ON FUNCTION core.area_sync_place_rule_area() FROM PUBLIC;

CREATE TRIGGER area_rule_area_insert AFTER INSERT ON core.area
  FOR EACH ROW WHEN (NEW.is_rule_area)
  EXECUTE FUNCTION core.area_sync_place_rule_area();

CREATE TRIGGER area_rule_area_update AFTER UPDATE OF geom, is_rule_area, hidden_at ON core.area
  FOR EACH ROW WHEN ((OLD.is_rule_area OR NEW.is_rule_area)
                     AND (OLD.is_rule_area IS DISTINCT FROM NEW.is_rule_area
                          OR OLD.hidden_at IS DISTINCT FROM NEW.hidden_at
                          OR ST_AsEWKB(OLD.geom::geometry) IS DISTINCT FROM ST_AsEWKB(NEW.geom::geometry)))
  EXECUTE FUNCTION core.area_sync_place_rule_area();

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TRIGGER IF EXISTS area_rule_area_update ON core.area;
DROP TRIGGER IF EXISTS area_rule_area_insert ON core.area;
DROP TRIGGER IF EXISTS place_set_rule_area ON core.place;
DROP FUNCTION IF EXISTS core.area_sync_place_rule_area();
DROP FUNCTION IF EXISTS core.place_set_rule_area();
DROP FUNCTION IF EXISTS core.place_rule_area(geography);
DROP FUNCTION IF EXISTS core.rule_area_part_refresh(int);
DROP TABLE IF EXISTS core.rule_area_part;
RESET ROLE;

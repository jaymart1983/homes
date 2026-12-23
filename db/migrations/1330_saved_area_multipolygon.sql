-- migrate:up
-- Saved Areas with complex boundaries (owner, 2026-11-18). AiR and AiF save a city boundary or an area
-- along a river from research. Such a boundary can have several parts (a MultiPolygon) and holes.
-- This file does these steps:
--   1. It changes core.saved_area.geom from geography(Polygon) to geography(Geometry).
--   2. It adds a check: the shape is a Polygon or a MultiPolygon.
-- scout.core.saved_areas checks each shape with ST_IsValid and repairs it with ST_MakeValid.
SET LOCAL ROLE scout_owner;

ALTER TABLE core.saved_area
  ALTER COLUMN geom TYPE geography(Geometry, 4326) USING geom::geography(Geometry, 4326);
ALTER TABLE core.saved_area
  ADD CONSTRAINT saved_area_geom_type_check
  CHECK (ST_GeometryType(geom::geometry) IN ('ST_Polygon', 'ST_MultiPolygon'));
COMMENT ON COLUMN core.saved_area.geom IS 'Area shape (WGS 84): a Polygon or a MultiPolygon with 2,000 points or fewer. A saved view is the rectangle of the map bounds. A person draws one ring. AiR and AiF can save several parts and holes.';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
-- A MultiPolygon keeps only its largest part.
UPDATE core.saved_area a
   SET geom = (SELECT d.geom::geography
                 FROM ST_Dump(a.geom::geometry) d
                ORDER BY ST_Area(d.geom) DESC
                LIMIT 1)
 WHERE ST_GeometryType(a.geom::geometry) = 'ST_MultiPolygon';
ALTER TABLE core.saved_area DROP CONSTRAINT saved_area_geom_type_check;
ALTER TABLE core.saved_area
  ALTER COLUMN geom TYPE geography(Polygon, 4326) USING geom::geography(Polygon, 4326);
COMMENT ON COLUMN core.saved_area.geom IS 'Area polygon (WGS 84). A saved view is the rectangle of the map bounds.';
RESET ROLE;

-- migrate:up
-- Work package L1c. Search parts (subsystem-listings.md section 5.1 and 11, PLAN.md section 13.3).
-- Work package L1 (0012) created jobs.search_part. This file adds a stable label, the test row count
-- and a check of the query shape. It adds two SQL functions for the query polygon of a tile.
-- It adds the provider row realtyapi-redfin, because each search part needs it. The row is off.
-- The seed scout/db/seeds/search_parts.sql writes the parts after the area seed.
SET LOCAL ROLE scout_owner;

-- The provider of the listing searches (subsystem-listings.md section 6.4). It is off after install.
-- Only the owner turns it on in the Jobs page (owner action O6). Work packages L2 and L3 add the
-- budget and egress values to this row with an UPDATE.
INSERT INTO jobs.provider (key, name, hosts)
VALUES ('realtyapi-redfin', 'RealtyAPI, Redfin endpoints', ARRAY['redfin.realtyapi.io'])
ON CONFLICT (key) DO NOTHING;

-- Columns ------------------------------------------------------------------------------------------

ALTER TABLE jobs.search_part
  ADD COLUMN label     text NOT NULL DEFAULT ('part-' || gen_random_uuid()::text)
                       CHECK (label ~ '^[a-z0-9][a-z0-9-]{0,79}$'),
  ADD COLUMN test_rows int  CHECK (test_rows >= 0),
  ADD CONSTRAINT search_part_label_key UNIQUE (provider_key, label),
  -- A polygon part holds a closed ring of 4 or more [longitude, latitude] points.
  -- A location part holds a locationName text.
  -- coalesce turns a missing key (null) into false. A CHECK accepts null.
  ADD CONSTRAINT search_part_query_shape CHECK (coalesce(
    CASE kind
      WHEN 'polygon' THEN jsonb_typeof(query -> 'polygon') = 'array'
                          AND jsonb_array_length(query -> 'polygon') >= 4
                          AND query -> 'polygon' -> 0 = query -> 'polygon' -> -1
      WHEN 'location' THEN jsonb_typeof(query -> 'locationName') = 'string'
                           AND btrim(query ->> 'locationName') <> ''
      ELSE false
    END, false));

COMMENT ON COLUMN jobs.search_part.label IS 'Stable key of the part for the provider, for example ut-salt-lake-county-t01. The seed updates a part by this key.';
COMMENT ON COLUMN jobs.search_part.test_rows IS 'Row count of the tile rectangle in the test coordinates of 2026-11-14. An upper bound. Null for a location part.';
COMMENT ON COLUMN jobs.search_part.query IS 'Query of the part. Polygon: {"polygon": closed ring of [longitude, latitude]}. Location: {"locationName": text}.';

-- Functions ----------------------------------------------------------------------------------------

-- The query polygon of one tile: the rectangle cut to the area polygon plus a margin.
-- The margin must be larger than the tolerance. Then the polygon still covers the area part of the tile.
-- Holes of the area are filled. A cut with two or more pieces gives their convex hull.
-- The result is a closed ring of [longitude, latitude] points with 6 decimal places, or null.
CREATE FUNCTION jobs.search_part_ring(
  p_area_id       int,
  p_west          float8,
  p_south         float8,
  p_east          float8,
  p_north         float8,
  p_margin_m      float8,
  p_tolerance_deg float8
) RETURNS jsonb
LANGUAGE sql STABLE PARALLEL SAFE
SET search_path = pg_catalog, public
AS $fn$
  WITH hull AS (
    SELECT ST_SimplifyPreserveTopology(ST_Buffer(a.geom, p_margin_m)::geometry, p_tolerance_deg) AS g
      FROM core.area a
     WHERE a.id = p_area_id
       AND p_margin_m > p_tolerance_deg * 111320
  ), shell AS (
    SELECT ST_UnaryUnion(ST_Collect(ST_MakePolygon(ST_ExteriorRing(d.geom)))) AS g
      FROM hull, ST_Dump(hull.g) AS d
  ), cut AS (
    SELECT ST_CollectionExtract(
             ST_Intersection(shell.g, ST_MakeEnvelope(p_west, p_south, p_east, p_north, 4326)), 3) AS g
      FROM shell
  ), one AS (
    SELECT CASE WHEN ST_NumGeometries(g) = 1 THEN ST_GeometryN(g, 1) ELSE ST_ConvexHull(g) END AS g
      FROM cut
     WHERE NOT ST_IsEmpty(g)
  )
  SELECT ST_AsGeoJSON(ST_ForcePolygonCCW(g), 6)::jsonb -> 'coordinates' -> 0
    FROM one
$fn$;
COMMENT ON FUNCTION jobs.search_part_ring(int, float8, float8, float8, float8, float8, float8) IS
  'Query polygon of a search tile: the rectangle cut to the area polygon plus a margin in meters, simplified by a tolerance in degrees. Returns a closed ring, longitude first, or null.';

-- The polygon of a search part query, for checks and for the area filter.
CREATE FUNCTION jobs.search_part_geom(p_query jsonb) RETURNS geometry
LANGUAGE sql IMMUTABLE PARALLEL SAFE
SET search_path = pg_catalog, public
AS $fn$
  SELECT ST_MakePolygon(ST_SetSRID(ST_MakeLine(ARRAY(
           SELECT ST_MakePoint((pt ->> 0)::float8, (pt ->> 1)::float8)
             FROM jsonb_array_elements(p_query -> 'polygon') WITH ORDINALITY AS e(pt, n)
            ORDER BY n)), 4326))
   WHERE jsonb_typeof(p_query -> 'polygon') = 'array'
$fn$;
COMMENT ON FUNCTION jobs.search_part_geom(jsonb) IS
  'Polygon (WGS 84) of a search part query with a "polygon" ring. Null for a location query.';

REVOKE ALL ON FUNCTION jobs.search_part_ring(int, float8, float8, float8, float8, float8, float8) FROM PUBLIC;
REVOKE ALL ON FUNCTION jobs.search_part_geom(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION jobs.search_part_ring(int, float8, float8, float8, float8, float8, float8)
  TO scout_app, scout_worker;
GRANT EXECUTE ON FUNCTION jobs.search_part_geom(jsonb) TO scout_app, scout_worker, scout_explorer;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP FUNCTION jobs.search_part_geom(jsonb);
DROP FUNCTION jobs.search_part_ring(int, float8, float8, float8, float8, float8, float8);
DELETE FROM jobs.search_part WHERE provider_key = 'realtyapi-redfin';
ALTER TABLE jobs.search_part
  DROP CONSTRAINT search_part_query_shape,
  DROP CONSTRAINT search_part_label_key,
  DROP COLUMN test_rows,
  DROP COLUMN label;
COMMENT ON COLUMN jobs.search_part.query IS 'Query of the part: a polygon ring (longitude first) or a locationName.';
-- Roll back each later migration that refers to the provider row before this step.
DELETE FROM jobs.provider p
 WHERE p.key = 'realtyapi-redfin'
   AND NOT EXISTS (SELECT 1 FROM jobs.search_part s WHERE s.provider_key = p.key);
RESET ROLE;

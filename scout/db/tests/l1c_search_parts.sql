-- Database checks of work package L1c (subsystem-listings.md section 5.1 and 11, PLAN.md section 13.3).
-- scout/ops/ci/migrations.sh runs each file in scout/db/tests/ after the migrations and the seeds,
-- as the superuser. Each check raises an error on a failure. The file rolls back each test row.
\set ON_ERROR_STOP on
BEGIN;

CREATE FUNCTION pg_temp.l1c_expect_error(p_sql text, p_label text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  BEGIN
    EXECUTE p_sql;
  EXCEPTION WHEN OTHERS THEN
    RETURN;
  END;
  RAISE EXCEPTION 'Check failed: % (the statement did not fail)', p_label;
END $$;

-- 1. The provider row exists and is off.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM jobs.provider
                  WHERE key = 'realtyapi-redfin' AND NOT enabled AND 'redfin.realtyapi.io' = ANY (hosts)) THEN
    RAISE EXCEPTION 'Check failed: the provider realtyapi-redfin is missing, is on, or has no host.';
  END IF;
END $$;

-- 2. Each collection area has polygon parts (on) and one location part (off). No other area has a part.
DO $$
DECLARE
  r record;
BEGIN
  FOR r IN
    SELECT a.slug,
           count(*) FILTER (WHERE s.kind = 'polygon' AND s.enabled)      AS polygons_on,
           count(*) FILTER (WHERE s.kind = 'location')                    AS locations,
           count(*) FILTER (WHERE s.kind = 'location' AND s.enabled)      AS locations_on
      FROM core.area a
      LEFT JOIN jobs.search_part s ON s.area_id = a.id AND s.provider_key = 'realtyapi-redfin'
     WHERE a.collect
     GROUP BY a.slug
  LOOP
    IF r.polygons_on = 0 OR r.locations <> 1 OR r.locations_on <> 0 THEN
      RAISE EXCEPTION 'Check failed: area % has % polygon parts on, % location parts, % location parts on.',
        r.slug, r.polygons_on, r.locations, r.locations_on;
    END IF;
  END LOOP;
  IF (SELECT count(DISTINCT a.slug) FROM core.area a WHERE a.collect) <> 2 THEN
    RAISE EXCEPTION 'Check failed: there must be exactly 2 collection areas (Salt Lake County and Lehi).';
  END IF;
  IF EXISTS (SELECT 1 FROM jobs.search_part s JOIN core.area a ON a.id = s.area_id
              WHERE s.provider_key = 'realtyapi-redfin' AND NOT a.collect) THEN
    RAISE EXCEPTION 'Check failed: a search part has an area that is not a collection area.';
  END IF;
END $$;

-- 3. Each polygon part is a valid polygon with a small ring and fewer than 800 test rows.
DO $$
DECLARE
  r record;
BEGIN
  FOR r IN
    SELECT s.label, s.test_rows, jsonb_array_length(s.query -> 'polygon') AS points,
           jobs.search_part_geom(s.query) AS g
      FROM jobs.search_part s
     WHERE s.provider_key = 'realtyapi-redfin' AND s.kind = 'polygon'
  LOOP
    IF r.g IS NULL OR NOT ST_IsValid(r.g) OR ST_IsEmpty(r.g) THEN
      RAISE EXCEPTION 'Check failed: the polygon of % is not valid.', r.label;
    END IF;
    IF r.points > 400 THEN
      RAISE EXCEPTION 'Check failed: the ring of % has % points. The maximum is 400.', r.label, r.points;
    END IF;
    IF r.test_rows IS NULL OR r.test_rows >= 800 THEN
      RAISE EXCEPTION 'Check failed: the part % has % test rows. The limit is fewer than 800.',
        r.label, r.test_rows;
    END IF;
    IF NOT ST_IsPolygonCCW(r.g) THEN
      RAISE EXCEPTION 'Check failed: the ring of % is not counterclockwise.', r.label;
    END IF;
  END LOOP;
END $$;

-- 4. The polygon parts of each area cover the area polygon with no gap, and they do not overlap.
DO $$
DECLARE
  r record;
BEGIN
  FOR r IN
    WITH parts AS (
      SELECT s.area_id, s.label, jobs.search_part_geom(s.query) AS g
        FROM jobs.search_part s
       WHERE s.provider_key = 'realtyapi-redfin' AND s.kind = 'polygon' AND s.enabled
    ), overlap AS (
      -- The intersection of two tiles that touch is a line with no area.
      SELECT x.area_id, sum(ST_Area(ST_Transform(ST_CollectionExtract(ST_Intersection(x.g, y.g), 3), 5070))) AS m2
        FROM parts x JOIN parts y ON y.area_id = x.area_id AND x.label < y.label
       GROUP BY x.area_id
    )
    -- The geometry operations use longitude and latitude as plane coordinates, as the tiles do.
    -- ST_Transform to EPSG:5070 (CONUS Albers) then gives the result in square meters.
    SELECT a.slug,
           ST_Area(ST_Transform(ST_Difference(a.geom::geometry, ST_Union(p.g)), 5070)) AS gap_m2,
           coalesce(max(o.m2), 0) AS overlap_m2,
           ST_Covers(ST_Union(p.g), a.geom::geometry) AS covers
      FROM core.area a
      JOIN parts p ON p.area_id = a.id
      LEFT JOIN overlap o ON o.area_id = a.id
     WHERE a.collect
     GROUP BY a.slug, a.geom
  LOOP
    IF NOT r.covers OR r.gap_m2 > 0 THEN
      RAISE EXCEPTION 'Check failed: the parts of % leave a gap of % square meters.', r.slug, r.gap_m2;
    END IF;
    IF r.overlap_m2 > 1 THEN
      RAISE EXCEPTION 'Check failed: the parts of % overlap by % square meters.', r.slug, r.overlap_m2;
    END IF;
  END LOOP;
END $$;

-- 5. The ring function gives null for a tile outside the area, and for a margin that is too small.
DO $$
DECLARE
  slco int := (SELECT id FROM core.area WHERE slug = 'ut-salt-lake-county');
BEGIN
  IF jobs.search_part_ring(slco, -100.0, 30.0, -99.9, 30.1, 200, 0.001) IS NOT NULL THEN
    RAISE EXCEPTION 'Check failed: a tile outside the area gave a ring.';
  END IF;
  IF jobs.search_part_ring(slco, -112.0, 40.6, -111.9, 40.7, 50, 0.001) IS NOT NULL THEN
    RAISE EXCEPTION 'Check failed: a margin smaller than the tolerance gave a ring.';
  END IF;
  IF jobs.search_part_ring(slco, -112.0, 40.6, -111.9, 40.7, 200, 0.001) IS NULL THEN
    RAISE EXCEPTION 'Check failed: a tile inside the area gave no ring.';
  END IF;
END $$;

-- 6. The query shape check and the label key.
INSERT INTO jobs.provider (key, name) VALUES ('l1c-test', 'L1c test provider');
INSERT INTO jobs.search_part (provider_key, area_id, kind, query)
SELECT 'l1c-test', id, 'location', '{"locationName": "Lehi, UT"}' FROM core.area WHERE slug = 'ut-lehi';
INSERT INTO jobs.search_part (provider_key, label, area_id, kind, query)
SELECT 'l1c-test', 'l1c-square', id, 'polygon', '{"polygon": [[-111.9,40.4],[-111.8,40.4],[-111.8,40.5],[-111.9,40.4]]}'
  FROM core.area WHERE slug = 'ut-lehi';
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM jobs.search_part WHERE provider_key = 'l1c-test' AND label LIKE 'part-%') THEN
    RAISE EXCEPTION 'Check failed: a part with no label did not get a default label.';
  END IF;
END $$;
SELECT pg_temp.l1c_expect_error($$INSERT INTO jobs.search_part (provider_key, label, area_id, kind, query)
  SELECT 'l1c-test', 'l1c-square', id, 'location', '{"locationName": "Lehi, UT"}' FROM core.area WHERE slug = 'ut-lehi'$$,
  'a second part with the same label');
SELECT pg_temp.l1c_expect_error($$INSERT INTO jobs.search_part (provider_key, area_id, kind, query)
  SELECT 'l1c-test', id, 'polygon', '{"locationName": "Lehi, UT"}' FROM core.area WHERE slug = 'ut-lehi'$$,
  'a polygon part with a location query');
SELECT pg_temp.l1c_expect_error($$INSERT INTO jobs.search_part (provider_key, area_id, kind, query)
  SELECT 'l1c-test', id, 'polygon', '{"polygon": [[-111.9,40.4],[-111.8,40.4],[-111.8,40.5],[-111.7,40.5]]}'
    FROM core.area WHERE slug = 'ut-lehi'$$,
  'a polygon part with a ring that is not closed');
SELECT pg_temp.l1c_expect_error($$INSERT INTO jobs.search_part (provider_key, area_id, kind, query)
  SELECT 'l1c-test', id, 'polygon', '{"polygon": [[-111.9,40.4],[-111.8,40.4],[-111.9,40.4]]}'
    FROM core.area WHERE slug = 'ut-lehi'$$,
  'a polygon part with fewer than 4 points');
SELECT pg_temp.l1c_expect_error($$INSERT INTO jobs.search_part (provider_key, area_id, kind, query)
  SELECT 'l1c-test', id, 'location', '{"locationName": " "}' FROM core.area WHERE slug = 'ut-lehi'$$,
  'a location part with an empty name');
SELECT pg_temp.l1c_expect_error($$INSERT INTO jobs.search_part (provider_key, label, area_id, kind, query)
  SELECT 'l1c-test', 'Bad Label', id, 'location', '{"locationName": "Lehi, UT"}' FROM core.area WHERE slug = 'ut-lehi'$$,
  'a part with a bad label');
SELECT pg_temp.l1c_expect_error($$INSERT INTO jobs.search_part (provider_key, label, area_id, kind, query, test_rows)
  SELECT 'l1c-test', 'l1c-neg', id, 'location', '{"locationName": "Lehi, UT"}', -1 FROM core.area WHERE slug = 'ut-lehi'$$,
  'a part with a negative test row count');

-- 7. Function grants. scout_readonly and scout_explorer cannot make query polygons.
DO $$
DECLARE
  r record;
  ring_fn text := 'jobs.search_part_ring(int, float8, float8, float8, float8, float8, float8)';
BEGIN
  FOR r IN SELECT * FROM (VALUES
    ('scout_worker',   ring_fn,                         true),
    ('scout_app',      ring_fn,                         true),
    ('scout_explorer', ring_fn,                         false),
    ('scout_readonly', ring_fn,                         false),
    ('scout_worker',   'jobs.search_part_geom(jsonb)',  true),
    ('scout_readonly', 'jobs.search_part_geom(jsonb)',  false)) AS v(role, fn, expected) LOOP
    IF has_function_privilege(r.role, r.fn, 'EXECUTE') IS DISTINCT FROM r.expected THEN
      RAISE EXCEPTION 'Check failed: EXECUTE on % for % must be %.', r.fn, r.role, r.expected;
    END IF;
  END LOOP;
END $$;

ROLLBACK;
\echo 'L1c database checks passed.'

-- Database checks of work package AI-13 (subsystem-area-intel.md section 11, row AI-13).
-- scout/ops/ci/migrations.sh runs each file in scout/db/tests/ after the last migration and the seeds,
-- as the superuser. Each check raises an error on a failure. The file rolls back each test row at the end.
\set ON_ERROR_STOP on
BEGIN;

-- 1. Four rule areas of kind group with block_m 240, 150, 150 and 120.
DO $$
DECLARE
  got text[];
BEGIN
  SELECT array_agg(slug || '=' || block_m::int ORDER BY slug) INTO got
    FROM core.area WHERE is_rule_area AND kind = 'group' AND hidden_at IS NULL;
  IF got IS DISTINCT FROM ARRAY['id-rule-ada-county=120', 'ut-rule-lehi=150',
                                'ut-rule-salt-lake-city=240', 'ut-rule-salt-lake-county-other=150'] THEN
    RAISE EXCEPTION 'Check failed: the 4 rule areas are not correct. Found: %', got;
  END IF;
  IF (SELECT count(*) FROM core.area WHERE is_rule_area) <> 4 THEN
    RAISE EXCEPTION 'Check failed: there must be exactly 4 rule areas.';
  END IF;
END $$;

-- 1b. The lookup parts cover each rule area exactly. No other area has a part.
DO $$
DECLARE
  got text[];
BEGIN
  SELECT array_agg(DISTINCT a.slug ORDER BY a.slug) INTO got
    FROM core.rule_area_part r JOIN core.area a ON a.id = r.area_id;
  IF got IS DISTINCT FROM ARRAY['id-rule-ada-county', 'ut-rule-lehi',
                                'ut-rule-salt-lake-city', 'ut-rule-salt-lake-county-other'] THEN
    RAISE EXCEPTION 'Check failed: the lookup parts belong to these areas: %', got;
  END IF;
  SELECT array_agg(a.slug) INTO got
    FROM core.area a
    JOIN (SELECT area_id, ST_Union(geom) AS g FROM core.rule_area_part GROUP BY area_id) u ON u.area_id = a.id
   WHERE abs(ST_Area(u.g) - ST_Area(a.geom::geometry)) > 1e-6 * greatest(ST_Area(a.geom::geometry), 1);
  IF got IS NOT NULL THEN
    RAISE EXCEPTION 'Check failed: the lookup parts do not have the area of the rule area: %', got;
  END IF;
  IF EXISTS (SELECT 1 FROM core.rule_area_part WHERE ST_NPoints(geom) > 128) THEN
    RAISE EXCEPTION 'Check failed: a lookup part has more than 128 points.';
  END IF;
END $$;

-- 2. The rule areas do not overlap.
DO $$
DECLARE
  got text[];
BEGIN
  SELECT array_agg(a.slug || ' and ' || b.slug) INTO got
    FROM core.area a JOIN core.area b ON a.slug < b.slug
   WHERE a.is_rule_area AND b.is_rule_area
     AND ST_Relate(a.geom::geometry, b.geom::geometry, '2********');
  IF got IS NOT NULL THEN
    RAISE EXCEPTION 'Check failed: these rule areas overlap: %', got;
  END IF;
END $$;

-- 3. The "other Salt Lake County cities" polygon is Salt Lake County minus Salt Lake City.
--    Its area is the county area minus the city area, within 0.1 percent.
--    It is inside the county, and it has no common interior with the city.
DO $$
DECLARE
  other geography;
  county geography;
  city geography;
  diff double precision;
BEGIN
  SELECT geom INTO other FROM core.area WHERE slug = 'ut-rule-salt-lake-county-other';
  SELECT geom INTO county FROM core.area WHERE slug = 'ut-salt-lake-county';
  SELECT geom INTO city FROM core.area WHERE slug = 'ut-salt-lake-city';
  IF other IS NULL OR county IS NULL OR city IS NULL THEN
    RAISE EXCEPTION 'Check failed: a rule area or a base area is missing.';
  END IF;
  diff := abs(ST_Area(other) - (ST_Area(county) - ST_Area(city))) / ST_Area(county);
  IF diff > 0.001 THEN
    RAISE EXCEPTION 'Check failed: the other-cities area differs from county minus city by % percent.', diff * 100;
  END IF;
  IF NOT ST_Covers(ST_Buffer(county::geometry, 0.00001), other::geometry) THEN
    RAISE EXCEPTION 'Check failed: the other-cities polygon is not inside Salt Lake County.';
  END IF;
  IF ST_Relate(other::geometry, city::geometry, '2********') THEN
    RAISE EXCEPTION 'Check failed: the other-cities polygon overlaps Salt Lake City.';
  END IF;
  IF NOT ST_Equals(ST_SnapToGrid((SELECT geom FROM core.area WHERE slug = 'ut-rule-salt-lake-city')::geometry, 0.000001),
                   ST_SnapToGrid(city::geometry, 0.000001)) THEN
    RAISE EXCEPTION 'Check failed: the Salt Lake City rule area is not the Salt Lake City polygon.';
  END IF;
END $$;

-- 4. The place loader sets rule_area_id by point-in-polygon on the rule areas only.
CREATE TEMP TABLE ai13_case (label text PRIMARY KEY, lon float8, lat float8, want text);
INSERT INTO ai13_case VALUES
  ('sugar-house',      -111.8590, 40.7250, 'ut-rule-salt-lake-city'),
  ('downtown-slc',     -111.8910, 40.7608, 'ut-rule-salt-lake-city'),
  ('midvale',          -111.8955, 40.6110, 'ut-rule-salt-lake-county-other'),
  ('west-valley-city', -111.9850, 40.6900, 'ut-rule-salt-lake-county-other'),
  ('slco-canyon',      -111.7100, 40.6250, 'ut-rule-salt-lake-county-other'),
  ('lehi',             -111.8508, 40.3916, 'ut-rule-lehi'),
  ('boise',            -116.2023, 43.6150, 'id-rule-ada-county'),
  ('meridian',         -116.3915, 43.6121, 'id-rule-ada-county'),
  ('saratoga-springs', -111.9047, 40.3491, NULL),
  ('nampa',            -116.5635, 43.5407, NULL);

-- The loader sends a wrong rule_area_id (the county row). The trigger replaces it.
INSERT INTO core.place (category, name, geom, rule_area_id, source_id, created_by, updated_by)
SELECT 'restaurant', 'ai13 ' || c.label, ST_SetSRID(ST_MakePoint(c.lon, c.lat), 4326)::geography,
       (SELECT id FROM core.area WHERE slug = 'ut-salt-lake-county'),
       s.id, 'test:ai13', 'test:ai13'
  FROM ai13_case c CROSS JOIN core.source s WHERE s.slug = 'user';

-- A place with no point (geocode pending) gets NULL.
INSERT INTO core.place (category, name, geom, source_id, created_by, updated_by)
SELECT 'restaurant', 'ai13 no point', NULL, id, 'test:ai13', 'test:ai13' FROM core.source WHERE slug = 'user';

DO $$
DECLARE
  bad text;
BEGIN
  SELECT string_agg(c.label || ' got ' || coalesce(a.slug, 'NULL') || ', want ' || coalesce(c.want, 'NULL'), '; ')
    INTO bad
    FROM ai13_case c
    JOIN core.place p ON p.name = 'ai13 ' || c.label
    LEFT JOIN core.area a ON a.id = p.rule_area_id
   WHERE a.slug IS DISTINCT FROM c.want;
  IF bad IS NOT NULL THEN
    RAISE EXCEPTION 'Check failed: wrong rule area: %', bad;
  END IF;
  IF (SELECT count(*) FROM core.place WHERE name LIKE 'ai13 %') <> 11 THEN
    RAISE EXCEPTION 'Check failed: the test places are missing.';
  END IF;
  IF (SELECT rule_area_id FROM core.place WHERE name = 'ai13 no point') IS NOT NULL THEN
    RAISE EXCEPTION 'Check failed: a place with no point has a rule area.';
  END IF;
  IF EXISTS (SELECT 1 FROM core.place p JOIN core.area a ON a.id = p.rule_area_id WHERE NOT a.is_rule_area) THEN
    RAISE EXCEPTION 'Check failed: a place has a rule area that is not a rule-area row.';
  END IF;
END $$;

-- 5. A new point gives a new rule area. A direct change of rule_area_id is replaced.
UPDATE core.place SET geom = ST_SetSRID(ST_MakePoint(-111.8955, 40.6110), 4326)::geography
 WHERE name = 'ai13 sugar-house';
UPDATE core.place SET rule_area_id = (SELECT id FROM core.area WHERE slug = 'id-rule-ada-county')
 WHERE name = 'ai13 lehi';
UPDATE core.place SET name = 'ai13 boise', confidence = 0.9 WHERE name = 'ai13 boise';
DO $$
BEGIN
  IF (SELECT a.slug FROM core.place p JOIN core.area a ON a.id = p.rule_area_id
       WHERE p.name = 'ai13 sugar-house') IS DISTINCT FROM 'ut-rule-salt-lake-county-other' THEN
    RAISE EXCEPTION 'Check failed: a moved place keeps its old rule area.';
  END IF;
  IF (SELECT a.slug FROM core.place p JOIN core.area a ON a.id = p.rule_area_id
       WHERE p.name = 'ai13 lehi') IS DISTINCT FROM 'ut-rule-lehi' THEN
    RAISE EXCEPTION 'Check failed: a direct change of rule_area_id was kept.';
  END IF;
  IF (SELECT a.slug FROM core.place p JOIN core.area a ON a.id = p.rule_area_id
       WHERE p.name = 'ai13 boise') IS DISTINCT FROM 'id-rule-ada-county' THEN
    RAISE EXCEPTION 'Check failed: an update of other columns changed the rule area.';
  END IF;
END $$;

-- 6. A point in the gap of about 0.5 m between Salt Lake City and the other-cities polygon gets a rule area.
DO $$
DECLARE
  gap_point geography;
  rid int;
BEGIN
  SELECT ST_PointOnSurface(ST_Difference(
           ST_Intersection(ST_Buffer(city.geom::geometry, 0.000005), county.geom::geometry),
           ST_Union(city.geom::geometry, other.geom::geometry)))::geography
    INTO gap_point
    FROM core.area city, core.area county, core.area other
   WHERE city.slug = 'ut-salt-lake-city' AND county.slug = 'ut-salt-lake-county'
     AND other.slug = 'ut-rule-salt-lake-county-other';
  IF gap_point IS NULL OR ST_IsEmpty(gap_point::geometry) THEN
    RAISE NOTICE 'The gap between the two Salt Lake County rule areas is empty. The check is skipped.';
    RETURN;
  END IF;
  rid := core.place_rule_area(gap_point);
  IF rid IS NULL OR rid NOT IN (SELECT id FROM core.area
                                 WHERE slug IN ('ut-rule-salt-lake-city', 'ut-rule-salt-lake-county-other')) THEN
    RAISE EXCEPTION 'Check failed: a point in the gap gets the rule area %.', rid;
  END IF;
END $$;

-- 7. A change of a rule area sets the rule area of its places again.
UPDATE core.area SET is_rule_area = false WHERE slug = 'ut-rule-lehi';
DO $$
BEGIN
  IF (SELECT rule_area_id FROM core.place WHERE name = 'ai13 lehi') IS NOT NULL THEN
    RAISE EXCEPTION 'Check failed: a place keeps a rule area that is no longer a rule area.';
  END IF;
  IF EXISTS (SELECT 1 FROM core.rule_area_part r JOIN core.area a ON a.id = r.area_id WHERE a.slug = 'ut-rule-lehi') THEN
    RAISE EXCEPTION 'Check failed: an area that is no longer a rule area keeps its lookup parts.';
  END IF;
END $$;
UPDATE core.area SET is_rule_area = true WHERE slug = 'ut-rule-lehi';
DO $$
BEGIN
  IF (SELECT a.slug FROM core.place p JOIN core.area a ON a.id = p.rule_area_id
       WHERE p.name = 'ai13 lehi') IS DISTINCT FROM 'ut-rule-lehi' THEN
    RAISE EXCEPTION 'Check failed: a place did not get its rule area back.';
  END IF;
END $$;
-- The Ada County rule area gets a small polygon around Boise only. Meridian loses its rule area.
UPDATE core.area SET geom = ST_Multi(ST_Buffer(ST_SetSRID(ST_MakePoint(-116.2023, 43.6150), 4326)::geography, 500)::geometry)::geography
 WHERE slug = 'id-rule-ada-county';
DO $$
BEGIN
  IF (SELECT rule_area_id FROM core.place WHERE name = 'ai13 meridian') IS NOT NULL THEN
    RAISE EXCEPTION 'Check failed: a place outside the new rule-area polygon keeps the rule area.';
  END IF;
  IF (SELECT a.slug FROM core.place p JOIN core.area a ON a.id = p.rule_area_id
       WHERE p.name = 'ai13 boise') IS DISTINCT FROM 'id-rule-ada-county' THEN
    RAISE EXCEPTION 'Check failed: a place inside the new rule-area polygon lost the rule area.';
  END IF;
END $$;
-- A change of a normal area does not change a rule area.
UPDATE core.area SET geom = ST_Multi(ST_Buffer(ST_SetSRID(ST_MakePoint(-111.8590, 40.7250), 4326)::geography, 500)::geometry)::geography
 WHERE slug = 'ut-salt-lake-city';
DO $$
BEGIN
  IF (SELECT a.slug FROM core.place p JOIN core.area a ON a.id = p.rule_area_id
       WHERE p.name = 'ai13 downtown-slc') IS DISTINCT FROM 'ut-rule-salt-lake-city' THEN
    RAISE EXCEPTION 'Check failed: a change of a normal area changed a rule area.';
  END IF;
END $$;

-- 8. core.city_link has a permit_portal row for each city of subsystem-area-intel.md section 12, item 2.
--    The seed also loads Salt Lake City, Boise and the other areas of scout/data/permit_portals.csv.
DO $$
DECLARE
  missing text[];
  n int;
BEGIN
  SELECT array_agg(v.slug ORDER BY v.slug) INTO missing
    FROM unnest(ARRAY[
      'ut-west-valley-city', 'ut-west-jordan', 'ut-sandy', 'ut-south-jordan', 'ut-draper', 'ut-riverton',
      'ut-murray', 'ut-taylorsville', 'ut-herriman', 'ut-millcreek', 'ut-cottonwood-heights', 'ut-holladay',
      'ut-midvale', 'ut-south-salt-lake', 'ut-bluffdale', 'ut-salt-lake-county', 'ut-magna', 'ut-kearns',
      'ut-white-city', 'ut-emigration-canyon', 'ut-copperton', 'ut-lehi', 'id-meridian', 'id-eagle',
      'id-star', 'id-kuna', 'id-garden-city', 'id-ada-county', 'ut-salt-lake-city', 'id-boise']) AS v(slug)
   WHERE NOT EXISTS (SELECT 1 FROM core.city_link l JOIN core.area a ON a.id = l.area_id
                      WHERE a.slug = v.slug AND l.kind = 'permit_portal' AND l.url ~ '^https://');
  IF missing IS NOT NULL THEN
    RAISE EXCEPTION 'Check failed: these areas have no permit_portal link: %', missing;
  END IF;
  SELECT count(*) INTO n FROM core.city_link WHERE kind = 'permit_portal';
  IF n <> 32 THEN
    RAISE EXCEPTION 'Check failed: core.city_link has % permit_portal rows, not 32.', n;
  END IF;
  SELECT count(*) INTO n FROM core.city_link WHERE kind = 'recorder_search';
  IF n <> 3 THEN
    RAISE EXCEPTION 'Check failed: core.city_link has % recorder_search rows, not 3.', n;
  END IF;
  -- Each verified row has a check date. Each row without a verified flag has none.
  IF EXISTS (SELECT 1 FROM core.city_link WHERE verified <> (verified_on IS NOT NULL)) THEN
    RAISE EXCEPTION 'Check failed: a city link has verified and verified_on that do not agree.';
  END IF;
  -- Only the permit portal rows carry the PC-6a verified flag. The other seed rows are not verified.
  IF EXISTS (SELECT 1 FROM core.city_link WHERE kind <> 'permit_portal' AND verified) THEN
    RAISE EXCEPTION 'Check failed: a seed link other than a permit portal is marked verified.';
  END IF;
END $$;

ROLLBACK;

\echo AI-13 database checks passed.

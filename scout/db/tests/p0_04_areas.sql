-- Database checks of work package P0-04: areas and seed data (PLAN.md sections 12.5 and 13.2).
-- scout/ops/ci/migrations.sh loads each file in scout/db/seeds/ two times before it runs this file.
-- Each check raises an error on a failure. The file changes no data.
\set ON_ERROR_STOP on
BEGIN;

-- 1. The required areas exist, with the correct kind, region and parent.
DO $$
DECLARE
  r record;
  bad text[] := '{}';
BEGIN
  FOR r IN SELECT * FROM (VALUES
    ('ut-salt-lake-county', 'county', 'utah', NULL),
    ('ut-alta', 'city', 'utah', 'ut-salt-lake-county'),
    ('ut-bluffdale', 'city', 'utah', 'ut-salt-lake-county'),
    ('ut-brighton', 'city', 'utah', 'ut-salt-lake-county'),
    ('ut-cottonwood-heights', 'city', 'utah', 'ut-salt-lake-county'),
    ('ut-draper', 'city', 'utah', 'ut-salt-lake-county'),
    ('ut-herriman', 'city', 'utah', 'ut-salt-lake-county'),
    ('ut-holladay', 'city', 'utah', 'ut-salt-lake-county'),
    ('ut-magna', 'city', 'utah', 'ut-salt-lake-county'),
    ('ut-midvale', 'city', 'utah', 'ut-salt-lake-county'),
    ('ut-millcreek', 'city', 'utah', 'ut-salt-lake-county'),
    ('ut-murray', 'city', 'utah', 'ut-salt-lake-county'),
    ('ut-riverton', 'city', 'utah', 'ut-salt-lake-county'),
    ('ut-salt-lake-city', 'city', 'utah', 'ut-salt-lake-county'),
    ('ut-sandy', 'city', 'utah', 'ut-salt-lake-county'),
    ('ut-south-jordan', 'city', 'utah', 'ut-salt-lake-county'),
    ('ut-south-salt-lake', 'city', 'utah', 'ut-salt-lake-county'),
    ('ut-taylorsville', 'city', 'utah', 'ut-salt-lake-county'),
    ('ut-west-jordan', 'city', 'utah', 'ut-salt-lake-county'),
    ('ut-west-valley-city', 'city', 'utah', 'ut-salt-lake-county'),
    ('ut-copperton', 'township', 'utah', 'ut-salt-lake-county'),
    ('ut-emigration-canyon', 'township', 'utah', 'ut-salt-lake-county'),
    ('ut-kearns', 'township', 'utah', 'ut-salt-lake-county'),
    ('ut-white-city', 'township', 'utah', 'ut-salt-lake-county'),
    ('ut-lehi', 'city', 'utah', NULL),
    ('id-ada-county', 'county', 'boise', NULL),
    ('id-boise', 'city', 'boise', 'id-ada-county'),
    ('id-eagle', 'city', 'boise', 'id-ada-county'),
    ('id-garden-city', 'city', 'boise', 'id-ada-county'),
    ('id-kuna', 'city', 'boise', 'id-ada-county'),
    ('id-meridian', 'city', 'boise', 'id-ada-county'),
    ('id-star', 'city', 'boise', 'id-ada-county'),
    ('id-boise-southeast', 'district', 'boise', 'id-ada-county'),
    ('id-boise-barber-valley', 'district', 'boise', 'id-ada-county')
  ) AS v(slug, kind, region, parent) LOOP
    IF NOT EXISTS (
      SELECT 1 FROM core.area a LEFT JOIN core.area p ON p.id = a.parent_id
      WHERE a.slug = r.slug AND a.kind = r.kind AND a.region = r.region
        AND p.slug IS NOT DISTINCT FROM r.parent AND a.hidden_at IS NULL) THEN
      bad := bad || r.slug;
    END IF;
  END LOOP;
  IF cardinality(bad) > 0 THEN
    RAISE EXCEPTION 'Check failed: these areas are missing or have a bad kind, region or parent: %', bad;
  END IF;
END $$;

-- 2. collect = true only on Salt Lake County and Lehi (owner, 2026-11-20: no Ada County collection).
DO $$
DECLARE
  got text[];
BEGIN
  SELECT array_agg(slug ORDER BY slug) INTO got FROM core.area WHERE collect;
  IF got IS DISTINCT FROM ARRAY['ut-lehi', 'ut-salt-lake-county'] THEN
    RAISE EXCEPTION 'Check failed: collect = true must be on exactly 2 areas. Found: %', got;
  END IF;
END $$;

-- 3. No Davis County or Weber County row.
DO $$
DECLARE
  got text[];
BEGIN
  SELECT array_agg(slug) INTO got FROM core.area
  WHERE slug ~ '(davis|weber)' OR name ~* '(davis|weber)';
  IF got IS NOT NULL THEN
    RAISE EXCEPTION 'Check failed: these Davis County or Weber County rows exist: %', got;
  END IF;
END $$;

-- 4. Four rule areas with block_m 240, 150, 150 and 120.
DO $$
DECLARE
  got text[];
BEGIN
  SELECT array_agg(slug || '=' || block_m::int ORDER BY slug) INTO got
  FROM core.area WHERE is_rule_area AND kind = 'group' AND NOT collect;
  IF got IS DISTINCT FROM ARRAY['id-rule-ada-county=120', 'ut-rule-lehi=150',
                                'ut-rule-salt-lake-city=240', 'ut-rule-salt-lake-county-other=150'] THEN
    RAISE EXCEPTION 'Check failed: the rule areas are not correct. Found: %', got;
  END IF;
  IF (SELECT count(*) FROM core.area WHERE is_rule_area) <> 4 THEN
    RAISE EXCEPTION 'Check failed: there must be exactly 4 rule areas.';
  END IF;
END $$;

-- 5. The rule areas do not overlap. The collection areas do not overlap.
DO $$
DECLARE
  got text[];
BEGIN
  SELECT array_agg(a.slug || ' and ' || b.slug) INTO got
  FROM core.area a JOIN core.area b ON a.slug < b.slug
  WHERE ((a.is_rule_area AND b.is_rule_area) OR (a.collect AND b.collect))
    AND ST_Relate(a.geom::geometry, b.geom::geometry, '2********');
  IF got IS NOT NULL THEN
    RAISE EXCEPTION 'Check failed: these areas overlap: %', got;
  END IF;
END $$;

-- 6. Each area polygon is valid and not empty.
DO $$
DECLARE
  got text[];
BEGIN
  SELECT array_agg(slug) INTO got FROM core.area
  WHERE NOT ST_IsValid(geom::geometry) OR ST_IsEmpty(geom::geometry) OR ST_Area(geom) < 1000;
  IF got IS NOT NULL THEN
    RAISE EXCEPTION 'Check failed: these area polygons are not valid or are empty: %', got;
  END IF;
END $$;

-- 7. Test points. Each point must be inside exactly the expected collection area and rule area.
DO $$
DECLARE
  r record;
  got_collect text;
  got_rule text;
  got_all text[];
BEGIN
  FOR r IN SELECT * FROM (VALUES
    -- Unincorporated Salt Lake County: Big Cottonwood Canyon and the Bingham Canyon Mine.
    ('slco-unincorporated-canyon', -111.7100, 40.6250, 'ut-salt-lake-county', 'ut-rule-salt-lake-county-other', NULL),
    ('slco-unincorporated-mine', -112.1500, 40.5200, 'ut-salt-lake-county', 'ut-rule-salt-lake-county-other', NULL),
    ('salt-lake-city', -111.8910, 40.7608, 'ut-salt-lake-county', 'ut-rule-salt-lake-city', 'ut-salt-lake-city'),
    ('kearns', -111.9963, 40.6600, 'ut-salt-lake-county', 'ut-rule-salt-lake-county-other', 'ut-kearns'),
    ('lehi', -111.8508, 40.3916, 'ut-lehi', 'ut-rule-lehi', 'ut-lehi'),
    -- Ada County is no collection area since 2026-11-20. Its points keep the rule area.
    ('meridian', -116.3915, 43.6121, NULL, 'id-rule-ada-county', 'id-meridian'),
    ('eagle', -116.3540, 43.6955, NULL, 'id-rule-ada-county', 'id-eagle'),
    ('kuna', -116.4201, 43.4918, NULL, 'id-rule-ada-county', 'id-kuna'),
    ('southeast-boise', -116.1500, 43.5650, NULL, 'id-rule-ada-county', 'id-boise-southeast'),
    ('barber-valley', -116.1044, 43.5607, NULL, 'id-rule-ada-county', 'id-boise-barber-valley'),
    -- Saratoga Springs (Utah County) must be outside each collection area and each rule area.
    ('saratoga-springs', -111.9047, 40.3491, NULL, NULL, NULL)
  ) AS v(label, lon, lat, want_collect, want_rule, want_area) LOOP
    SELECT string_agg(slug, ',' ORDER BY slug) INTO got_collect FROM core.area
    WHERE collect AND ST_Covers(geom, ST_SetSRID(ST_MakePoint(r.lon, r.lat), 4326)::geography);
    SELECT string_agg(slug, ',' ORDER BY slug) INTO got_rule FROM core.area
    WHERE is_rule_area AND ST_Covers(geom, ST_SetSRID(ST_MakePoint(r.lon, r.lat), 4326)::geography);
    SELECT array_agg(slug) INTO got_all FROM core.area
    WHERE kind IN ('city', 'township', 'district')
      AND ST_Covers(geom, ST_SetSRID(ST_MakePoint(r.lon, r.lat), 4326)::geography);
    IF got_collect IS DISTINCT FROM r.want_collect THEN
      RAISE EXCEPTION 'Check failed: the point % is in the collection area %. Expected: %.', r.label, got_collect, r.want_collect;
    END IF;
    IF got_rule IS DISTINCT FROM r.want_rule THEN
      RAISE EXCEPTION 'Check failed: the point % is in the rule area %. Expected: %.', r.label, got_rule, r.want_rule;
    END IF;
    IF r.label LIKE 'slco-unincorporated%' AND got_all IS NOT NULL THEN
      RAISE EXCEPTION 'Check failed: the point % must be unincorporated. It is in %.', r.label, got_all;
    END IF;
    IF r.want_area IS NOT NULL AND NOT (r.want_area = ANY (coalesce(got_all, '{}'))) THEN
      RAISE EXCEPTION 'Check failed: the point % is not in the area %.', r.label, r.want_area;
    END IF;
  END LOOP;
END $$;

-- 8. The seed is idempotent: the second load added no row. Each seeded row has its source.
DO $$
BEGIN
  IF (SELECT count(*) FROM core.area WHERE created_by = 'seed:areas') <> 38 THEN
    RAISE EXCEPTION 'Check failed: expected 38 seeded areas (34 from GeoJSON and 4 rule areas). Found %.',
      (SELECT count(*) FROM core.area WHERE created_by = 'seed:areas');
  END IF;
  IF (SELECT count(*) FROM core.area_external_id x JOIN core.area a ON a.id = x.area_id
      WHERE a.created_by = 'seed:areas') <> 26 THEN
    RAISE EXCEPTION 'Check failed: expected 26 area external ids.';
  END IF;
  IF EXISTS (SELECT 1 FROM core.area a JOIN core.source s ON s.id = a.source_id
             WHERE a.created_by = 'seed:areas' AND s.slug NOT IN ('ugrc', 'census-tiger', 'boise-gis')) THEN
    RAISE EXCEPTION 'Check failed: a seeded area has a source other than ugrc, census-tiger or boise-gis.';
  END IF;
END $$;

-- 9. Each child polygon is inside its parent polygon.
-- The tolerance is 1000 m2 for small differences at shared edges.
DO $$
DECLARE
  got text[];
BEGIN
  SELECT array_agg(c.slug || ' (' || round(ST_Area(ST_Difference(c.geom::geometry, p.geom::geometry)::geography))::text || ' m2)'
                   ORDER BY c.slug) INTO got
  FROM core.area c JOIN core.area p ON p.id = c.parent_id
  WHERE c.hidden_at IS NULL
    AND ST_Area(ST_Difference(c.geom::geometry, p.geom::geometry)::geography) >= 1000;
  IF got IS NOT NULL THEN
    RAISE EXCEPTION 'Check failed: these areas extend past their parent: %', got;
  END IF;
END $$;

ROLLBACK;
\echo 'P0-04 area checks passed.'

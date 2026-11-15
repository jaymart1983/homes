-- Work package P0-05. Old campgrounds to core.place (PLAN.md section 12.3).
-- import.sql includes this file. Do not run it alone.
--
-- Rules:
--   1. Move a Utah row if its point is within 100 miles of Salt Lake County or of Lehi.
--   2. Move an Idaho row only if its point is inside Ada County (owner decision Q27).
--   3. Archive each other row: Utah rows farther than 100 miles, Idaho rows outside Ada County,
--      and rows in other states. "Utah" means inside the outline pg_temp.utah_outline().
--   4. A moved row gets the category campground. The old meta values go to tags, without the
--      derived values (city, state, geo_checked) and without image URLs.

CREATE TEMP TABLE stage_campground ON COMMIT DROP AS
SELECT
  c.id AS old_id,
  c.provider,
  c.geom,
  coalesce(nullif(left(btrim(c.name), 200), ''), 'Campground (unnamed)') AS name,
  c.meta,
  c.geom IS NOT NULL AND ST_Intersects(pg_temp.utah_outline(), c.geom::geometry) AS in_utah,
  c.geom IS NOT NULL AND (ST_DWithin(c.geom, slco.geom, pg_temp.campground_radius_m())
                          OR ST_DWithin(c.geom, lehi.geom, pg_temp.campground_radius_m())) AS near_slc,
  c.geom IS NOT NULL AND ST_Intersects(ada.geom::geometry, c.geom::geometry) AS in_ada,
  CASE c.provider WHEN 'osm' THEN 'legacy-osm'
                  WHEN 'recreation_gov' THEN 'legacy-recgov'
                  ELSE 'legacy-other' END AS source_slug,
  NULL::text   AS action,
  NULL::text   AS reason,
  NULL::bigint AS new_id,
  NULL::bigint AS raw_id
FROM legacy.campgrounds c
CROSS JOIN (SELECT geom FROM core.area WHERE slug = 'ut-salt-lake-county') slco
CROSS JOIN (SELECT geom FROM core.area WHERE slug = 'ut-lehi') lehi
CROSS JOIN (SELECT geom FROM core.area WHERE slug = 'id-ada-county') ada;

UPDATE stage_campground SET (action, reason) = (
  SELECT CASE WHEN r LIKE 'move:%' THEN 'moved' ELSE 'archived' END, r
    FROM (SELECT CASE
            WHEN geom IS NULL           THEN 'reject:no_point'
            WHEN in_utah AND near_slc   THEN 'move:utah_within_100_miles'
            WHEN in_ada                 THEN 'move:ada_county'
            WHEN in_utah                THEN 'utah_farther_than_100_miles'
            ELSE 'outside_utah_and_ada_county' END AS r) x);

UPDATE stage_campground SET reason = substr(reason, 6) WHERE action = 'moved';

UPDATE stage_campground
   SET new_id = nextval(pg_get_serial_sequence('core.place', 'id')),
       raw_id = nextval(pg_get_serial_sequence('raw.record', 'id'))
 WHERE action = 'moved';

INSERT INTO raw.record (id, source_id, external_id, content_hash, payload, first_run_id, last_run_id,
                        is_current, entity_type, entity_id, parse_status)
OVERRIDING SYSTEM VALUE
SELECT s.raw_id, pg_temp.source_id(s.source_slug), 'campgrounds:' || s.old_id,
       sha256(convert_to(p.payload::text, 'UTF8')), p.payload, pg_temp.run_id(), pg_temp.run_id(),
       true, 'place', s.new_id, 'ok'
  FROM stage_campground s
 CROSS JOIN LATERAL (
   SELECT pg_temp.scrub((to_jsonb(c) - 'geom') || jsonb_build_object(
            'lon', ST_X(c.geom::geometry), 'lat', ST_Y(c.geom::geometry))) AS payload
     FROM legacy.campgrounds c WHERE c.id = s.old_id
 ) p
 WHERE s.action = 'moved';

INSERT INTO core.place (id, category, name, geom, city, state, city_area_id, website, tags,
                        source_id, last_run_id, created_by, updated_by, field_source)
OVERRIDING SYSTEM VALUE
SELECT s.new_id, 'campground', s.name, s.geom,
       nullif(left(btrim(s.meta ->> 'addr:city'), 80), ''),
       CASE WHEN s.in_utah THEN 'UT' WHEN s.in_ada THEN 'ID' END,
       pg_temp.city_area(s.geom),
       CASE WHEN s.meta ->> 'website' ~* '^https?://[^[:space:]]+$'
             AND NOT pg_temp.is_portal_image(s.meta ->> 'website') THEN s.meta ->> 'website' END,
       pg_temp.scrub(coalesce(s.meta, '{}') - ARRAY['city', 'state', 'geo_checked', 'preview_image_url', 'website']),
       pg_temp.source_id(s.source_slug), pg_temp.run_id(), 'migration:legacy', 'migration:legacy',
       jsonb_build_object('name', pg_temp.source_id(s.source_slug), 'geom', pg_temp.source_id(s.source_slug))
  FROM stage_campground s
 WHERE s.action = 'moved';

INSERT INTO legacy.import_log (old_table, old_id, action, reason, new_table, new_id, detail)
SELECT 'campgrounds', s.old_id, s.action, s.reason,
       CASE WHEN s.action = 'moved' THEN 'core.place' END, s.new_id,
       jsonb_strip_nulls(jsonb_build_object('raw_record_id', s.raw_id,
         'state', CASE WHEN s.in_utah THEN 'UT' WHEN s.in_ada THEN 'ID' END))
  FROM stage_campground s;

DO $$
DECLARE
  m bigint; a bigint;
BEGIN
  SELECT count(*) FILTER (WHERE action = 'moved'), count(*) FILTER (WHERE action = 'archived') INTO m, a
    FROM stage_campground;
  RAISE NOTICE 'Campgrounds: % moved, % archived.', m, a;
END $$;

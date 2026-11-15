-- Work package P0-05. Helper functions of the legacy import.
-- import.sql and checks.sql include this file. The functions are in pg_temp. They end with the session.
-- Call each function with the prefix pg_temp, because PostgreSQL does not search pg_temp for functions.

-- Text to a number. "$1,250" gives 1250. Text that is not a number gives NULL.
CREATE OR REPLACE FUNCTION pg_temp.num(t text) RETURNS numeric
LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE WHEN c ~ '^-?[0-9]{1,12}(\.[0-9]+)?$' THEN c::numeric END
    FROM (SELECT regexp_replace(coalesce(t, ''), '[$,[:space:]]', '', 'g') AS c) s
$$;

-- Text in the form YYYY-MM-DD to a date. Other text or a date that does not exist gives NULL.
CREATE OR REPLACE FUNCTION pg_temp.ymd(t text) RETURNS date
LANGUAGE plpgsql IMMUTABLE AS $$
BEGIN
  IF t IS NULL OR t !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}' THEN
    RETURN NULL;
  END IF;
  RETURN left(t, 10)::date;
EXCEPTION WHEN others THEN
  RETURN NULL;
END $$;

-- Text to a time. Text that is not a time gives NULL.
CREATE OR REPLACE FUNCTION pg_temp.ts(t text) RETURNS timestamptz
LANGUAGE plpgsql STABLE AS $$
BEGIN
  IF t IS NULL OR t !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}' THEN
    RETURN NULL;
  END IF;
  RETURN t::timestamptz;
EXCEPTION WHEN others THEN
  RETURN NULL;
END $$;

-- The text that replaces a removed portal image URL (subsystem-listings.md section 4.8).
CREATE OR REPLACE FUNCTION pg_temp.removed_marker() RETURNS text
LANGUAGE sql IMMUTABLE AS $$ SELECT '[portal image URL removed]' $$;

-- Replace each portal image URL in a text with the marker:
--   1. Each token that names an image host of a portal: zillowstatic.com, cdn-redfin.com, rdcpix.com.
--   2. Each URL on a portal domain that ends with an image file type.
-- A token stops at a double quote, a backslash or a space. Thus the function never breaks JSON text.
CREATE OR REPLACE FUNCTION pg_temp.scrub_text(t text) RETURNS text
LANGUAGE sql IMMUTABLE AS $$
  SELECT regexp_replace(
           regexp_replace(t,
             '[^"[:space:]\\]*(zillowstatic\.com|cdn-redfin\.com|rdcpix\.com)[^"[:space:]\\]*',
             pg_temp.removed_marker(), 'gi'),
           '(https?:)?//[^"[:space:]\\/]*(redfin|zillow|realtor|homes|trulia)\.com/[^"[:space:]\\]*\.(jpe?g|png|webp|gif|avif|heic)([?#][^"[:space:]\\]*)?',
           pg_temp.removed_marker(), 'gi')
$$;

-- The same rule for a JSON value.
CREATE OR REPLACE FUNCTION pg_temp.scrub(j jsonb) RETURNS jsonb
LANGUAGE sql IMMUTABLE AS $$ SELECT pg_temp.scrub_text(j::text)::jsonb $$;

-- True for a portal image URL.
CREATE OR REPLACE FUNCTION pg_temp.is_portal_image(u text) RETURNS boolean
LANGUAGE sql IMMUTABLE AS $$ SELECT u IS NOT NULL AND pg_temp.scrub_text(u) IS DISTINCT FROM u $$;

-- True for a Redfin photo URL that the image proxy can serve (subsystem-listings.md section 4.4).
CREATE OR REPLACE FUNCTION pg_temp.is_redfin_photo(u text) RETURNS boolean
LANGUAGE sql IMMUTABLE AS $$ SELECT coalesce(u ~ '^https://ssl\.cdn-redfin\.com/photo/[^[:space:]"\\]+$', false) $$;

-- An outline of the State of Utah. The borders are survey lines, so the outline is close:
-- north 42.0 N (Idaho), the Wyoming corner east of 111.047 W and north of 41.0 N,
-- east 109.041 W, south 37.0 N, west 114.053 W. Error: less than 1 km near the borders (estimate).
CREATE OR REPLACE FUNCTION pg_temp.utah_outline() RETURNS geometry
LANGUAGE sql IMMUTABLE AS $$
  SELECT ST_GeomFromText('POLYGON((-114.053 42.0, -111.047 42.0, -111.047 41.0, -109.041 41.0, '
                         || '-109.041 37.0, -114.053 37.0, -114.053 42.0))', 4326)
$$;

-- 100 miles in meters (PLAN.md section 12.3, campgrounds).
CREATE OR REPLACE FUNCTION pg_temp.campground_radius_m() RETURNS double precision
LANGUAGE sql IMMUTABLE AS $$ SELECT 160934.4::double precision $$;

-- The smallest city or township area that holds a point, or NULL.
CREATE OR REPLACE FUNCTION pg_temp.city_area(g geography) RETURNS int
LANGUAGE sql STABLE AS $$
  SELECT a.id FROM core.area a
   WHERE g IS NOT NULL AND a.kind IN ('city', 'township')
     AND ST_Intersects(a.geom::geometry, g::geometry)
   ORDER BY ST_Area(a.geom) LIMIT 1
$$;

-- The import settings as values. Outside import.sql (for example a later run of checks.sql),
-- the values come from the job run of the import.
CREATE OR REPLACE FUNCTION pg_temp.run_id() RETURNS bigint
LANGUAGE sql STABLE AS $$
  SELECT coalesce(nullif(current_setting('scout.run_id', true), '')::bigint,
                  (SELECT max(id) FROM jobs.run WHERE kind = 'import' AND requested_by = 'migration:legacy'))
$$;
CREATE OR REPLACE FUNCTION pg_temp.cutover_at() RETURNS timestamptz
LANGUAGE sql STABLE AS $$
  SELECT coalesce(nullif(current_setting('scout.cutover_at', true), '')::timestamptz,
                  (SELECT started_at FROM jobs.run WHERE id = pg_temp.run_id()),
                  now())
$$;
CREATE OR REPLACE FUNCTION pg_temp.source_id(p_slug text) RETURNS smallint
LANGUAGE sql STABLE AS $$ SELECT id FROM core.source WHERE slug = p_slug $$;

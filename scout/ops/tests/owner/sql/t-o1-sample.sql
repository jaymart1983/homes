-- T-O1 sample (AI-12b). Prints CSV: 30 "open" places in Salt Lake County and 30 in Ada County.
-- Runbook: docs/rebuild/runbooks/tests/ai12-area-intel.md
-- The order comes from md5(seed || id), so the same seed gives the same sample. Set it with -v seed=1
\set ON_ERROR_STOP on
COPY (
  WITH regions AS (
    SELECT 'salt_lake_county' AS region, geom FROM core.area WHERE slug = 'ut-salt-lake-county'
    UNION ALL
    SELECT 'boise_area', geom FROM core.area WHERE slug = 'id-ada-county'
  ), pool AS (
    SELECT r.region, p.id AS place_id, p.name, p.category, p.address_line, p.city,
           ST_Y(p.geom::geometry) AS lat, ST_X(p.geom::geometry) AS lon,
           row_number() OVER (PARTITION BY r.region ORDER BY md5(:'seed' || ':' || p.id)) AS n
      FROM core.place p
      JOIN regions r ON ST_Intersects(r.geom, p.geom)
     WHERE p.status = 'open'
       AND p.category IN ('restaurant', 'fast_food', 'coffee', 'wine_bar', 'brewery')
       AND p.duplicate_of IS NULL AND p.hidden_at IS NULL AND p.review_state = 'accepted'
  )
  SELECT region, place_id, name, category, address_line, city, round(lat::numeric, 6) AS lat,
         round(lon::numeric, 6) AS lon, '' AS check_result, '' AS notes
    FROM pool WHERE n <= 30 ORDER BY region, n
) TO STDOUT WITH (FORMAT csv, HEADER);

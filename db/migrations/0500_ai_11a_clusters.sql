-- migrate:up
-- Work package AI-11a. The amenity cluster function, the listing relation and the recompute state
-- (subsystem-area-intel.md sections 6.7, 7.3, 7.4, 7.5 and 7.7).
--
-- AI-1 owns core.cluster_rule, core.amenity_cluster and core.amenity_cluster_place. This file does not change them.
-- This file creates:
-- 1. The function core.amenity_clusters(). It finds the clusters for one set of rule values.
-- 2. The table core.cluster_rule_state. It holds the last calculation of each saved rule.
-- 3. The view core.listing_cluster. It gives the stored clusters within 800 m of each listing.
-- This file also does these steps:
-- 4. It adds the source row scout-clusters for the runs of the recompute job. The job sends no request.
-- 5. It adds the schedule clusters.recompute. The job runs each hour and is on after install.
--    It writes a rule again only when an input of the rule changed.
-- 6. It adds the two preset rules "Your rule" and "Suggested" (design section 7.6).
SET LOCAL ROLE scout_owner;

-- 1. Cluster function ---------------------------------------------------------------------------------
--
-- Differences from the SQL text of design section 7.5:
-- a. The function reads only places with review_state accepted (PLAN.md section 7.4).
-- b. The function refuses a value that is not valid. The design text returned no row for an unknown mode.
-- c. The result order has the partition and the cluster number as the second and third key.
-- d. The function has a fixed search_path. JIT is off, because the JIT compile took longer than the query.
-- e. The buffers are a MATERIALIZED step. A test with 7,800 places did not end in 10 minutes without it.
--
-- The distances are straight lines in EPSG 5070. This projection keeps areas true.
-- A length in the two regions differs from the ground length by 1 percent or less.
CREATE FUNCTION core.amenity_clusters(
  -- Defaults = "Your rule" (design section 7.6).
  p_categories      text[]           DEFAULT ARRAY['restaurant','fast_food','coffee','wine_bar','winery','brewery'],
  p_min_count       int              DEFAULT 3,        -- the place itself counts (PostGIS minpoints)
  p_eps_m           double precision DEFAULT NULL,     -- NULL: core.area.block_m of the rule area
  p_res_mode        text             DEFAULT 'count',  -- 'off', 'count' or 'density'
  p_res_dist_m      double precision DEFAULT NULL,     -- NULL: the cluster distance
  p_min_res_units   double precision DEFAULT 1,        -- mode 'count'
  p_min_units_acre  double precision DEFAULT 3,        -- mode 'density'. Not calibrated (design section 7.4).
  p_include_unknown boolean          DEFAULT false,
  p_exclude_chains  boolean          DEFAULT false,
  p_region          text             DEFAULT NULL)     -- 'utah', 'boise' or NULL
RETURNS TABLE (
  part_key text, cluster_no int, n_places int,
  n_restaurant int, n_fast_food int, n_coffee int, n_wine int, n_brewery int,
  res_units double precision, buffer_acres double precision, units_per_acre double precision,
  place_ids bigint[], shape_m geometry, shape geometry)
LANGUAGE plpgsql STABLE PARALLEL SAFE SET search_path = pg_catalog, public SET jit = off AS $fn$
#variable_conflict use_column
BEGIN
  IF p_categories IS NULL OR cardinality(p_categories) = 0 THEN
    RAISE EXCEPTION 'core.amenity_clusters: p_categories must have one or more values.';
  END IF;
  IF p_min_count IS NULL OR p_min_count < 2 THEN
    RAISE EXCEPTION 'core.amenity_clusters: p_min_count must be 2 or more.';
  END IF;
  IF p_eps_m IS NOT NULL AND NOT (p_eps_m > 0 AND p_eps_m <= 5000) THEN
    RAISE EXCEPTION 'core.amenity_clusters: p_eps_m must be more than 0 and not more than 5000.';
  END IF;
  IF p_res_mode IS NULL OR p_res_mode NOT IN ('off', 'count', 'density') THEN
    RAISE EXCEPTION 'core.amenity_clusters: p_res_mode must be off, count or density.';
  END IF;
  IF p_res_dist_m IS NOT NULL AND NOT (p_res_dist_m > 0 AND p_res_dist_m <= 5000) THEN
    RAISE EXCEPTION 'core.amenity_clusters: p_res_dist_m must be more than 0 and not more than 5000.';
  END IF;
  IF (p_res_mode = 'count' AND p_min_res_units IS NULL)
     OR (p_res_mode = 'density' AND p_min_units_acre IS NULL) THEN
    RAISE EXCEPTION 'core.amenity_clusters: the minimum value of the residential test must not be null.';
  END IF;
  IF p_region IS NOT NULL AND p_region NOT IN ('utah', 'boise') THEN
    RAISE EXCEPTION 'core.amenity_clusters: p_region must be utah, boise or null.';
  END IF;

  RETURN QUERY
  WITH pts AS (
    SELECT p.id, p.category, p.geom_m,
           CASE WHEN p_eps_m IS NULL THEN 'a' || a.id::text ELSE a.region END AS pkey,
           COALESCE(p_eps_m, a.block_m::double precision) AS eps
    FROM core.place p
    JOIN core.area a ON a.id = p.rule_area_id
    WHERE p.category = ANY (p_categories)
      AND p.hidden_at IS NULL
      AND p.review_state = 'accepted'
      AND p.geom_m IS NOT NULL
      AND (p.status = 'open' OR (COALESCE(p_include_unknown, false) AND p.status = 'unknown'))
      AND (NOT COALESCE(p_exclude_chains, false) OR p.brand IS NULL)
      AND (p_region IS NULL OR a.region = p_region)
  ),
  lab AS (
    -- eps is constant inside each partition, because it comes from the area or from p_eps_m.
    -- ORDER BY id makes the result repeatable.
    SELECT pts.*,
           ST_ClusterDBSCAN(pts.geom_m, pts.eps, p_min_count)
             OVER (PARTITION BY pts.pkey ORDER BY pts.id) AS cid
    FROM pts
  ),
  cl AS (
    SELECT lab.pkey, lab.cid, max(lab.eps) AS eps,
           count(*)::int                                                      AS n_places,
           count(*) FILTER (WHERE lab.category = 'restaurant')::int           AS n_restaurant,
           count(*) FILTER (WHERE lab.category = 'fast_food')::int            AS n_fast_food,
           count(*) FILTER (WHERE lab.category = 'coffee')::int               AS n_coffee,
           count(*) FILTER (WHERE lab.category IN ('wine_bar', 'winery'))::int AS n_wine,
           count(*) FILTER (WHERE lab.category = 'brewery')::int              AS n_brewery,
           array_agg(lab.id ORDER BY lab.id)                                  AS place_ids,
           -- A point or a line for a small cluster.
           ST_ConcaveHull(ST_Collect(lab.geom_m ORDER BY lab.id), 0.5)        AS hull
    FROM lab
    WHERE lab.cid IS NOT NULL
    GROUP BY lab.pkey, lab.cid
  ),
  -- MATERIALIZED: PostgreSQL calculates each buffer one time. Without it, the planner moves ST_Buffer
  -- into the parcel point test and calculates the buffer again for each parcel point.
  res AS MATERIALIZED (
    SELECT cl.*,
           -- Map footprint: the hull plus half the cluster distance.
           ST_Buffer(cl.hull, cl.eps / 2)                         AS shape_m,
           -- Residential area: the hull plus the residential distance (not the footprint).
           ST_Buffer(cl.hull, COALESCE(p_res_dist_m, cl.eps))     AS res_area
    FROM cl
  ),
  tot AS (
    SELECT r.*, u.units, ST_Area(r.res_area) / 4046.8564 AS acres
    FROM res r
    CROSS JOIN LATERAL (
      SELECT COALESCE(sum(pp.units), 0)::double precision AS units
      FROM core.parcel_point pp
      WHERE pp.is_res
        AND ST_Intersects(pp.geom_m, r.res_area)
    ) u
  )
  SELECT t.pkey, t.cid, t.n_places,
         t.n_restaurant, t.n_fast_food, t.n_coffee, t.n_wine, t.n_brewery,
         t.units, t.acres, t.units / NULLIF(t.acres, 0),
         t.place_ids, t.shape_m, ST_Transform(t.shape_m, 4326)
  FROM tot t
  WHERE p_res_mode = 'off'
     OR (p_res_mode = 'count'   AND t.units >= p_min_res_units)
     OR (p_res_mode = 'density' AND t.units / NULLIF(t.acres, 0) >= p_min_units_acre)
  ORDER BY t.n_places DESC, t.pkey, t.cid;
END
$fn$;
COMMENT ON FUNCTION core.amenity_clusters(text[], int, double precision, text, double precision,
                                          double precision, double precision, boolean, boolean, text) IS
  'Finds the amenity clusters for one set of rule values (subsystem-area-intel.md 7.5). No argument gives "Your rule". It reads core.place, core.area and core.parcel_point. It writes nothing.';
REVOKE ALL ON FUNCTION core.amenity_clusters(text[], int, double precision, text, double precision,
                                             double precision, double precision, boolean, boolean, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.amenity_clusters(text[], int, double precision, text, double precision,
                                                double precision, double precision, boolean, boolean, text)
  TO scout_app, scout_worker, scout_explorer;

-- 2. Recompute state ----------------------------------------------------------------------------------

CREATE TABLE core.cluster_rule_state (
  rule_id      int         PRIMARY KEY REFERENCES core.cluster_rule(id) ON DELETE CASCADE,
  computed_at  timestamptz NOT NULL,
  input_hash   text        NOT NULL CHECK (input_hash ~ '^[0-9a-f]{32}$'),
  n_clusters   int         NOT NULL CHECK (n_clusters >= 0),
  n_places     int         NOT NULL CHECK (n_places >= 0),
  duration_ms  int         NOT NULL CHECK (duration_ms >= 0),
  last_run_id  bigint      REFERENCES jobs.run(id) ON DELETE SET NULL
);
COMMENT ON TABLE core.cluster_rule_state IS 'Last calculation of the stored clusters of each saved rule. A rule with 0 clusters has a row too. The recompute job writes it (AI-11a). Derived data.';
COMMENT ON COLUMN core.cluster_rule_state.rule_id IS 'Rule (core.cluster_rule).';
COMMENT ON COLUMN core.cluster_rule_state.computed_at IS 'Calculation time. The stored clusters of the rule have the same time.';
COMMENT ON COLUMN core.cluster_rule_state.input_hash IS 'MD5 of the inputs of the calculation: the rule values, the places of its categories, the rule areas and the parcel point totals. The job writes the rule again when the value changes.';
COMMENT ON COLUMN core.cluster_rule_state.n_clusters IS 'Count of stored clusters of the rule.';
COMMENT ON COLUMN core.cluster_rule_state.n_places IS 'Count of places in the stored clusters of the rule.';
COMMENT ON COLUMN core.cluster_rule_state.duration_ms IS 'Time of the calculation and the write in milliseconds.';
COMMENT ON COLUMN core.cluster_rule_state.last_run_id IS 'Run that wrote the row (jobs.run). Null for a calculation outside a run.';
GRANT SELECT ON core.cluster_rule_state TO scout_app, scout_explorer, scout_readonly;
GRANT SELECT, INSERT, UPDATE, DELETE ON core.cluster_rule_state TO scout_worker;

-- 3. Listing relation (a view, not stored) ------------------------------------------------------------
-- The owner of the view is scout_owner. A reader needs SELECT on the view only.

CREATE VIEW core.listing_cluster AS
SELECT l.id AS listing_id, c.rule_id, c.part_key, c.cluster_no,
       ST_Distance(ST_Transform(l.geom::geometry, 5070), c.geom_m) AS distance_m
FROM core.listing l
JOIN core.amenity_cluster c
  ON ST_DWithin(ST_Transform(l.geom::geometry, 5070), c.geom_m, 800);  -- 800 m: design value
COMMENT ON VIEW core.listing_cluster IS 'Stored clusters within 800 m of each listing, with the straight-line distance (subsystem-area-intel.md 7.5). Not stored.';
COMMENT ON COLUMN core.listing_cluster.listing_id IS 'Listing (core.listing).';
COMMENT ON COLUMN core.listing_cluster.rule_id IS 'Rule of the cluster (core.cluster_rule).';
COMMENT ON COLUMN core.listing_cluster.part_key IS 'Partition of the cluster.';
COMMENT ON COLUMN core.listing_cluster.cluster_no IS 'Cluster number in the partition.';
COMMENT ON COLUMN core.listing_cluster.distance_m IS 'Distance from the listing to the cluster shape in meters. 0 inside the shape.';
GRANT SELECT ON core.listing_cluster TO scout_app, scout_worker, scout_explorer, scout_readonly;

-- 4. Source of the job runs -----------------------------------------------------------------------------

INSERT INTO core.source (slug, name, kind, trust_rank)
VALUES ('scout-clusters', 'Scout amenity cluster recompute (derived data, no request)', 'import', 90)
ON CONFLICT (slug) DO NOTHING;

-- 5. Schedule ---------------------------------------------------------------------------------------------

INSERT INTO jobs.schedule (kind, provider_key, area_id, params, run_interval, enabled)
VALUES ('clusters.recompute', NULL, NULL, '{}', interval '1 hour', true)
ON CONFLICT (kind, area_id) DO NOTHING;

-- 6. Preset rules (design section 7.6) ------------------------------------------------------------------
-- The homes-per-acre value of "Suggested" is provisional. Test T-C1 sets it.

INSERT INTO core.cluster_rule (name, intent, color, categories, min_count, eps_m, res_mode, res_dist_m,
                               min_res_units, min_units_acre, include_unknown, exclude_chains, region, created_by)
SELECT v.name, 'live_near', v.color, v.categories, v.min_count, NULL, v.res_mode, NULL,
       1, 3, false, v.exclude_chains, NULL, 'migration:ai-11a'
  FROM (VALUES
    (1, 'Your rule', '#2E7D32', ARRAY['restaurant','fast_food','coffee','wine_bar','winery','brewery'], 3, 'count', false),
    (2, 'Suggested', '#00838F', ARRAY['restaurant','coffee','wine_bar','winery','brewery'], 4, 'density', true)
  ) AS v(pos, name, color, categories, min_count, res_mode, exclude_chains)
 WHERE NOT EXISTS (SELECT 1 FROM core.cluster_rule r WHERE r.created_by = 'migration:ai-11a' AND r.name = v.name)
 ORDER BY v.pos;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM core.cluster_rule WHERE created_by = 'migration:ai-11a';
DELETE FROM jobs.schedule WHERE kind = 'clusters.recompute' AND area_id IS NULL;
DROP VIEW IF EXISTS core.listing_cluster;
DROP TABLE IF EXISTS core.cluster_rule_state;
DROP FUNCTION IF EXISTS core.amenity_clusters(text[], int, double precision, text, double precision,
                                              double precision, double precision, boolean, boolean, text);
DELETE FROM core.source s
 WHERE s.slug = 'scout-clusters'
   AND NOT EXISTS (SELECT 1 FROM jobs.run r WHERE r.source_id = s.id);
RESET ROLE;

-- Hazard flags for each listing (work package PC-5, subsystem-property-context.md sections 2, 6.2 and 7).
-- scout/scout/records/hazards.py loads this file. Each statement starts with a line "-- name: <name>".
-- The statements read core.ref_layer and core.ref_feature. They send no request.
-- The rules that turn the facts into flags are in hazards.py (decide), with unit tests.

-- name: facts
-- One row for each listing in %(listing_ids)s:
--   covered: layer key -> source id of each layer that covers the point. A layer covers the point when it has
--            a complete import (imported_at) and its import box contains the point.
--            Outside the box a layer gives no answer, not "no hazard".
--   inside:  each visible polygon of a covering polygon layer that contains the point.
--   nearest_fault: the nearest visible fault line of a covering fault layer, with the distance in meters.
--   parcel_wui, parcel_source_id: the WUI field of the matched parcel (Salt Lake City parcel layer).
--            Only a match by apn, point or address counts. A buffer match may be a neighbor parcel.
WITH l AS (
  SELECT id, geom FROM core.listing WHERE id = ANY (%(listing_ids)s::bigint[])
),
cov AS (
  SELECT l.id AS listing_id, r.key, r.source_id
    FROM l
    JOIN core.ref_layer r
      ON r.key = ANY (%(layer_keys)s::text[])
     AND r.imported_at IS NOT NULL
     AND r.import_extent IS NOT NULL
     AND ST_Intersects(r.import_extent, l.geom)
)
SELECT l.id,
       COALESCE((SELECT jsonb_object_agg(c.key, c.source_id) FROM cov c WHERE c.listing_id = l.id),
                '{}'::jsonb) AS covered,
       COALESCE((SELECT jsonb_agg(jsonb_build_object('layer', c.key, 'source_id', c.source_id,
                                                     'properties', f.properties)
                                  ORDER BY c.key, f.external_id)
                   FROM cov c
                   JOIN core.ref_feature f ON f.layer_key = c.key
                  WHERE c.listing_id = l.id
                    AND c.key = ANY (%(polygon_layers)s::text[])
                    AND f.hidden_at IS NULL
                    AND ST_Intersects(f.geom, l.geom)),
                '[]'::jsonb) AS inside,
       (SELECT jsonb_build_object('layer', c.key, 'source_id', c.source_id, 'distance_m', n.distance_m)
          FROM cov c
          CROSS JOIN LATERAL (
                SELECT ST_Distance(f.geom, l.geom) AS distance_m
                  FROM core.ref_feature f
                 WHERE f.layer_key = c.key AND f.hidden_at IS NULL
                 ORDER BY f.geom <-> l.geom
                 LIMIT 1) n
         WHERE c.listing_id = l.id AND c.key = ANY (%(fault_layers)s::text[])
         ORDER BY n.distance_m, c.key
         LIMIT 1) AS nearest_fault,
       p.flags ->> 'WUI' AS parcel_wui,
       p.source_id AS parcel_source_id
  FROM l
  LEFT JOIN core.listing_context x
         ON x.listing_id = l.id AND x.parcel_match IN ('apn', 'point', 'address')
  LEFT JOIN core.parcel p ON p.id = x.parcel_id
 ORDER BY l.id;

-- name: write
-- Upsert the hazard flags of one listing. The parcel match columns of PC-2 stay as they are.
-- value_sources: the statement removes the old entries of the hazard columns, then adds the new entries.
INSERT INTO core.listing_context AS c (
  listing_id, computed_at, hazards_at,
  flood_zone, flood_zone_subtype, flood_sfha, wui_flag, liquefaction_class, fault_rupture_zone,
  fault_distance_m, nri_tract, nri_wildfire_rating, nri_risk_rating, nri_version, value_sources)
VALUES (
  %(listing_id)s, now(), now(),
  %(flood_zone)s, %(flood_zone_subtype)s, %(flood_sfha)s, %(wui_flag)s, %(liquefaction_class)s,
  %(fault_rupture_zone)s, %(fault_distance_m)s, %(nri_tract)s, %(nri_wildfire_rating)s, %(nri_risk_rating)s,
  %(nri_version)s, %(value_sources)s)
ON CONFLICT (listing_id) DO UPDATE SET
  computed_at = now(),
  hazards_at = now(),
  flood_zone = EXCLUDED.flood_zone,
  flood_zone_subtype = EXCLUDED.flood_zone_subtype,
  flood_sfha = EXCLUDED.flood_sfha,
  wui_flag = EXCLUDED.wui_flag,
  liquefaction_class = EXCLUDED.liquefaction_class,
  fault_rupture_zone = EXCLUDED.fault_rupture_zone,
  fault_distance_m = EXCLUDED.fault_distance_m,
  nri_tract = EXCLUDED.nri_tract,
  nri_wildfire_rating = EXCLUDED.nri_wildfire_rating,
  nri_risk_rating = EXCLUDED.nri_risk_rating,
  nri_version = EXCLUDED.nri_version,
  value_sources = (c.value_sources - %(hazard_columns)s::text[]) || EXCLUDED.value_sources;

-- name: stale
-- The listings after %(after)s whose hazard flags are missing or older than an input, in id order.
-- Inputs: the listing row (new or moved), the context row and the matched parcel (store_match of PC-2),
-- and each complete import of a hazard layer whose import box contains the point.
-- The statement "write" sets computed_at and hazards_at to the same time. Thus its own write is not newer.
-- %(force)s = true gives each listing.
SELECT l.id
  FROM core.listing l
  LEFT JOIN core.listing_context c ON c.listing_id = l.id
  LEFT JOIN core.parcel p ON p.id = c.parcel_id
 WHERE l.id > %(after)s
   AND (%(force)s
        OR c.hazards_at IS NULL
        OR c.hazards_at < greatest(l.updated_at, c.computed_at, p.updated_at)
        OR EXISTS (SELECT 1
                     FROM core.ref_layer r
                    WHERE r.key = ANY (%(layer_keys)s::text[])
                      AND r.imported_at > c.hazards_at
                      AND r.import_extent IS NOT NULL
                      AND ST_Intersects(r.import_extent, l.geom)))
 ORDER BY l.id
 LIMIT %(limit)s

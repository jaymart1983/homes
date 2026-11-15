-- Database checks of work package AI-1 (subsystem-area-intel.md section 11, row AI-1).
-- scout/ops/ci/migrations.sh runs each file in scout/db/tests/ after the last migration and the seeds,
-- as the superuser. Each check raises an error on a failure. The file rolls back each test row at the end.
\set ON_ERROR_STOP on
BEGIN;

-- Run p_sql. The check passes only if the statement fails with the SQLSTATE p_state.
CREATE FUNCTION pg_temp.ai1_expect_error(p_sql text, p_label text, p_state text DEFAULT '23514')
RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  BEGIN
    EXECUTE p_sql;
  EXCEPTION WHEN OTHERS THEN
    IF SQLSTATE <> p_state THEN
      RAISE EXCEPTION 'Check failed: % (SQLSTATE %, not %: %)', p_label, SQLSTATE, p_state, SQLERRM;
    END IF;
    RETURN;
  END;
  RAISE EXCEPTION 'Check failed: % (the statement did not fail)', p_label;
END $$;

-- 1. The AI-1 tables and the new core.parcel columns exist. core.permit_portal does not exist.
DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['core.gis_layer', 'core.city_link', 'core.listing_report', 'core.listing_report_layer',
                           'core.permit', 'core.activity_item', 'core.plan_item', 'core.listing_item_link',
                           'core.parcel_district', 'core.parcel_document', 'core.parcel_point',
                           'core.cluster_rule', 'core.amenity_cluster', 'core.amenity_cluster_place'] LOOP
    IF to_regclass(t) IS NULL THEN
      RAISE EXCEPTION 'Check failed: the table % does not exist.', t;
    END IF;
  END LOOP;
  IF to_regclass('core.permit_portal') IS NOT NULL THEN
    RAISE EXCEPTION 'Check failed: core.permit_portal exists. core.city_link replaces it.';
  END IF;
  IF (SELECT count(*) FROM information_schema.columns
       WHERE table_schema = 'core' AND table_name = 'parcel'
         AND column_name IN ('geom', 'acres', 'land_use_code', 'housing_units', 'subdivision', 'lot', 'block',
                             'legal_desc', 'zoning_class', 'zoning_code_url', 'future_land_use',
                             'last_vesting_entry', 'match_distance_m', 'layer_key')) <> 14 THEN
    RAISE EXCEPTION 'Check failed: core.parcel does not have the 14 columns of design section 6.3.';
  END IF;
END $$;

-- 2. core.place.status is a stored generated column. It gives the expected value in the 7 fixture
--    cases of the AI-1 row, plus the Foursquare case.
DO $$
BEGIN
  IF (SELECT attgenerated FROM pg_attribute
       WHERE attrelid = 'core.place'::regclass AND attname = 'status' AND NOT attisdropped) IS DISTINCT FROM 's' THEN
    RAISE EXCEPTION 'Check failed: core.place.status is not a stored generated column.';
  END IF;
END $$;

CREATE TEMP TABLE ai1_status_case (name text, s_user text, s_osm text, s_ov text, fsq date, expected text);
INSERT INTO ai1_status_case VALUES
  ('user closed over Overture open', 'closed', NULL,     'open',               NULL,         'closed'),
  ('OSM closed over Overture open',  NULL,     'closed', 'open',               NULL,         'closed'),
  ('Overture permanently_closed',    NULL,     NULL,     'permanently_closed', NULL,         'closed'),
  ('temporarily_closed gives open',  NULL,     NULL,     'temporarily_closed', NULL,         'open'),
  ('gone with OSM open gives open',  NULL,     'open',   'gone',               NULL,         'open'),
  ('gone alone gives unknown',       NULL,     NULL,     'gone',               NULL,         'unknown'),
  ('no votes gives unknown',         NULL,     NULL,     NULL,                 NULL,         'unknown'),
  ('user open over OSM closed',      'open',   'closed', 'permanently_closed', NULL,         'open'),
  ('Foursquare closed over open',    NULL,     NULL,     'open',               '2026-01-02', 'closed');

INSERT INTO core.place (category, name, geom, status_user, status_user_by, status_osm, status_overture,
                        fsq_date_closed, source_id, created_by, updated_by)
SELECT 'restaurant', 'ai1 ' || c.name, ST_SetSRID(ST_MakePoint(-111.8562, 40.7246), 4326)::geography,
       c.s_user, CASE WHEN c.s_user IS NOT NULL THEN 'user:1' END, c.s_osm, c.s_ov, c.fsq,
       s.id, 'migration:test', 'migration:test'
  FROM ai1_status_case c CROSS JOIN core.source s WHERE s.slug = 'user';

DO $$
DECLARE
  bad text;
  n   int;
BEGIN
  SELECT count(*) INTO n FROM core.place WHERE name LIKE 'ai1 %';
  IF n <> 9 THEN
    RAISE EXCEPTION 'Check failed: % status fixture places, not 9.', n;
  END IF;
  SELECT string_agg(c.name || ' gave ' || p.status, '; ') INTO bad
    FROM ai1_status_case c JOIN core.place p ON p.name = 'ai1 ' || c.name
   WHERE p.status IS DISTINCT FROM c.expected;
  IF bad IS NOT NULL THEN
    RAISE EXCEPTION 'Check failed: core.place.status: %', bad;
  END IF;
END $$;

-- A vote change recalculates the status.
UPDATE core.place SET status_osm = 'closed' WHERE name = 'ai1 temporarily_closed gives open';
DO $$
BEGIN
  IF (SELECT status FROM core.place WHERE name = 'ai1 temporarily_closed gives open') <> 'closed' THEN
    RAISE EXCEPTION 'Check failed: an OSM closed vote does not change the status to closed.';
  END IF;
END $$;

SELECT pg_temp.ai1_expect_error($q$
  UPDATE core.place SET status = 'open' WHERE name = 'ai1 no votes gives unknown'
$q$, 'core.place refuses a direct write to the generated status', '428C9');

SELECT pg_temp.ai1_expect_error($q$
  UPDATE core.place SET status_overture = 'maybe' WHERE name = 'ai1 no votes gives unknown'
$q$, 'core.place refuses an unknown Overture vote');

-- 3. geom_m is filled for an inserted place. It is the EPSG 5070 copy of geom.
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM core.place
              WHERE name LIKE 'ai1 %'
                AND (geom_m IS NULL OR ST_SRID(geom_m) <> 5070
                     OR ST_Distance(geom_m, ST_Transform(geom::geometry, 5070)) > 0.01)) THEN
    RAISE EXCEPTION 'Check failed: core.place.geom_m is not filled for an inserted place.';
  END IF;
END $$;

-- 4. The explorer filters and query_data (the MCP read path) read status as a plain column.
DO $$
DECLARE
  n int;
BEGIN
  SET LOCAL ROLE scout_readonly;
  SELECT count(*) INTO n FROM core.place WHERE name LIKE 'ai1 %' AND status = 'closed';
  RESET ROLE;
  IF n <> 5 THEN
    RAISE EXCEPTION 'Check failed: scout_readonly finds % closed fixture places, not 5.', n;
  END IF;
  SET LOCAL ROLE scout_explorer;
  SELECT count(*) INTO n FROM core.place WHERE name LIKE 'ai1 %' AND status = 'unknown';
  RESET ROLE;
  IF n <> 2 THEN
    RAISE EXCEPTION 'Check failed: scout_explorer finds % unknown fixture places, not 2.', n;
  END IF;
  SET LOCAL ROLE scout_app;
  SELECT count(*) INTO n FROM core.place WHERE name LIKE 'ai1 %' AND status = 'open';
  RESET ROLE;
  IF n <> 2 THEN
    RAISE EXCEPTION 'Check failed: scout_app finds % open fixture places, not 2.', n;
  END IF;
END $$;

-- 5. Test rows for the report tables.
INSERT INTO jobs.provider (key, name, hosts) VALUES ('ai1-test-gis', 'AI-1 test GIS host', '{gis.example.org}');

INSERT INTO core.gis_layer (key, provider_key, parts, item_table, item_kind, url, area_slugs, query_mode,
                            out_fields, field_map, strip_fields)
VALUES ('ai1_activity', 'ai1-test-gis', '{activity}', 'activity_item', 'closure',
        'https://gis.example.org/arcgis/rest/services/Closures/MapServer/3', '{ut-salt-lake-city}', 'radius',
        '{OBJECTID,TITLE,START_DATE}', '{"title": "TITLE"}', '{}'),
       ('ai1_permits', 'ai1-test-gis', '{house_permit,activity}', 'permit', 'building',
        'https://gis.example.org/arcgis/rest/services/Permits/FeatureServer/16', '{ut-salt-lake-city}', 'radius',
        '{PermitNum,ParcelNumber}', '{"external_id": "PermitNum"}', '{}'),
       ('ai1_parcels', 'ai1-test-gis', '{parcel}', 'parcel', 'parcel',
        'https://gis.example.org/arcgis/rest/services/Parcels/MapServer/0', '{ut-salt-lake-city}', 'point',
        '{*}', '{"apn_raw": "PARCEL_ID"}', '{OWN_*,MAIL_*}');

-- 6. core.gis_layer.parts refuses an unknown value and an empty list. The field rules hold.
SELECT pg_temp.ai1_expect_error($q$
  INSERT INTO core.gis_layer (key, provider_key, parts, item_table, item_kind, url, area_slugs, query_mode,
                              out_fields, field_map)
  VALUES ('ai1_bad_part', 'ai1-test-gis', '{activity,weather}', 'activity_item', 'closure',
          'https://gis.example.org/x/MapServer/1', '{ut-lehi}', 'radius', '{A}', '{}')
$q$, 'core.gis_layer.parts refuses the unknown value weather');

SELECT pg_temp.ai1_expect_error($q$
  INSERT INTO core.gis_layer (key, provider_key, parts, item_table, item_kind, url, area_slugs, query_mode,
                              out_fields, field_map)
  VALUES ('ai1_no_part', 'ai1-test-gis', '{}', 'activity_item', 'closure',
          'https://gis.example.org/x/MapServer/1', '{ut-lehi}', 'radius', '{A}', '{}')
$q$, 'core.gis_layer.parts refuses an empty list');

SELECT pg_temp.ai1_expect_error($q$
  UPDATE core.gis_layer SET out_fields = '{OBJECTID,OWNER_NAME}' WHERE key = 'ai1_activity'
$q$, 'core.gis_layer refuses an owner field in out_fields');

SELECT pg_temp.ai1_expect_error($q$
  UPDATE core.gis_layer SET out_fields = '{OBJECTID,Applicant_Email}' WHERE key = 'ai1_activity'
$q$, 'core.gis_layer refuses an applicant or e-mail field in out_fields');

SELECT pg_temp.ai1_expect_error($q$
  UPDATE core.gis_layer SET out_fields = '{*}', strip_fields = '{}' WHERE key = 'ai1_activity'
$q$, 'core.gis_layer refuses the wildcard field list with no strip list');

SELECT pg_temp.ai1_expect_error($q$
  UPDATE core.gis_layer SET url = 'http://gis.example.org/x/MapServer/1' WHERE key = 'ai1_activity'
$q$, 'core.gis_layer refuses a URL that does not use https');

SELECT pg_temp.ai1_expect_error($q$
  UPDATE core.gis_layer SET state = 'broken' WHERE key = 'ai1_activity'
$q$, 'core.gis_layer refuses an unknown state');

-- 7. Listing, report and items.
INSERT INTO core.listing (address_line, address_key, geom, status, list_price, source_id, created_by, updated_by)
SELECT '1 ai1 test st', '1 ai1 test st|84106', ST_SetSRID(ST_MakePoint(-111.8931668, 40.7319291), 4326)::geography,
       'active', 500000, id, 'migration:test', 'migration:test'
  FROM core.source WHERE slug = 'user';
INSERT INTO core.listing (address_line, address_key, geom, status, list_price, source_id, created_by, updated_by)
SELECT '2 ai1 test st', '2 ai1 test st|84106', ST_SetSRID(ST_MakePoint(-111.89, 40.73), 4326)::geography,
       'active', 600000, id, 'migration:test', 'migration:test'
  FROM core.source WHERE slug = 'user';

CREATE TEMP TABLE ai1_ids AS
SELECT (SELECT id FROM core.listing WHERE address_key = '1 ai1 test st|84106') AS listing_a,
       (SELECT id FROM core.listing WHERE address_key = '2 ai1 test st|84106') AS listing_b;

INSERT INTO core.listing_report (listing_id, parts, trigger, requested_by)
SELECT listing_a, '{activity,plan,house_permit}', 'button', 'user:1' FROM ai1_ids;
INSERT INTO core.listing_report (listing_id, parts, trigger, requested_by)
SELECT listing_b, '{house_permit}', 'favorite', 'user:1' FROM ai1_ids;
ALTER TABLE ai1_ids
  ADD COLUMN report_a bigint, ADD COLUMN report_b bigint, ADD COLUMN permit bigint, ADD COLUMN activity bigint,
  ADD COLUMN plan bigint;
UPDATE ai1_ids SET report_a = (SELECT id FROM core.listing_report WHERE listing_id = listing_a),
                   report_b = (SELECT id FROM core.listing_report WHERE listing_id = listing_b);

INSERT INTO core.permit (layer_key, external_id, kind, apn_raw, apn_norm, geom, source_stale,
                         source_id, created_by, updated_by)
SELECT 'ai1_permits', 'BLD2024-00001', 'building', '15-13-428-019-0000', '15134280190000',
       ST_SetSRID(ST_MakePoint(-111.8931, 40.7319), 4326)::geography, true, id, 'connector:test', 'connector:test'
  FROM core.source WHERE slug = 'user';
INSERT INTO core.activity_item (layer_key, external_id, kind, title, geom, source_id, created_by, updated_by)
SELECT 'ai1_activity', 'CL-1', 'closure', 'Lane closure', ST_SetSRID(ST_MakePoint(-111.89, 40.735), 4326)::geography,
       id, 'connector:test', 'connector:test'
  FROM core.source WHERE slug = 'user';
INSERT INTO core.plan_item (layer_key, external_id, kind, plan_name, title, start_year, geom,
                            source_id, created_by, updated_by)
SELECT 'ai1_activity', 'RTP-1', 'rtp_project', 'WFRC RTP 2023-2050', 'Road widening', 2035,
       ST_SetSRID(ST_MakePoint(-111.88, 40.74), 4326)::geography, id, 'connector:test', 'connector:test'
  FROM core.source WHERE slug = 'user';
UPDATE ai1_ids SET permit = (SELECT id FROM core.permit WHERE external_id = 'BLD2024-00001'),
                   activity = (SELECT id FROM core.activity_item WHERE external_id = 'CL-1'),
                   plan = (SELECT id FROM core.plan_item WHERE external_id = 'RTP-1');

-- 8. core.listing_item_link: exactly one item id. The report belongs to the same listing.
INSERT INTO core.listing_item_link (listing_id, report_id, permit_id, relation, distance_m, band_mi)
SELECT listing_a, report_a, permit, 'on_parcel', 0, 0.25 FROM ai1_ids;
INSERT INTO core.listing_item_link (listing_id, report_id, activity_item_id, relation, distance_m, band_mi)
SELECT listing_a, report_a, activity, 'nearby', 360, 0.25 FROM ai1_ids;
INSERT INTO core.listing_item_link (listing_id, report_id, plan_item_id, relation, distance_m, band_mi)
SELECT listing_a, report_a, plan, 'nearby', 1500, 1.00 FROM ai1_ids;

SELECT pg_temp.ai1_expect_error($q$
  INSERT INTO core.listing_item_link (listing_id, report_id, relation, distance_m, band_mi)
  SELECT listing_a, report_a, 'nearby', 10, 0.25 FROM ai1_ids
$q$, 'core.listing_item_link refuses a row with zero item ids');

SELECT pg_temp.ai1_expect_error($q$
  INSERT INTO core.listing_item_link (listing_id, report_id, permit_id, activity_item_id, relation, distance_m, band_mi)
  SELECT listing_a, report_a, permit, activity, 'nearby', 10, 0.25 FROM ai1_ids
$q$, 'core.listing_item_link refuses a row with two item ids');

SELECT pg_temp.ai1_expect_error($q$
  INSERT INTO core.listing_item_link (listing_id, report_id, permit_id, activity_item_id, plan_item_id,
                                      relation, distance_m, band_mi)
  SELECT listing_a, report_a, permit, activity, plan, 'nearby', 10, 0.25 FROM ai1_ids
$q$, 'core.listing_item_link refuses a row with three item ids');

SELECT pg_temp.ai1_expect_error($q$
  INSERT INTO core.listing_item_link (listing_id, report_id, activity_item_id, relation, distance_m, band_mi)
  SELECT listing_a, report_b, activity, 'nearby', 10, 0.25 FROM ai1_ids
$q$, 'core.listing_item_link refuses a report of another listing', '23503');

SELECT pg_temp.ai1_expect_error($q$
  INSERT INTO core.listing_item_link (listing_id, report_id, activity_item_id, relation, distance_m, band_mi)
  SELECT listing_a, report_a, activity, 'nearby', 360, 0.25 FROM ai1_ids
$q$, 'core.listing_item_link refuses the same item two times in one report', '23505');

SELECT pg_temp.ai1_expect_error($q$
  INSERT INTO core.listing_item_link (listing_id, report_id, activity_item_id, relation, distance_m, band_mi)
  SELECT listing_b, report_b, activity, 'nearby', 360, 0.30 FROM ai1_ids
$q$, 'core.listing_item_link refuses a band other than 0.25, 0.50 and 1.00');

-- 9. core.listing_report rules.
SELECT pg_temp.ai1_expect_error($q$
  INSERT INTO core.listing_report (listing_id, parts, trigger, requested_by)
  SELECT listing_a, '{activity,weather}', 'button', 'user:1' FROM ai1_ids
$q$, 'core.listing_report refuses an unknown part');

SELECT pg_temp.ai1_expect_error($q$
  INSERT INTO core.listing_report (listing_id, parts, trigger, requested_by, state)
  SELECT listing_a, '{activity}', 'button', 'user:1', 'refused' FROM ai1_ids
$q$, 'core.listing_report refuses the state refused with no reason');

SELECT pg_temp.ai1_expect_error($q$
  INSERT INTO core.listing_report (listing_id, parts, trigger, requested_by, state, refused_reason)
  SELECT listing_b, '{house_permit}', 'favorite', 'user:1', 'refused', 'daily_limit' FROM ai1_ids
$q$, 'core.listing_report never refuses a favorite');

SELECT pg_temp.ai1_expect_error($q$
  INSERT INTO core.listing_report (listing_id, parts, trigger, requested_by, radius_m)
  SELECT listing_a, '{activity}', 'button', 'user:1', 5000 FROM ai1_ids
$q$, 'core.listing_report refuses a radius over 1,609 m');

INSERT INTO core.listing_report (listing_id, parts, trigger, requested_by, state, refused_reason)
SELECT listing_a, '{activity}', 'button', 'user:1', 'refused', 'daily_limit' FROM ai1_ids;
INSERT INTO core.listing_report (listing_id, parts, trigger, requested_by, state)
SELECT listing_b, '{house_permit}', 'favorite', 'user:1', 'queued_next_day' FROM ai1_ids;

INSERT INTO core.listing_report_layer (report_id, layer_key, outcome, http_status, error_text)
SELECT report_a, 'ai1_activity', 'error', 500, 'HTTP 500' FROM ai1_ids;
SELECT pg_temp.ai1_expect_error($q$
  INSERT INTO core.listing_report_layer (report_id, layer_key, outcome) SELECT report_a, 'ai1_permits', 'lost' FROM ai1_ids
$q$, 'core.listing_report_layer refuses an unknown outcome');

-- 10. core.city_link holds the permit portal rows (former core.permit_portal) for real areas.
-- The AI-13 seed already has a permit portal row for these areas. Remove it inside this transaction.
DELETE FROM core.city_link l USING core.area a
 WHERE l.area_id = a.id AND l.kind = 'permit_portal'
   AND a.slug IN ('ut-salt-lake-city', 'ut-lehi', 'id-boise', 'ut-midvale');
INSERT INTO core.city_link (area_id, kind, url, software, verified, verified_on, public_search, search_url, note)
SELECT a.id, 'permit_portal', v.url, v.software, true, '2026-11-14', v.public_search, v.search_url, 'AI-1 test row'
  FROM (VALUES
    ('ut-salt-lake-city', 'https://aca-prod.accela.com/SLCREF/Default.aspx', 'Accela Citizen Access', 'yes',
     'https://aca-prod.accela.com/SLCREF/Cap/CapHome.aspx?module=Building&TabName=HOME'),
    ('ut-lehi', 'https://lehibuilding.portal.iworq.net/portalhome/lehibuilding', 'iWorQ', 'yes', NULL),
    ('id-boise', 'https://permits.cityofboise.org/CitizenAccess/Default.aspx', 'Accela Citizen Access', 'yes', NULL),
    ('ut-midvale', 'https://www.midvale.utah.gov/government/departments/community_development', NULL, 'no', NULL)
  ) AS v(slug, url, software, public_search, search_url)
  JOIN core.area a ON a.slug = v.slug;
DO $$
DECLARE
  n int;
BEGIN
  SELECT count(*) INTO n FROM core.city_link WHERE note = 'AI-1 test row';
  -- The area seed is present in CI. Without it no area row exists, and the check needs 0 rows.
  IF n <> (SELECT count(*) FROM core.area
            WHERE slug IN ('ut-salt-lake-city', 'ut-lehi', 'id-boise', 'ut-midvale')) THEN
    RAISE EXCEPTION 'Check failed: core.city_link holds % of the permit portal test rows.', n;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM core.city_link WHERE note = 'AI-1 test row' AND kind = 'permit_portal'
                    AND verified) AND n > 0 THEN
    RAISE EXCEPTION 'Check failed: core.city_link lost the verified flag of a permit portal row.';
  END IF;
END $$;

SELECT pg_temp.ai1_expect_error($q$
  INSERT INTO core.city_link (area_id, kind, url)
  SELECT id, 'permit_portal', 'https://example.org/second' FROM core.area WHERE slug = 'ut-salt-lake-city'
  UNION ALL SELECT id, 'permit_portal', 'https://example.org/second' FROM core.area WHERE slug = 'ut-salt-lake-city'
$q$, 'core.city_link refuses a second permit portal for one area', '23505');

SELECT pg_temp.ai1_expect_error($q$
  INSERT INTO core.city_link (area_id, kind, url) SELECT min(id), 'tax_site', 'https://example.org/' FROM core.area
$q$, 'core.city_link refuses an unknown kind');

SELECT pg_temp.ai1_expect_error($q$
  INSERT INTO core.city_link (area_id, kind, url) SELECT min(id), 'agendas', 'javascript:alert(1)' FROM core.area
$q$, 'core.city_link refuses a URL that is not http or https');

-- 11. core.amenity_cluster accepts two rows with the same rule_id and cluster_no and a different part_key.
INSERT INTO core.cluster_rule (name, intent, color, categories, min_count, created_by)
VALUES ('AI-1 test rule', 'live_near', '#1f77b4', '{restaurant,fast_food,coffee,wine_bar,winery,brewery}', 3, 'user:1');
INSERT INTO core.amenity_cluster (rule_id, part_key, cluster_no, computed_at, n_places, counts, res_units,
                                  geom_m, geom)
SELECT r.id, p.part_key, 0, now(), 3, '{"restaurant": 3}', 12,
       ST_Transform(ST_SetSRID(ST_MakePoint(p.lon, p.lat), 4326), 5070),
       ST_SetSRID(ST_MakePoint(p.lon, p.lat), 4326)::geography
  FROM core.cluster_rule r
  CROSS JOIN (VALUES ('a1', -111.89, 40.76), ('a2', -111.85, 40.39)) AS p(part_key, lon, lat)
 WHERE r.name = 'AI-1 test rule';
DO $$
BEGIN
  IF (SELECT count(*) FROM core.amenity_cluster c JOIN core.cluster_rule r ON r.id = c.rule_id
       WHERE r.name = 'AI-1 test rule' AND c.cluster_no = 0) <> 2 THEN
    RAISE EXCEPTION 'Check failed: core.amenity_cluster does not hold two partitions with cluster_no 0.';
  END IF;
END $$;

SELECT pg_temp.ai1_expect_error($q$
  INSERT INTO core.amenity_cluster (rule_id, part_key, cluster_no, computed_at, n_places, counts, res_units, geom_m, geom)
  SELECT rule_id, part_key, cluster_no, now(), 3, '{}', 0, geom_m, geom
    FROM core.amenity_cluster WHERE part_key = 'a1' AND cluster_no = 0
     AND rule_id = (SELECT id FROM core.cluster_rule WHERE name = 'AI-1 test rule')
$q$, 'core.amenity_cluster refuses a second row with the same rule_id, part_key and cluster_no', '23505');

INSERT INTO core.amenity_cluster_place (rule_id, part_key, cluster_no, place_id)
SELECT r.id, 'a1', 0, p.id
  FROM core.cluster_rule r CROSS JOIN core.place p
 WHERE r.name = 'AI-1 test rule' AND p.name = 'ai1 no votes gives unknown';
SELECT pg_temp.ai1_expect_error($q$
  INSERT INTO core.amenity_cluster_place (rule_id, part_key, cluster_no, place_id)
  SELECT r.id, 'a9', 0, p.id FROM core.cluster_rule r CROSS JOIN core.place p
   WHERE r.name = 'AI-1 test rule' AND p.name = 'ai1 no votes gives unknown'
$q$, 'core.amenity_cluster_place refuses a cluster that does not exist', '23503');

SELECT pg_temp.ai1_expect_error($q$
  INSERT INTO core.cluster_rule (name, intent, color, categories, min_count, created_by)
  VALUES ('bad', 'live_near', '#123456', '{coffee}', 1, 'user:1')
$q$, 'core.cluster_rule refuses min_count 1');

-- A rule delete removes its clusters and their place rows.
DELETE FROM core.cluster_rule WHERE name = 'AI-1 test rule';
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM core.amenity_cluster_place cp
              JOIN core.place p ON p.id = cp.place_id WHERE p.name LIKE 'ai1 %') THEN
    RAISE EXCEPTION 'Check failed: a rule delete leaves cluster place rows.';
  END IF;
END $$;

-- 12. core.parcel_point: a residential point in EPSG 5070.
INSERT INTO core.parcel_point (county_fips, apn_norm, is_res, units, geom_m, as_of, source_id)
SELECT '49035', '16201010010000', true, 4,
       ST_Transform(ST_SetSRID(ST_MakePoint(-111.856, 40.7246), 4326), 5070), '2026-11-14', id
  FROM core.source WHERE slug = 'user';
SELECT pg_temp.ai1_expect_error($q$
  INSERT INTO core.parcel_point (county_fips, apn_norm, is_res, units, geom_m, as_of, source_id)
  SELECT '49035', '16201010010001', true, 1, ST_SetSRID(ST_MakePoint(-111.856, 40.7246), 4326), '2026-11-14', id
    FROM core.source WHERE slug = 'user'
$q$, 'core.parcel_point refuses a point that is not in EPSG 5070', '22023');

-- 13. Parcel details link to a parcel and a layer.
INSERT INTO core.parcel (county_fips, apn_raw, apn_norm, tax_year, acres, lot, block, layer_key, geom,
                         source_id, created_by, updated_by)
SELECT '49035', '15134280190099', '15134280190099', 2026, 0.14, '1 & 44', '3', 'ai1_parcels',
       ST_Multi(ST_GeomFromText('POLYGON((-111.8935 40.7317,-111.8928 40.7317,-111.8928 40.7322,-111.8935 40.7322,-111.8935 40.7317))', 4326))::geography,
       id, 'connector:test', 'connector:test'
  FROM core.source WHERE slug = 'user';
INSERT INTO core.parcel_district (parcel_id, layer_key, name, kind, rate_info)
SELECT id, 'ai1_parcels', 'Salt Lake City School District', 'school', 0.004211
  FROM core.parcel WHERE apn_norm = '15134280190099';
INSERT INTO core.parcel_document (parcel_id, doc_ref, ref_kind, doc_type, layer_key)
SELECT id, '3827-0033', 'book_page', 'plat', 'ai1_parcels' FROM core.parcel WHERE apn_norm = '15134280190099';
SELECT pg_temp.ai1_expect_error($q$
  INSERT INTO core.parcel_document (parcel_id, doc_ref, ref_kind, layer_key)
  SELECT id, '1', 'deed_page', 'ai1_parcels' FROM core.parcel WHERE apn_norm = '15134280190099'
$q$, 'core.parcel_document refuses an unknown ref_kind');

-- 14. raw.record accepts the four new entity types and keeps the old ones. It still refuses an unknown type.
INSERT INTO raw.record (source_id, external_id, content_hash, payload, entity_type, entity_id)
SELECT s.id, 'ai1:' || t, '\x00'::bytea, '{}'::jsonb, t, 1
  FROM core.source s
  CROSS JOIN unnest(ARRAY['parcel', 'permit', 'activity_item', 'plan_item', 'listing', 'place', 'event',
                          'news_item', 'area', 'ref_feature', 'market_stat', 'submission']) t
 WHERE s.slug = 'user';
SELECT pg_temp.ai1_expect_error($q$
  INSERT INTO raw.record (source_id, external_id, content_hash, payload, entity_type)
  SELECT id, 'ai1:bad', '\x00'::bytea, '{}'::jsonb, 'weather' FROM core.source WHERE slug = 'user'
$q$, 'raw.record refuses an unknown entity type');

-- 15. Grants: the app cannot write items. The worker can. query_data reads the report tables.
DO $$
BEGIN
  BEGIN
    SET LOCAL ROLE scout_app;
    INSERT INTO core.activity_item (layer_key, external_id, kind, title, geom, source_id, created_by, updated_by)
    SELECT 'ai1_activity', 'CL-app', 'closure', 'x', ST_SetSRID(ST_MakePoint(-111.9, 40.7), 4326)::geography,
           id, 'user:1', 'user:1' FROM core.source WHERE slug = 'user';
    RAISE EXCEPTION 'Check failed: scout_app can insert an activity item.';
  EXCEPTION WHEN insufficient_privilege THEN
    NULL;
  END;
  RESET ROLE;
  SET LOCAL ROLE scout_worker;
  INSERT INTO core.activity_item (layer_key, external_id, kind, title, geom, source_id, created_by, updated_by)
  SELECT 'ai1_activity', 'CL-worker', 'closure', 'x', ST_SetSRID(ST_MakePoint(-111.9, 40.7), 4326)::geography,
         id, 'connector:test', 'connector:test' FROM core.source WHERE slug = 'user';
  RESET ROLE;
  SET LOCAL ROLE scout_app;
  INSERT INTO core.listing_report (listing_id, parts, trigger, requested_by)
  SELECT id, '{activity}', 'button', 'user:1' FROM core.listing WHERE address_key = '2 ai1 test st|84106';
  RESET ROLE;
END $$;

DO $$
DECLARE
  n int;
BEGIN
  SET LOCAL ROLE scout_readonly;
  SELECT count(*) INTO n FROM core.listing_item_link l JOIN core.listing_report r ON r.id = l.report_id
    JOIN core.gis_layer g ON g.key = 'ai1_activity';
  RESET ROLE;
  IF n <> 3 THEN
    RAISE EXCEPTION 'Check failed: scout_readonly reads % item links, not 3.', n;
  END IF;
  IF has_schema_privilege('scout_readonly', 'auth', 'USAGE') THEN
    RAISE EXCEPTION 'Check failed: scout_readonly has USAGE on the schema auth.';
  END IF;
END $$;

-- 16. A listing delete removes its reports and links.
DELETE FROM core.listing WHERE address_key = '1 ai1 test st|84106';
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM core.listing_item_link l JOIN ai1_ids i ON l.listing_id = i.listing_a)
     OR EXISTS (SELECT 1 FROM core.listing_report r JOIN ai1_ids i ON r.listing_id = i.listing_a) THEN
    RAISE EXCEPTION 'Check failed: a listing delete leaves report rows.';
  END IF;
END $$;

ROLLBACK;

\echo AI-1 database checks passed.

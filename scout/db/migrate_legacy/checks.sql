-- Work package P0-05. Checks of the legacy import (PLAN.md section 13.2, row P0-05).
--
-- import.sql includes this file at the end of its transaction. A failed check stops the import,
-- and nothing changes. You can also run the file alone right after the import (it changes no data):
--   psql -X -v ON_ERROR_STOP=1 -d scoutguide -v expected_listings=13132 -v expected_users=2 -f checks.sql
-- Run it before the first listing refresh. The refresh changes the status of the old rows.
\set ON_ERROR_STOP on
\if :{?expected_listings}
\else
  \set expected_listings 13132
\endif
\if :{?expected_users}
\else
  \set expected_users 2
\endif
SELECT set_config('scout.expected_listings', (:'expected_listings')::int::text, false) AS expected_listings,
       set_config('scout.expected_users', (:'expected_users')::int::text, false) AS expected_users
\gset check_
\if :{?cutover_at}
SELECT set_config('scout.cutover_at', (:'cutover_at')::timestamptz::text, false) AS cutover_at
\gset check_
\endif

\ir helpers.sql

CREATE TEMP TABLE IF NOT EXISTS check_result (name text PRIMARY KEY, ok boolean NOT NULL, detail text);
TRUNCATE check_result;

CREATE OR REPLACE TEMP VIEW legacy_listing AS
  SELECT l.* FROM core.listing l JOIN core.source s ON s.id = l.source_id
   WHERE s.slug IN ('legacy-redfin', 'legacy-zillow');
CREATE OR REPLACE TEMP VIEW import_place AS
  SELECT p.* FROM core.place p WHERE p.created_by = 'migration:legacy' AND p.category = 'campground';
CREATE OR REPLACE TEMP VIEW import_event AS
  SELECT e.* FROM core.event e WHERE e.created_by = 'migration:legacy';
CREATE OR REPLACE TEMP VIEW import_news AS
  SELECT n.* FROM core.news_item n WHERE n.created_by = 'migration:legacy';

-- 1. Listings: count and accounting. ----------------------------------------------------------------
INSERT INTO check_result
SELECT 'listings_read', n = current_setting('scout.expected_listings')::bigint,
       format('legacy.listings has %s rows, expected %s', n, current_setting('scout.expected_listings'))
  FROM (SELECT count(*) AS n FROM legacy.listings) x;

INSERT INTO check_result
SELECT 'listings_moved_plus_archived', m + a = t AND t = current_setting('scout.expected_listings')::bigint AND missing = 0,
       format('moved %s + archived %s = %s, old rows %s, old rows with no log row %s', m, a, m + a, t, missing)
  FROM (SELECT count(*) FILTER (WHERE action = 'moved') AS m, count(*) FILTER (WHERE action = 'archived') AS a
          FROM legacy.import_log WHERE old_table = 'listings') g,
       (SELECT count(*) AS t FROM legacy.listings) t,
       (SELECT count(*) AS missing FROM legacy.listings l
         WHERE NOT EXISTS (SELECT 1 FROM legacy.import_log i WHERE i.old_table = 'listings' AND i.old_id = l.id)) mi;

INSERT INTO check_result
SELECT 'listings_moved_rows_exist', n = m, format('core.listing has %s legacy rows, the log has %s moved rows', n, m)
  FROM (SELECT count(*) AS n FROM legacy_listing) a,
       (SELECT count(*) AS m FROM legacy.import_log WHERE old_table = 'listings' AND action = 'moved') b;

INSERT INTO check_result
SELECT 'listings_inside_ada_county', n = 0, format('%s moved rows are outside Ada County', n)
  FROM (SELECT count(*) AS n FROM legacy_listing l, core.area a
         WHERE a.slug = 'id-ada-county' AND NOT ST_Intersects(a.geom::geometry, l.geom::geometry)) x;

INSERT INTO check_result
SELECT 'listings_status_unknown', n = 0, format('%s moved rows have a status other than unknown', n)
  FROM (SELECT count(*) AS n FROM legacy_listing WHERE status <> 'unknown') x;

INSERT INTO check_result
SELECT 'listings_no_known_price_outside_band', n = 0,
       format('%s moved rows have a known price outside 225,000 to 1,200,000 USD', n)
  FROM (SELECT count(*) AS n FROM legacy_listing
         WHERE list_price IS NOT NULL AND list_price NOT BETWEEN 225000 AND 1200000) x;

INSERT INTO check_result
SELECT 'listings_in_band_and_price_known_set', n = 0,
       format('%s moved rows have in_band not true or a wrong price_known', n)
  FROM (SELECT count(*) AS n FROM legacy_listing
         WHERE in_band IS NOT TRUE OR price_known IS DISTINCT FROM (list_price IS NOT NULL)) x;

INSERT INTO check_result
SELECT 'listings_redfin_external_id', missing = 0,
       format('%s moved Redfin rows have no core.listing_external_id row with the old Redfin home number', missing)
  FROM (SELECT count(*) AS missing FROM legacy.import_log i
         WHERE i.old_table = 'listings' AND i.action = 'moved' AND i.old_id LIKE 'redfin:%'
           AND NOT EXISTS (SELECT 1 FROM core.listing_external_id x
                            WHERE x.scheme = 'redfin' AND x.listing_id = i.new_id
                              AND 'redfin:' || x.external_id = i.old_id)) x;

INSERT INTO check_result
SELECT 'listings_photos', p = k AND bad = 0,
       format('%s photo rows, %s kept thumbnails in the log, %s photo rows not seq 0', p, k, bad)
  FROM (SELECT count(*) AS p, count(*) FILTER (WHERE ph.seq <> 0) AS bad
          FROM core.listing_photo ph JOIN legacy_listing l ON l.id = ph.listing_id) a,
       (SELECT count(*) AS k FROM legacy.import_log
         WHERE old_table = 'listings' AND action = 'moved' AND detail ->> 'photo' = 'kept') b;

-- 2. Listing history. -------------------------------------------------------------------------------
INSERT INTO check_result
SELECT 'listing_events_change_rows_only', got = want,
       format('%s legacy listing events, %s change rows in the old snapshots of moved listings', got, want)
  FROM (SELECT count(*) AS got FROM core.listing_event e JOIN legacy_listing l ON l.id = e.listing_id
         WHERE e.run_id = pg_temp.run_id()) a,
       (SELECT count(*) FILTER (WHERE rn = 1)
             + count(*) FILTER (WHERE rn > 1 AND price IS DISTINCT FROM prev_price)
             + count(*) FILTER (WHERE rn > 1 AND status IS DISTINCT FROM prev_status) AS want
          FROM (SELECT CASE WHEN st.price > 0 THEN st.price END AS price,
                       lag(CASE WHEN st.price > 0 THEN st.price END) OVER w AS prev_price,
                       nullif(lower(regexp_replace(btrim(coalesce(st.status, '')), '[[:space:]-]+', '_', 'g')), '') AS status,
                       lag(nullif(lower(regexp_replace(btrim(coalesce(st.status, '')), '[[:space:]-]+', '_', 'g')), '')) OVER w AS prev_status,
                       row_number() OVER w AS rn
                  FROM legacy.listing_snapshots st
                  JOIN legacy.import_log i ON i.old_table = 'listings' AND i.old_id = st.listing_id AND i.action = 'moved'
                WINDOW w AS (PARTITION BY st.listing_id ORDER BY st.observed_at, st.id)) s) b;

-- 3. Raw records. -----------------------------------------------------------------------------------
INSERT INTO check_result
SELECT 'raw_record_for_each_moved_row', missing = 0,
       format('%s moved rows of listings, campgrounds, events and news have no raw.record with the old ID', missing)
  FROM (SELECT count(*) AS missing FROM legacy.import_log i
         WHERE i.action = 'moved' AND i.old_table IN ('listings', 'campgrounds', 'events', 'news_items')
           AND NOT EXISTS (
             SELECT 1 FROM raw.record r
              WHERE r.entity_id = i.new_id
                AND r.entity_type = CASE i.old_table WHEN 'listings' THEN 'listing' WHEN 'campgrounds' THEN 'place'
                                                     WHEN 'events' THEN 'event' ELSE 'news_item' END
                AND r.external_id = CASE WHEN i.old_table = 'listings' THEN i.old_id ELSE i.old_table || ':' || i.old_id END)) x;

-- 4. No portal image URL in a served table. ----------------------------------------------------------
-- Served tables: each table in core, raw, jobs and ops. The scan reads each text, JSON and array column.
CREATE TEMP TABLE IF NOT EXISTS url_scan (tbl text, col text, n bigint, host text);
TRUNCATE url_scan;
DO $$
DECLARE
  c record;
  h text;
  n bigint;
BEGIN
  FOR c IN
    SELECT a.table_schema, a.table_name, a.column_name
      FROM information_schema.columns a
      JOIN information_schema.tables t ON t.table_schema = a.table_schema AND t.table_name = a.table_name
     WHERE a.table_schema IN ('core', 'raw', 'jobs', 'ops') AND t.table_type = 'BASE TABLE'
       AND (a.data_type IN ('text', 'character varying', 'character', 'json', 'jsonb')
            OR (a.data_type = 'ARRAY' AND a.udt_name IN ('_text', '_varchar')))
  LOOP
    FOREACH h IN ARRAY ARRAY['zillowstatic.com', 'rdcpix.com', 'cdn-redfin.com'] LOOP
      -- The image proxy can serve Redfin photo URLs. Only core.listing_photo may hold them.
      CONTINUE WHEN h = 'cdn-redfin.com' AND c.table_schema = 'core' AND c.table_name = 'listing_photo'
                    AND c.column_name IN ('url_medium', 'url_large');
      EXECUTE format('SELECT count(*) FROM %I.%I WHERE %I::text ILIKE %L', c.table_schema, c.table_name,
                     c.column_name, '%' || h || '%') INTO n;
      IF n > 0 THEN
        INSERT INTO url_scan VALUES (c.table_schema || '.' || c.table_name, c.column_name, n, h);
      END IF;
    END LOOP;
  END LOOP;
END $$;

INSERT INTO check_result
SELECT 'no_zillowstatic_url_in_served_tables', count(*) = 0,
       coalesce('found in ' || string_agg(tbl || '.' || col || ' (' || n || ' rows)', ', '), 'none found')
  FROM url_scan WHERE host = 'zillowstatic.com';

INSERT INTO check_result
SELECT 'no_other_portal_image_url_in_served_tables', count(*) = 0,
       coalesce('found in ' || string_agg(tbl || '.' || col || ' (' || n || ' rows, ' || host || ')', ', '), 'none found')
  FROM url_scan WHERE host <> 'zillowstatic.com';

-- 5. Campgrounds, events and news. ------------------------------------------------------------------
INSERT INTO check_result
SELECT 'campgrounds_scope', bad = 0,
       format('%s moved campgrounds are not (in Utah within 100 miles of Salt Lake County or Lehi) and not in Ada County', bad)
  FROM (SELECT count(*) AS bad
          FROM import_place p,
               (SELECT geom FROM core.area WHERE slug = 'ut-salt-lake-county') slco,
               (SELECT geom FROM core.area WHERE slug = 'ut-lehi') lehi,
               (SELECT geom FROM core.area WHERE slug = 'id-ada-county') ada
         WHERE NOT (
                 (ST_Intersects(pg_temp.utah_outline(), p.geom::geometry)
                  AND (ST_DWithin(p.geom, slco.geom, pg_temp.campground_radius_m())
                       OR ST_DWithin(p.geom, lehi.geom, pg_temp.campground_radius_m())))
              OR ST_Intersects(ada.geom::geometry, p.geom::geometry))) x;

INSERT INTO check_result
SELECT 'no_idaho_row_outside_ada_county', bad = 0,
       format('%s moved places, events or news rows are in Idaho (or outside Utah) but outside Ada County', bad)
  FROM (SELECT (SELECT count(*) FROM import_place p, core.area a
                 WHERE a.slug = 'id-ada-county'
                   AND NOT ST_Intersects(pg_temp.utah_outline(), p.geom::geometry)
                   AND NOT ST_Intersects(a.geom::geometry, p.geom::geometry))
             + (SELECT count(*) FROM import_event e, core.area a
                 WHERE a.slug = 'id-ada-county' AND NOT ST_Intersects(a.geom::geometry, e.geom::geometry))
             + (SELECT count(*) FROM import_news WHERE region <> 'boise') AS bad) x;

INSERT INTO check_result
SELECT 'events_future_in_ada_county', bad = 0,
       format('%s moved events end before the cutover time or are outside Ada County', bad)
  FROM (SELECT count(*) AS bad FROM import_event e, core.area a
         WHERE a.slug = 'id-ada-county'
           AND (coalesce(e.ends_at, e.starts_at) < pg_temp.cutover_at()
                OR NOT ST_Intersects(a.geom::geometry, e.geom::geometry))) x;

INSERT INTO check_result
SELECT 'news_last_90_days_boise', bad = 0,
       format('%s moved news rows are older than 90 days before the cutover or not for Boise', bad)
  FROM (SELECT count(*) AS bad FROM import_news
         WHERE region <> 'boise' OR published_at < pg_temp.cutover_at() - interval '90 days') x;

INSERT INTO check_result
SELECT 'other_tables_accounted', bad = 0,
       format('%s old rows of campgrounds, events, news_items or app_settings have no log row, or the moved count is wrong', bad)
  FROM (SELECT
          (SELECT count(*) FROM legacy.campgrounds c WHERE NOT EXISTS (SELECT 1 FROM legacy.import_log i WHERE i.old_table = 'campgrounds' AND i.old_id = c.id))
        + (SELECT count(*) FROM legacy.events e WHERE NOT EXISTS (SELECT 1 FROM legacy.import_log i WHERE i.old_table = 'events' AND i.old_id = e.id))
        + (SELECT count(*) FROM legacy.news_items n WHERE NOT EXISTS (SELECT 1 FROM legacy.import_log i WHERE i.old_table = 'news_items' AND i.old_id = n.id::text))
        + (SELECT count(*) FROM legacy.app_settings s WHERE NOT EXISTS (SELECT 1 FROM legacy.import_log i WHERE i.old_table = 'app_settings' AND i.old_id = s.key))
        + abs((SELECT count(*) FROM import_place) - (SELECT count(*) FROM legacy.import_log WHERE old_table = 'campgrounds' AND action = 'moved'))
        + abs((SELECT count(*) FROM import_event) - (SELECT count(*) FROM legacy.import_log WHERE old_table = 'events' AND action = 'moved'))
        + abs((SELECT count(*) FROM import_news) - (SELECT count(*) FROM legacy.import_log WHERE old_table = 'news_items' AND action = 'moved'))
          AS bad) x;

-- 6. Users. -----------------------------------------------------------------------------------------
INSERT INTO check_result
SELECT 'users_roles', moved = want AND old = want AND admins = old_admins AND members = old - old_admins,
       format('old users %s (admin %s), expected %s, moved %s: admin %s, member %s',
              old, old_admins, want, moved, admins, members)
  FROM (SELECT count(*) AS old, count(*) FILTER (WHERE coalesce(is_admin, false)) AS old_admins FROM legacy.users) o,
       (SELECT current_setting('scout.expected_users')::bigint AS want) w,
       (SELECT count(*) AS moved,
               count(*) FILTER (WHERE a.role = 'admin') AS admins,
               count(*) FILTER (WHERE a.role = 'member') AS members
          FROM legacy.import_log i JOIN auth.app_user a ON a.id = i.new_id
         WHERE i.old_table = 'users' AND i.action = 'moved') m;

-- 7. The schema legacy and the secret tables. ---------------------------------------------------------
INSERT INTO check_result
SELECT 'legacy_readable_by_scout_owner_only', bad = 0,
       format('%s problems: owner, PUBLIC grant, role grant or object owner', bad)
  FROM (SELECT
          (SELECT count(*) FROM pg_namespace WHERE nspname = 'legacy' AND pg_get_userbyid(nspowner) <> 'scout_owner')
        + (SELECT count(*) FROM pg_namespace n, aclexplode(coalesce(n.nspacl, acldefault('n', n.nspowner))) x
            WHERE n.nspname = 'legacy' AND x.grantee <> n.nspowner)
        + (SELECT count(*) FROM unnest(ARRAY['scout_app', 'scout_worker', 'scout_explorer', 'scout_readonly']) r
            WHERE has_schema_privilege(r, 'legacy', 'USAGE'))
        + (SELECT count(*) FROM pg_class c JOIN pg_namespace s ON s.oid = c.relnamespace
            WHERE s.nspname = 'legacy' AND c.relkind IN ('r', 'S', 'v', 'm', 'p')
              AND pg_get_userbyid(c.relowner) <> 'scout_owner') AS bad) x;

INSERT INTO check_result
SELECT 'no_secrets_or_api_tokens_table', n = 0, format('%s tables named secrets or api_tokens in scoutguide', n)
  FROM (SELECT count(*) AS n FROM pg_class c JOIN pg_namespace s ON s.oid = c.relnamespace
         WHERE c.relname IN ('secrets', 'api_tokens') AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
           AND s.nspname NOT IN ('pg_catalog', 'information_schema')) x;

-- Result. -------------------------------------------------------------------------------------------
SELECT CASE WHEN ok THEN 'OK    ' ELSE 'FAILED' END AS result, name AS check_name, detail
  FROM check_result ORDER BY ok, name;

DO $$
DECLARE
  failed text;
BEGIN
  SELECT string_agg(name, ', ' ORDER BY name) INTO failed FROM check_result WHERE NOT ok;
  IF failed IS NOT NULL THEN
    RAISE EXCEPTION 'CHECK FAILED: %', failed;
  END IF;
  RAISE NOTICE 'CHECK OK: all % import checks passed.', (SELECT count(*) FROM check_result);
END $$;

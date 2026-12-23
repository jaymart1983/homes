-- Database checks of work package L1 (PLAN.md section 13.2, subsystem-listings.md work package L1).
-- scout/ops/ci/migrations.sh runs each file in scout/db/tests/ after the last migration, as the superuser.
-- Each check raises an error on a failure. The file rolls back each test row at the end.
\set ON_ERROR_STOP on
BEGIN;

CREATE FUNCTION pg_temp.l1_expect_error(p_sql text, p_label text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  BEGIN
    EXECUTE p_sql;
  EXCEPTION WHEN OTHERS THEN
    RETURN;
  END;
  RAISE EXCEPTION 'Check failed: % (the statement did not fail)', p_label;
END $$;

-- 1. The new tables exist.
DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['core.listing_external_id', 'core.listing_photo', 'core.listing_detail',
                           'jobs.search_part'] LOOP
    IF to_regclass(t) IS NULL THEN
      RAISE EXCEPTION 'Check failed: the table % does not exist.', t;
    END IF;
  END LOOP;
END $$;

-- 2. The new core.listing columns exist with their types.
DO $$
DECLARE
  r record;
  got text;
BEGIN
  FOR r IN SELECT * FROM (VALUES
    ('is_builder_plan', 'boolean'), ('listing_kind', 'text'), ('photo_count', 'smallint'),
    ('detail_state', 'text'), ('in_band', 'boolean'), ('price_known', 'boolean')) AS v(col, typ) LOOP
    SELECT data_type INTO got FROM information_schema.columns
     WHERE table_schema = 'core' AND table_name = 'listing' AND column_name = r.col;
    IF got IS DISTINCT FROM r.typ THEN
      RAISE EXCEPTION 'Check failed: core.listing.% has the type %, not %.', r.col, got, r.typ;
    END IF;
  END LOOP;
END $$;

-- 3. The provenance columns exist on core.listing_photo and core.listing_detail (subsystem-listings.md 4.7).
DO $$
DECLARE
  t text;
  c text;
BEGIN
  FOREACH t IN ARRAY ARRAY['listing_photo', 'listing_detail'] LOOP
    FOREACH c IN ARRAY ARRAY['source_id', 'first_seen_at', 'last_seen_at', 'last_run_id', 'created_by',
                             'updated_by', 'field_source', 'locked_fields', 'hidden_at', 'hidden_by'] LOOP
      IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                     WHERE table_schema = 'core' AND table_name = t AND column_name = c) THEN
        RAISE EXCEPTION 'Check failed: core.% has no provenance column %.', t, c;
      END IF;
    END LOOP;
  END LOOP;
END $$;

-- 4. Each new table and each new column has a comment.
DO $$
DECLARE
  bad text[];
BEGIN
  SELECT array_agg(format('%s.%s', c.table_schema || '.' || c.table_name, c.column_name)) INTO bad
    FROM information_schema.columns c
   WHERE ((c.table_schema = 'core' AND c.table_name IN ('listing_external_id', 'listing_photo', 'listing_detail'))
          OR (c.table_schema = 'jobs' AND c.table_name = 'search_part')
          OR (c.table_schema = 'core' AND c.table_name = 'listing'
              AND c.column_name IN ('is_builder_plan', 'listing_kind', 'photo_count', 'detail_state',
                                    'in_band', 'price_known')))
     AND coalesce(col_description(format('%I.%I', c.table_schema, c.table_name)::regclass, c.ordinal_position), '') = '';
  IF bad IS NOT NULL THEN
    RAISE EXCEPTION 'Check failed: these columns have no comment: %', bad;
  END IF;
  IF EXISTS (SELECT 1 FROM unnest(ARRAY['core.listing_external_id', 'core.listing_photo', 'core.listing_detail',
                                        'jobs.search_part']) t
             WHERE coalesce(obj_description(t::regclass, 'pg_class'), '') = '') THEN
    RAISE EXCEPTION 'Check failed: a new L1 table has no comment.';
  END IF;
END $$;

-- 5. Test rows. One source, one area and listings with a price in the band, out of the band and with no price.
INSERT INTO core.listing (address_line, address_key, geom, status, list_price, source_id, created_by, updated_by)
VALUES ('1 l1 test st', '1 l1 test st|83702', 'SRID=4326;POINT(-116.2 43.6)', 'coming_soon', 500000,
        (SELECT id FROM core.source WHERE slug = 'legacy-redfin'), 'migration:legacy', 'migration:legacy'),
       ('2 l1 test st', '2 l1 test st|83702', 'SRID=4326;POINT(-116.2 43.6)', 'active', NULL,
        (SELECT id FROM core.source WHERE slug = 'legacy-redfin'), 'migration:legacy', 'migration:legacy');

DO $$
BEGIN
  -- 5a. coming_soon is a valid status. price_known follows list_price. in_band defaults to true.
  IF NOT EXISTS (SELECT 1 FROM core.listing WHERE address_key = '1 l1 test st|83702'
                 AND status = 'coming_soon' AND price_known AND in_band
                 AND detail_state = 'none' AND photo_count = 0 AND NOT is_builder_plan) THEN
    RAISE EXCEPTION 'Check failed: the coming_soon row does not have the expected default values.';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM core.listing WHERE address_key = '2 l1 test st|83702'
                 AND NOT price_known AND in_band) THEN
    RAISE EXCEPTION 'Check failed: a row with no price must have price_known = false and in_band = true.';
  END IF;
END $$;

-- 5b. A stored listing that leaves the band stays with in_band = false (PLAN.md section 5, rule 1).
UPDATE core.listing SET list_price = 1300000, in_band = false WHERE address_key = '1 l1 test st|83702';
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM core.listing WHERE address_key = '1 l1 test st|83702'
                 AND list_price = 1300000 AND NOT in_band AND price_known) THEN
    RAISE EXCEPTION 'Check failed: an out-of-band row must keep in_band = false and price_known = true.';
  END IF;
END $$;

-- 5c. Constraint checks.
SELECT pg_temp.l1_expect_error($$UPDATE core.listing SET in_band = false WHERE address_key = '2 l1 test st|83702'$$,
  'a row with no price is out of the band');
SELECT pg_temp.l1_expect_error($$UPDATE core.listing SET price_known = true WHERE address_key = '2 l1 test st|83702'$$,
  'a writer sets the generated column price_known');
SELECT pg_temp.l1_expect_error($$UPDATE core.listing SET status = 'withdrawn' WHERE address_key = '2 l1 test st|83702'$$,
  'an unknown status');
SELECT pg_temp.l1_expect_error($$UPDATE core.listing SET detail_state = 'fetching' WHERE address_key = '2 l1 test st|83702'$$,
  'an unknown detail_state');
-- Z-01 (1020) adds the kinds auction, bank_owned and new_construction and the scheme zillow.
SELECT pg_temp.l1_expect_error($$UPDATE core.listing SET listing_kind = 'rental' WHERE address_key = '2 l1 test st|83702'$$,
  'an unknown listing_kind');
SELECT pg_temp.l1_expect_error($$UPDATE core.listing SET is_builder_plan = true, listing_kind = 'mls' WHERE address_key = '2 l1 test st|83702'$$,
  'a builder plan row with the kind mls');

-- 5d. External ids: one id for each scheme, and a listing can have ids in more than one scheme.
INSERT INTO core.listing_external_id (scheme, external_id, listing_id, listing_ref, portal_path)
SELECT 'redfin', '91726399', id, '123', '/ID/Boise/1-L1-Test-St-83702/home/91726399'
  FROM core.listing WHERE address_key = '1 l1 test st|83702';
INSERT INTO core.listing_external_id (scheme, external_id, listing_id)
SELECT 'mls', 'IMLS:98000001', id FROM core.listing WHERE address_key = '1 l1 test st|83702';
SELECT pg_temp.l1_expect_error($$INSERT INTO core.listing_external_id (scheme, external_id, listing_id)
  SELECT 'redfin', '91726399', id FROM core.listing WHERE address_key = '2 l1 test st|83702'$$,
  'a second listing with the same redfin id');
SELECT pg_temp.l1_expect_error($$INSERT INTO core.listing_external_id (scheme, external_id, listing_id)
  SELECT 'trulia', '1', id FROM core.listing WHERE address_key = '2 l1 test st|83702'$$,
  'an unknown id scheme');
SELECT pg_temp.l1_expect_error($$INSERT INTO core.listing_external_id (scheme, external_id, listing_id, portal_path)
  SELECT 'redfin', '2', id, 'https://www.redfin.com/x' FROM core.listing WHERE address_key = '2 l1 test st|83702'$$,
  'a portal_path that is a full URL');

-- 5e. Photos: only Redfin photo URLs. A Zillow image URL fails (subsystem-listings.md 4.4 and 4.8).
INSERT INTO core.listing_photo (listing_id, seq, url_medium, url_large, source_id, created_by, updated_by)
SELECT id, 0, 'https://ssl.cdn-redfin.com/photo/1/mbphoto/399/genMid.1_0.jpg',
       'https://ssl.cdn-redfin.com/photo/1/bigphoto/399/1_0.jpg', source_id, 'migration:legacy', 'migration:legacy'
  FROM core.listing WHERE address_key = '1 l1 test st|83702';
SELECT pg_temp.l1_expect_error($$INSERT INTO core.listing_photo (listing_id, seq, url_medium, source_id, created_by, updated_by)
  SELECT id, 1, 'https://photos.zillowstatic.com/fp/x.jpg', source_id, 'migration:legacy', 'migration:legacy'
  FROM core.listing WHERE address_key = '1 l1 test st|83702'$$, 'a zillowstatic.com photo URL');
SELECT pg_temp.l1_expect_error($$INSERT INTO core.listing_photo (listing_id, seq, url_medium, source_id, created_by, updated_by)
  SELECT id, 1, 'https://ssl.cdn-redfin.com/system_files/x.jpg', source_id, 'migration:legacy', 'migration:legacy'
  FROM core.listing WHERE address_key = '1 l1 test st|83702'$$, 'a Redfin URL that is not a /photo/ path');
SELECT pg_temp.l1_expect_error($$INSERT INTO core.listing_photo (listing_id, seq, url_medium, source_id, created_by, updated_by)
  SELECT id, 0, 'https://ssl.cdn-redfin.com/photo/2.jpg', source_id, 'migration:legacy', 'migration:legacy'
  FROM core.listing WHERE address_key = '1 l1 test st|83702'$$, 'a second photo with the same seq');

-- 5f. Details: one row for each listing.
INSERT INTO core.listing_detail (listing_id, description, stories, tax_history, schools, fetched_at,
                                 source_id, created_by, updated_by)
SELECT id, 'Test remarks.', 2, '[]', '[]', now(), source_id, 'connector:test', 'connector:test'
  FROM core.listing WHERE address_key = '1 l1 test st|83702';
SELECT pg_temp.l1_expect_error($$INSERT INTO core.listing_detail (listing_id, fetched_at, source_id, created_by, updated_by)
  SELECT id, now(), source_id, 'connector:test', 'connector:test' FROM core.listing WHERE address_key = '1 l1 test st|83702'$$,
  'a second detail row for one listing');
SELECT pg_temp.l1_expect_error($$INSERT INTO core.listing_detail (listing_id, schools, fetched_at, source_id, created_by, updated_by)
  SELECT id, '{"a": 1}', now(), source_id, 'connector:test', 'connector:test' FROM core.listing WHERE address_key = '2 l1 test st|83702'$$,
  'schools that is not a JSON list');

-- 5g. Search parts need a known provider, a known area and a known kind.
INSERT INTO jobs.provider (key, name) VALUES ('l1-test', 'L1 test provider');
INSERT INTO core.area (slug, name, kind, region, geom, source_id, created_by, updated_by)
VALUES ('l1-test-area', 'L1 test area', 'custom', 'boise',
        'SRID=4326;MULTIPOLYGON(((-116.3 43.5,-116.1 43.5,-116.1 43.7,-116.3 43.7,-116.3 43.5)))',
        (SELECT id FROM core.source WHERE slug = 'user'), 'user:0', 'user:0');
INSERT INTO jobs.search_part (provider_key, area_id, kind, query)
SELECT 'l1-test', id, 'location', '{"locationName": "Boise, ID"}' FROM core.area WHERE slug = 'l1-test-area';
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM jobs.search_part WHERE provider_key = 'l1-test' AND enabled AND last_rows IS NULL) THEN
    RAISE EXCEPTION 'Check failed: a valid search part was not stored with enabled = true.';
  END IF;
END $$;
SELECT pg_temp.l1_expect_error($$INSERT INTO jobs.search_part (provider_key, area_id, kind, query)
  SELECT 'no-such-provider', id, 'polygon', '[]' FROM core.area WHERE slug = 'l1-test-area'$$,
  'a search part with an unknown provider');
SELECT pg_temp.l1_expect_error($$INSERT INTO jobs.search_part (provider_key, area_id, kind, query)
  VALUES ('l1-test', -1, 'polygon', '[]')$$, 'a search part with an unknown area');
SELECT pg_temp.l1_expect_error($$INSERT INTO jobs.search_part (provider_key, area_id, kind, query)
  SELECT 'l1-test', id, 'circle', '[]' FROM core.area WHERE slug = 'l1-test-area'$$,
  'a search part with an unknown kind');

-- 5h. A delete of a listing removes its ids, photos and details.
DELETE FROM core.listing WHERE address_key = '1 l1 test st|83702';
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM core.listing_external_id WHERE external_id = '91726399')
     OR EXISTS (SELECT 1 FROM core.listing_photo p WHERE NOT EXISTS (SELECT 1 FROM core.listing l WHERE l.id = p.listing_id))
     OR EXISTS (SELECT 1 FROM core.listing_detail d WHERE NOT EXISTS (SELECT 1 FROM core.listing l WHERE l.id = d.listing_id)) THEN
    RAISE EXCEPTION 'Check failed: a listing delete left an external id, a photo or a detail row.';
  END IF;
END $$;

-- 6. Grants (PLAN.md section 4.1).
DO $$
DECLARE
  r record;
BEGIN
  FOR r IN SELECT * FROM (VALUES
    ('scout_app',      'core.listing_photo',       'SELECT', true),
    ('scout_app',      'core.listing_photo',       'DELETE', false),
    ('scout_worker',   'core.listing_photo',       'DELETE', true),
    ('scout_explorer', 'core.listing_detail',      'UPDATE', true),
    ('scout_readonly', 'core.listing_detail',      'SELECT', true),
    ('scout_readonly', 'core.listing_photo',       'SELECT', false),
    ('scout_readonly', 'core.listing_external_id', 'SELECT', false),
    ('scout_readonly', 'jobs.search_part',         'SELECT', false),
    ('scout_explorer', 'jobs.search_part',         'SELECT', true),
    ('scout_explorer', 'jobs.search_part',         'INSERT', false),
    ('scout_app',      'jobs.search_part',         'UPDATE', true),
    ('scout_worker',   'jobs.search_part',         'DELETE', true)) AS v(role, tbl, priv, expected) LOOP
    IF has_table_privilege(r.role, r.tbl, r.priv) IS DISTINCT FROM r.expected THEN
      RAISE EXCEPTION 'Check failed: % % on % must be %.', r.role, r.priv, r.tbl, r.expected;
    END IF;
  END LOOP;
END $$;

ROLLBACK;
\echo 'L1 database checks passed.'

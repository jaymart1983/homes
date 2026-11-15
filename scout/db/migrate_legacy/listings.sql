-- Work package P0-05 and L13. Old listings to core.listing (PLAN.md section 12.3,
-- subsystem-listings.md section 4.8). import.sql includes this file. Do not run it alone.
--
-- Rules:
--   1. Move a row only if its point is inside Ada County and its price is unknown or from
--      225,000 to 1,200,000 USD. Archive each other row. The row stays in legacy.listings.
--   2. A moved row gets status unknown, in_band = true and the source legacy-redfin or legacy-zillow.
--      The database calculates price_known from list_price. A null price or a price of 0 is unknown.
--   3. A moved Redfin row gets core.listing_external_id (scheme redfin, the old Redfin home number).
--   4. An old Redfin /photo/ thumbnail becomes core.listing_photo seq 0. Each other image URL is dropped.
--   5. Each moved row gets a raw.record with the old ID and the old row. Portal image URLs in the
--      raw record are replaced with "[portal image URL removed]".

-- Stage 1: read each old row and calculate the new values. ---------------------------------------
CREATE TEMP TABLE stage_listing ON COMMIT DROP AS
SELECT
  l.id                                                     AS old_id,
  l.geom,
  CASE WHEN l.id ~ '^redfin:[0-9]+$'               THEN 'legacy-redfin'
       WHEN l.id ~ '^zillow:[0-9A-Za-z_-]+$'       THEN 'legacy-zillow' END AS source_slug,
  substring(l.id FROM '^redfin:([0-9]+)$')                 AS redfin_id,
  l.geom IS NOT NULL AND ST_Intersects(ada.geom::geometry, l.geom::geometry) AS in_ada,
  CASE WHEN l.price > 0 THEN l.price END                   AS price,
  l.price                                                  AS price_raw,
  addr.street, addr.city, addr.state, addr.zip,
  upper((regexp_match(addr.street, '(?:^|[[:space:]])(?:#|apt\.?|unit|ste\.?|suite)[[:space:]]*([a-z0-9-]+)$', 'i'))[1]) AS unit,
  regexp_replace(addr.street, '(^|[[:space:]])(#|apt\.?|unit|ste\.?|suite)[[:space:]]*[a-z0-9-]+$', '', 'i') AS street_base,
  l.beds, l.baths, l.sqft,
  f.facts ->> 'year_built'                                 AS year_built_raw,
  f.facts ->> 'lot_sqft'                                   AS lot_sqft_raw,
  f.facts ->> 'hoa'                                        AS hoa_raw,
  f.facts ->> 'list_date'                                  AS list_date_raw,
  f.facts ->> 'property_type'                              AS property_type_raw,
  CASE WHEN jsonb_typeof(l.details -> 'agent') = 'string'
       THEN nullif(left(btrim(l.details ->> 'agent'), 200), '') END AS agent,
  CASE WHEN l.details ->> 'listing_url' ~* '^https?://(www\.)?redfin\.com/'
       THEN nullif(split_part(split_part(regexp_replace(l.details ->> 'listing_url', '^https?://[^/]+', ''), '?', 1), '#', 1), '')
  END                                                      AS portal_path,
  CASE WHEN l.details ->> 'listing_url' ~* '^https?://[^[:space:]"\\]+$' THEN l.details ->> 'listing_url' END AS source_url,
  CASE WHEN l.thumbnail_url ~* '^http://ssl\.cdn-redfin\.com/photo/'
       THEN regexp_replace(l.thumbnail_url, '^http://', 'https://', 'i')
       ELSE l.thumbnail_url END                            AS thumb,
  nullif(left(btrim(l.status), 60), '')                    AS old_status,
  l.first_seen, l.last_seen,
  -- The old row for raw.record: the point as numbers, each portal image URL removed.
  pg_temp.scrub((to_jsonb(l) - 'geom') || jsonb_build_object(
    'lon', ST_X(l.geom::geometry), 'lat', ST_Y(l.geom::geometry))) AS payload,
  NULL::text   AS action,
  NULL::text   AS reason,
  NULL::bigint AS new_id,
  NULL::bigint AS raw_id
FROM legacy.listings l
CROSS JOIN (SELECT geom FROM core.area WHERE slug = 'id-ada-county') ada
CROSS JOIN LATERAL (
  SELECT CASE WHEN jsonb_typeof(l.details -> 'facts') = 'object' THEN l.details -> 'facts' END AS facts
) f
CROSS JOIN LATERAL (
  -- Two address forms occur. The old Redfin scraper writes "street, city, ST, 12345" (4 parts).
  -- Other rows use "street, city, ST 12345" (3 parts). The street can contain a comma (unit text).
  SELECT p, cardinality(p) AS n, p[cardinality(p)] AS last,
         cardinality(p) >= 2 AND p[cardinality(p)] ~* '^[a-z]{2}([[:space:]]+[0-9]{5}(-[0-9]{4})?)?$' AS last_is_state,
         cardinality(p) >= 4 AND p[cardinality(p)] ~ '^[0-9]{5}(-[0-9]{4})?$'
                             AND p[cardinality(p) - 1] ~* '^[a-z]{2}$' AS zip_part
    FROM (SELECT array_remove(array(SELECT btrim(x) FROM unnest(string_to_array(coalesce(l.address, ''), ',')) x), '') AS p) s
) a
CROSS JOIN LATERAL (
  SELECT
    CASE WHEN a.n = 0                         THEN NULL
         WHEN a.zip_part                      THEN array_to_string(a.p[1:a.n - 3], ', ')
         WHEN a.n >= 3                        THEN array_to_string(a.p[1:a.n - 2], ', ')
         ELSE a.p[1] END                                          AS street,
    CASE WHEN a.zip_part                      THEN a.p[a.n - 2]
         WHEN a.n >= 3                        THEN a.p[a.n - 1]
         WHEN a.n = 2 AND NOT a.last_is_state THEN a.p[2] END     AS city,
    CASE WHEN a.zip_part      THEN upper(a.p[a.n - 1])
         WHEN a.last_is_state THEN upper(substring(a.last FROM '^([A-Za-z]{2})')) END AS state,
    CASE WHEN a.n >= 2 THEN substring(a.last FROM '([0-9]{5})(?:-[0-9]{4})?[[:space:]]*$') END AS zip
) addr;

-- Stage 2: parse the numbers and the facts. A bad value becomes NULL and a field reject. ----------
ALTER TABLE stage_listing
  ADD COLUMN beds_v       smallint,
  ADD COLUMN baths_v      numeric(3,1),
  ADD COLUMN sqft_v       int,
  ADD COLUMN year_built_v smallint,
  ADD COLUMN lot_sqft_v   int,
  ADD COLUMN hoa_v        int,
  ADD COLUMN list_date_v  date,
  ADD COLUMN ptype_v      text;

UPDATE stage_listing SET
  beds_v       = CASE WHEN beds BETWEEN 0 AND 50 THEN beds END,
  baths_v      = CASE WHEN baths >= 0 AND baths < 100 THEN round(baths::numeric, 1) END,
  sqft_v       = CASE WHEN sqft > 0 AND sqft <= 100000 THEN sqft END,
  year_built_v = CASE WHEN pg_temp.num(year_built_raw) BETWEEN 1700 AND 2100
                      AND pg_temp.num(year_built_raw) = trunc(pg_temp.num(year_built_raw))
                      THEN pg_temp.num(year_built_raw)::smallint END,
  lot_sqft_v   = CASE WHEN pg_temp.num(lot_sqft_raw) BETWEEN 0 AND 2000000000
                      THEN round(pg_temp.num(lot_sqft_raw))::int END,
  hoa_v        = (SELECT CASE WHEN v BETWEEN 0 AND 100000 THEN round(v)::int END
                    FROM (SELECT pg_temp.num(substring(hoa_raw FROM '[0-9][0-9,]*(?:\.[0-9]+)?'))
                                 / CASE WHEN hoa_raw ~* '(year|annual|/ ?yr)' THEN 12
                                        WHEN hoa_raw ~* '(quarter|/ ?qtr)'    THEN 3
                                        ELSE 1 END AS v) h),
  list_date_v  = CASE WHEN pg_temp.ymd(list_date_raw) BETWEEN date '1990-01-01' AND pg_temp.cutover_at()::date + 1
                      THEN pg_temp.ymd(list_date_raw) END,
  ptype_v      = CASE
                   WHEN property_type_raw IS NULL OR btrim(property_type_raw) = '' THEN NULL
                   WHEN property_type_raw ~* 'single'                                  THEN 'single_family'
                   WHEN property_type_raw ~* '(condo|co-op)'                           THEN 'condo'
                   WHEN property_type_raw ~* 'town'                                    THEN 'townhouse'
                   WHEN property_type_raw ~* '(multi|duplex|triplex|fourplex|[0-9]-[0-9] unit)' THEN 'multi_family'
                   WHEN property_type_raw ~* '(manufactured|mobile)'                   THEN 'manufactured'
                   WHEN property_type_raw ~* '(land|lot)'                              THEN 'land'
                   ELSE 'other' END;

-- Stage 3: the action and the reason for each row. The order of the rules matters. ---------------
UPDATE stage_listing SET (action, reason) = (
  SELECT CASE WHEN r = 'in_scope' THEN 'moved' ELSE 'archived' END, r
    FROM (SELECT CASE
            WHEN geom IS NULL                            THEN 'reject:no_point'
            WHEN NOT in_ada                              THEN 'outside_ada_county'
            WHEN price IS NOT NULL AND price NOT BETWEEN 225000 AND 1200000 THEN 'price_outside_band'
            WHEN source_slug IS NULL                     THEN 'reject:unknown_id_format'
            WHEN street IS NULL OR btrim(street) = ''    THEN 'reject:no_street_address'
            ELSE 'in_scope' END AS r) x);

UPDATE stage_listing SET reason = 'in_ada_county_and_price_band' WHERE action = 'moved';

UPDATE stage_listing
   SET new_id = nextval(pg_get_serial_sequence('core.listing', 'id')),
       raw_id = nextval(pg_get_serial_sequence('raw.record', 'id'))
 WHERE action = 'moved';

CREATE INDEX ON stage_listing (old_id);
ANALYZE stage_listing;

-- Stage 4: write the rows. ------------------------------------------------------------------------
INSERT INTO raw.record (id, source_id, external_id, content_hash, payload, source_url,
                        first_run_id, last_run_id, first_seen_at, last_seen_at, is_current,
                        entity_type, entity_id, parse_status)
OVERRIDING SYSTEM VALUE
SELECT s.raw_id, pg_temp.source_id(s.source_slug), s.old_id,
       sha256(convert_to(s.payload::text, 'UTF8')), s.payload, s.source_url,
       pg_temp.run_id(), pg_temp.run_id(), s.first_seen, s.last_seen, true,
       'listing', s.new_id, 'ok'
  FROM stage_listing s
 WHERE s.action = 'moved';

INSERT INTO core.listing (
  id, address_line, unit, city, state, postal_code, county, address_key, geom, city_area_id,
  status, status_detail, list_price, list_date, beds, baths, sqft, lot_sqft, year_built,
  property_type, hoa_fee_monthly, listing_agent, photo_count, in_band,
  source_id, first_seen_at, last_seen_at, last_run_id, created_by, updated_by, field_source)
OVERRIDING SYSTEM VALUE
SELECT
  s.new_id,
  left(btrim(s.street), 200),
  s.unit,
  nullif(left(btrim(s.city), 80), ''),
  CASE WHEN s.state ~ '^[A-Z]{2}$' THEN s.state END,
  s.zip,
  'Ada',
  btrim(regexp_replace(regexp_replace(lower(s.street_base), '[^a-z0-9 ]', '', 'g'), '[[:space:]]+', ' ', 'g'))
    || '|' || coalesce(lower(s.unit), '') || '|' || coalesce(s.zip, ''),
  s.geom,
  pg_temp.city_area(s.geom),
  'unknown',
  CASE WHEN s.old_status IS NOT NULL THEN 'Old status: ' || lower(s.old_status) END,
  s.price, s.list_date_v, s.beds_v, s.baths_v, s.sqft_v, s.lot_sqft_v, s.year_built_v,
  s.ptype_v, s.hoa_v, s.agent,
  CASE WHEN pg_temp.is_redfin_photo(s.thumb) THEN 1 ELSE 0 END,
  true,
  src.id, s.first_seen, s.last_seen, pg_temp.run_id(), 'migration:legacy', 'migration:legacy',
  (SELECT coalesce(jsonb_object_agg(k, src.id), '{}') FROM (VALUES
     ('list_price', s.price IS NOT NULL), ('list_date', s.list_date_v IS NOT NULL),
     ('beds', s.beds_v IS NOT NULL), ('baths', s.baths_v IS NOT NULL), ('sqft', s.sqft_v IS NOT NULL),
     ('lot_sqft', s.lot_sqft_v IS NOT NULL), ('year_built', s.year_built_v IS NOT NULL),
     ('property_type', s.ptype_v IS NOT NULL), ('hoa_fee_monthly', s.hoa_v IS NOT NULL),
     ('listing_agent', s.agent IS NOT NULL), ('address_line', true), ('geom', true)) v(k, has)
    WHERE has)
FROM stage_listing s
JOIN core.source src ON src.slug = s.source_slug
WHERE s.action = 'moved';

INSERT INTO core.listing_external_id (scheme, external_id, listing_id, portal_path)
SELECT 'redfin', s.redfin_id, s.new_id, CASE WHEN s.portal_path ~ '^/' THEN s.portal_path END
  FROM stage_listing s
 WHERE s.action = 'moved' AND s.redfin_id IS NOT NULL;

INSERT INTO core.listing_photo (listing_id, seq, url_medium, source_id, first_seen_at, last_seen_at,
                                last_run_id, created_by, updated_by)
SELECT s.new_id, 0, s.thumb, pg_temp.source_id(s.source_slug), s.first_seen, s.last_seen,
       pg_temp.run_id(), 'migration:legacy', 'migration:legacy'
  FROM stage_listing s
 WHERE s.action = 'moved' AND pg_temp.is_redfin_photo(s.thumb);

-- Stage 5: the import log and the field rejects. --------------------------------------------------
INSERT INTO legacy.import_log (old_table, old_id, action, reason, new_table, new_id, detail)
SELECT 'listings', s.old_id, s.action, s.reason,
       CASE WHEN s.action = 'moved' THEN 'core.listing' END, s.new_id,
       jsonb_strip_nulls(jsonb_build_object(
         'raw_record_id', s.raw_id,
         'photo', CASE WHEN s.thumb IS NULL THEN 'none'
                       WHEN pg_temp.is_redfin_photo(s.thumb) THEN 'kept'
                       ELSE 'dropped' END,
         'price_known', s.price IS NOT NULL))
  FROM stage_listing s;

INSERT INTO legacy.import_field_reject (old_table, old_id, field, value, reason)
SELECT 'listings', s.old_id, v.field, left(v.raw, 200), v.why
  FROM stage_listing s
 CROSS JOIN LATERAL (VALUES
   ('price',         s.price_raw::text,   s.price_raw < 0,                    'negative price'),
   ('beds',          s.beds::text,        s.beds_v IS NULL,                   'not a whole number from 0 to 50'),
   ('baths',         s.baths::text,       s.baths_v IS NULL,                  'not a number from 0 to 99.9'),
   ('sqft',          s.sqft::text,        s.sqft <> 0 AND s.sqft_v IS NULL,   'not a number from 1 to 100,000'),
   ('year_built',    s.year_built_raw,    s.year_built_v IS NULL,             'not a year from 1700 to 2100'),
   ('lot_sqft',      s.lot_sqft_raw,      s.lot_sqft_v IS NULL,               'not a number of square feet'),
   ('hoa',           s.hoa_raw,           s.hoa_v IS NULL,                    'no amount from 0 to 100,000 USD each month'),
   ('list_date',     s.list_date_raw,     s.list_date_v IS NULL,              'not a date from 1990 to the cutover'),
   ('thumbnail_url', CASE WHEN s.thumb IS NOT NULL AND NOT pg_temp.is_redfin_photo(s.thumb)
                          THEN pg_temp.scrub_text(s.thumb) END, true,         'not a Redfin /photo/ URL, dropped')
 ) v(field, raw, bad, why)
 WHERE s.action = 'moved' AND v.raw IS NOT NULL AND v.bad;

DO $$
DECLARE
  m bigint; a bigint;
BEGIN
  SELECT count(*) FILTER (WHERE action = 'moved'), count(*) FILTER (WHERE action = 'archived') INTO m, a
    FROM stage_listing;
  RAISE NOTICE 'Listings: % moved, % archived.', m, a;
END $$;

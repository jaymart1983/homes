-- Work package P0-05. Old news_items to core.news_item (PLAN.md section 12.3).
-- import.sql includes this file. Do not run it alone.
--
-- Rules:
--   1. Move a news row only if it is for the Boise area and it is from the last 90 days before
--      the cutover time. "Boise area" means: the point of its old location is inside Ada County.
--      The time is the published time, or the created time if the published time is empty.
--   2. The URL must start with http:// or https://. Two rows with the same URL give one row.
--   3. An image URL must start with https:// and must not be a portal image URL. Else it is dropped.

CREATE TEMP TABLE stage_news ON COMMIT DROP AS
SELECT
  n.id AS old_id,
  n.url,
  nullif(left(btrim(n.title), 500), '') AS title,
  n.source AS publisher,
  n.summary, n.image_url, n.category,
  coalesce(n.published, n.created_at) AS published_at,
  loc.id IS NOT NULL AND loc.lat IS NOT NULL AND loc.lng IS NOT NULL
    AND ST_Intersects(ada.geom::geometry, ST_SetSRID(ST_MakePoint(loc.lng, loc.lat), 4326)) AS in_boise_area,
  loc.id IS NOT NULL AS has_location,
  coalesce(coalesce(n.published, n.created_at) >= pg_temp.cutover_at() - interval '90 days', false) AS is_recent,
  coalesce(n.url ~* '^https?://[^[:space:]]+$', false) AS url_ok,
  sha256(convert_to(coalesce(n.url, ''), 'UTF8')) AS url_hash,
  NULL::text   AS action,
  NULL::text   AS reason,
  NULL::bigint AS new_id,
  NULL::bigint AS raw_id
FROM legacy.news_items n
LEFT JOIN legacy.locations loc ON loc.id = n.location_id
CROSS JOIN (SELECT geom FROM core.area WHERE slug = 'id-ada-county') ada;

UPDATE stage_news SET (action, reason) = (
  SELECT CASE WHEN r = 'in_scope' THEN 'moved' ELSE 'archived' END, r
    FROM (SELECT CASE
            WHEN NOT has_location   THEN 'no_location'
            WHEN NOT in_boise_area  THEN 'location_outside_ada_county'
            WHEN NOT is_recent      THEN 'older_than_90_days'
            WHEN NOT url_ok         THEN 'reject:bad_url'
            WHEN title IS NULL      THEN 'reject:no_title'
            ELSE 'in_scope' END AS r) x);

-- Two rows with the same URL: keep the newest row.
UPDATE stage_news s SET action = 'archived', reason = 'reject:duplicate_url'
  FROM (SELECT old_id, row_number() OVER (PARTITION BY url_hash ORDER BY published_at DESC, old_id DESC) AS rn
          FROM stage_news WHERE action = 'moved') d
 WHERE d.old_id = s.old_id AND d.rn > 1;

UPDATE stage_news SET reason = 'boise_area_last_90_days' WHERE action = 'moved';

UPDATE stage_news
   SET new_id = nextval(pg_get_serial_sequence('core.news_item', 'id')),
       raw_id = nextval(pg_get_serial_sequence('raw.record', 'id'))
 WHERE action = 'moved';

INSERT INTO raw.record (id, source_id, external_id, content_hash, payload, source_url, first_run_id, last_run_id,
                        is_current, entity_type, entity_id, parse_status)
OVERRIDING SYSTEM VALUE
SELECT s.raw_id, pg_temp.source_id('legacy-news'), 'news_items:' || s.old_id,
       sha256(convert_to(p.payload::text, 'UTF8')), p.payload, pg_temp.scrub_text(s.url),
       pg_temp.run_id(), pg_temp.run_id(), true, 'news_item', s.new_id, 'ok'
  FROM stage_news s
 CROSS JOIN LATERAL (
   SELECT pg_temp.scrub(to_jsonb(n)) AS payload FROM legacy.news_items n WHERE n.id = s.old_id
 ) p
 WHERE s.action = 'moved';

INSERT INTO core.news_item (id, url, url_hash, title, publisher, summary, image_url, category, published_at, region,
                            source_id, last_run_id, created_by, updated_by, field_source)
OVERRIDING SYSTEM VALUE
SELECT s.new_id, s.url, s.url_hash, pg_temp.scrub_text(s.title),
       nullif(left(btrim(s.publisher), 200), ''),
       pg_temp.scrub_text(nullif(left(btrim(s.summary), 4000), '')),
       CASE WHEN s.image_url ~* '^https://[^[:space:]]+$' AND NOT pg_temp.is_portal_image(s.image_url) THEN s.image_url END,
       nullif(left(btrim(s.category), 40), ''),
       s.published_at, 'boise',
       pg_temp.source_id('legacy-news'), pg_temp.run_id(), 'migration:legacy', 'migration:legacy',
       jsonb_build_object('title', pg_temp.source_id('legacy-news'), 'url', pg_temp.source_id('legacy-news'))
  FROM stage_news s
 WHERE s.action = 'moved';

INSERT INTO legacy.import_log (old_table, old_id, action, reason, new_table, new_id, detail)
SELECT 'news_items', s.old_id::text, s.action, s.reason,
       CASE WHEN s.action = 'moved' THEN 'core.news_item' END, s.new_id,
       jsonb_strip_nulls(jsonb_build_object('raw_record_id', s.raw_id))
  FROM stage_news s;

INSERT INTO legacy.import_field_reject (old_table, old_id, field, value, reason)
SELECT 'news_items', s.old_id::text, 'image_url', left(pg_temp.scrub_text(s.image_url), 200),
       'not an https image URL, or a portal image URL'
  FROM stage_news s
 WHERE s.action = 'moved' AND s.image_url IS NOT NULL
   AND (NOT (s.image_url ~* '^https://[^[:space:]]+$') OR pg_temp.is_portal_image(s.image_url));

DO $$
DECLARE
  m bigint; a bigint;
BEGIN
  SELECT count(*) FILTER (WHERE action = 'moved'), count(*) FILTER (WHERE action = 'archived') INTO m, a
    FROM stage_news;
  RAISE NOTICE 'News: % moved, % archived.', m, a;
END $$;

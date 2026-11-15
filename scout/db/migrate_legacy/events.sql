-- Work package P0-05. Old events to core.event (PLAN.md section 12.3).
-- import.sql includes this file. Do not run it alone.
--
-- Rules:
--   1. Move an event only if its point is inside Ada County and it ends (or, with no end, starts)
--      at the cutover time or later. Archive each other row.
--   2. The category goes to the controlled list. An unknown category becomes other.
--   3. A URL must start with http:// or https://. An image URL must start with https:// and must
--      not be a portal image URL. Else the value is dropped.

CREATE TEMP TABLE stage_event ON COMMIT DROP AS
SELECT
  e.id AS old_id,
  e.source,
  e.geom,
  nullif(left(btrim(e.title), 300), '') AS title,
  e.category,
  e.starts_at,
  CASE WHEN e.ends_at >= e.starts_at THEN e.ends_at END AS ends_at,
  e.venue, e.url, e.image, e.meta,
  e.geom IS NOT NULL AND ST_Intersects(ada.geom::geometry, e.geom::geometry) AS in_ada,
  coalesce(coalesce(CASE WHEN e.ends_at >= e.starts_at THEN e.ends_at END, e.starts_at) >= pg_temp.cutover_at(), false) AS is_future,
  CASE WHEN e.source = 'jsonld' THEN 'legacy-jsonld' ELSE 'legacy-other' END AS source_slug,
  NULL::text   AS action,
  NULL::text   AS reason,
  NULL::bigint AS new_id,
  NULL::bigint AS raw_id
FROM legacy.events e
CROSS JOIN (SELECT geom FROM core.area WHERE slug = 'id-ada-county') ada;

UPDATE stage_event SET (action, reason) = (
  SELECT CASE WHEN r = 'in_scope' THEN 'moved' ELSE 'archived' END, r
    FROM (SELECT CASE
            WHEN geom IS NULL       THEN 'reject:no_point'
            WHEN NOT in_ada         THEN 'outside_ada_county'
            WHEN starts_at IS NULL  THEN 'reject:no_start_time'
            WHEN NOT is_future      THEN 'past_event'
            WHEN title IS NULL      THEN 'reject:no_title'
            ELSE 'in_scope' END AS r) x);

UPDATE stage_event SET reason = 'future_event_in_ada_county' WHERE action = 'moved';

UPDATE stage_event
   SET new_id = nextval(pg_get_serial_sequence('core.event', 'id')),
       raw_id = nextval(pg_get_serial_sequence('raw.record', 'id'))
 WHERE action = 'moved';

INSERT INTO raw.record (id, source_id, external_id, content_hash, payload, first_run_id, last_run_id,
                        is_current, entity_type, entity_id, parse_status)
OVERRIDING SYSTEM VALUE
SELECT s.raw_id, pg_temp.source_id(s.source_slug), 'events:' || s.old_id,
       sha256(convert_to(p.payload::text, 'UTF8')), p.payload, pg_temp.run_id(), pg_temp.run_id(),
       true, 'event', s.new_id, 'ok'
  FROM stage_event s
 CROSS JOIN LATERAL (
   SELECT pg_temp.scrub((to_jsonb(e) - 'geom') || jsonb_build_object(
            'lon', ST_X(e.geom::geometry), 'lat', ST_Y(e.geom::geometry))) AS payload
     FROM legacy.events e WHERE e.id = s.old_id
 ) p
 WHERE s.action = 'moved';

INSERT INTO core.event (id, title, category, starts_at, ends_at, venue_text, geom, city_area_id,
                        url, image_url, description, source_id, last_run_id, created_by, updated_by, field_source)
OVERRIDING SYSTEM VALUE
SELECT s.new_id, pg_temp.scrub_text(s.title),
       CASE
         WHEN s.category ~* '(music|concert|band|dj)'          THEN 'music'
         WHEN s.category ~* 'sport'                             THEN 'sports'
         WHEN s.category ~* '(theat|theater|theatre|comedy)'    THEN 'theatre'
         WHEN s.category ~* '(art|museum|gallery)'              THEN 'arts'
         WHEN s.category ~* '(festival|fair)'                   THEN 'festival'
         WHEN s.category ~* 'market'                            THEN 'market'
         WHEN s.category ~* '(family|kid|child)'                THEN 'family'
         WHEN s.category ~* 'community'                         THEN 'community'
         ELSE 'other' END,
       s.starts_at, s.ends_at,
       nullif(left(btrim(s.venue), 200), ''),
       s.geom, pg_temp.city_area(s.geom),
       CASE WHEN s.url ~* '^https?://[^[:space:]]+$' AND NOT pg_temp.is_portal_image(s.url) THEN s.url END,
       CASE WHEN s.image ~* '^https://[^[:space:]]+$' AND NOT pg_temp.is_portal_image(s.image) THEN s.image END,
       pg_temp.scrub_text(nullif(left(btrim(s.meta ->> 'description'), 4000), '')),
       pg_temp.source_id(s.source_slug), pg_temp.run_id(), 'migration:legacy', 'migration:legacy',
       jsonb_build_object('title', pg_temp.source_id(s.source_slug), 'starts_at', pg_temp.source_id(s.source_slug))
  FROM stage_event s
 WHERE s.action = 'moved';

INSERT INTO legacy.import_log (old_table, old_id, action, reason, new_table, new_id, detail)
SELECT 'events', s.old_id, s.action, s.reason,
       CASE WHEN s.action = 'moved' THEN 'core.event' END, s.new_id,
       jsonb_strip_nulls(jsonb_build_object('raw_record_id', s.raw_id))
  FROM stage_event s;

INSERT INTO legacy.import_field_reject (old_table, old_id, field, value, reason)
SELECT 'events', s.old_id, v.field, left(pg_temp.scrub_text(v.raw), 200), v.why
  FROM stage_event s
 CROSS JOIN LATERAL (VALUES
   ('url',   s.url,   NOT (s.url ~* '^https?://[^[:space:]]+$') OR pg_temp.is_portal_image(s.url), 'not an http or https URL'),
   ('image', s.image, NOT (s.image ~* '^https://[^[:space:]]+$') OR pg_temp.is_portal_image(s.image), 'not an https image URL, or a portal image URL'),
   ('ends_at', (SELECT e.ends_at::text FROM legacy.events e WHERE e.id = s.old_id),
              s.ends_at IS NULL, 'end time before the start time')
 ) v(field, raw, bad, why)
 WHERE s.action = 'moved' AND v.raw IS NOT NULL AND v.bad;

DO $$
DECLARE
  m bigint; a bigint;
BEGIN
  SELECT count(*) FILTER (WHERE action = 'moved'), count(*) FILTER (WHERE action = 'archived') INTO m, a
    FROM stage_event;
  RAISE NOTICE 'Events: % moved, % archived.', m, a;
END $$;

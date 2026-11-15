-- Work package P0-05. Old listing_snapshots to core.listing_event (PLAN.md section 12.3).
-- import.sql includes this file after listings.sql. Do not run it alone.
--
-- Rules:
--   1. Read only the snapshots of moved listings. The other snapshots stay in legacy.listing_snapshots.
--   2. Keep only the change rows (code/db-schema.md section 12):
--      - the first snapshot of a listing gives the kind listed (the first observation, not the list date),
--      - a changed price gives price_change,
--      - a changed status gives status_change.
--      A snapshot with a changed price and a changed status gives two events.
--   3. A price of 0 or less is unknown. The status is lower case, with "_" for spaces and dashes.

CREATE TEMP TABLE stage_snapshot_change ON COMMIT DROP AS
WITH s AS (
  SELECT st.id, m.new_id, m.raw_id, m.source_slug, st.observed_at,
         CASE WHEN st.price > 0 THEN st.price END AS price,
         nullif(lower(regexp_replace(btrim(coalesce(st.status, '')), '[[:space:]-]+', '_', 'g')), '') AS status
    FROM legacy.listing_snapshots st
    JOIN stage_listing m ON m.old_id = st.listing_id AND m.action = 'moved'
), w AS (
  SELECT s.*,
         lag(price)  OVER win AS prev_price,
         lag(status) OVER win AS prev_status,
         row_number() OVER win AS rn
    FROM s
  WINDOW win AS (PARTITION BY new_id ORDER BY observed_at, id)
)
SELECT w.*, k.kind
  FROM w
 CROSS JOIN LATERAL (VALUES
   ('listed',        w.rn = 1),
   ('price_change',  w.rn > 1 AND w.price  IS DISTINCT FROM w.prev_price),
   ('status_change', w.rn > 1 AND w.status IS DISTINCT FROM w.prev_status)
 ) k(kind, keep)
 WHERE k.keep;

INSERT INTO core.listing_event (listing_id, at, kind, price, status, detail, source_id, run_id, raw_record_id)
SELECT c.new_id, c.observed_at, c.kind, c.price, c.status,
       jsonb_strip_nulls(jsonb_build_object(
         'legacy_snapshot_id', c.id,
         'previous_price',  CASE WHEN c.kind = 'price_change'  THEN c.prev_price END,
         'previous_status', CASE WHEN c.kind = 'status_change' THEN c.prev_status END,
         'note', CASE WHEN c.kind = 'listed' THEN 'First observation in the old app' END)),
       pg_temp.source_id(c.source_slug), pg_temp.run_id(), c.raw_id
  FROM stage_snapshot_change c
 ORDER BY c.new_id, c.observed_at, c.id, c.kind;

DO $$
DECLARE
  total bigint; read_n bigint; events bigint;
BEGIN
  SELECT count(*) INTO total FROM legacy.listing_snapshots;
  SELECT count(*) INTO read_n
    FROM legacy.listing_snapshots st JOIN stage_listing m ON m.old_id = st.listing_id AND m.action = 'moved';
  SELECT count(*) INTO events FROM stage_snapshot_change;
  RAISE NOTICE 'Snapshots: % in total, % of moved listings, % change events written, % archived.',
    total, read_n, events, total - read_n;
END $$;

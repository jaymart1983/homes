-- T6 old photo URLs (L0b). Prints 20 lines "old <url>" of moved legacy listings.
-- Runbook: docs/rebuild/runbooks/tests/l0b-photo-t6.md
-- The URLs are portal image URLs. Do not open them. Sign them in the app container only.
\set ON_ERROR_STOP on
\pset tuples_only on
\pset format unaligned
SELECT 'old ' || ph.url_medium
  FROM core.listing_photo ph
  JOIN core.listing l ON l.id = ph.listing_id
  JOIN core.source s ON s.id = l.source_id
 WHERE s.slug LIKE 'legacy%'
   AND ph.url_medium LIKE 'https://ssl.cdn-redfin.com/photo/%'
 ORDER BY md5('t6:' || ph.listing_id || ':' || ph.seq)
 LIMIT 20;

-- migrate:up
-- AiR follow-ups round 2 (owner feedback 2026-11-17): "Start a File" starts a full data review.
--
-- 1. core.air_run.kind gets the value data_review: a review of ALL listings of a scope, data only (no
--    photos). The File exists from the start. The run streams its results into the File.
-- 2. air.max_listings_per_run is now the cap of a data review: 500 (was 60).
--    The new setting air.max_photo_listings_per_run keeps the old cap of 60 for a photo review and the other
--    researcher runs.
SET LOCAL ROLE scout_owner;

ALTER TABLE core.air_run DROP CONSTRAINT air_run_kind_check;
ALTER TABLE core.air_run
  ADD CONSTRAINT air_run_kind_check CHECK (kind IN ('photo_review', 'listing_eval', 'area_research', 'data_review'));
COMMENT ON COLUMN core.air_run.kind IS 'photo_review, listing_eval, area_research or data_review (a full data review that streams into its File).';

UPDATE ops.setting SET value = '500'::jsonb, updated_at = now(), updated_by = 'migration:air-data-review'
 WHERE key = 'air.max_listings_per_run' AND value = '60'::jsonb;
INSERT INTO ops.setting (key, value, updated_by) VALUES
  ('air.max_photo_listings_per_run', '60'::jsonb, 'migration:air-data-review')
ON CONFLICT (key) DO NOTHING;
RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM ops.setting WHERE key = 'air.max_photo_listings_per_run';
UPDATE ops.setting SET value = '60'::jsonb, updated_at = now(), updated_by = 'migration:air-data-review'
 WHERE key = 'air.max_listings_per_run' AND value = '500'::jsonb;
UPDATE core.air_run SET kind = 'listing_eval' WHERE kind = 'data_review';
ALTER TABLE core.air_run DROP CONSTRAINT air_run_kind_check;
ALTER TABLE core.air_run
  ADD CONSTRAINT air_run_kind_check CHECK (kind IN ('photo_review', 'listing_eval', 'area_research'));
COMMENT ON COLUMN core.air_run.kind IS 'photo_review, listing_eval or area_research.';
RESET ROLE;

-- migrate:up
-- Place location check, part 2 (branch air-followups, 2026-11-18). This file creates no table.
--
-- Settings of the address point lookup job (scout.jobs.place_lookups) and of the map default:
-- - places.show_unverified: true shows each place except the class suspect (the default for now).
--   false shows only verified, moved and unknown places with an address point near the point. The map toggle
--   "Show unverified places" shows the rest. AiR, AiF and MCP always see each place with its class.
-- - places.lookup_run_cap: lookups in one run of the job (one run each hour at most).
-- - places.lookup_daily_cap: lookups in 24 hours. The providers arcgis-services1 and arcgis-services2 also
--   serve the area reports (2,000 and 3,000 requests each day), so the cap leaves room for them.
-- - places.lookup_interval_min: minutes between two runs. An Overture load starts the next run at once.
--
-- Runbook: scout/ops/runbooks/place-location-check.md.
SET LOCAL ROLE scout_owner;

INSERT INTO ops.setting (key, value, updated_by) VALUES
  ('places.show_unverified', 'true'::jsonb, 'migration:1351'),
  ('places.lookup_run_cap', '300'::jsonb, 'migration:1351'),
  ('places.lookup_daily_cap', '1500'::jsonb, 'migration:1351'),
  ('places.lookup_interval_min', '60'::jsonb, 'migration:1351')
ON CONFLICT (key) DO NOTHING;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM ops.setting
 WHERE key IN ('places.show_unverified', 'places.lookup_run_cap', 'places.lookup_daily_cap',
               'places.lookup_interval_min');
RESET ROLE;

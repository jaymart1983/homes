-- migrate:up
-- Work package PC-7. Insurance model and flood line (subsystem-property-context.md sections 6.3 and 7).
-- This file creates no table. PC-1 owns core.insurance_estimate, core.listing_context and the ref tables.
-- This file does these steps:
-- 1. It adds the source realtyapi-floodinfo. The daily floodInfo batch writes its raw records
--    (external_id listing:<id>:floodinfo) and its runs with this source. The provider is realtyapi-redfin,
--    so the listing budget applies. The Jobs page counts the floodInfo calls of the month from the runs of
--    this source (scout/scout/jobs/usage.py, FLOOD_INFO_SOURCE).
-- 2. It adds the source scout-insurance for the runs of the daily estimate job. That job sends no request.
-- 3. It adds the schedule insurance.floodinfo (each day, off after install, like each paid provider job).
-- 4. It adds the schedule insurance.estimate (each day, on after install, no request).
SET LOCAL ROLE scout_owner;

-- 1 and 2. Sources ----------------------------------------------------------------------------------------

INSERT INTO core.source (slug, name, kind, provider_key, attribution, trust_rank)
VALUES ('realtyapi-floodinfo', 'RealtyAPI, Redfin floodInfo (flood factor and flood insurance range)', 'api',
        'realtyapi-redfin', 'Flood data from First Street through Redfin and RealtyAPI', 50),
       ('scout-insurance', 'Scout insurance estimate model (derived data, no request)', 'import',
        NULL, NULL, 90)
ON CONFLICT (slug) DO NOTHING;

-- 3 and 4. Schedules --------------------------------------------------------------------------------------

INSERT INTO jobs.schedule (kind, provider_key, area_id, params, run_interval, enabled)
VALUES ('insurance.floodinfo', 'realtyapi-redfin', NULL, '{}', interval '1 day', false),
       ('insurance.estimate', NULL, NULL, '{}', interval '1 day', true)
ON CONFLICT (kind, area_id) DO NOTHING;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM jobs.schedule WHERE kind IN ('insurance.floodinfo', 'insurance.estimate') AND area_id IS NULL;
-- A source with a run or a raw record stays. Its rows keep their provenance.
DELETE FROM core.source s
 WHERE s.slug IN ('realtyapi-floodinfo', 'scout-insurance')
   AND NOT EXISTS (SELECT 1 FROM jobs.run r WHERE r.source_id = s.id)
   AND NOT EXISTS (SELECT 1 FROM raw.record r WHERE r.source_id = s.id);
RESET ROLE;

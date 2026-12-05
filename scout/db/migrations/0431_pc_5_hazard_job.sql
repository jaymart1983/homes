-- migrate:up
-- Work package PC-5 (review fix). The schedule of the hazard flag job
-- (subsystem-property-context.md sections 2, 6.2 and 7, scout/scout/jobs/hazard_flags.py).
-- This file creates no table. It does these steps:
-- 1. It adds the core.source row of the job. The job writes derived data and sends no request.
-- 2. It adds the schedule row hazards.compute. The job has no provider. Thus the row is on after install.
--    Each 15 minutes the job calculates the flags of each listing that is new, that moved, that got a
--    parcel match, or that is inside the box of a hazard layer with a newer complete import.
SET LOCAL ROLE scout_owner;

INSERT INTO core.source (slug, name, kind, provider_key, attribution, trust_rank)
VALUES ('scout-hazards', 'Scout hazard flags (derived data, no request)', 'import', NULL, NULL, 90)
ON CONFLICT (slug) DO NOTHING;

INSERT INTO jobs.schedule (kind, provider_key, area_id, params, run_interval, enabled)
VALUES ('hazards.compute', NULL, NULL, '{}', interval '15 minutes', true)
ON CONFLICT (kind, area_id) DO NOTHING;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM jobs.schedule WHERE kind = 'hazards.compute' AND area_id IS NULL;
-- A source with a run stays. Its rows keep their provenance.
DELETE FROM core.source s
 WHERE s.slug = 'scout-hazards'
   AND NOT EXISTS (SELECT 1 FROM jobs.run r WHERE r.source_id = s.id)
   AND NOT EXISTS (SELECT 1 FROM raw.record r WHERE r.source_id = s.id);
RESET ROLE;

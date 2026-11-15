-- migrate:up
-- Work package L9b. Job registration (subsystem-listings.md sections 5.2, 6.3 and 11, row L9b).
--
-- This file does these steps:
-- 1. It adds the source row realtyapi-openapi. The OpenAPI watch (scout/scout/jobs/listings.py) keeps the
--    RealtyAPI OpenAPI file in raw.record with this source. The file costs no credit.
-- 2. It adds one jobs.schedule row for each listing job. Each row is off after install (enabled = false).
--    next_due_at is null. The owner sets it when he turns a row on (scout/ops/runbooks/listing-jobs.md).
--    - listings.refresh: each day at 04:30 America/Denver (the parameters local_time and time_zone).
--    - listings.details: each hour. Each refresh also makes this row due when listings wait for details.
--    - listings.openapi_watch: each week.
--    Each row uses the provider realtyapi-redfin. The provider is off after install. A disabled provider
--    starts no job: the scheduler checks the provider before it queues a job.
-- 3. listings.sold_ada gets no row. Test T5 (section 5.6) decides if the job exists. T5 has no result yet.
-- This file adds no table.
SET LOCAL ROLE scout_owner;

INSERT INTO core.source (slug, name, kind, provider_key, attribution, trust_rank)
VALUES ('realtyapi-openapi', 'RealtyAPI, Redfin OpenAPI file', 'api', 'realtyapi-redfin',
        'API description file of RealtyAPI', 90)
ON CONFLICT (slug) DO NOTHING;

INSERT INTO jobs.schedule (kind, provider_key, area_id, params, run_interval, enabled, next_due_at)
VALUES ('listings.refresh', 'realtyapi-redfin', NULL,
        '{"local_time": "04:30", "time_zone": "America/Denver"}', interval '1 day', false, NULL),
       ('listings.details', 'realtyapi-redfin', NULL, '{}', interval '1 hour', false, NULL),
       ('listings.openapi_watch', 'realtyapi-redfin', NULL, '{}', interval '7 days', false, NULL)
ON CONFLICT (kind, area_id) DO NOTHING;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
-- A row that a run refers to stays. Then the history of the run stays complete.
DELETE FROM jobs.schedule s
 WHERE s.kind IN ('listings.refresh', 'listings.details', 'listings.openapi_watch')
   AND s.area_id IS NULL
   AND NOT EXISTS (SELECT 1 FROM jobs.run r WHERE r.schedule_id = s.id);
-- The source row stays when a raw record or a run refers to it. Then the data stays.
DELETE FROM core.source s
 WHERE s.slug = 'realtyapi-openapi'
   AND NOT EXISTS (SELECT 1 FROM raw.record x WHERE x.source_id = s.id)
   AND NOT EXISTS (SELECT 1 FROM jobs.run r WHERE r.source_id = s.id);
RESET ROLE;

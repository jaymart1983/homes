-- migrate:up
-- Work package REF-01, review fix. The FEMA flood layer now uses 5 features in each request
-- (scout/data/ref_layers.yaml), to lower the memory of the run. One run sends about 750 requests.
-- The worker tries a failed run 3 times in all. The old budget of 600 requests each day stops the first run.
-- The update keeps a budget that a person changed.
SET LOCAL ROLE scout_owner;
UPDATE jobs.provider SET daily_request_budget = 2400, updated_at = now()
 WHERE key = 'ref-fema' AND daily_request_budget = 600;
RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
UPDATE jobs.provider SET daily_request_budget = 600, updated_at = now()
 WHERE key = 'ref-fema' AND daily_request_budget = 2400;
RESET ROLE;

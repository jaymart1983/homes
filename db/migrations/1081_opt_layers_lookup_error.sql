-- migrate:up
-- OPT-LAYERS (review fix): the lookup outcome "error" for the optional Google place IDs.
-- A place that gives HTTP 400, or a response that the connector cannot read, gets a lookup row with this
-- outcome. Thus the place does not block the places after it. The connector asks again after 30 days.
-- This file creates no table. It changes one check constraint of jobs.google_place_lookup (migration 1080).
SET LOCAL ROLE scout_owner;
ALTER TABLE jobs.google_place_lookup DROP CONSTRAINT google_place_lookup_outcome_check;
ALTER TABLE jobs.google_place_lookup
  ADD CONSTRAINT google_place_lookup_outcome_check CHECK (outcome IN ('match', 'none', 'ambiguous', 'error'));
COMMENT ON COLUMN jobs.google_place_lookup.outcome IS 'Result of the last lookup: match (one result), none (no result), ambiguous (two or more results) or error (HTTP 400 or a response that is not valid).';
RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM jobs.google_place_lookup WHERE outcome = 'error';
ALTER TABLE jobs.google_place_lookup DROP CONSTRAINT google_place_lookup_outcome_check;
ALTER TABLE jobs.google_place_lookup
  ADD CONSTRAINT google_place_lookup_outcome_check CHECK (outcome IN ('match', 'none', 'ambiguous'));
COMMENT ON COLUMN jobs.google_place_lookup.outcome IS 'Result of the last lookup: match (one result), none (no result) or ambiguous (two or more results).';
RESET ROLE;

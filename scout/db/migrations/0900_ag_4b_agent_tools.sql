-- migrate:up
-- Work package AG-4b. Agent job, screen and report tools on /mcp/agent
-- (subsystem-ai-agents.md sections 4.3, 4.4, 6.4 and 7.3, PLAN.md section 13.7 row AG-4b).
-- This file adds no table. It adds these objects:
--   1. jobs.agent_run.manifest_token_hash and manifest_downloads. start_agent_job writes the hash of the
--      manifest token of the run. The manifest route of work package AG-5 finds the run by this hash,
--      counts the downloads (10 or fewer) and reads the lease end from jobs.agent_job.
--   2. core.screen_item.verify and staging_signs. submit_screen_results marks the listings of the verify
--      list. submit_verified_findings accepts only these listings. staging_signs keeps the optional
--      note of the verifier about virtual staging or heavy edits.
--   3. A unique index on jobs.agent_job.claim_token_hash. Each agent tool finds its job by the hash.
--   4. The setting agents.research_domains with the starting research allowlist of section 7.3.
--      save_research_report stores a source on another domain with unverified_source = true.
-- AG-1 (0810) creates jobs.agent_job, jobs.agent_run and core.screen_item. The grants of 0810 cover the
-- new columns: scout_app can read and update both tables.
SET LOCAL ROLE scout_owner;

-- 1. Manifest token of a run.
ALTER TABLE jobs.agent_run
  ADD COLUMN manifest_token_hash bytea
             CHECK (manifest_token_hash IS NULL OR octet_length(manifest_token_hash) = 32),
  ADD COLUMN manifest_downloads  smallint NOT NULL DEFAULT 0 CHECK (manifest_downloads >= 0);
CREATE UNIQUE INDEX agent_run_manifest_ux ON jobs.agent_run (manifest_token_hash)
  WHERE manifest_token_hash IS NOT NULL;
COMMENT ON COLUMN jobs.agent_run.manifest_token_hash IS 'SHA-256 hash of the manifest token of the run (32 bytes). The plain token goes only to the session. The manifest is valid until the lease end of the job.';
COMMENT ON COLUMN jobs.agent_run.manifest_downloads IS 'Count of manifest downloads of the run. The manifest route refuses download 11.';

-- 2. Verify list of a run.
ALTER TABLE core.screen_item
  ADD COLUMN verify        boolean NOT NULL DEFAULT false,
  ADD COLUMN staging_signs text CHECK (staging_signs IS NULL OR length(staging_signs) BETWEEN 1 AND 300);
-- Only a screened or verified match item can be in the verify list.
ALTER TABLE core.screen_item
  ADD CONSTRAINT screen_item_verify_state CHECK (NOT verify OR state IN ('screened', 'verified'));
CREATE INDEX screen_item_verify_ix ON core.screen_item (run_id, listing_id) WHERE verify;
COMMENT ON COLUMN core.screen_item.verify IS 'True if submit_screen_results put the listing of the item in the verify list of its run.';
COMMENT ON COLUMN core.screen_item.staging_signs IS 'Note of the verifier about virtual staging, sky replacement or heavy edits, 25 words or fewer. Untrusted text. Show it as plain text only.';

-- 3. Claim token lookup.
CREATE UNIQUE INDEX agent_job_claim_token_ux ON jobs.agent_job (claim_token_hash)
  WHERE claim_token_hash IS NOT NULL;

-- 4. Research allowlist (section 7.3, starting list). The owner checks each domain.
INSERT INTO ops.setting (key, value, updated_by)
VALUES ('agents.research_domains',
        '["slc.gov", "saltlakecounty.gov", "lehi-ut.gov", "cityofboise.org", "adacounty.id.gov",
          "commerce.utah.gov", "ksl.com", "sltrib.com", "deseret.com", "idahostatesman.com",
          "boisedev.com"]'::jsonb,
        'migration:ag-4b')
ON CONFLICT (key) DO NOTHING;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM ops.setting WHERE key = 'agents.research_domains' AND updated_by = 'migration:ag-4b';
DROP INDEX jobs.agent_job_claim_token_ux;
DROP INDEX core.screen_item_verify_ix;
ALTER TABLE core.screen_item
  DROP CONSTRAINT screen_item_verify_state,
  DROP COLUMN staging_signs,
  DROP COLUMN verify;
DROP INDEX jobs.agent_run_manifest_ux;
ALTER TABLE jobs.agent_run
  DROP COLUMN manifest_downloads,
  DROP COLUMN manifest_token_hash;
RESET ROLE;

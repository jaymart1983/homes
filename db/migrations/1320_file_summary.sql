-- migrate:up
-- The executive summary of each File (owner, 2026-11-18). It covers the listings of the File and what the
-- research found so far. AiF writes it with a File change. The cloud researcher sends it with a progress save
-- or the finish. A change of the File by AiR or AiF with no new summary marks it stale. The worker tick then
-- writes a new summary with Sonnet (scout.air.file_summary). The existing Files start stale, so the tick fills
-- them once after the deploy.
SET LOCAL ROLE scout_owner;

ALTER TABLE core.file ADD COLUMN summary_md text NOT NULL DEFAULT '' CHECK (char_length(summary_md) <= 4000);
ALTER TABLE core.file ADD COLUMN summary_at timestamptz;
ALTER TABLE core.file ADD COLUMN summary_stale boolean NOT NULL DEFAULT false;
COMMENT ON COLUMN core.file.summary_md IS
  'Executive summary of the File in Markdown: its listings and what the research found so far. Empty: none yet.';
COMMENT ON COLUMN core.file.summary_at IS 'Time of the last change of summary_md. Null: no summary yet.';
COMMENT ON COLUMN core.file.summary_stale IS
  'True when AiR or AiF changed the File after the summary. The worker tick then writes a new summary.';

UPDATE core.file SET summary_stale = true WHERE deleted_at IS NULL AND body_md <> '';
CREATE INDEX file_summary_stale_idx ON core.file (updated_at) WHERE summary_stale AND deleted_at IS NULL;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP INDEX core.file_summary_stale_idx;
ALTER TABLE core.file DROP COLUMN summary_stale;
ALTER TABLE core.file DROP COLUMN summary_at;
ALTER TABLE core.file DROP COLUMN summary_md;
RESET ROLE;

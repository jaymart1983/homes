-- migrate:up
-- File visited flag (owner, 2026-11-18). A person marks that the couple visited the place of a File.
-- PATCH /api/files/{id} with {"visited": true} sets the time. {"visited": false} clears it.
SET LOCAL ROLE scout_owner;

ALTER TABLE core.file ADD COLUMN visited_at timestamptz;
COMMENT ON COLUMN core.file.visited_at IS 'Time when a person marked the File as visited. Null: not visited.';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
ALTER TABLE core.file DROP COLUMN visited_at;
RESET ROLE;

-- migrate:up
-- Work package AUD-01. Grants for the undo of a change set from the Data page
-- (PLAN.md section 4.4, proposal-data-first.md section 9.4 write path, step 8).
--
-- The explorer write path and the undo use the role scout_explorer. This role has no right on the
-- schema auth. It can insert change sets and audit rows (0004_p0_03_provenance.sql).
-- An undo must also mark the change set as undone. The role gets UPDATE on these two columns only.
-- The role cannot change the actor, the origin or the time of a change set.
-- This file adds no table.
SET LOCAL ROLE scout_owner;

GRANT UPDATE (undone_at, undone_by) ON ops.change_set TO scout_explorer;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
REVOKE UPDATE (undone_at, undone_by) ON ops.change_set FROM scout_explorer;
RESET ROLE;

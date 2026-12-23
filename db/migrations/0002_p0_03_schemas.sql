-- migrate:up
-- Work package P0-03. The five schemas and the schema grants (PLAN.md section 4.1).
-- scout_owner owns each schema and each object in it. No role is a superuser.
-- The schema ref (tax rates and tax rules) belongs to work package PC-1.
SET LOCAL ROLE scout_owner;

CREATE SCHEMA core AUTHORIZATION scout_owner;
CREATE SCHEMA raw  AUTHORIZATION scout_owner;
CREATE SCHEMA jobs AUTHORIZATION scout_owner;
CREATE SCHEMA ops  AUTHORIZATION scout_owner;
CREATE SCHEMA auth AUTHORIZATION scout_owner;

COMMENT ON SCHEMA core IS 'Canonical data: sources, areas, listings, places, events, news, marks, reference layers and submissions.';
COMMENT ON SCHEMA raw  IS 'Raw source records. Raw data is immutable for the explorer.';
COMMENT ON SCHEMA jobs IS 'Providers, schedules, runs, the request ledger and the Procrastinate queue tables.';
COMMENT ON SCHEMA ops  IS 'Audit log, change sets, review list, MCP call log, notifications, outbox, settings and other operations tables.';
COMMENT ON SCHEMA auth IS 'Users, sessions, OAuth data and encrypted secrets. Only scout_app can use this schema.';

REVOKE ALL ON SCHEMA core, raw, jobs, ops, auth FROM PUBLIC;

-- scout_app: core, ops and auth, part of jobs, and the raw records that the app writes.
GRANT USAGE ON SCHEMA core, raw, jobs, ops, auth TO scout_app;
-- scout_worker: core, raw, jobs and ops. No right on auth.
GRANT USAGE ON SCHEMA core, raw, jobs, ops TO scout_worker;
-- scout_explorer: edit core, view raw, jobs and ops. No right on auth.
GRANT USAGE ON SCHEMA core, raw, jobs, ops TO scout_explorer;
-- scout_readonly: the explicit table list in scout/db/readonly-tables.txt. No right on raw or auth.
GRANT USAGE ON SCHEMA core, jobs, ops TO scout_readonly;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP SCHEMA auth;
DROP SCHEMA ops;
DROP SCHEMA jobs;
DROP SCHEMA raw;
DROP SCHEMA core;
RESET ROLE;

-- Work package P0-05. Legacy import, PLAN.md sections 12.2 step 9 and 12.3,
-- subsystem-listings.md section 4.8 and work package L13.
--
-- Run this file as the cluster superuser in the database scoutguide, after dbmate applied all
-- migrations and after the area seed (scout/db/seeds/areas.sql) is loaded.
-- The import runs in one transaction with the role scout_owner. If one check fails, nothing changes.
-- The import refuses to run a second time.
--
-- Usage:
--   psql -X -v ON_ERROR_STOP=1 -d scoutguide \
--        -v expected_listings=13132 -v expected_users=2 -f import.sql
--
-- psql variables (all optional):
--   expected_listings  Row count of the old table listings. Default 13132 (PLAN.md section 12.3).
--   expected_users     Row count of the old table users. Default 2.
--   cutover_at         Reference time for "future event" and "news of the last 90 days". Default now.
--
-- After the import, run report.sql and save its output as the reject report.
\set ON_ERROR_STOP on
\if :{?expected_listings}
\else
  \set expected_listings 13132
\endif
\if :{?expected_users}
\else
  \set expected_users 2
\endif
\if :{?cutover_at}
\else
  \set cutover_at now
\endif

BEGIN;
SET LOCAL ROLE scout_owner;
SET LOCAL search_path = pg_catalog, public;
SET LOCAL client_min_messages = notice;

-- The settings carry the psql variables into the DO blocks. They end with the transaction.
SELECT set_config('scout.expected_listings', (:'expected_listings')::int::text, true) AS expected_listings,
       set_config('scout.expected_users', (:'expected_users')::int::text, true) AS expected_users,
       set_config('scout.cutover_at', (:'cutover_at')::timestamptz::text, true) AS cutover_at
\gset import_

\echo 'Step 1 of 10: preflight checks.'
\ir preflight.sql
\echo 'Step 2 of 10: helper functions.'
\ir helpers.sql
\echo 'Step 3 of 10: listings, external ids, photos and raw records.'
\ir listings.sql
\echo 'Step 4 of 10: listing history from listing_snapshots.'
\ir listing_events.sql
\echo 'Step 5 of 10: campgrounds.'
\ir campgrounds.sql
\echo 'Step 6 of 10: events.'
\ir events.sql
\echo 'Step 7 of 10: news.'
\ir news.sql
\echo 'Step 8 of 10: users.'
\ir users.sql
\echo 'Step 9 of 10: app settings.'
\ir settings.sql
\ir finish.sql
\echo 'Step 10 of 10: checks.'
\ir checks.sql

COMMIT;
\echo 'The legacy import is complete. Run report.sql and save the output.'

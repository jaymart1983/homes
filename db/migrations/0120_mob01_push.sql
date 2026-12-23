-- migrate:up
-- Work package MOB-01. Web Push for saved searches (PLAN.md section 10 item 1, proposal-data-first.md 10.4).
--
-- This file does these steps:
-- 1. It creates ops.push_match. The push job writes one row for each listing that it announced for a
--    saved search. A listing thus causes one push for one saved search at most.
-- 2. It adds the Chrome endpoint path /wp/ to the provider row web-push. The row stays off after install.
-- The worker sends each push through scout.egress (provider web-push, class push).
SET LOCAL ROLE scout_owner;

-- 1. Announced matches ------------------------------------------------------------------------------

CREATE TABLE ops.push_match (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  saved_search_id  bigint NOT NULL REFERENCES core.saved_search(id) ON DELETE CASCADE,
  listing_id       bigint NOT NULL REFERENCES core.listing(id) ON DELETE CASCADE,
  created_at       timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT push_match_once UNIQUE (saved_search_id, listing_id)
);
CREATE INDEX push_match_listing_ix ON ops.push_match (listing_id);
COMMENT ON TABLE ops.push_match IS 'Listings that the push job announced for each saved search with notify push. One row stops a second push for the same listing and search.';
COMMENT ON COLUMN ops.push_match.id IS 'Row id. The first id of one batch is part of the outbox dedupe key.';
COMMENT ON COLUMN ops.push_match.saved_search_id IS 'Saved search that matched.';
COMMENT ON COLUMN ops.push_match.listing_id IS 'Listing that matched.';
COMMENT ON COLUMN ops.push_match.created_at IS 'Time when the push job found the match.';

-- scout_owner owns the table. The worker writes it. The app and the explorer read it.
-- query_data cannot read it (operations data). Thus no row in readonly-tables.txt.
GRANT SELECT, INSERT, DELETE ON ops.push_match TO scout_worker;
GRANT SELECT ON ops.push_match TO scout_app, scout_explorer;

-- 2. Provider row web-push --------------------------------------------------------------------------

-- Chrome gives endpoints under /fcm/send/ and under /wp/. Both are FCM Web Push paths.
UPDATE jobs.provider
   SET path_prefixes = array_append(path_prefixes, 'fcm.googleapis.com/wp/'), updated_at = now()
 WHERE key = 'web-push' AND NOT ('fcm.googleapis.com/wp/' = ANY(path_prefixes));

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
UPDATE jobs.provider
   SET path_prefixes = array_remove(path_prefixes, 'fcm.googleapis.com/wp/'), updated_at = now()
 WHERE key = 'web-push';
DROP TABLE ops.push_match;
RESET ROLE;

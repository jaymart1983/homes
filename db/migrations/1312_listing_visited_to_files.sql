-- migrate:up
-- Remove "Visited" as a listing mark (owner, 2026-11-18). The File visited flag (1311) replaces it.
-- This file does these steps:
--   1. For each listing with a visited mark, it sets visited_at of each File of that listing.
--      A File is a File of the listing when core.file.listing_id is the listing, or when the File text has
--      the chip [[listing:<id>]]. visited_at gets the oldest update time of the visited marks of the listing.
--      A deleted File does not change. A File that has visited_at keeps it.
--   2. It clears each visited mark of a listing (all persons, hidden rows too).
--   3. A check refuses a new visited mark on a listing. A place, an event, an area or a news item keeps it.
-- The migration prints the counts with RAISE NOTICE: the visited listings, the Files that got visited_at,
-- and the cleared marks. The local test database has no rows. The lead copies the counts from the
-- migration output on prod into the release note.
SET LOCAL ROLE scout_owner;

DO $$
DECLARE
  listings_n int;
  files_n int;
  marks_n int;
BEGIN
  SELECT count(DISTINCT entity_id) INTO listings_n
    FROM core.note WHERE entity_type = 'listing' AND visited AND deleted_at IS NULL;
  WITH v AS (
    SELECT entity_id AS listing_id, min(updated_at) AS at
      FROM core.note
     WHERE entity_type = 'listing' AND visited AND deleted_at IS NULL
     GROUP BY entity_id
  ), hit AS (
    SELECT f.id, min(v.at) AS at
      FROM core.file f
      JOIN v ON v.listing_id = f.listing_id
             OR position('[[listing:' || v.listing_id::text || ']]' IN f.body_md) > 0
     WHERE f.deleted_at IS NULL AND f.visited_at IS NULL
     GROUP BY f.id
  )
  UPDATE core.file f SET visited_at = hit.at FROM hit WHERE f.id = hit.id;
  GET DIAGNOSTICS files_n = ROW_COUNT;
  UPDATE core.note SET visited = false WHERE entity_type = 'listing' AND visited;
  GET DIAGNOSTICS marks_n = ROW_COUNT;
  RAISE NOTICE '1312 listing visited: % visited listings, % Files got visited_at, % visited marks cleared.',
    listings_n, files_n, marks_n;
END $$;

ALTER TABLE core.note
  ADD CONSTRAINT note_visited_not_listing CHECK (NOT visited OR entity_type <> 'listing');
COMMENT ON COLUMN core.note.visited IS
  'True if the person visited the record. Not allowed on a listing (owner, 2026-11-18): the File has visited_at.';

RESET ROLE;

-- migrate:down
-- The down step allows the visited mark on a listing again. The cleared marks do not come back.
-- core.file.visited_at stays until the down step of 1311.
SET LOCAL ROLE scout_owner;
ALTER TABLE core.note DROP CONSTRAINT note_visited_not_listing;
COMMENT ON COLUMN core.note.visited IS 'True if the person visited the record.';
RESET ROLE;

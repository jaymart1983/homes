-- migrate:up
-- Place card photos (branch places-photos, owner 2026-11-18). When a person opens a place card, the worker
-- asks the Google Places API (New) for the photos of that place. Nothing loads for the map pins.
--
-- This file adds:
-- 1. The provider row google-places (off after install). Text Search, Place Photos media and the image hosts.
-- 2. Four settings: the daily and the monthly cap of the two billable calls (scout.core.place_photos).
-- 3. jobs.place_photo_match: the Google place ID of a place (Google permits storage of the ID with no
--    time limit), or "none" for 30 days, so that the same place gets no new search.
-- 4. jobs.place_photo_set and jobs.place_photo_image: the hand-off from the worker to the app. Google content
--    (photo names, author names, image bytes) stays in these rows for 10 minutes at most. The worker deletes
--    each expired row. The app container has no egress, so the image bytes come to it through these rows.
-- 5. jobs.google_places_usage: the counter of the billable calls for each day (Pacific time, as Google bills).
--
-- Runbook: scout/ops/runbooks/google-places.md.
SET LOCAL ROLE scout_owner;

-- 1. Provider (off after install) --------------------------------------------------------------------------
-- The code caps (settings below) are the money guard. daily_request_budget is for the Jobs page only:
-- 40 searches + 40 media calls + 40 free image GETs a day.
INSERT INTO jobs.provider (key, name, enabled, egress_class, hosts, path_prefixes, min_gap_ms,
                           daily_request_budget)
VALUES ('google-places', 'Google Places API (New), Text Search and Place Photos (place card photos)',
        false, 'licensed_api',
        ARRAY['places.googleapis.com', 'lh3.googleusercontent.com', 'lh4.googleusercontent.com',
              'lh5.googleusercontent.com', 'lh6.googleusercontent.com'],
        ARRAY['places.googleapis.com/v1/places:searchText', 'places.googleapis.com/v1/places/',
              'lh3.googleusercontent.com/', 'lh4.googleusercontent.com/', 'lh5.googleusercontent.com/',
              'lh6.googleusercontent.com/'],
        200, 120)
ON CONFLICT (key) DO NOTHING;

-- 2. Settings ---------------------------------------------------------------------------------------------
-- Google gives 5,000 free Text Search Pro events and 1,000 free Place Photos events each month.
-- The code refuses a value above those numbers (scout.core.place_photos.HARD_CEILING).
INSERT INTO ops.setting (key, value, updated_by) VALUES
  ('google_places.search_daily_cap', '40'::jsonb, 'migration:1340'),
  ('google_places.search_monthly_cap', '4500'::jsonb, 'migration:1340'),
  ('google_places.photo_daily_cap', '40'::jsonb, 'migration:1340'),
  ('google_places.photo_monthly_cap', '900'::jsonb, 'migration:1340')
ON CONFLICT (key) DO NOTHING;

-- 3. Match of a place -------------------------------------------------------------------------------------

CREATE TABLE jobs.place_photo_match (
  place_id         bigint PRIMARY KEY REFERENCES core.place(id) ON DELETE CASCADE,
  outcome          text NOT NULL CHECK (outcome IN ('match', 'none', 'error')),
  google_place_id  text CHECK (google_place_id ~ '^[A-Za-z0-9_-]{10,255}$'),
  photo_count      smallint NOT NULL DEFAULT 0 CHECK (photo_count BETWEEN 0 AND 10),
  looked_up_at     timestamptz NOT NULL DEFAULT now(),
  CHECK ((outcome = 'match') = (google_place_id IS NOT NULL))
);
ALTER TABLE jobs.place_photo_match OWNER TO scout_owner;
COMMENT ON TABLE jobs.place_photo_match IS 'Google place ID of a place for the place card photos. Holds no other Google content.';
COMMENT ON COLUMN jobs.place_photo_match.place_id IS 'Place (core.place).';
COMMENT ON COLUMN jobs.place_photo_match.outcome IS 'Result of the last Text Search: match, none (no near place with a similar name) or error.';
COMMENT ON COLUMN jobs.place_photo_match.google_place_id IS 'Google place ID of a match. Google permits storage of the ID with no time limit.';
COMMENT ON COLUMN jobs.place_photo_match.photo_count IS 'Count of photos of the match at the last search (at most 10). 0 stops a new search for 30 days.';
COMMENT ON COLUMN jobs.place_photo_match.looked_up_at IS 'Time of the last Text Search.';

GRANT SELECT, INSERT, UPDATE, DELETE ON jobs.place_photo_match TO scout_worker;
GRANT SELECT ON jobs.place_photo_match TO scout_app, scout_explorer;

-- 4. Hand-off rows (10 minutes at most) -------------------------------------------------------------------

CREATE TABLE jobs.place_photo_set (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  place_id    bigint NOT NULL UNIQUE REFERENCES core.place(id) ON DELETE CASCADE,
  state       text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'ready', 'none')),
  reason      text CHECK (reason ~ '^[a-z_]{1,32}$'),
  photos      jsonb NOT NULL DEFAULT '[]'::jsonb
                CHECK (jsonb_typeof(photos) = 'array' AND jsonb_array_length(photos) <= 5),
  created_at  timestamptz NOT NULL DEFAULT now(),
  expires_at  timestamptz NOT NULL
);
ALTER TABLE jobs.place_photo_set OWNER TO scout_owner;
CREATE INDEX place_photo_set_expires_ix ON jobs.place_photo_set (expires_at);
COMMENT ON TABLE jobs.place_photo_set IS 'Photo list of one open place card. A short hand-off from the worker to the app. The worker deletes the row after expires_at.';
COMMENT ON COLUMN jobs.place_photo_set.id IS 'Set id. The image URL of the app holds it, so a new set gets new URLs.';
COMMENT ON COLUMN jobs.place_photo_set.place_id IS 'Place (core.place). One set for each place.';
COMMENT ON COLUMN jobs.place_photo_set.state IS 'pending (the worker searches), ready (photos has the list) or none (no photo).';
COMMENT ON COLUMN jobs.place_photo_set.reason IS 'Code of a none state, for example cap, off, no_key, no_match, no_photos or error.';
COMMENT ON COLUMN jobs.place_photo_set.photos IS 'Up to 5 photos: Google photo name, size and author attributions. Google content, kept 10 minutes at most.';
COMMENT ON COLUMN jobs.place_photo_set.created_at IS 'Time when the app asked for the photos.';
COMMENT ON COLUMN jobs.place_photo_set.expires_at IS 'The row is not valid after this time. The worker deletes it.';

CREATE TABLE jobs.place_photo_image (
  set_id        bigint NOT NULL REFERENCES jobs.place_photo_set(id) ON DELETE CASCADE,
  idx           smallint NOT NULL CHECK (idx BETWEEN 0 AND 4),
  state         text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'ready', 'none')),
  content_type  text CHECK (content_type IN ('image/jpeg', 'image/png', 'image/webp')),
  body          bytea CHECK (octet_length(body) <= 2097152),
  created_at    timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (set_id, idx),
  CHECK ((state = 'ready') = (body IS NOT NULL AND content_type IS NOT NULL))
);
ALTER TABLE jobs.place_photo_image OWNER TO scout_owner;
COMMENT ON TABLE jobs.place_photo_image IS 'Image bytes of one photo of a set. A short hand-off from the worker to the app. It goes with its set.';
COMMENT ON COLUMN jobs.place_photo_image.set_id IS 'Set (jobs.place_photo_set).';
COMMENT ON COLUMN jobs.place_photo_image.idx IS 'Position of the photo in the set, 0 to 4.';
COMMENT ON COLUMN jobs.place_photo_image.state IS 'pending (the worker loads it), ready (body has the image) or none (cap or error).';
COMMENT ON COLUMN jobs.place_photo_image.content_type IS 'Image type: image/jpeg, image/png or image/webp.';
COMMENT ON COLUMN jobs.place_photo_image.body IS 'Image bytes, 2 MiB at most. Google content, kept 10 minutes at most.';
COMMENT ON COLUMN jobs.place_photo_image.created_at IS 'Time when the app asked for the image.';

GRANT SELECT, INSERT, DELETE ON jobs.place_photo_set TO scout_app;
GRANT SELECT, UPDATE, DELETE ON jobs.place_photo_set TO scout_worker;
GRANT SELECT, INSERT ON jobs.place_photo_image TO scout_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON jobs.place_photo_image TO scout_worker;

-- 5. Usage counter --------------------------------------------------------------------------------------

CREATE TABLE jobs.google_places_usage (
  day         date NOT NULL,
  kind        text NOT NULL CHECK (kind IN ('search', 'photo')),
  calls       int NOT NULL DEFAULT 0 CHECK (calls >= 0),
  updated_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (day, kind)
);
ALTER TABLE jobs.google_places_usage OWNER TO scout_owner;
COMMENT ON TABLE jobs.google_places_usage IS 'Count of the billable Google Places calls of the place card photos, for each day and kind.';
COMMENT ON COLUMN jobs.google_places_usage.day IS 'Day in the time zone America/Los_Angeles (the Google billing month).';
COMMENT ON COLUMN jobs.google_places_usage.kind IS 'search (Text Search Pro) or photo (Place Photos media).';
COMMENT ON COLUMN jobs.google_places_usage.calls IS 'Count of calls. The worker counts each call before it leaves, also a call that fails.';
COMMENT ON COLUMN jobs.google_places_usage.updated_at IS 'Time of the last count.';

GRANT SELECT, INSERT, UPDATE ON jobs.google_places_usage TO scout_worker;
GRANT SELECT ON jobs.google_places_usage TO scout_app, scout_explorer;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TABLE jobs.google_places_usage;
DROP TABLE jobs.place_photo_image;
DROP TABLE jobs.place_photo_set;
DROP TABLE jobs.place_photo_match;
DELETE FROM ops.setting WHERE key LIKE 'google_places.%';
DELETE FROM jobs.provider p
 WHERE p.key = 'google-places'
   AND NOT EXISTS (SELECT 1 FROM jobs.request_log l WHERE l.provider_key = p.key);
RESET ROLE;

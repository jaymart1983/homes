-- migrate:up
-- Work package L10b. R2 copy of kept photos (PLAN.md row L10b, research/photo-strategy.md 8.1 with fix 1,
-- OWNER-DECISIONS.md, Architecture: photo filter set in R2).
--
-- This file does these steps:
-- 1. It creates ops.photo_keep: one row for each photo size that the keep job sent to the photo Worker.
--    The job reads it to resume at the last photo after a stop.
-- 2. It adds the setting photos.keep with the photo filter values of the owner (2026-11-14).
--    The provider row img-proxy-keep (migration 0060) stays off. The owner turns it on with
--    scout/ops/runbooks/photo-keep.md after the bucket and the Worker exist.
-- query_data cannot read ops.photo_keep. It is operations data.
SET LOCAL ROLE scout_owner;

-- 1. Keep state ---------------------------------------------------------------------------------------

CREATE TABLE ops.photo_keep (
  listing_id   bigint      NOT NULL,
  seq          smallint    NOT NULL,
  size         text        NOT NULL CHECK (size IN ('m', 'l')),
  url_md5      text        NOT NULL CHECK (url_md5 ~ '^[0-9a-f]{32}$'),
  reason       text        NOT NULL CHECK (reason IN ('favorite', 'candidate', 'filter_set')),
  state        text        NOT NULL CHECK (state IN ('kept', 'missing', 'failed')),
  last_status  smallint    CHECK (last_status BETWEEN 100 AND 599),
  attempts     int         NOT NULL DEFAULT 0 CHECK (attempts >= 0),
  kept_at      timestamptz,
  next_try_at  timestamptz,
  updated_at   timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (listing_id, seq, size),
  FOREIGN KEY (listing_id, seq) REFERENCES core.listing_photo (listing_id, seq) ON DELETE CASCADE,
  CONSTRAINT photo_keep_times CHECK ((state = 'kept' AND kept_at IS NOT NULL AND next_try_at IS NULL)
                                     OR (state <> 'kept' AND next_try_at IS NOT NULL))
);
CREATE INDEX photo_keep_retry_ix ON ops.photo_keep (next_try_at) WHERE state <> 'kept';
COMMENT ON TABLE ops.photo_keep IS 'Keep job state (row L10b): one row for each photo size that the job sent to the photo Worker with a keep URL. A kept row has a copy in the private R2 bucket scout-photos.';
COMMENT ON COLUMN ops.photo_keep.listing_id IS 'Listing of the photo.';
COMMENT ON COLUMN ops.photo_keep.seq IS 'Position of the photo (core.listing_photo.seq).';
COMMENT ON COLUMN ops.photo_keep.size IS 'Photo size: m (medium) or l (large).';
COMMENT ON COLUMN ops.photo_keep.url_md5 IS 'MD5 of the source URL at the time of the request. A new source URL makes the photo due again.';
COMMENT ON COLUMN ops.photo_keep.reason IS 'Why the app keeps the photo: favorite, candidate or filter_set (photo filter set of the setting photos.keep).';
COMMENT ON COLUMN ops.photo_keep.state IS 'kept (R2 has a copy), missing (the image host has no photo: 403, 404 or 410) or failed (an error, the job tries again).';
COMMENT ON COLUMN ops.photo_keep.last_status IS 'HTTP status of the last Worker answer. Null when no answer came.';
COMMENT ON COLUMN ops.photo_keep.attempts IS 'Requests since the last kept answer. The retry wait doubles with each attempt, up to 7 days.';
COMMENT ON COLUMN ops.photo_keep.kept_at IS 'Time of the kept answer. Null when the photo has no R2 copy.';
COMMENT ON COLUMN ops.photo_keep.next_try_at IS 'Earliest time of the next request for a missing or failed photo. Null for a kept photo.';
COMMENT ON COLUMN ops.photo_keep.updated_at IS 'Time of the last change.';

GRANT SELECT, INSERT, UPDATE, DELETE ON ops.photo_keep TO scout_worker;
GRANT SELECT ON ops.photo_keep TO scout_app, scout_explorer;

-- 2. Setting photos.keep --------------------------------------------------------------------------
-- Photo filter of the owner (OWNER-DECISIONS.md): price 600,000 to 1,000,000 USD, 3 to 6 beds,
-- 2,500 to 4,000 square feet. The filter set keeps the large photos. 1 request each second (design value,
-- the owner allows 5 at most). scout.api.photos.KeepSettings validates the value.
INSERT INTO ops.setting (key, value, updated_by)
VALUES ('photos.keep',
        '{"filter_set": true, "min_price_usd": 600000, "max_price_usd": 1000000, "min_beds": 3, "max_beds": 6, "min_sqft": 2500, "max_sqft": 4000, "filter_sizes": ["l"], "rate_per_second": 1.0}'::jsonb,
        'migration:0110_l10b_photo_keep')
ON CONFLICT (key) DO NOTHING;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM ops.setting WHERE key = 'photos.keep' AND updated_by = 'migration:0110_l10b_photo_keep';
DROP TABLE ops.photo_keep;
RESET ROLE;

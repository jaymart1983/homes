-- migrate:up
-- Listing detail refresh (branch detail-refresh, 2026-11-18). Code: scout/scout/core/listing_refresh.py and
-- scout/scout/jobs/listing_refresh.py.
-- The detail job sent one detail request for each new listing and never again. Builders add photos later.
-- This file does these steps:
--   1. jobs.listing_refresh: one refresh row for each listing (on demand, daily, weekly, backfill).
--   2. Setting listings.refresh (thresholds and money guards), and the queued rows of the one-off backfill.
--   3. jobs.schedule row listings.detail_refresh: each hour, on at install, first run 15 minutes after the
--      migration. A disabled or paused provider realtyapi-redfin still starts no run (scheduler rule 2).
--   4. The daily credit limit of realtyapi-redfin goes from 300 to 600, so the backfill ends in about 4 days.
--      The monthly cap of the provider row and the code ceiling of scout.egress.budget stay as they are.
SET LOCAL ROLE scout_owner;

CREATE TABLE jobs.listing_refresh (
  listing_id     bigint PRIMARY KEY REFERENCES core.listing(id) ON DELETE CASCADE,
  state          text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued', 'done', 'error', 'skipped')),
  reason         text NOT NULL CHECK (reason ~ '^[a-z_]{1,40}$'),
  mode           text NOT NULL CHECK (mode IN ('on_demand', 'scheduled', 'backfill')),
  priority       smallint NOT NULL CHECK (priority BETWEEN 0 AND 9),
  requested_at   timestamptz NOT NULL DEFAULT now(),
  requested_by   text NOT NULL CHECK (length(requested_by) BETWEEN 1 AND 120),
  finished_at    timestamptz,
  run_id         bigint REFERENCES jobs.run(id) ON DELETE SET NULL,
  photos_before  int CHECK (photos_before >= 0),
  photos_after   int CHECK (photos_after >= 0),
  error          text CHECK (length(error) <= 200),
  updated_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX listing_refresh_queue_ix ON jobs.listing_refresh (priority, requested_at) WHERE state = 'queued';
ALTER TABLE jobs.listing_refresh OWNER TO scout_owner;
COMMENT ON TABLE jobs.listing_refresh IS 'Detail refresh queue: one row for each listing. A queued row waits for a refresh run of realtyapi-redfin-refresh(-now).';
COMMENT ON COLUMN jobs.listing_refresh.listing_id IS 'Listing of the refresh.';
COMMENT ON COLUMN jobs.listing_refresh.state IS 'queued, done, error or skipped (the listing can no longer get a detail request).';
COMMENT ON COLUMN jobs.listing_refresh.reason IS 'Reason of the last request, for example no_detail, few_photos, stale, changed, watched.';
COMMENT ON COLUMN jobs.listing_refresh.mode IS 'on_demand (a person opened the listing), scheduled (daily or weekly) or backfill.';
COMMENT ON COLUMN jobs.listing_refresh.priority IS '0 on demand, 1 and 2 backfill, 3 daily watched set, 4 weekly few-photos set. The run takes the lowest number first.';
COMMENT ON COLUMN jobs.listing_refresh.requested_at IS 'Time of the last request. A listing gets at most one refresh in 24 hours.';
COMMENT ON COLUMN jobs.listing_refresh.requested_by IS 'Actor of the last request: user:<id>, schedule or backfill.';
COMMENT ON COLUMN jobs.listing_refresh.finished_at IS 'Time when the last refresh ended. Null while the row waits.';
COMMENT ON COLUMN jobs.listing_refresh.run_id IS 'Run that did the last refresh.';
COMMENT ON COLUMN jobs.listing_refresh.photos_before IS 'Live photos of the listing before the last refresh.';
COMMENT ON COLUMN jobs.listing_refresh.photos_after IS 'Live photos of the listing after the last refresh.';
COMMENT ON COLUMN jobs.listing_refresh.error IS 'Error code of the last refresh, for example http_404 or schema. No listing value.';
COMMENT ON COLUMN jobs.listing_refresh.updated_at IS 'Time of the last change of the row.';

-- The app queues on-demand rows and reads the state. The worker queues and runs the rest.
GRANT SELECT, INSERT, UPDATE ON jobs.listing_refresh TO scout_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON jobs.listing_refresh TO scout_worker;
GRANT SELECT ON jobs.listing_refresh TO scout_explorer;

INSERT INTO ops.setting (key, value, updated_by) VALUES
  ('listings.refresh',
   '{"on_demand": true, "min_photos": 10, "stale_days": 3, "min_gap_hours": 24, "watched_days": 2,
     "weekly_days": 7, "slow_days": 28, "run_max": 60, "now_run_max": 10, "daily_reserve": 100,
     "month_alert_credits": 15000, "month_stop_credits": 20000}'::jsonb,
   'migration:1380')
ON CONFLICT (key) DO NOTHING;

-- One-off backfill. Active, pending and coming-soon listings that can get a Redfin detail request and pass
-- the detail filter (listings.detail_filter: price band, not hidden, optional minimums):
--   priority 1: no detail row or no live photo. priority 2: 1 to 6 live photos.
-- The hourly bulk run sends them inside the daily room (about 450 credits each day at a limit of 600).
WITH f AS (
  SELECT coalesce((SELECT value FROM ops.setting WHERE key = 'listings.detail_filter'), '{}'::jsonb) AS v
)
INSERT INTO jobs.listing_refresh (listing_id, reason, mode, priority, requested_by)
SELECT l.id,
       CASE WHEN d.listing_id IS NULL THEN 'no_detail' WHEN p.n = 0 THEN 'no_photos' ELSE 'few_photos' END,
       'backfill',
       CASE WHEN d.listing_id IS NULL OR p.n = 0 THEN 1 ELSE 2 END,
       'backfill'
  FROM core.listing l
  CROSS JOIN f
  LEFT JOIN core.listing_detail d ON d.listing_id = l.id
  CROSS JOIN LATERAL (SELECT count(*) AS n FROM core.listing_photo ph
                       WHERE ph.listing_id = l.id AND ph.gone_at IS NULL) p
 WHERE l.status IN ('active', 'pending', 'coming_soon')
   AND l.hidden_at IS NULL AND l.in_band
   AND NOT l.is_builder_plan AND l.listing_kind IS DISTINCT FROM 'builder_plan'
   AND EXISTS (SELECT 1 FROM core.listing_external_id x
                WHERE x.listing_id = l.id AND x.scheme = 'redfin'
                  AND x.external_id ~ '^[0-9]{1,20}$' AND x.listing_ref ~ '^[0-9]{1,20}$')
   AND (f.v->>'min_sqft' IS NULL OR coalesce(l.sqft >= (f.v->>'min_sqft')::numeric, false))
   AND (f.v->>'min_beds' IS NULL OR coalesce(l.beds >= (f.v->>'min_beds')::numeric, false))
   AND (f.v->>'min_baths' IS NULL OR coalesce(l.baths >= (f.v->>'min_baths')::numeric, false))
   AND (d.listing_id IS NULL OR p.n <= 6)
ON CONFLICT (listing_id) DO NOTHING;

DO $$
BEGIN
  RAISE NOTICE '1380 listing refresh backfill: % listings with no detail or no photo, % with 1 to 6 photos.',
    (SELECT count(*) FROM jobs.listing_refresh WHERE mode = 'backfill' AND priority = 1),
    (SELECT count(*) FROM jobs.listing_refresh WHERE mode = 'backfill' AND priority = 2);
END $$;

INSERT INTO jobs.schedule (kind, provider_key, area_id, params, run_interval, enabled, next_due_at)
VALUES ('listings.detail_refresh', 'realtyapi-redfin', NULL, '{}', interval '1 hour', true,
        now() + interval '15 minutes')
ON CONFLICT (kind, area_id) DO NOTHING;

UPDATE jobs.provider SET daily_credit_limit = 600
 WHERE key = 'realtyapi-redfin' AND daily_credit_limit < 600;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
UPDATE jobs.provider SET daily_credit_limit = 300 WHERE key = 'realtyapi-redfin' AND daily_credit_limit = 600;
DELETE FROM jobs.schedule WHERE kind = 'listings.detail_refresh';
DELETE FROM ops.setting WHERE key = 'listings.refresh';
DROP TABLE jobs.listing_refresh;
RESET ROLE;

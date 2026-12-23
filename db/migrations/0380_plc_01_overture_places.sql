-- migrate:up
-- Work package PLC-01. Overture Maps places connector (proposal-data-first.md section 7.1,
-- subsystem-area-intel.md sections 5.3 (B1), 6.6 and 7.1).
--
-- This file does these steps:
-- 1. It adds the provider overture-s3: the host of the public Overture bucket only, class open_data,
--    a gap of 1 s and 200 requests or fewer each day. The provider is off after install.
--    The host serves only the Overture bucket (virtual-hosted style), so the row has no path prefix.
-- 2. It adds the source overture with the licences and the attribution text. The UI shows the text.
-- 3. It creates jobs.overture_load: one row for each region and release that the connector loaded.
--    The gone rule (a GERS id absent in 2 releases) reads the previous release of a region from it.
-- 4. It adds the weekly schedule places.overture. The schedule is off after install.
--    The connector loads a release once. A weekly run of a loaded release sends 1 request.
SET LOCAL ROLE scout_owner;

INSERT INTO jobs.provider (key, name, enabled, egress_class, hosts, path_prefixes, min_gap_ms,
                           daily_request_budget)
VALUES ('overture-s3', 'Overture Maps public bucket (places release files)', false, 'open_data',
        ARRAY['overturemaps-us-west-2.s3.us-west-2.amazonaws.com'], '{}', 1000, 200)
ON CONFLICT (key) DO NOTHING;

INSERT INTO core.source (slug, name, kind, provider_key, licence, attribution, terms_url, trust_rank)
VALUES ('overture', 'Overture Maps Places', 'file', 'overture-s3',
        'CDLA-Permissive-2.0, Apache-2.0 (Foursquare rows), CC0-1.0 (AllThePlaces rows)',
        'Overture Maps Foundation (overturemaps.org). Place data from Meta, Microsoft, Foursquare, AllThePlaces and others.',
        'https://docs.overturemaps.org/attribution/', 70)
ON CONFLICT (slug) DO NOTHING;

CREATE TABLE jobs.overture_load (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  region        text NOT NULL CHECK (region ~ '^[a-z][a-z0-9-]{0,31}$'),
  release       text NOT NULL CHECK (release ~ '^\d{4}-\d{2}-\d{2}\.\d{1,3}$'),
  release_date  date NOT NULL,
  release_seq   smallint NOT NULL CHECK (release_seq >= 0),
  run_id        bigint NOT NULL REFERENCES jobs.run(id),
  records       int NOT NULL CHECK (records >= 0),
  loaded_at     timestamptz NOT NULL DEFAULT now(),
  UNIQUE (region, release)
);
CREATE INDEX overture_load_order_ix ON jobs.overture_load (region, release_date DESC, release_seq DESC);
COMMENT ON TABLE jobs.overture_load IS 'Overture places releases that the connector loaded, one row for each region and release. The gone rule reads the previous release from it.';
COMMENT ON COLUMN jobs.overture_load.id IS 'Row id.';
COMMENT ON COLUMN jobs.overture_load.region IS 'Load region: utah, boise or a measurement box name.';
COMMENT ON COLUMN jobs.overture_load.release IS 'Overture release name, for example 2026-10-21.0.';
COMMENT ON COLUMN jobs.overture_load.release_date IS 'Date part of the release name. It sorts the releases.';
COMMENT ON COLUMN jobs.overture_load.release_seq IS 'Number after the dot of the release name. It sorts two releases of one day.';
COMMENT ON COLUMN jobs.overture_load.run_id IS 'Last run that loaded this release for the region (jobs.run).';
COMMENT ON COLUMN jobs.overture_load.records IS 'Count of records of the region in the release after the filters.';
COMMENT ON COLUMN jobs.overture_load.loaded_at IS 'Time of the last load.';

-- query_data cannot read this table. It is operations data, like jobs.run.
GRANT SELECT, INSERT, UPDATE ON jobs.overture_load TO scout_worker;
GRANT SELECT ON jobs.overture_load TO scout_app, scout_explorer;

INSERT INTO jobs.schedule (kind, provider_key, area_id, params, run_interval, enabled)
VALUES ('places.overture', 'overture-s3', NULL, '{}', interval '7 days', false)
ON CONFLICT (kind, area_id) DO NOTHING;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM jobs.schedule WHERE kind = 'places.overture' AND area_id IS NULL;
DROP TABLE jobs.overture_load;
DELETE FROM core.source s
 WHERE s.slug = 'overture'
   AND NOT EXISTS (SELECT 1 FROM raw.record r WHERE r.source_id = s.id)
   AND NOT EXISTS (SELECT 1 FROM core.place p WHERE p.source_id = s.id)
   AND NOT EXISTS (SELECT 1 FROM jobs.run j WHERE j.source_id = s.id);
DELETE FROM jobs.provider p
 WHERE p.key = 'overture-s3'
   AND NOT EXISTS (SELECT 1 FROM jobs.request_log l WHERE l.provider_key = p.key)
   AND NOT EXISTS (SELECT 1 FROM core.source s WHERE s.provider_key = p.key);
RESET ROLE;

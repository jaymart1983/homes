-- migrate:up
-- Work package L3. Egress allowlist, deny list, per-host gap and the request ledger
-- (PLAN.md sections 6.1 and 6.2, subsystem-listings.md sections 6.4 and 6.6,
-- subsystem-property-context.md section 7 and row PC-4).
--
-- This file does these steps:
-- 1. It replaces the egress classes of jobs.provider with the classes of PLAN.md section 6.1.
-- 2. It adds the outcome "sent" to jobs.request_log. The egress client writes a "sent" row before
--    the request leaves. After the response, it changes the row to the final outcome.
--    A request that left thus always has a ledger row, also after a crash.
-- 3. It creates jobs.egress_host: the next free send time of each host (the per-host gap).
-- 4. It adds the phase 1 provider rows: img-proxy-keep (class photo) and web-push (class push).
--    It sets the class of the RealtyAPI rows. Each provider stays off after install.
-- The code (scout/scout/egress/http.py) holds the deny list. No row in this file can change it.
SET LOCAL ROLE scout_owner;

-- 1. Egress classes -------------------------------------------------------------------------------

ALTER TABLE jobs.provider DROP CONSTRAINT IF EXISTS provider_egress_class_check;
ALTER TABLE jobs.provider
  ADD CONSTRAINT provider_egress_class_check CHECK (egress_class IN (
    'direct', 'licensed_api', 'open_data', 'photo', 'push', 'mail', 'unblocker_api', 'relay_only'));
COMMENT ON COLUMN jobs.provider.egress_class IS 'Egress class: licensed_api, open_data, photo, push, mail, unblocker_api, relay_only or direct (tests and generic rows). Only unblocker_api can carry a portal URL, and only in the request body. Class photo needs a signed URL (query values e and s).';
COMMENT ON COLUMN jobs.provider.hosts IS 'Allowed hosts. Each request goes to exactly one of these names (no subdomain match). The deny list in code always wins.';
COMMENT ON COLUMN jobs.provider.path_prefixes IS 'Allowed path prefixes. An empty list allows each path on the hosts. An entry "/p/" applies to each host of the row. An entry "host/p/" applies to that host only. A host with no matching entry is refused.';
COMMENT ON COLUMN jobs.provider.min_gap_ms IS 'Minimum gap between two requests to one host, in milliseconds. A Postgres advisory lock for each host makes the gap global for all worker processes.';

-- 2. Ledger outcome "sent" ---------------------------------------------------------------------------

ALTER TABLE jobs.request_log DROP CONSTRAINT IF EXISTS request_log_outcome_check;
ALTER TABLE jobs.request_log
  ADD CONSTRAINT request_log_outcome_check CHECK (outcome IN (
    'sent', 'ok', 'http_error', 'network_error', 'timeout', 'denied', 'budget', 'paused'));
COMMENT ON COLUMN jobs.request_log.outcome IS 'Result: sent (the request left, no result yet), ok, http_error, network_error, timeout, denied, budget or paused.';
COMMENT ON COLUMN jobs.request_log.at IS 'Time of the request. For a sent request: the planned send time after the per-host gap.';

-- The egress client changes the result columns of its own "sent" row after the response.
GRANT UPDATE (status_code, bytes, duration_ms, outcome) ON jobs.request_log TO scout_worker, scout_app;

-- 3. Per-host gap ----------------------------------------------------------------------------------

CREATE TABLE jobs.egress_host (
  host        text PRIMARY KEY CHECK (host = lower(host) AND length(host) BETWEEN 1 AND 253),
  next_at     timestamptz NOT NULL,
  updated_at  timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE jobs.egress_host IS 'Next free send time of each outbound host. The egress client reads and writes it under a Postgres advisory lock for the host.';
COMMENT ON COLUMN jobs.egress_host.host IS 'Target host name in lower case.';
COMMENT ON COLUMN jobs.egress_host.next_at IS 'The next request to this host must not start before this time.';
COMMENT ON COLUMN jobs.egress_host.updated_at IS 'Time of the last change.';

-- query_data cannot read this table. It is operations data, like jobs.provider.
GRANT SELECT, INSERT, UPDATE ON jobs.egress_host TO scout_worker, scout_app;
GRANT SELECT ON jobs.egress_host TO scout_explorer;

-- 4. Provider rows of phase 1 (PLAN.md section 6.1) ------------------------------------------------

UPDATE jobs.provider SET egress_class = 'licensed_api', updated_at = now()
 WHERE key = 'realtyapi-redfin' AND egress_class = 'direct';

-- Gap fill only. Off. subsystem-listings.md section 6.4.
INSERT INTO jobs.provider (key, name, egress_class, hosts, min_gap_ms)
VALUES ('realtyapi-realtor', 'RealtyAPI, Realtor endpoints (gap fill only)', 'licensed_api',
        ARRAY['realtor.realtyapi.io'], 2000)
ON CONFLICT (key) DO NOTHING;

-- keep fetches of the photo Worker (row L10b): signed proxy paths only, 1 request each second.
-- The Worker admin paths (/admin/...) are not in the list.
INSERT INTO jobs.provider (key, name, egress_class, hosts, path_prefixes, min_gap_ms)
VALUES ('img-proxy-keep', 'Photo Worker, keep fetches', 'photo', ARRAY['img.scoutguide.net'],
        ARRAY['/r/m/photo/', '/r/l/photo/'], 1000)
ON CONFLICT (key) DO NOTHING;

-- Web Push endpoints of Safari, Chrome and Firefox (row MOB-01).
INSERT INTO jobs.provider (key, name, egress_class, hosts, path_prefixes, min_gap_ms)
VALUES ('web-push', 'Web Push endpoints', 'push',
        ARRAY['web.push.apple.com', 'fcm.googleapis.com', 'updates.push.services.mozilla.com'],
        ARRAY['web.push.apple.com/', 'fcm.googleapis.com/fcm/send/', 'updates.push.services.mozilla.com/wpush/'],
        100)
ON CONFLICT (key) DO NOTHING;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM jobs.provider p
 WHERE p.key IN ('web-push', 'img-proxy-keep', 'realtyapi-realtor')
   AND NOT EXISTS (SELECT 1 FROM jobs.request_log l WHERE l.provider_key = p.key)
   AND NOT EXISTS (SELECT 1 FROM core.source s WHERE s.provider_key = p.key);
DROP TABLE jobs.egress_host;
REVOKE UPDATE (status_code, bytes, duration_ms, outcome) ON jobs.request_log FROM scout_worker, scout_app;
UPDATE jobs.request_log SET outcome = 'network_error' WHERE outcome = 'sent';
ALTER TABLE jobs.request_log DROP CONSTRAINT request_log_outcome_check;
ALTER TABLE jobs.request_log
  ADD CONSTRAINT request_log_outcome_check CHECK (outcome IN (
    'ok', 'http_error', 'network_error', 'timeout', 'denied', 'budget', 'paused'));
COMMENT ON COLUMN jobs.request_log.outcome IS 'Result: ok, http_error, network_error, timeout, denied, budget or paused.';
COMMENT ON COLUMN jobs.request_log.at IS 'Time of the request.';
UPDATE jobs.provider SET egress_class = 'direct'
 WHERE egress_class NOT IN ('direct', 'unblocker_api', 'relay_only');
ALTER TABLE jobs.provider DROP CONSTRAINT provider_egress_class_check;
ALTER TABLE jobs.provider
  ADD CONSTRAINT provider_egress_class_check CHECK (egress_class IN ('direct', 'unblocker_api', 'relay_only'));
COMMENT ON COLUMN jobs.provider.egress_class IS 'Egress class: direct, unblocker_api or relay_only.';
COMMENT ON COLUMN jobs.provider.hosts IS 'Allowed hosts. The deny list in code always wins.';
COMMENT ON COLUMN jobs.provider.path_prefixes IS 'Allowed path prefixes. An empty list allows each path on the hosts.';
COMMENT ON COLUMN jobs.provider.min_gap_ms IS 'Minimum gap between two requests to one host, in milliseconds.';
RESET ROLE;

-- migrate:up
-- Work package EVT-01. Event sources: Ticketmaster, NowPlayingUtah and the Census geocoder
-- (proposal-data-first.md section 7.3, research/events.md Verification, PLAN.md sections 5 and 6.1,
-- judge must_fix cost-safety and requirements).
--
-- This file does these steps. It creates no table.
-- 1. It adds three providers. Each provider is off after install.
--    - ticketmaster: host app.ticketmaster.com, path /discovery/v2/events, 120 requests or fewer each day.
--    - nowplayingutah: the feed host. It stays off until the Utah Cultural Alliance gives permission and
--      a client name. The pause reason says this.
--    - census-geocoder: host geocoding.geo.census.gov, one-line address path, 300 requests or fewer each day.
-- 2. It adds three sources. The Ticketmaster source records the terms clauses, storage_rule expire and
--    retention_days 30 (days after the event end).
-- 3. It adds four daily schedules. events.purge sends no request and is on after install.
--    The other three schedules are off after install.
-- 4. It adds two indexes for the event match and the venue match.
SET LOCAL ROLE scout_owner;

-- 1. Providers ------------------------------------------------------------------------------------

-- Gap 250 ms: the default quota permits 5 requests each second.
INSERT INTO jobs.provider (key, name, enabled, egress_class, hosts, path_prefixes, min_gap_ms,
                           daily_request_budget)
VALUES ('ticketmaster', 'Ticketmaster Discovery API', false, 'licensed_api',
        ARRAY['app.ticketmaster.com'], ARRAY['/discovery/v2/events'], 250, 120)
ON CONFLICT (key) DO NOTHING;

INSERT INTO jobs.provider (key, name, enabled, egress_class, hosts, path_prefixes, min_gap_ms,
                           daily_request_budget, pause_reason)
VALUES ('nowplayingutah', 'NowPlayingUtah iCal feed', false, 'open_data',
        ARRAY['nowplayingutah.com'], ARRAY['/wp-json/apollo/v1/calendar/subscribe/'], 60000, 2,
        'Off until the Utah Cultural Alliance gives permission and a client name (owner action 0.11, Q22).')
ON CONFLICT (key) DO NOTHING;

INSERT INTO jobs.provider (key, name, enabled, egress_class, hosts, path_prefixes, min_gap_ms,
                           daily_request_budget)
VALUES ('census-geocoder', 'U.S. Census Bureau geocoder', false, 'open_data',
        ARRAY['geocoding.geo.census.gov'], ARRAY['/geocoder/locations/onelineaddress'], 1000, 300)
ON CONFLICT (key) DO NOTHING;

-- 2. Sources --------------------------------------------------------------------------------------

INSERT INTO core.source (slug, name, kind, provider_key, licence, attribution, terms_url, storage_rule,
                         retention_days, trust_rank)
VALUES ('ticketmaster', 'Ticketmaster Discovery API', 'api', 'ticketmaster',
        'Ticketmaster Developer Terms of Use. Clause 1: the app must not store Event Content other than '
        || 'for reasonable periods. Scout deletes each event 30 days after its end. Clause 2: Ticketmaster '
        || 'can limit or block an app that makes a large number of calls not primarily in response to direct '
        || 'user actions. Scout sends 120 calls or fewer each day. Clause 3: no revenue from the API.',
        'Event data from Ticketmaster', 'https://developer.ticketmaster.com/support/terms-of-use/',
        'expire', 30, 55)
ON CONFLICT (slug) DO NOTHING;

INSERT INTO core.source (slug, name, kind, provider_key, licence, attribution, terms_url, trust_rank)
VALUES ('nowplayingutah', 'NowPlayingUtah (Utah Cultural Alliance) iCal feed', 'feed', 'nowplayingutah',
        'Public calendar subscription. A daily read needs the permission of the Utah Cultural Alliance.',
        'Event data from NowPlayingUtah.com', 'https://nowplayingutah.com/', 55)
ON CONFLICT (slug) DO NOTHING;

INSERT INTO core.source (slug, name, kind, provider_key, licence, attribution, terms_url, trust_rank)
VALUES ('census-geocoder', 'U.S. Census Bureau geocoder', 'api', 'census-geocoder',
        'Public domain (U.S. Government work)', 'U.S. Census Bureau geocoder',
        'https://geocoding.geo.census.gov/geocoder/Geocoding_Services_API.html', 60)
ON CONFLICT (slug) DO NOTHING;

-- 3. Schedules ------------------------------------------------------------------------------------

INSERT INTO jobs.schedule (kind, provider_key, area_id, params, run_interval, enabled)
VALUES ('events.ticketmaster', 'ticketmaster', NULL, '{"months": 6}', interval '1 day', false),
       ('events.nowplayingutah', 'nowplayingutah', NULL, '{}', interval '1 day', false),
       ('events.geocode', 'census-geocoder', NULL, '{}', interval '1 day', false),
       ('events.purge', NULL, NULL, '{}', interval '1 day', true)
ON CONFLICT (kind, area_id) DO NOTHING;

-- 4. Indexes --------------------------------------------------------------------------------------

-- The event match reads the events of one venue on one day.
CREATE INDEX event_venue_time_ix ON core.event (venue_place_id, starts_at) WHERE hidden_at IS NULL;
-- The venue match reads the source venue keys and the normalized addresses in core.place.tags.
CREATE INDEX place_venue_keys_gix ON core.place USING gin ((tags -> 'venue_keys'));
CREATE INDEX place_address_norms_gix ON core.place USING gin ((tags -> 'address_norms'));

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP INDEX core.place_address_norms_gix;
DROP INDEX core.place_venue_keys_gix;
DROP INDEX core.event_venue_time_ix;
DELETE FROM jobs.schedule
 WHERE kind IN ('events.ticketmaster', 'events.nowplayingutah', 'events.geocode', 'events.purge')
   AND area_id IS NULL;
DELETE FROM core.source s
 WHERE s.slug IN ('ticketmaster', 'nowplayingutah', 'census-geocoder')
   AND NOT EXISTS (SELECT 1 FROM raw.record r WHERE r.source_id = s.id)
   AND NOT EXISTS (SELECT 1 FROM core.event e WHERE e.source_id = s.id)
   AND NOT EXISTS (SELECT 1 FROM core.place p WHERE p.source_id = s.id)
   AND NOT EXISTS (SELECT 1 FROM jobs.run j WHERE j.source_id = s.id);
DELETE FROM jobs.provider p
 WHERE p.key IN ('ticketmaster', 'nowplayingutah', 'census-geocoder')
   AND NOT EXISTS (SELECT 1 FROM jobs.request_log l WHERE l.provider_key = p.key)
   AND NOT EXISTS (SELECT 1 FROM core.source s WHERE s.provider_key = p.key);
RESET ROLE;

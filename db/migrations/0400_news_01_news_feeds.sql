-- migrate:up
-- Work package NEWS-01. News feed (proposal-data-first.md sections 7.4 and 9.5, PLAN.md row NEWS-01).
--
-- This file does these steps:
-- 1. It creates core.news_feed: the publisher feed list. The admin edits it in the app.
--    A feed URL must be https on a host name. A portal host and news.google.com are refused.
--    16 enabled feeds or fewer (a trigger refuses more).
-- 2. It adds two triggers. They write the hosts and the path prefixes of the enabled feeds to the
--    provider row news-publishers. The egress client thus sends a request only to an enabled feed URL path.
-- 3. It adds the providers news-publishers (16 requests each day) and news-google (2 requests each day).
--    Both providers are off after install. The Google News provider has its own switch.
--    Together: 18 requests each day or fewer. The code also stops at 19 for both providers together.
-- 4. It adds the sources news-rss and news-google. Google News rows expire after 30 days.
-- 5. It adds the daily schedules news.publishers and news.google. Both are off after install.
-- 6. It adds a title key function and an index on core.news_item for the duplicate check of the sink.
-- 7. It adds six candidate publisher feeds. Each is off. The research did not verify the feed addresses.
--    The owner checks each address with the runbook scout/ops/runbooks/news-feeds.md before enabling it.
SET LOCAL ROLE scout_owner;

-- 1. Publisher feed list --------------------------------------------------------------------------

CREATE TABLE core.news_feed (
  id               smallint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name             text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 120),
  feed_url         text NOT NULL UNIQUE CHECK (
                     length(feed_url) <= 500
                     AND feed_url ~ '^https://[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+(/[^[:space:]#\\]*)?$'),
  host             text NOT NULL GENERATED ALWAYS AS (substring(feed_url FROM '^https://([^/?#]+)')) STORED,
  path             text NOT NULL GENERATED ALWAYS AS (
                     coalesce(nullif(substring(feed_url FROM '^https://[^/?#]+(/[^?#]*)'), ''), '/')) STORED,
  region           text NOT NULL CHECK (region IN ('utah', 'boise')),
  category         text NOT NULL DEFAULT 'local' CHECK (category IN (
                     'local', 'real_estate', 'development', 'government', 'transportation', 'business',
                     'community')),
  area_filter      boolean NOT NULL DEFAULT true,
  match_terms      text[] NOT NULL DEFAULT '{}' CHECK (cardinality(match_terms) <= 30),
  enabled          boolean NOT NULL DEFAULT false,
  note             text CHECK (length(note) <= 500),
  last_fetched_at  timestamptz,
  last_status      text CHECK (last_status IN (
                     'ok', 'http_error', 'redirect', 'network_error', 'denied', 'parse_error', 'skipped_limit')),
  last_http_status smallint,
  last_item_count  int CHECK (last_item_count >= 0),
  last_error       text CHECK (length(last_error) <= 500),
  created_at       timestamptz NOT NULL DEFAULT now(),
  created_by       text NOT NULL DEFAULT 'migration:news-01',
  updated_at       timestamptz NOT NULL DEFAULT now(),
  updated_by       text NOT NULL DEFAULT 'migration:news-01',
  -- The deny list in code (scout/scout/egress/deny.py) wins in each case. This check stops a wrong row early.
  CONSTRAINT news_feed_no_portal_host CHECK (
    substring(feed_url FROM '^https://([^/?#]+)') !~
      '(^|\.)(redfin\.com|zillow\.com|realtor\.com|homes\.com|trulia\.com|cdn-redfin\.com|rdcpix\.com|zillowstatic\.com|truliacdn\.com|move\.com|accela\.com)$'),
  CONSTRAINT news_feed_no_ip_host CHECK (feed_url !~ '^https://[0-9.]+(/|$)'),
  -- Google News is a separate provider with its own switch (proposal-data-first.md section 7.4).
  CONSTRAINT news_feed_no_google_news CHECK (substring(feed_url FROM '^https://([^/?#]+)') <> 'news.google.com')
);
CREATE INDEX news_feed_enabled_ix ON core.news_feed (region) WHERE enabled;
COMMENT ON TABLE core.news_feed IS 'Publisher RSS and Atom feeds of the news feed. The admin edits this list in the app. The worker reads each enabled feed one time each day (NEWS-01).';
COMMENT ON COLUMN core.news_feed.id IS 'Feed id.';
COMMENT ON COLUMN core.news_feed.name IS 'Publisher name. The feed tiles show it when the item has no publisher.';
COMMENT ON COLUMN core.news_feed.feed_url IS 'Feed URL: https, a host name in lower case, no port, no user name, no fragment.';
COMMENT ON COLUMN core.news_feed.host IS 'Host of the feed URL. PostgreSQL calculates it. The provider row news-publishers gets the hosts of the enabled feeds.';
COMMENT ON COLUMN core.news_feed.path IS 'Path of the feed URL. PostgreSQL calculates it. The provider row news-publishers gets it as a path prefix of the host.';
COMMENT ON COLUMN core.news_feed.region IS 'Region of the feed: utah or boise. A boise feed covers the Boise area only.';
COMMENT ON COLUMN core.news_feed.category IS 'Default category of the items: local, real_estate, development, government, transportation, business or community. A keyword rule can set a more exact category.';
COMMENT ON COLUMN core.news_feed.area_filter IS 'True: keep only items that name a place of the region (match_terms, or the default terms in code). A boise item always needs a Boise-area term.';
COMMENT ON COLUMN core.news_feed.match_terms IS 'Place terms for the area filter, for example Boise or Meridian. Empty means the default terms of the region in code.';
COMMENT ON COLUMN core.news_feed.enabled IS 'True if the worker reads the feed. Default: false. 16 enabled feeds or fewer.';
COMMENT ON COLUMN core.news_feed.note IS 'Note of the admin, for example the date of the address check.';
COMMENT ON COLUMN core.news_feed.last_fetched_at IS 'Time of the last read attempt.';
COMMENT ON COLUMN core.news_feed.last_status IS 'Result of the last read: ok, http_error, redirect, network_error, denied, parse_error or skipped_limit.';
COMMENT ON COLUMN core.news_feed.last_http_status IS 'HTTP status of the last read.';
COMMENT ON COLUMN core.news_feed.last_item_count IS 'Count of items in the last good read.';
COMMENT ON COLUMN core.news_feed.last_error IS 'Error text of the last read. For a redirect: the new address with no query string.';
COMMENT ON COLUMN core.news_feed.created_at IS 'Time when the row was created.';
COMMENT ON COLUMN core.news_feed.created_by IS 'Actor text of the creator, for example user:1.';
COMMENT ON COLUMN core.news_feed.updated_at IS 'Time of the last change by a person.';
COMMENT ON COLUMN core.news_feed.updated_by IS 'Actor text of the last change by a person.';

-- 2. Triggers -------------------------------------------------------------------------------------

-- Refuse a 17th enabled feed. A lock serializes the count, so two parallel changes cannot pass the limit.
CREATE FUNCTION core.news_feed_check_limit() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $fn$
DECLARE
  n int;
BEGIN
  IF NOT NEW.enabled THEN
    RETURN NEW;
  END IF;
  PERFORM pg_advisory_xact_lock(hashtext('core.news_feed.enabled'));
  SELECT count(*) INTO n FROM core.news_feed WHERE enabled AND id IS DISTINCT FROM NEW.id;
  IF n >= 16 THEN
    RAISE EXCEPTION 'The feed list has 16 enabled feeds. Disable a feed first.'
      USING ERRCODE = 'check_violation', HINT = 'news_feed_limit';
  END IF;
  RETURN NEW;
END $fn$;
COMMENT ON FUNCTION core.news_feed_check_limit() IS
  'Trigger function. Refuses more than 16 enabled publisher feeds, so a daily run stays below 20 requests (NEWS-01).';
REVOKE ALL ON FUNCTION core.news_feed_check_limit() FROM PUBLIC;

CREATE TRIGGER news_feed_limit BEFORE INSERT OR UPDATE OF enabled, feed_url ON core.news_feed
  FOR EACH ROW EXECUTE FUNCTION core.news_feed_check_limit();

-- Write the hosts and the path prefixes of the enabled feeds to the provider row.
-- The function runs as scout_owner, so the app role needs no other privilege for the sync.
CREATE FUNCTION core.news_feed_sync_provider() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $fn$
BEGIN
  UPDATE jobs.provider p
     SET hosts = s.hosts, path_prefixes = s.prefixes, updated_at = now()
    FROM (SELECT coalesce(array_agg(DISTINCT f.host ORDER BY f.host), '{}') AS hosts,
                 coalesce(array_agg(DISTINCT f.host || f.path ORDER BY f.host || f.path), '{}') AS prefixes
            FROM core.news_feed f WHERE f.enabled) s
   WHERE p.key = 'news-publishers'
     AND (p.hosts IS DISTINCT FROM s.hosts OR p.path_prefixes IS DISTINCT FROM s.prefixes);
  RETURN NULL;
END $fn$;
COMMENT ON FUNCTION core.news_feed_sync_provider() IS
  'Trigger function. Writes the hosts and the path prefixes of the enabled feeds to jobs.provider news-publishers (NEWS-01).';
REVOKE ALL ON FUNCTION core.news_feed_sync_provider() FROM PUBLIC;

CREATE TRIGGER news_feed_sync AFTER INSERT OR DELETE OR UPDATE OF enabled, feed_url ON core.news_feed
  FOR EACH STATEMENT EXECUTE FUNCTION core.news_feed_sync_provider();

GRANT SELECT, INSERT, DELETE ON core.news_feed TO scout_app;
GRANT UPDATE (name, feed_url, region, category, area_filter, match_terms, enabled, note, updated_at, updated_by)
  ON core.news_feed TO scout_app;
GRANT SELECT ON core.news_feed TO scout_worker, scout_explorer, scout_readonly;
GRANT UPDATE (last_fetched_at, last_status, last_http_status, last_item_count, last_error)
  ON core.news_feed TO scout_worker;

-- 3. Providers ------------------------------------------------------------------------------------

-- The hosts and the path prefixes come from the enabled feeds (trigger above). Empty hosts: no request.
INSERT INTO jobs.provider (key, name, enabled, egress_class, hosts, path_prefixes, min_gap_ms,
                           daily_request_budget)
VALUES ('news-publishers', 'Local publisher RSS feeds (news feed)', false, 'open_data', '{}', '{}', 2000, 16)
ON CONFLICT (key) DO NOTHING;

-- An automated read of Google News RSS can conflict with the terms of that site. Off after install.
INSERT INTO jobs.provider (key, name, enabled, egress_class, hosts, path_prefixes, min_gap_ms,
                           daily_request_budget)
VALUES ('news-google', 'Google News RSS search (news feed)', false, 'open_data', ARRAY['news.google.com'],
        ARRAY['/rss/search'], 5000, 2)
ON CONFLICT (key) DO NOTHING;

-- 4. Sources --------------------------------------------------------------------------------------

INSERT INTO core.source (slug, name, kind, provider_key, licence, attribution, trust_rank)
VALUES ('news-rss', 'Local publisher RSS feeds', 'feed', 'news-publishers',
        'Headline, summary and link only. The article stays on the publisher site.',
        'Each tile names its publisher.', 70)
ON CONFLICT (slug) DO NOTHING;

INSERT INTO core.source (slug, name, kind, provider_key, licence, attribution, terms_url, storage_rule,
                         retention_days, trust_rank)
VALUES ('news-google', 'Google News RSS search', 'feed', 'news-google',
        'Headline and link only. Rows expire after 30 days.', 'Google News', 'https://policies.google.com/terms',
        'expire', 30, 80)
ON CONFLICT (slug) DO NOTHING;

-- 5. Schedules ------------------------------------------------------------------------------------

INSERT INTO jobs.schedule (kind, provider_key, area_id, params, run_interval, enabled)
VALUES ('news.publishers', 'news-publishers', NULL, '{}', interval '1 day', false),
       ('news.google', 'news-google', NULL, '{}', interval '1 day', false)
ON CONFLICT (kind, area_id) DO NOTHING;

-- 6. Duplicate check of the sink --------------------------------------------------------------------

CREATE FUNCTION core.news_title_key(p_title text) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = pg_catalog AS $fn$
  SELECT left(btrim(regexp_replace(lower(p_title), '[^[:alnum:]]+', ' ', 'g')), 200)
$fn$;
COMMENT ON FUNCTION core.news_title_key(text) IS
  'Returns the compare key of a news title: lower case, letters and digits only. The news sink finds the same story from two sources with it (NEWS-01).';
REVOKE ALL ON FUNCTION core.news_title_key(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.news_title_key(text) TO scout_app, scout_worker, scout_explorer, scout_readonly;

CREATE INDEX news_item_title_key_ix ON core.news_item (region, core.news_title_key(title));

-- 7. Candidate publisher feeds (off) -----------------------------------------------------------------

INSERT INTO core.news_feed (name, feed_url, region, category, area_filter, note) VALUES
  ('Building Salt Lake', 'https://buildingsaltlake.com/feed/', 'utah', 'development', false,
   'Candidate. The address is not verified. Check it with the runbook before you enable it.'),
  ('Utah News Dispatch', 'https://utahnewsdispatch.com/feed/', 'utah', 'government', true,
   'Candidate. Statewide publisher, so the area filter is on. The address is not verified.'),
  ('The Salt Lake Tribune', 'https://www.sltrib.com/arc/outboundfeeds/rss/', 'utah', 'local', true,
   'Candidate. The address is not verified. Check it with the runbook before you enable it.'),
  ('Deseret News', 'https://www.deseret.com/arc/outboundfeeds/rss/', 'utah', 'local', true,
   'Candidate. Statewide publisher, so the area filter is on. The address is not verified.'),
  ('BoiseDev', 'https://boisedev.com/feed/', 'boise', 'development', true,
   'Candidate. The address is not verified. Check it with the runbook before you enable it.'),
  ('Idaho Capital Sun', 'https://idahocapitalsun.com/feed/', 'boise', 'government', true,
   'Candidate. Statewide publisher. The area filter keeps Boise-area items only. The address is not verified.')
ON CONFLICT (feed_url) DO NOTHING;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP INDEX core.news_item_title_key_ix;
DROP FUNCTION core.news_title_key(text);
DELETE FROM jobs.schedule WHERE kind IN ('news.publishers', 'news.google') AND area_id IS NULL;
DELETE FROM core.source s
 WHERE s.slug IN ('news-rss', 'news-google')
   AND NOT EXISTS (SELECT 1 FROM raw.record r WHERE r.source_id = s.id)
   AND NOT EXISTS (SELECT 1 FROM core.news_item n WHERE n.source_id = s.id)
   AND NOT EXISTS (SELECT 1 FROM jobs.run j WHERE j.source_id = s.id);
DROP TABLE core.news_feed;
DROP FUNCTION core.news_feed_sync_provider();
DROP FUNCTION core.news_feed_check_limit();
DELETE FROM jobs.provider p
 WHERE p.key IN ('news-publishers', 'news-google')
   AND NOT EXISTS (SELECT 1 FROM jobs.request_log l WHERE l.provider_key = p.key)
   AND NOT EXISTS (SELECT 1 FROM core.source s WHERE s.provider_key = p.key);
RESET ROLE;

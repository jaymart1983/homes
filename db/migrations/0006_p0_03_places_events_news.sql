-- migrate:up
-- Work package P0-03. Places, events and news (proposal-data-first.md section 3.5,
-- subsystem-area-intel.md section 6.6, PLAN.md section 4.2).
-- core.place.status is a generated column from the status votes (work package AI-1 tests the 7 cases).
-- AI-1 adds the other area-intel tables.
SET LOCAL ROLE scout_owner;

CREATE TABLE core.place_category (
  key          text PRIMARY KEY CHECK (key ~ '^[a-z][a-z0-9_]{0,31}$'),
  label        text NOT NULL,
  layer_group  text NOT NULL CHECK (layer_group IN ('daily_life', 'outdoors', 'events')),
  icon         text NOT NULL,
  sort         smallint NOT NULL DEFAULT 100
);
COMMENT ON TABLE core.place_category IS 'Controlled list of place categories.';
COMMENT ON COLUMN core.place_category.key IS 'Category key, for example restaurant or campground.';
COMMENT ON COLUMN core.place_category.label IS 'Display label.';
COMMENT ON COLUMN core.place_category.layer_group IS 'Map layer group: daily_life, outdoors or events.';
COMMENT ON COLUMN core.place_category.icon IS 'Icon key of the map style.';
COMMENT ON COLUMN core.place_category.sort IS 'Sort order in lists. A low number comes first.';

INSERT INTO core.place_category (key, label, layer_group, icon, sort) VALUES
  ('restaurant',    'Restaurant',    'daily_life', 'restaurant',    10),
  ('fast_food',     'Fast food',     'daily_life', 'fastfood',      15),
  ('coffee',        'Coffee shop',   'daily_life', 'coffee',        20),
  ('bar',           'Bar',           'daily_life', 'bar',           30),
  ('wine_bar',      'Wine bar',      'daily_life', 'wine',          35),
  ('brewery',       'Brewery',       'daily_life', 'brewery',       40),
  ('winery',        'Winery',        'daily_life', 'winery',        45),
  ('distillery',    'Distillery',    'daily_life', 'distillery',    50),
  ('grocery',       'Grocery',       'daily_life', 'grocery',       60),
  ('shopping',      'Shopping',      'daily_life', 'shopping',      70),
  ('entertainment', 'Entertainment', 'daily_life', 'entertainment', 80),
  ('park',          'Park',          'outdoors',   'park',          90),
  ('campground',    'Campground',    'outdoors',   'campground',   100),
  ('venue',         'Event venue',   'events',     'venue',        110),
  ('other',         'Other',         'daily_life', 'place',        200);

CREATE TABLE core.place (
  id                   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  category             text NOT NULL REFERENCES core.place_category(key),
  name                 text NOT NULL,
  alt_names            text[] NOT NULL DEFAULT '{}',
  geom                 geography(Point, 4326),
  address_line         text,
  city                 text,
  state                char(2),
  postal_code          text,
  city_area_id         int REFERENCES core.area(id),
  phone                text,
  website              text CHECK (website ~ '^https?://'),
  opening_hours        text,
  cuisine              text[] NOT NULL DEFAULT '{}',
  tags                 jsonb NOT NULL DEFAULT '{}',
  confidence           real CHECK (confidence BETWEEN 0 AND 1),
  google_place_id      text,
  alcohol_licence      text,
  age_21_only          boolean,
  food_order_required  boolean,
  status_overture      text CHECK (status_overture IN ('open', 'permanently_closed', 'temporarily_closed', 'gone')),
  status_overture_src  text,
  status_overture_at   date,
  status_osm           text CHECK (status_osm IN ('open', 'closed')),
  status_osm_at        date,
  fsq_date_closed      date,
  status_user          text CHECK (status_user IN ('open', 'closed')),
  status_user_by       text,
  status_user_at       timestamptz,
  status               text NOT NULL GENERATED ALWAYS AS (
    CASE
      WHEN status_user IS NOT NULL                    THEN status_user
      WHEN status_osm = 'closed'                      THEN 'closed'
      WHEN fsq_date_closed IS NOT NULL                THEN 'closed'
      WHEN status_overture = 'permanently_closed'     THEN 'closed'
      WHEN status_overture IN ('open', 'temporarily_closed')
           OR status_osm = 'open'                     THEN 'open'
      ELSE 'unknown'
    END) STORED,
  brand                text,
  rule_area_id         int REFERENCES core.area(id),
  duplicate_of         bigint REFERENCES core.place(id),
  geom_m               geometry(Point, 5070) GENERATED ALWAYS AS (ST_Transform(geom::geometry, 5070)) STORED,
  review_state         text NOT NULL DEFAULT 'accepted' CHECK (review_state IN ('unreviewed', 'accepted')),
  CHECK ((status_user IS NULL) = (status_user_by IS NULL)),
  CHECK (duplicate_of IS DISTINCT FROM id)
);
SELECT ops.add_provenance_columns('core.place');
CREATE INDEX place_geom_gix      ON core.place USING gist (geom);
CREATE INDEX place_geom_m_gix    ON core.place USING gist (geom_m);
CREATE INDEX place_name_trgm     ON core.place USING gin (name gin_trgm_ops);
CREATE INDEX place_cat_status_ix ON core.place (category, status);
COMMENT ON TABLE core.place IS 'Places: restaurants, coffee shops, bars, breweries, wineries, shopping, parks, campgrounds, venues and other places.';
COMMENT ON COLUMN core.place.id IS 'Place id.';
COMMENT ON COLUMN core.place.category IS 'Category (core.place_category). A manual category from a person or the AI is a locked field.';
COMMENT ON COLUMN core.place.name IS 'Name.';
COMMENT ON COLUMN core.place.alt_names IS 'Other names of the place.';
COMMENT ON COLUMN core.place.geom IS 'Location (WGS 84). Null only while a geocode job is pending.';
COMMENT ON COLUMN core.place.address_line IS 'Street address line.';
COMMENT ON COLUMN core.place.city IS 'City name.';
COMMENT ON COLUMN core.place.state IS 'Two-letter state code.';
COMMENT ON COLUMN core.place.postal_code IS 'ZIP code.';
COMMENT ON COLUMN core.place.city_area_id IS 'City area that contains the point.';
COMMENT ON COLUMN core.place.phone IS 'Phone number.';
COMMENT ON COLUMN core.place.website IS 'Website URL.';
COMMENT ON COLUMN core.place.opening_hours IS 'Opening hours in OpenStreetMap syntax.';
COMMENT ON COLUMN core.place.cuisine IS 'Cuisine values.';
COMMENT ON COLUMN core.place.tags IS 'Other source tags as JSON.';
COMMENT ON COLUMN core.place.confidence IS 'Source confidence from 0 to 1.';
COMMENT ON COLUMN core.place.google_place_id IS 'Google place id. Google permits storage of the id only.';
COMMENT ON COLUMN core.place.alcohol_licence IS 'Utah alcohol licence type.';
COMMENT ON COLUMN core.place.age_21_only IS 'True if only persons aged 21 or more can enter.';
COMMENT ON COLUMN core.place.food_order_required IS 'True if a guest must order food with alcohol.';
COMMENT ON COLUMN core.place.status_overture IS 'Status vote of Overture: open, permanently_closed, temporarily_closed or gone.';
COMMENT ON COLUMN core.place.status_overture_src IS 'Overture dataset that set the status vote.';
COMMENT ON COLUMN core.place.status_overture_at IS 'Date of the Overture status vote.';
COMMENT ON COLUMN core.place.status_osm IS 'Status vote of OpenStreetMap: open or closed.';
COMMENT ON COLUMN core.place.status_osm_at IS 'OSM edit time or check_date of the vote.';
COMMENT ON COLUMN core.place.fsq_date_closed IS 'Foursquare closed date. Only when Foursquare is loaded.';
COMMENT ON COLUMN core.place.status_user IS 'Status vote of a person or an accepted AI submission: open or closed. It wins over each other vote.';
COMMENT ON COLUMN core.place.status_user_by IS 'Actor text of the person status vote.';
COMMENT ON COLUMN core.place.status_user_at IS 'Time of the person status vote.';
COMMENT ON COLUMN core.place.status IS 'Open status: open, closed or unknown. PostgreSQL calculates it from the votes (subsystem-area-intel.md 6.6).';
COMMENT ON COLUMN core.place.brand IS 'Brand name. Null means not a chain.';
COMMENT ON COLUMN core.place.rule_area_id IS 'Rule area that contains the point. Null outside all rule areas. Such a place is not in a cluster.';
COMMENT ON COLUMN core.place.duplicate_of IS 'Kept place of a duplicate pair. The duplicate merge also sets hidden_at on this row.';
COMMENT ON COLUMN core.place.geom_m IS 'Location in meters (EPSG 5070) for the cluster rule. PostgreSQL calculates it from geom.';
COMMENT ON COLUMN core.place.review_state IS 'unreviewed for a row that the parser added, accepted for other rows. An unreviewed place is not in a cluster.';

CREATE TABLE core.event (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  title           text NOT NULL,
  category        text NOT NULL DEFAULT 'other' CHECK (category IN ('music', 'sports', 'theatre', 'arts', 'festival', 'market', 'family', 'community', 'other')),
  starts_at       timestamptz NOT NULL,
  ends_at         timestamptz,
  all_day         boolean NOT NULL DEFAULT false,
  tz              text NOT NULL DEFAULT 'America/Denver',
  venue_place_id  bigint REFERENCES core.place(id),
  venue_text      text,
  geom            geography(Point, 4326),
  city_area_id    int REFERENCES core.area(id),
  url             text CHECK (url ~ '^https?://'),
  ticket_urls     text[] NOT NULL DEFAULT '{}',
  image_url       text CHECK (image_url ~ '^https://'),
  description     text,
  series_key      text,
  status          text NOT NULL DEFAULT 'scheduled' CHECK (status IN ('scheduled', 'cancelled', 'postponed')),
  review_state    text NOT NULL DEFAULT 'accepted' CHECK (review_state IN ('unreviewed', 'accepted')),
  CHECK (ends_at IS NULL OR ends_at >= starts_at)
);
SELECT ops.add_provenance_columns('core.event');
CREATE INDEX event_geom_gix ON core.event USING gist (geom);
CREATE INDEX event_time_ix  ON core.event (starts_at);
COMMENT ON TABLE core.event IS 'Events. One row can have raw records from more than one source.';
COMMENT ON COLUMN core.event.id IS 'Event id.';
COMMENT ON COLUMN core.event.title IS 'Title.';
COMMENT ON COLUMN core.event.category IS 'Category: music, sports, theatre, arts, festival, market, family, community or other.';
COMMENT ON COLUMN core.event.starts_at IS 'Start time.';
COMMENT ON COLUMN core.event.ends_at IS 'End time.';
COMMENT ON COLUMN core.event.all_day IS 'True for an event with no start time of day.';
COMMENT ON COLUMN core.event.tz IS 'Time zone of the event.';
COMMENT ON COLUMN core.event.venue_place_id IS 'Venue place (core.place).';
COMMENT ON COLUMN core.event.venue_text IS 'Venue text of the source.';
COMMENT ON COLUMN core.event.geom IS 'Location (WGS 84).';
COMMENT ON COLUMN core.event.city_area_id IS 'City area that contains the point.';
COMMENT ON COLUMN core.event.url IS 'Event page URL. Untrusted text from the source.';
COMMENT ON COLUMN core.event.ticket_urls IS 'Ticket URLs.';
COMMENT ON COLUMN core.event.image_url IS 'Image URL of the source. Never a portal image.';
COMMENT ON COLUMN core.event.description IS 'Description. Untrusted text from the source. The AI treats it as data.';
COMMENT ON COLUMN core.event.series_key IS 'Key that repeated occurrences share. They share one map pin.';
COMMENT ON COLUMN core.event.status IS 'Status: scheduled, cancelled or postponed.';
COMMENT ON COLUMN core.event.review_state IS 'unreviewed for a row that the parser added, accepted for other rows.';

CREATE TABLE core.news_item (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  url           text NOT NULL CHECK (url ~ '^https?://'),
  url_hash      bytea NOT NULL UNIQUE,
  title         text NOT NULL,
  publisher     text,
  summary       text,
  image_url     text CHECK (image_url ~ '^https://'),
  category      text,
  published_at  timestamptz,
  region        text NOT NULL CHECK (region IN ('utah', 'boise'))
);
SELECT ops.add_provenance_columns('core.news_item');
CREATE INDEX news_item_published_ix ON core.news_item (region, published_at DESC);
COMMENT ON TABLE core.news_item IS 'News items for the feed.';
COMMENT ON COLUMN core.news_item.id IS 'News item id.';
COMMENT ON COLUMN core.news_item.url IS 'Article URL.';
COMMENT ON COLUMN core.news_item.url_hash IS 'SHA-256 of the normalized URL.';
COMMENT ON COLUMN core.news_item.title IS 'Title.';
COMMENT ON COLUMN core.news_item.publisher IS 'Publisher name.';
COMMENT ON COLUMN core.news_item.summary IS 'Summary. Untrusted text from the source. The AI treats it as data.';
COMMENT ON COLUMN core.news_item.image_url IS 'Image URL of the publisher.';
COMMENT ON COLUMN core.news_item.category IS 'Category of the item.';
COMMENT ON COLUMN core.news_item.published_at IS 'Publish time.';
COMMENT ON COLUMN core.news_item.region IS 'Region: utah or boise.';

GRANT SELECT ON core.place_category TO scout_app, scout_worker, scout_explorer, scout_readonly;
GRANT INSERT, UPDATE ON core.place_category TO scout_app, scout_explorer;

GRANT SELECT, INSERT, UPDATE ON core.place, core.event, core.news_item TO scout_app, scout_explorer;
GRANT SELECT, INSERT, UPDATE, DELETE ON core.place, core.event, core.news_item TO scout_worker;
GRANT SELECT ON core.place, core.event, core.news_item TO scout_readonly;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TABLE core.news_item, core.event, core.place, core.place_category;
RESET ROLE;

-- migrate:up
-- Work package P0-03. Base listing tables (proposal-data-first.md section 3.5).
-- Work package L1 adds the other listing tables and columns (subsystem-listings.md section 4.2,
-- core.listing.in_band and core.listing.price_known).
SET LOCAL ROLE scout_owner;

CREATE TABLE core.listing (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  address_line     text NOT NULL,
  unit             text,
  city             text,
  state            char(2),
  postal_code      text,
  county           text,
  address_key      text NOT NULL,
  geom             geography(Point, 4326) NOT NULL,
  city_area_id     int REFERENCES core.area(id),
  zip_area_id      int REFERENCES core.area(id),
  status           text NOT NULL CHECK (status IN ('active', 'pending', 'off_market', 'sold', 'unknown')),
  status_detail    text,
  list_price       int CHECK (list_price >= 0),
  list_date        date,
  off_market_date  date,
  beds             smallint CHECK (beds >= 0),
  baths            numeric(3,1) CHECK (baths >= 0),
  sqft             int CHECK (sqft >= 0),
  lot_sqft         int CHECK (lot_sqft >= 0),
  year_built       smallint,
  property_type    text CHECK (property_type IN ('single_family', 'condo', 'townhouse', 'multi_family', 'manufactured', 'land', 'other')),
  hoa_fee_monthly  int CHECK (hoa_fee_monthly >= 0),
  mls_name         text,
  mls_number       text,
  listing_agent    text,
  listing_office   text,
  open_house_at    timestamptz,
  miss_count       smallint NOT NULL DEFAULT 0
);
SELECT ops.add_provenance_columns('core.listing');
CREATE INDEX listing_geom_gix   ON core.listing USING gist (geom);
CREATE INDEX listing_address_ix ON core.listing (address_key);
CREATE INDEX listing_active_ix  ON core.listing (city_area_id, list_price) WHERE status = 'active' AND hidden_at IS NULL;
COMMENT ON TABLE core.listing IS 'One row for each home that is or was for sale. A relisted home keeps its row. The history is in core.listing_event.';
COMMENT ON COLUMN core.listing.id IS 'Listing id.';
COMMENT ON COLUMN core.listing.address_line IS 'Street address line.';
COMMENT ON COLUMN core.listing.unit IS 'Unit number.';
COMMENT ON COLUMN core.listing.city IS 'City name from the source. Display text only. The area comes from the polygon.';
COMMENT ON COLUMN core.listing.state IS 'Two-letter state code.';
COMMENT ON COLUMN core.listing.postal_code IS 'ZIP code.';
COMMENT ON COLUMN core.listing.county IS 'County name.';
COMMENT ON COLUMN core.listing.address_key IS 'Normalized street, unit and ZIP. Two sources match on this key and a distance of 30 m or less.';
COMMENT ON COLUMN core.listing.geom IS 'Location of the home (WGS 84).';
COMMENT ON COLUMN core.listing.city_area_id IS 'City area that contains the point.';
COMMENT ON COLUMN core.listing.zip_area_id IS 'ZIP area that contains the point.';
COMMENT ON COLUMN core.listing.status IS 'Status: active, pending, off_market, sold or unknown.';
COMMENT ON COLUMN core.listing.status_detail IS 'Status words of the source.';
COMMENT ON COLUMN core.listing.list_price IS 'List price in USD. Null if the source gives no price or hides it.';
COMMENT ON COLUMN core.listing.list_date IS 'Date when the home was listed. Days on market is calculated from this date.';
COMMENT ON COLUMN core.listing.off_market_date IS 'Date when the home went off the market.';
COMMENT ON COLUMN core.listing.beds IS 'Bedrooms.';
COMMENT ON COLUMN core.listing.baths IS 'Bathrooms.';
COMMENT ON COLUMN core.listing.sqft IS 'Living area in square feet.';
COMMENT ON COLUMN core.listing.lot_sqft IS 'Lot size in square feet.';
COMMENT ON COLUMN core.listing.year_built IS 'Year built.';
COMMENT ON COLUMN core.listing.property_type IS 'Property type: single_family, condo, townhouse, multi_family, manufactured, land or other.';
COMMENT ON COLUMN core.listing.hoa_fee_monthly IS 'HOA fee each month in USD. Null means not given, not 0.';
COMMENT ON COLUMN core.listing.mls_name IS 'Name of the MLS.';
COMMENT ON COLUMN core.listing.mls_number IS 'MLS number.';
COMMENT ON COLUMN core.listing.listing_agent IS 'Listing agent name.';
COMMENT ON COLUMN core.listing.listing_office IS 'Listing office name.';
COMMENT ON COLUMN core.listing.open_house_at IS 'Start of the next open house.';
COMMENT ON COLUMN core.listing.miss_count IS 'Complete pulls in sequence with no row from the source. Two misses set off_market.';

CREATE TABLE core.listing_event (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  listing_id    bigint NOT NULL REFERENCES core.listing(id) ON DELETE CASCADE,
  at            timestamptz NOT NULL,
  kind          text NOT NULL CHECK (kind IN ('listed', 'price_change', 'status_change', 'off_market', 'relisted', 'sold', 'open_house', 'alert')),
  price         int CHECK (price >= 0),
  status        text,
  detail        jsonb,
  source_id     smallint NOT NULL REFERENCES core.source(id),
  run_id        bigint REFERENCES jobs.run(id),
  raw_record_id bigint REFERENCES raw.record(id)
);
CREATE INDEX listing_event_listing_ix ON core.listing_event (listing_id, at);
COMMENT ON TABLE core.listing_event IS 'Listing history. A row exists only for a change: listed, price change, status change, off market, relisted, sold, open house or alert.';
COMMENT ON COLUMN core.listing_event.id IS 'Event id.';
COMMENT ON COLUMN core.listing_event.listing_id IS 'Listing of the event.';
COMMENT ON COLUMN core.listing_event.at IS 'Time of the event.';
COMMENT ON COLUMN core.listing_event.kind IS 'Event kind.';
COMMENT ON COLUMN core.listing_event.price IS 'Price after the event, in USD.';
COMMENT ON COLUMN core.listing_event.status IS 'Status after the event.';
COMMENT ON COLUMN core.listing_event.detail IS 'Other values of the event as JSON.';
COMMENT ON COLUMN core.listing_event.source_id IS 'Source of the event.';
COMMENT ON COLUMN core.listing_event.run_id IS 'Run that wrote the event.';
COMMENT ON COLUMN core.listing_event.raw_record_id IS 'Raw record that supplied the event.';

GRANT SELECT, INSERT, UPDATE ON core.listing, core.listing_event TO scout_app, scout_explorer;
GRANT SELECT, INSERT, UPDATE, DELETE ON core.listing, core.listing_event TO scout_worker;
GRANT SELECT ON core.listing, core.listing_event TO scout_readonly;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TABLE core.listing_event, core.listing;
RESET ROLE;

-- migrate:up
-- Work package L1. Listing schema additions (subsystem-listings.md section 4.2 and 4.7,
-- PLAN.md section 13.2 row L1 with the delta core.listing.in_band and core.listing.price_known).
-- This file creates core.listing_external_id, core.listing_photo, core.listing_detail and jobs.search_part.
-- It adds columns to core.listing and adds the status coming_soon. It changes no existing column type.
SET LOCAL ROLE scout_owner;

-- Columns on core.listing --------------------------------------------------------------------------

ALTER TABLE core.listing
  ADD COLUMN is_builder_plan boolean  NOT NULL DEFAULT false,
  ADD COLUMN listing_kind    text     CHECK (listing_kind IN ('mls', 'builder_plan', 'fsbo', 'other')),
  ADD COLUMN photo_count     smallint NOT NULL DEFAULT 0 CHECK (photo_count >= 0),
  ADD COLUMN detail_state    text     NOT NULL DEFAULT 'none'
             CHECK (detail_state IN ('none', 'queued', 'done', 'skipped', 'error')),
  -- The price band of the owner is 225,000 to 1,200,000 USD (OWNER-DECISIONS.md, Listings).
  -- The normalize step sets in_band. A row with no known price is in the band.
  ADD COLUMN in_band         boolean  NOT NULL DEFAULT true,
  -- The database calculates price_known. A writer cannot set a value that disagrees with list_price.
  ADD COLUMN price_known     boolean  GENERATED ALWAYS AS (list_price IS NOT NULL) STORED;

-- Only a row with a known price can be outside the band.
ALTER TABLE core.listing
  ADD CONSTRAINT listing_in_band_needs_price CHECK (in_band OR list_price IS NOT NULL);

-- A builder plan row has the kind builder_plan.
ALTER TABLE core.listing
  ADD CONSTRAINT listing_builder_plan_kind CHECK (NOT is_builder_plan OR listing_kind = 'builder_plan');

-- Extend the controlled status list by the value coming_soon.
ALTER TABLE core.listing DROP CONSTRAINT listing_status_check;
ALTER TABLE core.listing
  ADD CONSTRAINT listing_status_check
  CHECK (status IN ('active', 'coming_soon', 'pending', 'off_market', 'sold', 'unknown'));

-- Rows that exist before this migration get in_band from the band rule.
UPDATE core.listing
   SET in_band = (list_price IS NULL OR list_price BETWEEN 225000 AND 1200000)
 WHERE in_band IS DISTINCT FROM (list_price IS NULL OR list_price BETWEEN 225000 AND 1200000);

-- The default map reads in-band rows that are not hidden.
CREATE INDEX listing_map_ix ON core.listing USING gist (geom) WHERE in_band AND hidden_at IS NULL;

COMMENT ON COLUMN core.listing.status IS 'Status: active, coming_soon, pending, off_market, sold or unknown.';
COMMENT ON COLUMN core.listing.is_builder_plan IS 'True if the row is a builder floor plan or a ready-to-build plan, not a built home.';
COMMENT ON COLUMN core.listing.listing_kind IS 'Listing kind: mls, builder_plan, fsbo or other. Null if the source gives no kind.';
COMMENT ON COLUMN core.listing.photo_count IS 'Count of photos in the last search result of the source.';
COMMENT ON COLUMN core.listing.detail_state IS 'State of the detail request: none, queued, done, skipped or error.';
COMMENT ON COLUMN core.listing.in_band IS 'True if the price is in the owner price band (225,000 to 1,200,000 USD) or the price is not known. The default map hides false rows.';
COMMENT ON COLUMN core.listing.price_known IS 'True if list_price has a value. False if the source gives no price or hides it. The database calculates this column.';

-- External ids ---------------------------------------------------------------------------------------

CREATE TABLE core.listing_external_id (
  scheme       text   NOT NULL CHECK (scheme IN ('redfin', 'realtor', 'mls')),
  external_id  text   NOT NULL CHECK (external_id <> ''),
  listing_id   bigint NOT NULL REFERENCES core.listing(id) ON DELETE CASCADE,
  listing_ref  text,
  portal_path  text   CHECK (portal_path IS NULL OR portal_path ~ '^/'),
  PRIMARY KEY (scheme, external_id)
);
CREATE INDEX listing_external_id_listing_ix ON core.listing_external_id (listing_id);
COMMENT ON TABLE core.listing_external_id IS 'Portal ids of a listing. One id scheme for each portal. RealtyAPI, HasData and a project collector write the same redfin ids.';
COMMENT ON COLUMN core.listing_external_id.scheme IS 'Id scheme: redfin, realtor or mls. The scheme names the portal, not the vendor.';
COMMENT ON COLUMN core.listing_external_id.external_id IS 'Id in the scheme. redfin: the propertyId. mls: <mls name>:<mls number>.';
COMMENT ON COLUMN core.listing_external_id.listing_id IS 'Listing that has this id.';
COMMENT ON COLUMN core.listing_external_id.listing_ref IS 'Redfin listingId. The detail request needs it. A new value for the same propertyId is a relist.';
COMMENT ON COLUMN core.listing_external_id.portal_path IS 'Portal path of the listing, for example /UT/Salt-Lake-City/.../home/91726399. A path only. The server never fetches it.';

-- Photos ---------------------------------------------------------------------------------------------

CREATE TABLE core.listing_photo (
  listing_id  bigint   NOT NULL REFERENCES core.listing(id) ON DELETE CASCADE,
  seq         smallint NOT NULL CHECK (seq >= 0),
  -- Only Redfin photo URLs (subsystem-listings.md section 4.4). Other hosts cannot go through the image proxy.
  url_medium  text     NOT NULL CHECK (url_medium ~ '^https://ssl\.cdn-redfin\.com/photo/'),
  url_large   text     CHECK (url_large IS NULL OR url_large ~ '^https://ssl\.cdn-redfin\.com/photo/'),
  gone_at     timestamptz,
  PRIMARY KEY (listing_id, seq)
);
SELECT ops.add_provenance_columns('core.listing_photo');
COMMENT ON TABLE core.listing_photo IS 'Photo URLs of a listing. The app shows a photo only through the image proxy. The server never downloads a photo.';
COMMENT ON COLUMN core.listing_photo.listing_id IS 'Listing of the photo.';
COMMENT ON COLUMN core.listing_photo.seq IS 'Position of the photo. 0 is the cover photo.';
COMMENT ON COLUMN core.listing_photo.url_medium IS 'Source URL of the medium photo. The UI never uses it directly. The explorer shows it as plain text only.';
COMMENT ON COLUMN core.listing_photo.url_large IS 'Source URL of the large photo. Same rules as url_medium.';
COMMENT ON COLUMN core.listing_photo.gone_at IS 'Time when the source stopped listing this photo. A complete run sets it. The row stays.';

-- Details --------------------------------------------------------------------------------------------

CREATE TABLE core.listing_detail (
  listing_id          bigint PRIMARY KEY REFERENCES core.listing(id) ON DELETE CASCADE,
  description         text,
  parcel_apn          text,
  stories             smallint CHECK (stories >= 0),
  year_renovated      smallint,
  tax_history         jsonb CHECK (tax_history IS NULL OR jsonb_typeof(tax_history) = 'array'),
  insurance_estimate  int CHECK (insurance_estimate >= 0),
  property_tax_rate   numeric(6,4) CHECK (property_tax_rate >= 0),
  schools             jsonb CHECK (schools IS NULL OR jsonb_typeof(schools) = 'array'),
  amenities           jsonb,
  walk_score          jsonb,
  mls_source_name     text,
  mls_disclaimer      text,
  fetched_at          timestamptz NOT NULL,
  raw_record_id       bigint REFERENCES raw.record(id)
);
SELECT ops.add_provenance_columns('core.listing_detail');
COMMENT ON TABLE core.listing_detail IS 'Detail data of a listing. One row for each listing that had a detail request.';
COMMENT ON COLUMN core.listing_detail.listing_id IS 'Listing of the detail data.';
COMMENT ON COLUMN core.listing_detail.description IS 'Marketing remarks of the listing, joined.';
COMMENT ON COLUMN core.listing_detail.parcel_apn IS 'Parcel number (APN) from the public records.';
COMMENT ON COLUMN core.listing_detail.stories IS 'Number of stories.';
COMMENT ON COLUMN core.listing_detail.year_renovated IS 'Year of the last renovation.';
COMMENT ON COLUMN core.listing_detail.tax_history IS 'Tax history as a JSON list: year, taxes_due, land_value, improvement_value.';
COMMENT ON COLUMN core.listing_detail.insurance_estimate IS 'Home insurance estimate in USD each year. Redfin estimate. The method is not published.';
COMMENT ON COLUMN core.listing_detail.property_tax_rate IS 'Property tax rate from the source.';
COMMENT ON COLUMN core.listing_detail.schools IS 'Schools that serve the home as a JSON list: name, grades, rating, distance_mi.';
COMMENT ON COLUMN core.listing_detail.amenities IS 'MLS amenity groups as key-value lists.';
COMMENT ON COLUMN core.listing_detail.walk_score IS 'Walk score data of the source.';
COMMENT ON COLUMN core.listing_detail.mls_source_name IS 'Name of the MLS that supplied the listing.';
COMMENT ON COLUMN core.listing_detail.mls_disclaimer IS 'MLS disclaimer text. The UI shows it with the detail data.';
COMMENT ON COLUMN core.listing_detail.fetched_at IS 'Time of the detail request.';
COMMENT ON COLUMN core.listing_detail.raw_record_id IS 'Raw record of the detail response (external_id redfin:<propertyId>:detail).';

-- Search parts ---------------------------------------------------------------------------------------

CREATE TABLE jobs.search_part (
  id            int     GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  provider_key  text    NOT NULL REFERENCES jobs.provider(key),
  area_id       int     NOT NULL REFERENCES core.area(id),
  kind          text    NOT NULL CHECK (kind IN ('polygon', 'location')),
  query         jsonb   NOT NULL,
  last_rows     int     CHECK (last_rows >= 0),
  enabled       boolean NOT NULL DEFAULT true
);
CREATE INDEX search_part_provider_ix ON jobs.search_part (provider_key, area_id) WHERE enabled;
COMMENT ON TABLE jobs.search_part IS 'Search parts of a listing provider. Each part is one request that returns fewer than 1,000 rows.';
COMMENT ON COLUMN jobs.search_part.id IS 'Search part id.';
COMMENT ON COLUMN jobs.search_part.provider_key IS 'Provider of the search, for example realtyapi-redfin.';
COMMENT ON COLUMN jobs.search_part.area_id IS 'Collection area of the part, for example Salt Lake County, Lehi or Ada County.';
COMMENT ON COLUMN jobs.search_part.kind IS 'Part kind: polygon or location.';
COMMENT ON COLUMN jobs.search_part.query IS 'Query of the part: a polygon ring (longitude first) or a locationName.';
COMMENT ON COLUMN jobs.search_part.last_rows IS 'Row count of the last complete run of the part.';
COMMENT ON COLUMN jobs.search_part.enabled IS 'True if the collector runs the part.';

-- Grants ---------------------------------------------------------------------------------------------
-- scout_readonly (query_data) reads core.listing_detail only. It does not read core.listing_photo or
-- core.listing_external_id, because they hold portal image URLs and portal paths (E-8).
-- scout_readonly reads no jobs table other than jobs.run and jobs.provider_usage (PLAN.md section 4.1).

GRANT SELECT, INSERT, UPDATE ON core.listing_external_id, core.listing_photo, core.listing_detail
  TO scout_app, scout_explorer;
GRANT SELECT, INSERT, UPDATE, DELETE ON core.listing_external_id, core.listing_photo, core.listing_detail
  TO scout_worker;
GRANT SELECT ON core.listing_detail TO scout_readonly;

GRANT SELECT, INSERT, UPDATE ON jobs.search_part TO scout_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON jobs.search_part TO scout_worker;
GRANT SELECT ON jobs.search_part TO scout_explorer;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TABLE jobs.search_part, core.listing_detail, core.listing_photo, core.listing_external_id;
DROP INDEX core.listing_map_ix;
-- A coming_soon row cannot keep its status after the down step. It becomes unknown.
UPDATE core.listing SET status = 'unknown' WHERE status = 'coming_soon';
ALTER TABLE core.listing DROP CONSTRAINT listing_status_check;
ALTER TABLE core.listing
  ADD CONSTRAINT listing_status_check
  CHECK (status IN ('active', 'pending', 'off_market', 'sold', 'unknown'));
ALTER TABLE core.listing
  DROP CONSTRAINT listing_builder_plan_kind,
  DROP CONSTRAINT listing_in_band_needs_price,
  DROP COLUMN price_known,
  DROP COLUMN in_band,
  DROP COLUMN detail_state,
  DROP COLUMN photo_count,
  DROP COLUMN listing_kind,
  DROP COLUMN is_builder_plan;
COMMENT ON COLUMN core.listing.status IS 'Status: active, pending, off_market, sold or unknown.';
RESET ROLE;

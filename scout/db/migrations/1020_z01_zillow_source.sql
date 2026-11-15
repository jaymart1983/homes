-- migrate:up
-- Work package Z-01. Zillow as a second listing source (OWNER-DECISIONS.md, Listings, item
-- "Zillow as a second source", and research/zillow-vs-redfin.md).
--
-- This file does these steps:
-- 1. It adds the provider row realtyapi-zillow (off) and the source row realtyapi-zillow.
-- 2. It adds the id scheme 'zillow' to core.listing_external_id (the zpid).
-- 3. It adds the listing kinds auction, bank_owned and new_construction to core.listing.
-- 4. It creates core.listing_source_price: the price of each source for a listing.
-- 5. It creates core.listing_zillow: the state of each Zillow row (zpid), with or without a listing.
-- 6. It adds an index on core.listing.postal_code for the address match.
-- Redfin stays the main source. Each provider stays off after install.
SET LOCAL ROLE scout_owner;

-- 1. Provider and source --------------------------------------------------------------------------

-- Daily For Sale sweep through RealtyAPI. About 40 credits each day (owner decision).
-- One request costs 1 credit. The limits below stop a run that goes wrong. The owner can lower them.
INSERT INTO jobs.provider (key, name, egress_class, hosts, path_prefixes, min_gap_ms,
                           credits_per_request, daily_credit_limit, monthly_request_limit,
                           alert_target_credits)
VALUES ('realtyapi-zillow', 'RealtyAPI, Zillow search (second listing source)', 'licensed_api',
        ARRAY['zillow.realtyapi.io'], ARRAY['/search/byaddress'], 2000,
        1, 120, 2500, 1500)
ON CONFLICT (key) DO NOTHING;

INSERT INTO core.source (slug, name, kind, provider_key, attribution, trust_rank)
VALUES ('realtyapi-zillow', 'RealtyAPI, Zillow search', 'api', 'realtyapi-zillow',
        'Listing data from Zillow through RealtyAPI', 60)
ON CONFLICT (slug) DO NOTHING;

-- 2. The id scheme zillow ---------------------------------------------------------------------------

ALTER TABLE core.listing_external_id DROP CONSTRAINT listing_external_id_scheme_check;
ALTER TABLE core.listing_external_id
  ADD CONSTRAINT listing_external_id_scheme_check CHECK (scheme IN ('redfin', 'realtor', 'mls', 'zillow'));
COMMENT ON COLUMN core.listing_external_id.scheme IS 'Id scheme: redfin, realtor, mls or zillow. The scheme names the portal, not the vendor.';
COMMENT ON COLUMN core.listing_external_id.external_id IS 'Id in the scheme. redfin: the propertyId. zillow: the zpid. mls: <mls name>:<mls number>.';
COMMENT ON COLUMN core.listing_external_id.portal_path IS 'Portal path of the listing, for example /UT/Salt-Lake-City/.../home/91726399 or /homedetails/<zpid>_zpid/. A path only. The server never fetches it.';

-- 3. Listing kinds of the Zillow rows ---------------------------------------------------------------

ALTER TABLE core.listing DROP CONSTRAINT listing_listing_kind_check;
ALTER TABLE core.listing
  ADD CONSTRAINT listing_listing_kind_check
  CHECK (listing_kind IN ('mls', 'builder_plan', 'fsbo', 'auction', 'bank_owned', 'new_construction', 'other'));
COMMENT ON COLUMN core.listing.listing_kind IS 'Listing kind: mls (agent listing), builder_plan, fsbo, auction, bank_owned, new_construction (built builder spec home) or other. Null if the source gives no kind.';

-- 4. Price of each source ---------------------------------------------------------------------------

CREATE TABLE core.listing_source_price (
  listing_id         bigint      NOT NULL REFERENCES core.listing(id) ON DELETE CASCADE,
  source_id          smallint    NOT NULL REFERENCES core.source(id),
  price              int         CHECK (price >= 0),
  price_changed_at   timestamptz,
  price_observed_at  timestamptz,
  listed_at          timestamptz,
  is_active          boolean     NOT NULL,
  first_seen_at      timestamptz NOT NULL DEFAULT now(),
  last_seen_at       timestamptz NOT NULL DEFAULT now(),
  last_run_id        bigint      REFERENCES jobs.run(id),
  raw_record_id      bigint      REFERENCES raw.record(id),
  PRIMARY KEY (listing_id, source_id)
);
CREATE INDEX listing_source_price_source_ix ON core.listing_source_price (source_id);
COMMENT ON TABLE core.listing_source_price IS 'The last list price of each source for a listing. core.listing.list_price shows the newer price (owner decision: keep the price of each source, show the newer one).';
COMMENT ON COLUMN core.listing_source_price.listing_id IS 'Listing of the price.';
COMMENT ON COLUMN core.listing_source_price.source_id IS 'Source of the price (core.source).';
COMMENT ON COLUMN core.listing_source_price.price IS 'List price of the source in USD. Null if the source gives no price.';
COMMENT ON COLUMN core.listing_source_price.price_changed_at IS 'Time of the last price change that the source states. Null if the source states no time.';
COMMENT ON COLUMN core.listing_source_price.price_observed_at IS 'Time when Scout saw this source change the price. Null on the first sighting.';
COMMENT ON COLUMN core.listing_source_price.listed_at IS 'Listing time that the source states.';
COMMENT ON COLUMN core.listing_source_price.is_active IS 'True if the source shows the listing as for sale. Only active prices can be shown.';
COMMENT ON COLUMN core.listing_source_price.first_seen_at IS 'Time when Scout first saw a price of this source for the listing.';
COMMENT ON COLUMN core.listing_source_price.last_seen_at IS 'Time of the last sighting in the source.';
COMMENT ON COLUMN core.listing_source_price.last_run_id IS 'Last run that saw the price (jobs.run).';
COMMENT ON COLUMN core.listing_source_price.raw_record_id IS 'Raw record that supplied the price.';

-- 5. Zillow rows ------------------------------------------------------------------------------------

CREATE TABLE core.listing_zillow (
  zpid              text        PRIMARY KEY CHECK (zpid ~ '^[0-9]{1,12}$'),
  listing_id        bigint      REFERENCES core.listing(id) ON DELETE SET NULL,
  area_id           int         REFERENCES core.area(id),
  match_method      text        NOT NULL CHECK (match_method IN ('address', 'point', 'loose', 'created', 'none')),
  match_distance_m  real        CHECK (match_distance_m >= 0),
  subtype           text        NOT NULL
                    CHECK (subtype IN ('agent', 'fsbo', 'auction', 'bank_owned', 'new_construction', 'builder_plan')),
  listing_status    text        NOT NULL CHECK (listing_status ~ '^[A-Za-z_]{1,40}$'),
  marketing_status  text        NOT NULL CHECK (marketing_status ~ '^[A-Za-z_]{1,40}$'),
  price             int         CHECK (price >= 0),
  skip_reason       text        CHECK (skip_reason IN ('off_market', 'builder_plan', 'out_of_band', 'outside_area', 'no_point')),
  first_seen_at     timestamptz NOT NULL DEFAULT now(),
  last_seen_at      timestamptz NOT NULL DEFAULT now(),
  last_run_id       bigint      REFERENCES jobs.run(id),
  raw_record_id     bigint      REFERENCES raw.record(id),
  CHECK ((listing_id IS NULL) = (match_method = 'none')),
  CHECK (listing_id IS NULL OR skip_reason IS NULL)
);
CREATE INDEX listing_zillow_listing_ix ON core.listing_zillow (listing_id) WHERE listing_id IS NOT NULL;
CREATE INDEX listing_zillow_area_ix ON core.listing_zillow (area_id, last_run_id);
COMMENT ON TABLE core.listing_zillow IS 'One row for each Zillow row (zpid) of the daily For Sale sweep: the match to a listing, the subtype and the Zillow status.';
COMMENT ON COLUMN core.listing_zillow.zpid IS 'Zillow property id.';
COMMENT ON COLUMN core.listing_zillow.listing_id IS 'Listing of the row. Null if the row has no listing (see skip_reason).';
COMMENT ON COLUMN core.listing_zillow.area_id IS 'Collection area that contains the point of the row. Null if no collection area contains it.';
COMMENT ON COLUMN core.listing_zillow.match_method IS 'How the row got its listing: address (street and ZIP), point (less than 40 m), loose (house number and ZIP), created (Zillow-only listing) or none.';
COMMENT ON COLUMN core.listing_zillow.match_distance_m IS 'Distance from the Zillow point to the listing point, in meters.';
COMMENT ON COLUMN core.listing_zillow.subtype IS 'Zillow subtype: agent, fsbo, auction, bank_owned, new_construction (builder spec home) or builder_plan.';
COMMENT ON COLUMN core.listing_zillow.listing_status IS 'Zillow listing status, for example forSale or preForeclosure.';
COMMENT ON COLUMN core.listing_zillow.marketing_status IS 'Zillow marketing status: active or offMarket. An offMarket row is never shown as active.';
COMMENT ON COLUMN core.listing_zillow.price IS 'Last Zillow list price in USD. Null if Zillow gives no price.';
COMMENT ON COLUMN core.listing_zillow.skip_reason IS 'Why the row has no listing: off_market, builder_plan, out_of_band, outside_area or no_point. Null if the row has a listing.';
COMMENT ON COLUMN core.listing_zillow.first_seen_at IS 'Time when Scout first saw the row.';
COMMENT ON COLUMN core.listing_zillow.last_seen_at IS 'Time of the last sighting in a sweep or an import.';
COMMENT ON COLUMN core.listing_zillow.last_run_id IS 'Last run that saw the row (jobs.run). The reconcile step of the Zillow-only listings reads it.';
COMMENT ON COLUMN core.listing_zillow.raw_record_id IS 'Raw record of the row (external_id zillow:<zpid>).';

-- 6. Address match index ----------------------------------------------------------------------------

CREATE INDEX listing_postal_code_ix ON core.listing (postal_code);

-- Grants ---------------------------------------------------------------------------------------------
-- scout_readonly (query_data) reads core.listing_source_price. It does not read core.listing_zillow,
-- because a zpid gives a portal link, like core.listing_external_id.

GRANT SELECT ON core.listing_source_price, core.listing_zillow TO scout_app, scout_explorer;
GRANT SELECT, INSERT, UPDATE, DELETE ON core.listing_source_price, core.listing_zillow TO scout_worker;
GRANT SELECT ON core.listing_source_price TO scout_readonly;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP INDEX core.listing_postal_code_ix;
DROP TABLE core.listing_zillow, core.listing_source_price;
-- Rows with a new kind cannot keep it after the down step. They become other.
UPDATE core.listing SET listing_kind = 'other'
 WHERE listing_kind IN ('auction', 'bank_owned', 'new_construction');
ALTER TABLE core.listing DROP CONSTRAINT listing_listing_kind_check;
ALTER TABLE core.listing
  ADD CONSTRAINT listing_listing_kind_check CHECK (listing_kind IN ('mls', 'builder_plan', 'fsbo', 'other'));
COMMENT ON COLUMN core.listing.listing_kind IS 'Listing kind: mls, builder_plan, fsbo or other. Null if the source gives no kind.';
DELETE FROM core.listing_external_id WHERE scheme = 'zillow';
ALTER TABLE core.listing_external_id DROP CONSTRAINT listing_external_id_scheme_check;
ALTER TABLE core.listing_external_id
  ADD CONSTRAINT listing_external_id_scheme_check CHECK (scheme IN ('redfin', 'realtor', 'mls'));
COMMENT ON COLUMN core.listing_external_id.scheme IS 'Id scheme: redfin, realtor or mls. The scheme names the portal, not the vendor.';
COMMENT ON COLUMN core.listing_external_id.external_id IS 'Id in the scheme. redfin: the propertyId. mls: <mls name>:<mls number>.';
COMMENT ON COLUMN core.listing_external_id.portal_path IS 'Portal path of the listing, for example /UT/Salt-Lake-City/.../home/91726399. A path only. The server never fetches it.';
DELETE FROM jobs.search_part WHERE provider_key = 'realtyapi-zillow';
-- A row of another table can refer to the source or the provider (raw records, runs, events, usage).
-- Then the down step keeps the source row and the provider row.
DO $$
BEGIN
  DELETE FROM core.source WHERE slug = 'realtyapi-zillow';
  DELETE FROM jobs.provider WHERE key = 'realtyapi-zillow';
EXCEPTION WHEN foreign_key_violation THEN
  RAISE NOTICE 'Rows refer to the source or the provider realtyapi-zillow. The down step keeps both rows.';
END $$;
RESET ROLE;

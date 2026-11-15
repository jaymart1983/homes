-- migrate:up
-- Work package PC-1. Schema for parcels, tax and the insurance estimate
-- (subsystem-property-context.md sections 5.2, 6.2, 6.3 and 6.4, PLAN.md sections 4.1 and 4.2).
-- This file creates the schema ref and these tables:
--   ref.tax_rate, ref.tax_rule, ref.insurance_param, ref.insurance_band, ref.flood_policy_cost,
--   core.parcel, core.tax_history, core.listing_context, core.insurance_estimate, core.insurance_quote.
-- The seed scout/db/seeds/property_context.sql fills the ref tables from scout/data/.
-- AI-1 adds the geometry and lot columns to core.parcel (subsystem-area-intel.md section 6.3).
-- AI-1 owns core.city_link. That table replaces core.permit_portal, so this file does not create core.permit_portal.
SET LOCAL ROLE scout_owner;

-- Schema ref ------------------------------------------------------------------------------------------

CREATE SCHEMA ref AUTHORIZATION scout_owner;
COMMENT ON SCHEMA ref IS 'Reference values that a person or a yearly loader sets: tax rates, tax rules and insurance model constants.';
REVOKE ALL ON SCHEMA ref FROM PUBLIC;
-- The explorer can view ref. query_data can read ref. Only the worker loader and the seed write it.
GRANT USAGE ON SCHEMA ref TO scout_app, scout_worker, scout_explorer, scout_readonly;

CREATE TABLE ref.tax_rate (
  state              text     NOT NULL CHECK (state IN ('UT', 'ID')),
  county_fips        text     NOT NULL CHECK (county_fips ~ '^[0-9]{5}$'),
  year               smallint NOT NULL CHECK (year BETWEEN 2000 AND 2100),
  district_code      text     NOT NULL CHECK (district_code ~ '^[A-Z0-9-]{1,32}$'),
  district_code_raw  text     NOT NULL,
  rate               numeric(12,10) NOT NULL CHECK (rate >= 0 AND rate < 0.1),
  source_url         text     NOT NULL CHECK (source_url ~ '^https://'),
  loaded_at          timestamptz NOT NULL DEFAULT now(),
  loaded_by          text     NOT NULL,
  PRIMARY KEY (state, county_fips, year, district_code)
);
COMMENT ON TABLE ref.tax_rate IS 'Tax rate of each tax area (Utah) or tax code area (Idaho) for one year. PC-11 loads the state files one time each year.';
COMMENT ON COLUMN ref.tax_rate.state IS 'State code: UT or ID.';
COMMENT ON COLUMN ref.tax_rate.county_fips IS 'County FIPS code, for example 49049 (Utah County) or 16001 (Ada County).';
COMMENT ON COLUMN ref.tax_rate.year IS 'Tax year of the rate.';
COMMENT ON COLUMN ref.tax_rate.district_code IS 'Normalized tax area or TCA code. The format map of PC-11 gives this value. The parcel join uses it.';
COMMENT ON COLUMN ref.tax_rate.district_code_raw IS 'Tax area or TCA code as the state file gives it.';
COMMENT ON COLUMN ref.tax_rate.rate IS 'Total tax rate as a fraction of the taxable value, for example 0.009611. Not a percent.';
COMMENT ON COLUMN ref.tax_rate.source_url IS 'URL of the state file or page that gave the rate.';
COMMENT ON COLUMN ref.tax_rate.loaded_at IS 'Load time.';
COMMENT ON COLUMN ref.tax_rate.loaded_by IS 'Actor text of the loader, for example connector:tax_rates or user:<id>.';

CREATE TABLE ref.tax_rule (
  state                      text     NOT NULL CHECK (state IN ('UT', 'ID')),
  year                       smallint NOT NULL CHECK (year BETWEEN 2000 AND 2100),
  residential_taxable_share  numeric(5,4) CHECK (residential_taxable_share > 0 AND residential_taxable_share <= 1),
  exemption_percent          numeric(5,4) CHECK (exemption_percent > 0 AND exemption_percent <= 1),
  exemption_cap              int      CHECK (exemption_cap > 0),
  exemption_land_acres       numeric(6,2) CHECK (exemption_land_acres > 0),
  verified                   boolean  NOT NULL DEFAULT false,
  verified_on                date,
  source_url                 text     NOT NULL CHECK (source_url ~ '^https://'),
  note                       text,
  loaded_at                  timestamptz NOT NULL DEFAULT now(),
  loaded_by                  text     NOT NULL,
  PRIMARY KEY (state, year),
  -- Utah taxes a share of the market value of a primary residence.
  CHECK (state <> 'UT' OR residential_taxable_share IS NOT NULL),
  -- Idaho subtracts a homeowner exemption with a percent and a cap.
  CHECK (state <> 'ID' OR (exemption_percent IS NOT NULL AND exemption_cap IS NOT NULL)),
  CHECK (NOT verified OR verified_on IS NOT NULL)
);
COMMENT ON TABLE ref.tax_rule IS 'Primary-residence tax rule of each state and year (subsystem-property-context.md 5.4). The new-owner tax estimate uses it.';
COMMENT ON COLUMN ref.tax_rule.state IS 'State code: UT or ID.';
COMMENT ON COLUMN ref.tax_rule.year IS 'Tax year of the rule.';
COMMENT ON COLUMN ref.tax_rule.residential_taxable_share IS 'Utah: taxed share of the market value of a primary residence (0.55). Null in Idaho.';
COMMENT ON COLUMN ref.tax_rule.exemption_percent IS 'Idaho: homeowner exemption as a share of the eligible value (0.50). Null in Utah.';
COMMENT ON COLUMN ref.tax_rule.exemption_cap IS 'Idaho: maximum homeowner exemption in USD. Null in Utah.';
COMMENT ON COLUMN ref.tax_rule.exemption_land_acres IS 'Idaho: land area in acres that is eligible with the home. Null in Utah.';
COMMENT ON COLUMN ref.tax_rule.verified IS 'True if a person or PC-11 checked the values for this year on the state page.';
COMMENT ON COLUMN ref.tax_rule.verified_on IS 'Date of the check. Null if the values are not verified.';
COMMENT ON COLUMN ref.tax_rule.source_url IS 'URL of the state page for the rule.';
COMMENT ON COLUMN ref.tax_rule.note IS 'Note about the source or the check.';
COMMENT ON COLUMN ref.tax_rule.loaded_at IS 'Load time.';
COMMENT ON COLUMN ref.tax_rule.loaded_by IS 'Actor text of the loader, for example seed:property_context.';

CREATE TABLE ref.insurance_param (
  version     text    NOT NULL CHECK (version ~ '^[0-9]{4}\.[0-9]+$'),
  key         text    NOT NULL CHECK (key ~ '^[a-z][a-z0-9_]{0,63}$'),
  value       numeric NOT NULL,
  unit        text    NOT NULL,
  basis       text    NOT NULL CHECK (basis IN ('source', 'estimate', 'design_value')),
  source_url  text    CHECK (source_url ~ '^https://'),
  note        text,
  loaded_at   timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (version, key),
  CHECK (basis <> 'source' OR source_url IS NOT NULL)
);
COMMENT ON TABLE ref.insurance_param IS 'Constants of the insurance estimate model for each model version (subsystem-property-context.md 6.2 and 6.3).';
COMMENT ON COLUMN ref.insurance_param.version IS 'Model constant version, for example 2026.1. core.insurance_estimate.method_version names it.';
COMMENT ON COLUMN ref.insurance_param.key IS 'Constant key, for example ut_taylorsville_brick_median.';
COMMENT ON COLUMN ref.insurance_param.value IS 'Constant value in the unit of the row.';
COMMENT ON COLUMN ref.insurance_param.unit IS 'Unit, for example USD/year, USD/sqft, factor or USD.';
COMMENT ON COLUMN ref.insurance_param.basis IS 'Basis: source (a published value), estimate (no data) or design_value (a value that the design selects).';
COMMENT ON COLUMN ref.insurance_param.source_url IS 'URL of the source. Required when the basis is source.';
COMMENT ON COLUMN ref.insurance_param.note IS 'Note about the value, its scenario or its limits.';
COMMENT ON COLUMN ref.insurance_param.loaded_at IS 'Load time.';

CREATE TABLE ref.insurance_band (
  version              text     NOT NULL CHECK (version ~ '^[0-9]{4}\.[0-9]+$'),
  state                text     NOT NULL CHECK (state IN ('UT', 'ID')),
  policy_form          text     NOT NULL CHECK (policy_form IN ('HO-3')),
  data_year            smallint NOT NULL CHECK (data_year BETWEEN 2000 AND 2100),
  band_low_usd         int      NOT NULL CHECK (band_low_usd >= 0),
  band_high_usd        int      CHECK (band_high_usd > band_low_usd),
  anchor_usd           int      CHECK (anchor_usd > 0),
  avg_premium_usd      int      NOT NULL CHECK (avg_premium_usd > 0),
  exposure             numeric(12,1) NOT NULL CHECK (exposure > 0),
  in_research          boolean  NOT NULL,
  source_table         text     NOT NULL,
  source_page_printed  smallint NOT NULL CHECK (source_page_printed > 0),
  source_page_pdf      smallint NOT NULL CHECK (source_page_pdf > 0),
  source_url           text     NOT NULL CHECK (source_url ~ '^https://'),
  loaded_at            timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (version, state, policy_form, band_low_usd),
  -- A band with a high bound has an anchor at its midpoint. The open top band has a design anchor.
  CHECK (anchor_usd IS NULL OR anchor_usd >= band_low_usd)
);
COMMENT ON TABLE ref.insurance_band IS 'NAIC average premium for each state and dwelling coverage band (NAIC homeowners report, Table 4). The curve N(C, state) of the model uses it.';
COMMENT ON COLUMN ref.insurance_band.version IS 'Model constant version (ref.insurance_param.version).';
COMMENT ON COLUMN ref.insurance_band.state IS 'State code: UT or ID.';
COMMENT ON COLUMN ref.insurance_band.policy_form IS 'Policy form. Only HO-3.';
COMMENT ON COLUMN ref.insurance_band.data_year IS 'Data year of the NAIC report, for example 2023.';
COMMENT ON COLUMN ref.insurance_band.band_low_usd IS 'Lowest dwelling coverage of the band in USD. 0 for the band "149,999 and under".';
COMMENT ON COLUMN ref.insurance_band.band_high_usd IS 'Highest dwelling coverage of the band in USD, for example 274999. Null for the open top band.';
COMMENT ON COLUMN ref.insurance_band.anchor_usd IS 'x value of the curve anchor in USD: the band midpoint, or the design value 1,250,000 for the open top band. Null if the band gives no anchor.';
COMMENT ON COLUMN ref.insurance_band.avg_premium_usd IS 'NAIC average premium in USD each year (premium divided by exposure).';
COMMENT ON COLUMN ref.insurance_band.exposure IS 'NAIC exposure of the band in house-years. A small value means a less reliable average.';
COMMENT ON COLUMN ref.insurance_band.in_research IS 'True if research/home-insurance.md section 5.1 lists the band. False for a band that PC-1 added from the report.';
COMMENT ON COLUMN ref.insurance_band.source_table IS 'Table of the report, for example Table 4.';
COMMENT ON COLUMN ref.insurance_band.source_page_printed IS 'Page number that is printed on the report page.';
COMMENT ON COLUMN ref.insurance_band.source_page_pdf IS 'Page number in the PDF file.';
COMMENT ON COLUMN ref.insurance_band.source_url IS 'URL of the report.';
COMMENT ON COLUMN ref.insurance_band.loaded_at IS 'Load time.';

CREATE TABLE ref.flood_policy_cost (
  version                    text     NOT NULL CHECK (version ~ '^[0-9]{4}\.[0-9]+$'),
  county_fips                text     NOT NULL CHECK (county_fips ~ '^[0-9]{5}$'),
  zone_group                 text     NOT NULL CHECK (zone_group IN ('A', 'XBC')),
  policies                   int      NOT NULL CHECK (policies > 0),
  cost_p25_usd               int      NOT NULL CHECK (cost_p25_usd > 0),
  cost_median_usd            int      NOT NULL,
  cost_p75_usd               int      NOT NULL,
  median_building_coverage   int      CHECK (median_building_coverage > 0),
  period_start               date     NOT NULL,
  period_end                 date     NOT NULL,
  source_url                 text     NOT NULL CHECK (source_url ~ '^https://'),
  note                       text,
  loaded_at                  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (version, county_fips, zone_group),
  CHECK (cost_p25_usd <= cost_median_usd AND cost_median_usd <= cost_p75_usd),
  CHECK (period_end >= period_start)
);
COMMENT ON TABLE ref.flood_policy_cost IS 'OpenFEMA NFIP policy cost quartiles for each county and zone group. The flood line uses them when no floodInfo result exists.';
COMMENT ON COLUMN ref.flood_policy_cost.version IS 'Model constant version (ref.insurance_param.version).';
COMMENT ON COLUMN ref.flood_policy_cost.county_fips IS 'County FIPS code: 49035, 49049 or 16001.';
COMMENT ON COLUMN ref.flood_policy_cost.zone_group IS 'Flood zone group: A (zones A and V) or XBC (zones X, B and C).';
COMMENT ON COLUMN ref.flood_policy_cost.policies IS 'Count of policies in the query result.';
COMMENT ON COLUMN ref.flood_policy_cost.cost_p25_usd IS '25th percentile of policyCost in USD each year.';
COMMENT ON COLUMN ref.flood_policy_cost.cost_median_usd IS 'Median of policyCost in USD each year.';
COMMENT ON COLUMN ref.flood_policy_cost.cost_p75_usd IS '75th percentile of policyCost in USD each year.';
COMMENT ON COLUMN ref.flood_policy_cost.median_building_coverage IS 'Median building coverage of the policies in USD.';
COMMENT ON COLUMN ref.flood_policy_cost.period_start IS 'First policy effective date of the query.';
COMMENT ON COLUMN ref.flood_policy_cost.period_end IS 'Last policy effective date of the query.';
COMMENT ON COLUMN ref.flood_policy_cost.source_url IS 'URL of the OpenFEMA data set.';
COMMENT ON COLUMN ref.flood_policy_cost.note IS 'Filter and limits of the values. These are costs of existing policies, not a price for a new buyer.';
COMMENT ON COLUMN ref.flood_policy_cost.loaded_at IS 'Load time.';

-- Parcels ---------------------------------------------------------------------------------------------

CREATE TABLE core.parcel (
  id                bigint   GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  county_fips       text     NOT NULL CHECK (county_fips IN ('49035', '49049', '16001')),
  apn_raw           text     NOT NULL CHECK (apn_raw <> ''),
  apn_norm          text     NOT NULL CHECK (apn_norm ~ '^[A-Z0-9]{1,32}$'),
  unit              text,
  tax_year          smallint CHECK (tax_year BETWEEN 1990 AND 2100),
  market_value      int      CHECK (market_value >= 0),
  land_value        int      CHECK (land_value >= 0),
  building_value    int      CHECK (building_value >= 0),
  taxable_value     int      CHECK (taxable_value >= 0),
  exemption_amount  int      CHECK (exemption_amount >= 0),
  tax_district      text,
  tax_rate          numeric(12,10) CHECK (tax_rate >= 0 AND tax_rate < 0.1),
  year_built        smallint CHECK (year_built BETWEEN 1800 AND 2100),
  building_sqft     int      CHECK (building_sqft >= 0),
  construction      text,
  zoning            text,
  flags             jsonb    NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(flags) = 'object'),
  fetched_at        timestamptz,
  UNIQUE NULLS NOT DISTINCT (county_fips, apn_norm, tax_year)
);
SELECT ops.add_provenance_columns('core.parcel');
CREATE INDEX parcel_apn_ix ON core.parcel (county_fips, apn_norm);
COMMENT ON TABLE core.parcel IS 'One row for each parcel and tax year from the county and city parcel layers (subsystem-property-context.md 5.2). No owner names or mailing addresses.';
COMMENT ON COLUMN core.parcel.id IS 'Parcel row id.';
COMMENT ON COLUMN core.parcel.county_fips IS 'County FIPS code: 49035 (Salt Lake), 49049 (Utah County, Lehi) or 16001 (Ada).';
COMMENT ON COLUMN core.parcel.apn_raw IS 'Parcel number as the layer gives it.';
COMMENT ON COLUMN core.parcel.apn_norm IS 'Normalized parcel number: uppercase letters and digits only. Ada keeps the letter prefix. The match key is (county_fips, apn_norm).';
COMMENT ON COLUMN core.parcel.unit IS 'Unit number of a condo parcel (SLC UNIT or Ada PROPUNIT). Null for other parcels.';
COMMENT ON COLUMN core.parcel.tax_year IS 'Tax year of the values. Null if the layer gives no year.';
COMMENT ON COLUMN core.parcel.market_value IS 'Market value in USD. Salt Lake County: only from the SLCo county layer, except when that layer fails. Never FULL_MKT_PRCL_TOTAL.';
COMMENT ON COLUMN core.parcel.land_value IS 'Market value of the land in USD.';
COMMENT ON COLUMN core.parcel.building_value IS 'Market value of the buildings in USD.';
COMMENT ON COLUMN core.parcel.taxable_value IS 'Taxable value in USD. Ada: TOTALVALUE minus the seller homeowner exemption. Null for Lehi LIR.';
COMMENT ON COLUMN core.parcel.exemption_amount IS 'Homeowner exemption of the current owner in USD (Ada HOMEEXEMPT as a positive number).';
COMMENT ON COLUMN core.parcel.tax_district IS 'Tax district or tax code area as the layer gives it. PC-11 normalizes it for the ref.tax_rate join.';
COMMENT ON COLUMN core.parcel.tax_rate IS 'Tax rate as a fraction (0.009611), from the layer or from ref.tax_rate. Not a percent.';
COMMENT ON COLUMN core.parcel.year_built IS 'Year built from the layer. Null if the layer gives no value.';
COMMENT ON COLUMN core.parcel.building_sqft IS 'Building area in square feet from the layer.';
COMMENT ON COLUMN core.parcel.construction IS 'Construction material (Lehi CONST_MATERIAL). Null for other layers.';
COMMENT ON COLUMN core.parcel.zoning IS 'Zoning code (SLC city layer or Ada layer).';
COMMENT ON COLUMN core.parcel.flags IS 'Other layer attributes as JSON, for example OVERLAYS, FP100YR, WUI, Landmark_Site, PRIMARY_RES, PROP_CLASS, PROPCODE and duplicate_rows.';
COMMENT ON COLUMN core.parcel.fetched_at IS 'Time of the layer query that gave the row.';

CREATE TABLE core.tax_history (
  listing_id         bigint   NOT NULL REFERENCES core.listing(id) ON DELETE CASCADE,
  roll_year          smallint NOT NULL CHECK (roll_year BETWEEN 1990 AND 2100),
  apn_norm           text     CHECK (apn_norm ~ '^[A-Z0-9]{1,32}$'),
  taxes_due          numeric(12,2) CHECK (taxes_due >= 0),
  land_value         int      CHECK (land_value >= 0),
  improvement_value  int      CHECK (improvement_value >= 0),
  PRIMARY KEY (listing_id, roll_year)
);
SELECT ops.add_provenance_columns('core.tax_history');
COMMENT ON TABLE core.tax_history IS 'Tax paid each year for a listing, from the stored RealtyAPI detail (allTaxInfo). The worker fills it with no request.';
COMMENT ON COLUMN core.tax_history.listing_id IS 'Listing (core.listing).';
COMMENT ON COLUMN core.tax_history.roll_year IS 'Tax roll year (rollYear).';
COMMENT ON COLUMN core.tax_history.apn_norm IS 'Normalized parcel number from the detail response.';
COMMENT ON COLUMN core.tax_history.taxes_due IS 'Tax due for the year in USD (taxesDue). This is the tax of the current owner.';
COMMENT ON COLUMN core.tax_history.land_value IS 'Taxable land value in USD (taxableLandValue). Older rows only.';
COMMENT ON COLUMN core.tax_history.improvement_value IS 'Taxable improvement value in USD (taxableImprovementValue). Older rows only.';

-- Derived listing context --------------------------------------------------------------------------------

CREATE TABLE core.listing_context (
  listing_id               bigint   PRIMARY KEY REFERENCES core.listing(id) ON DELETE CASCADE,
  computed_at              timestamptz NOT NULL DEFAULT now(),
  parcel_id                bigint   REFERENCES core.parcel(id) ON DELETE SET NULL,
  parcel_match             text     CHECK (parcel_match IN ('apn', 'point', 'buffer', 'address', 'none')),
  flood_zone               text,
  flood_factor             smallint CHECK (flood_factor BETWEEN 1 AND 10),
  wui_flag                 boolean,
  liquefaction_class       text,
  fault_rupture_zone       boolean,
  fault_distance_m         real     CHECK (fault_distance_m >= 0),
  trax_station_m           real     CHECK (trax_station_m >= 0),
  frontrunner_station_m    real     CHECK (frontrunner_station_m >= 0),
  school_district          text,
  places_1500m             int      CHECK (places_1500m >= 0),
  value_sources            jsonb    NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(value_sources) = 'object'),
  -- A parcel id needs a match method. The match method none has no parcel id.
  CHECK (parcel_id IS NULL OR parcel_match IN ('apn', 'point', 'buffer', 'address')),
  CHECK (parcel_match IS DISTINCT FROM 'none' OR parcel_id IS NULL)
);
CREATE INDEX listing_context_parcel_ix ON core.listing_context (parcel_id);
COMMENT ON TABLE core.listing_context IS 'Values that a job calculates one time for each listing: parcel match, hazards, transit and nearby places. Derived data. A job can build it again.';
COMMENT ON COLUMN core.listing_context.listing_id IS 'Listing (core.listing).';
COMMENT ON COLUMN core.listing_context.computed_at IS 'Time of the last calculation.';
COMMENT ON COLUMN core.listing_context.parcel_id IS 'Matched parcel (core.parcel). Null if no parcel matches.';
COMMENT ON COLUMN core.listing_context.parcel_match IS 'Match method: apn, point, buffer (5 m, may be a neighbor parcel), address or none. Null if the match did not run.';
COMMENT ON COLUMN core.listing_context.flood_zone IS 'FEMA NFHL flood zone code, for example AE or X. The value unknown if the NFHL result is empty. Null if not calculated.';
COMMENT ON COLUMN core.listing_context.flood_factor IS 'Flood Factor from RealtyAPI floodInfo, 1 to 10. Null if no floodInfo result exists.';
COMMENT ON COLUMN core.listing_context.wui_flag IS 'True if the point is inside a wildfire boundary (Utah high-risk WUI, SLC WUI, Ada or Boise WUI).';
COMMENT ON COLUMN core.listing_context.liquefaction_class IS 'Liquefaction class from the SGID layer (Utah only). Null in Idaho.';
COMMENT ON COLUMN core.listing_context.fault_rupture_zone IS 'True if the point is inside a UGS fault rupture zone.';
COMMENT ON COLUMN core.listing_context.fault_distance_m IS 'Distance to the nearest mapped fault in meters.';
COMMENT ON COLUMN core.listing_context.trax_station_m IS 'Distance to the nearest TRAX station in meters (Utah only).';
COMMENT ON COLUMN core.listing_context.frontrunner_station_m IS 'Distance to the nearest FrontRunner station in meters (Utah only).';
COMMENT ON COLUMN core.listing_context.school_district IS 'School district name of the point.';
COMMENT ON COLUMN core.listing_context.places_1500m IS 'Count of places within 1,500 m.';
COMMENT ON COLUMN core.listing_context.value_sources IS 'Column name to source id of each value as JSON.';

-- Insurance ---------------------------------------------------------------------------------------------

CREATE TABLE core.insurance_estimate (
  listing_id       bigint   NOT NULL REFERENCES core.listing(id) ON DELETE CASCADE,
  method_version   text     NOT NULL CHECK (method_version ~ '^[0-9]{4}\.[0-9]+$'),
  computed_at      timestamptz NOT NULL DEFAULT now(),
  ho3_low          int      CHECK (ho3_low >= 0),
  ho3_mid          int      CHECK (ho3_mid >= 0),
  ho3_high         int      CHECK (ho3_high >= 0),
  flood_low        int      CHECK (flood_low >= 0),
  flood_mid        int      CHECK (flood_mid >= 0),
  flood_high       int      CHECK (flood_high >= 0),
  flood_required   boolean  NOT NULL DEFAULT false,
  flood_source     text     CHECK (flood_source IN ('floodinfo', 'openfema')),
  earthquake_note  text,
  redfin_estimate  int      CHECK (redfin_estimate >= 0),
  inputs           jsonb    NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(inputs) = 'object'),
  calibrated       boolean  NOT NULL DEFAULT false,
  k_area           numeric(8,4) CHECK (k_area > 0),
  PRIMARY KEY (listing_id, method_version),
  CHECK (ho3_low <= ho3_mid AND ho3_mid <= ho3_high),
  CHECK (flood_low <= flood_high),
  CHECK (flood_mid IS NULL OR (flood_low <= flood_mid AND flood_mid <= flood_high)),
  CHECK ((flood_low IS NULL) = (flood_source IS NULL)),
  CHECK (calibrated = (k_area IS NOT NULL))
);
COMMENT ON TABLE core.insurance_estimate IS 'Home insurance estimate for a listing (subsystem-property-context.md 6.3). Each value is an estimate, not a quote.';
COMMENT ON COLUMN core.insurance_estimate.listing_id IS 'Listing (core.listing).';
COMMENT ON COLUMN core.insurance_estimate.method_version IS 'Version of the model constants (ref.insurance_param.version).';
COMMENT ON COLUMN core.insurance_estimate.computed_at IS 'Calculation time.';
COMMENT ON COLUMN core.insurance_estimate.ho3_low IS 'HO-3 low value in USD each year (estimate).';
COMMENT ON COLUMN core.insurance_estimate.ho3_mid IS 'HO-3 middle value in USD each year (estimate).';
COMMENT ON COLUMN core.insurance_estimate.ho3_high IS 'HO-3 high value in USD each year (estimate).';
COMMENT ON COLUMN core.insurance_estimate.flood_low IS 'Flood line low value in USD each year. Not part of the HO-3 policy.';
COMMENT ON COLUMN core.insurance_estimate.flood_mid IS 'Flood line middle value in USD each year. Null for a floodInfo result.';
COMMENT ON COLUMN core.insurance_estimate.flood_high IS 'Flood line high value in USD each year.';
COMMENT ON COLUMN core.insurance_estimate.flood_required IS 'True if the flood zone is A or V. A lender then requires flood insurance.';
COMMENT ON COLUMN core.insurance_estimate.flood_source IS 'Source of the flood line: floodinfo (RealtyAPI) or openfema (county quartiles). Null if no flood line exists.';
COMMENT ON COLUMN core.insurance_estimate.earthquake_note IS 'Earthquake line text, for example "Quote required", with the liquefaction class and the fault rupture flag.';
COMMENT ON COLUMN core.insurance_estimate.redfin_estimate IS 'Redfin homeInsuranceYearlyEstimate in USD. Null if no detail response exists. Method not published.';
COMMENT ON COLUMN core.insurance_estimate.inputs IS 'Model inputs and factors as JSON: C, N, S, construction column and each factor.';
COMMENT ON COLUMN core.insurance_estimate.calibrated IS 'True if the area has a calibration factor k_area from real quotes.';
COMMENT ON COLUMN core.insurance_estimate.k_area IS 'Calibration factor of the area. Null if the area is not calibrated.';

CREATE TABLE core.insurance_quote (
  id               bigint   GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  listing_id       bigint   NOT NULL REFERENCES core.listing(id) ON DELETE RESTRICT,
  carrier          text     NOT NULL CHECK (carrier <> ''),
  quoted_on        date     NOT NULL,
  line             text     NOT NULL CHECK (line IN ('ho3', 'flood', 'earthquake')),
  dwelling_limit   int      CHECK (dwelling_limit > 0),
  deductible       int      CHECK (deductible >= 0),
  liability_limit  int      CHECK (liability_limit >= 0),
  premium          numeric(10,2) NOT NULL CHECK (premium > 0),
  note             text     CHECK (length(note) <= 1000),
  created_at       timestamptz NOT NULL DEFAULT now(),
  created_by       text     NOT NULL,
  updated_at       timestamptz NOT NULL DEFAULT now(),
  updated_by       text     NOT NULL,
  hidden_at        timestamptz,
  hidden_by        text,
  -- The calibration compares the premium for each 1,000 USD of coverage, so an HO-3 quote needs the limit.
  CHECK (line <> 'ho3' OR dwelling_limit IS NOT NULL)
);
CREATE INDEX insurance_quote_listing_ix ON core.insurance_quote (listing_id);
COMMENT ON TABLE core.insurance_quote IS 'Real insurance quotes that the couple got from an agent (subsystem-property-context.md 6.4). Only the results. No personal data of the couple.';
COMMENT ON COLUMN core.insurance_quote.id IS 'Quote id.';
COMMENT ON COLUMN core.insurance_quote.listing_id IS 'Listing of the quoted house (core.listing).';
COMMENT ON COLUMN core.insurance_quote.carrier IS 'Insurance carrier name.';
COMMENT ON COLUMN core.insurance_quote.quoted_on IS 'Date of the quote.';
COMMENT ON COLUMN core.insurance_quote.line IS 'Insurance line: ho3, flood or earthquake.';
COMMENT ON COLUMN core.insurance_quote.dwelling_limit IS 'Dwelling coverage limit that the agent used, in USD. Required for an HO-3 quote.';
COMMENT ON COLUMN core.insurance_quote.deductible IS 'Deductible in USD.';
COMMENT ON COLUMN core.insurance_quote.liability_limit IS 'Liability limit in USD.';
COMMENT ON COLUMN core.insurance_quote.premium IS 'Premium in USD each year.';
COMMENT ON COLUMN core.insurance_quote.note IS 'Short note about the quote, 1,000 characters or fewer. Do not store personal data.';
COMMENT ON COLUMN core.insurance_quote.created_at IS 'Time when the row was created.';
COMMENT ON COLUMN core.insurance_quote.created_by IS 'Actor text of the person who entered the quote, for example user:<id>.';
COMMENT ON COLUMN core.insurance_quote.updated_at IS 'Time of the last change.';
COMMENT ON COLUMN core.insurance_quote.updated_by IS 'Actor text of the last change.';
COMMENT ON COLUMN core.insurance_quote.hidden_at IS 'Time when a person hid the row. The calibration ignores a hidden quote.';
COMMENT ON COLUMN core.insurance_quote.hidden_by IS 'Actor text of the person who hid the row.';

-- Grants ------------------------------------------------------------------------------------------------

-- ref: the worker loads the yearly files. The app, the explorer and query_data read.
GRANT SELECT ON ref.tax_rate, ref.tax_rule, ref.insurance_param, ref.insurance_band, ref.flood_policy_cost
  TO scout_app, scout_explorer, scout_readonly;
GRANT SELECT, INSERT, UPDATE, DELETE
  ON ref.tax_rate, ref.tax_rule, ref.insurance_param, ref.insurance_band, ref.flood_policy_cost
  TO scout_worker;

-- Parcel, tax and context rows: the worker writes them. The explorer can edit core. query_data reads.
GRANT SELECT ON core.parcel, core.tax_history, core.listing_context, core.insurance_estimate TO scout_app;
GRANT SELECT, INSERT, UPDATE ON core.parcel, core.tax_history, core.listing_context, core.insurance_estimate
  TO scout_explorer;
GRANT SELECT, INSERT, UPDATE, DELETE
  ON core.parcel, core.tax_history, core.listing_context, core.insurance_estimate
  TO scout_worker;
GRANT SELECT ON core.parcel, core.tax_history, core.listing_context, core.insurance_estimate TO scout_readonly;

-- Quotes: a person enters them in the app or the explorer. The worker reads them for the calibration.
-- query_data does not read quotes.
GRANT SELECT, INSERT, UPDATE ON core.insurance_quote TO scout_app, scout_explorer;
GRANT SELECT ON core.insurance_quote TO scout_worker;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TABLE core.insurance_quote, core.insurance_estimate, core.listing_context, core.tax_history, core.parcel;
DROP TABLE ref.flood_policy_cost, ref.insurance_band, ref.insurance_param, ref.tax_rule, ref.tax_rate;
DROP SCHEMA ref;
RESET ROLE;

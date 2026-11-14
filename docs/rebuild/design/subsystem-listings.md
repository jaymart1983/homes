# Subsystem design: listing data with pictures

- Date: 2026-11-14. Revision 2, after two critic reviews (safety-cost, feasibility-data).
- Status: design. This document changes no code.
- Scope: listing data for Salt Lake County, the city of Lehi and the Boise area (Ada County). The source is RealtyAPI. The design includes a fallback route.
- Inputs: `research/realtyapi-test.md`, `research/realtyapi-source.md`, `research/scrape-fallback.md`, `research/listing-apis.md`, `research/egress.md`, `code/realestate.md`, `code/db-schema.md`, `code/scraper.md`, `design/proposal-data-first.md`.
- Revision 2 also uses a type and count survey of the raw test responses (session scratchpad, read locally, no network request). Section 8.3 holds the result.
- Where a verifier corrected a fact, this design uses the corrected fact.
- Each number with the word "estimate" is not a measured value. "Measured" means the lead agent's API test of 2026-11-14.

### Parts of `proposal-data-first.md` that this design replaces

| Proposal part | Replacement |
|---|---|
| Section 5 (RentCast) | This design. |
| Section 6.2, control 12 ("No portal photos") | Section 7 of this design. |
| Section 3, area table rows for Davis County and Weber County | Out. Do not load them, or load them with `collect = false` (work package L1b). |
| Section 3, area table: Utah collection areas | Salt Lake County (whole county) and the city of Lehi. Boise: Ada County, with Southeast Boise as a separate UI area. |
| Section 13, phase 2 check "listings from Lehi to south Weber County" | "Listings in Salt Lake County and Lehi, and none in Davis County, Weber County or other parts of Utah County." |
| Section 13, phase 2 check "70% of the Realtor.com-basis count in section 5.3" | The count check of work package L14 (within 10% of the test counts). |
| Section 13, phase 2 check "projection is 50 USD or less" | Stays. Section 5.5 of this design enforces it in USD. |

All other parts of that proposal stay valid.

## 1. The owner decision and its effects

1. Source: RealtyAPI, Redfin endpoints only (`redfin.realtyapi.io`). The owner selected RealtyAPI on 2026-11-14.
2. The home IP address contacts only `redfin.realtyapi.io` for listing data. It sends zero requests to a listing portal or to a portal image host.
3. Pictures: the app stores all photo URLs. Phones load each picture through a Cloudflare image proxy on `img.scoutguide.net`.
4. Cost: if test T1 confirms a credit price of 0.005 USD or less, the steady state is about 14 to 18.50 USD each month (estimate). The first load adds about 42 USD one time (estimate), spread over two months. The code refuses each request that would make the month spend pass 50 USD (section 5.5). At a higher credit price, the request caps get smaller, and the first load takes more months.
5. Billing: prepaid credits, if the dashboard check T1 passes. A zero balance stops the spend only if T1 shows that overage, automatic top-up and a stored card are all off for credits (section 5.6). The HTTP 402 stop is documented, not tested.
6. Containers: this design adds no container. It adds one Cloudflare Worker, which is not a container and has no Scout data.
7. Fallback: the owner selects the fallback route now, not at a trigger (owner action O10). The default is fallback 1: the project Redfin collector through an unblocker API in direct-API mode (0 to 13 USD each month, estimate). HasData (59 USD each month, more than the budget) is an option only with a written owner yes. A VPN alone is not adequate.
8. Weak point: RealtyAPI is young and unofficial. It reads the portals against the portal terms. The app must work with stale data if RealtyAPI stops.

## 2. Results of the API test

Source: `research/realtyapi-test.md`. The test used 17 of 250 free credits. 233 credits remain (last response header).

### 2.1 Confirmed (measured)

| Item | Result |
|---|---|
| Search page size | Up to 1,000 rows for each request. 1 credit for each page. |
| Full refresh in the test | 12 requests with paging: Salt Lake County 6, Lehi 1, Ada County 5. Section 5.1 changes the search plan. |
| Properties | 10,946 unique: Salt Lake County 5,702, Lehi search 653, Ada County 4,591. |
| IDs | `propertyId`, `listingId`, `mlsId` (one missing in Ada), Redfin URL path. 100%. |
| Coordinates | 100% of properties. |
| Photos | 99.8% of properties. Median 25 to 28 photos. Two sizes: `mediumRes`, `highRes`. |
| Price | 99.7% (5,690 + 653 + 4,572 of 10,946). |
| Beds, baths, living area | About 95%. Builder floor plans explain most gaps (estimate). |
| Year built, lot size | 88% in Salt Lake County. 83% in Lehi. 78% to 79% in Ada County. |
| HOA fee | 48% (SLCo), 63% (Lehi), 69% (Ada). A missing value can mean "no HOA". |
| Unit number | `addressInfo.unitNumber` is present on 1,676 SLCo rows, 252 Lehi rows and 178 Ada rows (row counts with page duplicates). |
| List date | 100% (`daysOnMarket.listingAddedDate`). |
| Open houses | 565 + 48 + 419 properties had times. |
| Status | Number codes and labels. Meanings are inferred, not documented. One Ada row has `searchStatus` null. |
| Listing type | Codes 1, 2, 4, 5. Code 4 has 244 rows (SLCo 122, Lehi 32, Ada 90). Its meaning is not known. |
| Detail request | 1 credit in the test. The credits page says "Detailed Property" costs 1 to 3 credits. Adds description, event history, schools, tax history, parcel number, insurance estimate, MLS amenities, MLS source name. |
| Flood and climate | `/floodInfo` (1 credit, one house) and `/climateRisk` (1 credit, one region). |
| Rate | One request each 1.2 seconds gave no error. |
| Quota headers | `x-credits-limit`, `x-credits-remaining`. |

### 2.2 Missing or weak

| Item | Fact | Effect |
|---|---|---|
| Description | Not in search results. Detail request only. | Rule A detail requests (section 5). |
| Sold price in Utah | Hidden (`priceInfo.displayLevel = 5`). Utah does not publish sale prices. | No sold-price data for Utah from any portal. Idaho sold search not tested (T5). |
| Agent names in Ada County | 9 of 4,591 in search results. | The detail response has `listingAgents[]`. |
| Status meaning | Codes 1, 2, 8, 128 are inferred from labels. | Unknown codes and null go to `unknown` with a warning. |
| Area precision | Location searches return rows outside the area (Lehi search: about 95 rows outside Lehi, 91 of them in Saratoga Springs. SLCo search: 6 Park City rows, 23 "Outside Washington County"). | Point-in-polygon filter is necessary. |
| Duplicates and missed rows | 241 duplicate rows in SLCo. 237 of them are on page 1 and also on page 2. Ada has 4. The response gives no total count. | The SLCo page set probably skipped about 241 listings (about 4%) (estimate). Section 5.1 removes paging. |
| Builder plans | Unique builder rows (sash "FLOOR PLAN" or "Ready to Build", or `listingType = 5`): SLCo 1,247, Lehi 146, Ada 1,012. Total 2,405. | Flag and hide by default. Do not request details. |
| City names | Not clean ("Cottonwd Hts", "West Valley"). | Assign the city by polygon, not by text. |
| Response schema | The OpenAPI files have empty response schemas. Numbers such as price and square feet come as strings. | Scout keeps its own strict model with the true JSON types (section 8.3). |
| Not tested | Paid-plan credit cost, failed-request cost, empty-result cost, HTTP 402 at zero balance, photo URL expiry, `search/bypolygon`, sort parameters, rate limit. | Section 5.6 test. |

## 3. Primary portal inside RealtyAPI

**Primary: Redfin.** Reasons:

1. It is the only portal that the project measured.
2. It needs the fewest requests: 12 for one full refresh with paging, about 15 with search parts (section 5.1, estimate). Realtor.com needs about 57, Zillow about 57 to 85, Homes.com about 280 (estimates).
3. The search result has all photos, coordinates and main facts. The app needs no detail request for the map, the cards or the gallery.
4. Its IDs (`redfin:<propertyId>`) agree with the 13,031 old Redfin rows and with a later project Redfin collector.

**Second portal: Realtor.com (`realtor.realtyapi.io`). It is off at the start.**

- It is the only other portal with a clean detail response that names the MLS and the MLS number. The match to Redfin rows is then by MLS number and address.
- It can fill these gaps: listing agent and office for Ada County, and a second description source.
- It cannot fill the Utah sold price. Utah law hides it for all portals.
- Use it only for a gap that the owner names, one listing at a time (1 credit each, documented).
- Its pictures are on `ap.rdcpix.com`. The image proxy does not accept that host now (section 9.1, step 0).
- Do not use Zillow. Its RealtyAPI pages return "API Not Found". Do not use Homes.com. Its page size is 40.

## 4. Field map

### 4.1 Rules for compatibility

- The canonical model is `proposal-data-first.md` section 3. This design adds four tables and four columns. It changes no existing column.
- The source slug is `realtyapi-redfin`. The actor text is `connector:realtyapi-redfin`.
- The external id is `redfin:<propertyId>`. The prefix names the portal, not the vendor. HasData and a project Redfin collector write the same ids. A source change then needs no address match.
- No consumer reads a vendor field. Only the provider module reads RealtyAPI JSON (`code/realestate.md` risk 1).

### 4.2 Additions to the canonical model

```sql
-- One id scheme for each portal. 'redfin' is shared by RealtyAPI, HasData and a project collector.
CREATE TABLE core.listing_external_id (
  scheme       text   NOT NULL CHECK (scheme IN ('redfin','realtor','mls')),
  external_id  text   NOT NULL,            -- propertyId for 'redfin', '<mls name>:<mls number>' for 'mls'
  listing_id   bigint NOT NULL REFERENCES core.listing(id) ON DELETE CASCADE,
  listing_ref  text,                       -- Redfin listingId (necessary for /detailsbyid)
  portal_path  text,                       -- '/UT/Salt-Lake-City/.../home/91726399' (a path, never fetched by the server)
  PRIMARY KEY (scheme, external_id)
);

CREATE TABLE core.listing_photo (
  listing_id    bigint   NOT NULL REFERENCES core.listing(id) ON DELETE CASCADE,
  seq           smallint NOT NULL,         -- 0 is the cover photo
  url_medium    text     NOT NULL,         -- source URL. The UI never uses it directly. The explorer shows it as plain text only.
  url_large     text,
  source_id     smallint NOT NULL REFERENCES core.source(id),
  first_seen_at timestamptz NOT NULL DEFAULT now(),
  last_seen_at  timestamptz NOT NULL DEFAULT now(),
  gone_at       timestamptz,               -- set when the source stops listing this photo
  PRIMARY KEY (listing_id, seq)
);

CREATE TABLE core.listing_detail (            -- 1 row for each listing that had a detail request
  listing_id          bigint PRIMARY KEY REFERENCES core.listing(id) ON DELETE CASCADE,
  description         text,
  parcel_apn          text,
  stories             smallint,
  year_renovated      smallint,
  tax_history         jsonb,     -- [{year, taxes_due, land_value, improvement_value}]
  insurance_estimate  int,       -- USD each year, Redfin estimate, method not published
  property_tax_rate   numeric(6,4),
  schools             jsonb,     -- [{name, grades, rating, distance_mi}]
  amenities           jsonb,     -- MLS amenity groups, as key-value lists
  walk_score          jsonb,
  mls_source_name     text,
  mls_disclaimer      text,
  fetched_at          timestamptz NOT NULL,
  raw_record_id       bigint REFERENCES raw.record(id)
  -- + provenance columns
);

-- Search parts: each part is one request that returns fewer than 1,000 rows (section 5.1).
CREATE TABLE jobs.search_part (
  id            serial PRIMARY KEY,
  provider_key  text    NOT NULL,          -- 'realtyapi-redfin'
  area_id       bigint  NOT NULL REFERENCES core.area(id),   -- the collection area (SLCo, Lehi, Ada)
  kind          text    NOT NULL CHECK (kind IN ('polygon','location')),
  query         jsonb   NOT NULL,          -- polygon ring (longitude first) or locationName
  last_rows     int,                       -- row count of the last complete run
  enabled       boolean NOT NULL DEFAULT true
);

ALTER TABLE core.listing
  ADD COLUMN is_builder_plan boolean NOT NULL DEFAULT false,
  ADD COLUMN listing_kind    text CHECK (listing_kind IN ('mls','builder_plan','fsbo','other')),
  ADD COLUMN photo_count     smallint NOT NULL DEFAULT 0,
  ADD COLUMN detail_state    text NOT NULL DEFAULT 'none'
             CHECK (detail_state IN ('none','queued','done','skipped','error'));
-- Extend the controlled status list by one value:
--   status IN ('active','coming_soon','pending','off_market','sold','unknown')
```

### 4.3 Search result to `core.listing`

Paths are inside `searchResults[].homeData`. The JSON types are measured (section 8.3).

| Canonical column | RealtyAPI path (JSON type) | Rule |
|---|---|---|
| external id | `propertyId` (string of digits) | `redfin:<propertyId>` in `core.listing_external_id` and `raw.record.external_id`. |
| `listing_ref` | `listingId` (string) | Store. A new `listingId` for the same `propertyId` is a relist. Write a `relisted` event. |
| `portal_path` | `url` (string) | Store the path only. |
| `mls_number` | `mlsId` (string) | Also write scheme `mls` after a detail request gives the MLS name. |
| `address_line`, `city`, `state`, `postal_code` | `addressInfo.formattedStreetLine`, `.city`, `.state`, `.zip` | Keep the source city as display text only. The area comes from the polygon. |
| `unit` | `addressInfo.unitNumber` (string or null) | Present on part of the rows (section 2.1). Parse from the street line if null. |
| `geom` | `addressInfo.centroid.centroid.latitude`, `.longitude` (float) | Reject the row if absent or outside the US box. |
| `city_area_id`, `zip_area_id` | Calculated | Point-in-polygon with `core.area`. A row outside all `collect = true` areas is skipped (`parse_status = 'skipped'`). |
| `address_key` | Calculated | Normalized street, unit and ZIP. |
| `list_price` | `priceInfo.amount` (numeric string or null), `priceInfo.displayLevel` (int) | Parse the string to an integer. Store null if the value is null or hidden by `displayLevel`. Reject only text that is not numeric. |
| `beds` | `beds` (int or null) | |
| `baths` | `baths` (float or null) | Numeric. |
| `sqft` | `sqftInfo.amount` (numeric string or null), `sqftInfo.displayLevel` | Parse to an integer. Same null rule as price. |
| `lot_sqft` | `lotSize.amount` (numeric string or null), `lotSize.displayLevel` | Square feet. Parse to an integer. Same null rule. |
| `year_built` | `yearBuilt.yearBuilt` (int or null) | |
| `hoa_fee_monthly` | `hoaDues.amount` (numeric string or null), `hoaDues.displayLevel` | Parse to numeric. Null means "not given", not 0. |
| `list_date` | `daysOnMarket.listingAddedDate` (ISO text) | Store the date. Never store the day count (`code/realestate.md` section 14). |
| `status`, `status_detail` | `listingMetadata.searchStatus` (int or null), `sashes[].sashTypeName` | 1 = `active`. 2 = `active` with detail "backup offers". 8 = `coming_soon`. 128 = `pending`. Other or null = `unknown` and a warning. |
| `listing_kind`, `is_builder_plan` | sash names first, then `listingMetadata.listingType` (int) | A "FLOOR PLAN" or "Ready to Build" sash, or type 5 = `builder_plan`. Type 1 = `mls`. Type 2 = `fsbo` (probable). Type 4 and other = `other`, with a warning count. |
| `property_type` | `propertyType` (int) | Codes not confirmed. Map only codes that the first-load check confirms with the detail response (`publicRecordsInfo.basicInfo.propertyTypeName`). Other codes = `other`. |
| `listing_agent`, `listing_office` | `brokers.listingBrokerAndAgent.agentName`, `.brokerName` (string) | Detail response fills Ada County gaps. |
| `open_house_at` | `openHouses[].openHouseStart` (ISO text) | Next future start. All times go to `listing_event` kind `open_house`. |
| `photo_count` | length of `photoUrls.mediumRes` (list) | |
| `last_seen_at`, `last_run_id`, `miss_count` | Calculated | Reset `miss_count` to 0 on each sighting. |

### 4.4 Search result to `core.listing_photo`

1. Read `photoUrls.mediumRes[]` and `photoUrls.highRes[]`. Pair them by index.
2. Accept a URL only if the host is `ssl.cdn-redfin.com` and the path starts with `/photo/`. Reject other URLs and count them.
3. Upsert by `(listing_id, seq)`. Update `last_seen_at`. Clear `gone_at` if the photo comes back.
4. A `seq` that is absent from a complete run gets `gone_at`. Do not delete the row.
5. Volume: about 240,000 to 300,000 rows (8,500 to 10,800 listings x median 28 photos, estimate). About 50 to 60 MB (estimate).

### 4.5 Detail response to `core.listing_detail`

Paths are inside the `details` object of `/detailsbyid`. The paths are checked against the raw detail response of the test.

| Column | Path (JSON type) |
|---|---|
| `description` | `aboveTheFold.mainHouseInfo.marketingRemarks[].marketingRemark` (joined) |
| `listing_agent` (on `core.listing`, only if empty) | `aboveTheFold.mainHouseInfo.listingAgents[].agentInfo.agentName` |
| `listing_office` (on `core.listing`, only if empty) | `aboveTheFold.mainHouseInfo.listingAgents[].brokerName` (a separate path, not under `agentInfo`) |
| `parcel_apn`, `stories`, `year_renovated` | `belowTheFold.publicRecordsInfo.basicInfo.apn`, `.numStories` (float, cast to smallint), `.yearRenovated` |
| `tax_history` | `belowTheFold.publicRecordsInfo.allTaxInfo[]` |
| `insurance_estimate` | `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.homeInsuranceData.homeInsuranceYearlyEstimate` (int) |
| `property_tax_rate` | `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.propertyTaxRate` (float) |
| `schools` | `belowTheFold.schoolsInfo.servingThisHomeSchools[]` |
| `amenities` | `amenities.superGroups[].amenityGroups[].amenityEntries[]` |
| `walk_score` | `neighborhoodStats.walkScoreData` |
| `mls_source_name`, `mls_disclaimer` | `mainHouseInfoPanelInfo.mainHouseInfo.source.dataSourceName`, `belowTheFold.mlsDisclaimerInfo.mlsDislcaimerPlainText` |
| `core.listing_event` rows | `belowTheFold.propertyHistoryInfo.events[]`: `eventDate` (milliseconds), `eventDescription`, `price`, `source`. Insert only events that are not already present. |

### 4.6 Raw records and the snapshot rule

1. One `raw.record` for each property for each source (`external_id = redfin:<propertyId>`), with the `homeData` object as `payload`.
2. The `content_hash` uses a normalized subset only: ids, price, status codes, sash names, beds, baths, sqft, lot, HOA, open houses, photo URL list, agent. It excludes the day count, view counts and other values that change each day. Without this rule, each row changes each day.
3. Same hash: update `last_seen_at` and `last_run_id` only (rule 1 of `proposal-data-first.md` section 3.4).
4. A detail response is a second `raw.record` with `external_id = redfin:<propertyId>:detail`. Store only the sections of section 4.5, not the full 291 KB response. Estimate: 20 to 60 KB each, 0.2 to 0.5 GB for about 8,400 listings.
5. `core.listing_event` is the snapshot table. It replaces `listing_snapshots`. Write a row only for these changes:
   - `listed`: a new `propertyId`.
   - `relisted`: a new `listingId` for a known `propertyId`, or a return after `off_market`.
   - `price_change`: `list_price` changed.
   - `status_change`: `status` changed.
   - `off_market`: two complete runs in sequence with no row (section 6.5).
   - `open_house`: a new open-house time.
   - `sold`: only from the weekly Ada County sold search, and only if test T5 shows sold rows (section 6.5).
6. Each event row has `source_id`, `run_id` and `raw_record_id`.
7. Retention: non-current raw records go after 180 days (design value of the proposal).
8. Status `sold` rule: phase 2 sets `sold` only through rule 5. In Utah, a sold listing and a withdrawn listing both become `off_market`. Utah has no sold-price data (section 2.2).

### 4.7 Provenance fields

Each `core.listing`, `core.listing_photo` and `core.listing_detail` row has the standard provenance columns (`proposal-data-first.md` section 3.3). Specific rules:

- `source_id` = the `realtyapi-redfin` row. `trust_rank` = 50.
- `field_source` names the source for each column. A detail value does not replace a search value from a source with a better rank.
- `locked_fields` protects each column that a person or an AI changed.
- `hidden_at` survives each refresh. The refresh updates `last_seen_at` only.
- `jobs.run` records `requests_made`, `credits_used`, `cost_usd` (section 5.5 formula) and `complete_pull`.

### 4.8 Old Boise data

- The old `listings.id` is `redfin:<home number from the URL>`. That number is the Redfin `propertyId` (`research/realtyapi-source.md` section 9).
- The migration writes old rows with source `legacy-redfin` and status `unknown` (proposal section 4.3).
- The first RealtyAPI refresh then matches old rows by `core.listing_external_id`. It updates them and keeps their history. No address match is necessary.
- Picture URLs in old rows:
  - An old Redfin `thumbnail_url` on `ssl.cdn-redfin.com` with a `/photo/` path becomes a `core.listing_photo` row with `seq = 0`.
  - Other `thumbnail_url` values and `details.photos` values are dropped. This includes all Zillow image URLs (`zillowstatic.com`). The image proxy cannot serve them.
  - The migration writes the old `details` jsonb to `raw.record` without portal image URLs. It replaces each removed URL with the text `[portal image URL removed]`.
- The 101 old Zillow rows keep their listing facts. They have no pictures.

## 5. Schedule and request budget

### 5.1 Areas and searches

Paging can skip rows. In the test, 237 of the 241 SLCo duplicates were on page 1 and page 2 (section 2.2). The design thus reads each area in parts. Each part is one request with fewer than 1,000 rows. No part needs a second page.

| Area | Search parts | Filter after the read | Requests (estimate) |
|---|---|---|---|
| Salt Lake County | About 8 polygon tiles that cover the county polygon (`GET /search/bypolygon`), each with fewer than 800 rows in the test data | Inside the Salt Lake County polygon | About 8 |
| Lehi | One search, `bylocation` with `locationName=Lehi, UT`, or `bypolygon` with the Lehi polygon (T4) | Inside the Lehi city polygon. Discard Saratoga Springs, Eagle Mountain, American Fork. | 1 (measured) |
| Boise area | About 6 polygon tiles that cover the Ada County polygon | Inside the Ada County polygon. Southeast Boise is a separate `core.area` for the UI. | About 6 |

Common parameters: `status=Active_ComingSoon_UnderContract`, `resultCount=1000`.

Rules:

1. Make the tiles from the test coordinates. Split a tile until it holds fewer than 800 rows. Store the tiles in `jobs.search_part`.
2. A part that returns `nextPage` true or 900 or more rows is "full". The run reads its second page. The run then counts no miss for that area. The job splits the tile before the next run and sends a notice.
3. Tiles touch but do not overlap. Dedupe by `propertyId` still applies.
4. If T4 shows that `bypolygon` does not work, use `bylocation` parts: one for each city or metro township in Salt Lake County, and ZIP codes for unincorporated parts. That is about 25 to 30 parts for SLCo (estimate). Ada County uses cities: Boise, Meridian, Eagle, Garden City, Star, Kuna, and ZIP codes for the rest (about 8 to 10 parts, estimate).
5. Before T4, read `https://redfin.realtyapi.io/openapi.json` (no credit) for a sort parameter or a price filter. A price filter can split a full part into price bands.
6. Davis County and Weber County are out (owner update). No other part of Utah County is in.

### 5.2 Plan

| Part | When | Requests | Basis |
|---|---|---|---|
| First full load, search | Day 1 | About 15 | Estimate from the tile plan of section 5.1 |
| First full load, details | Month 1 and month 2 (section 5.4) | About 8,400 (range 8,300 to 8,600) | Estimate: 10,946 properties minus 2,405 builder rows gives 8,541. Minus about 120 rows outside the areas (about 95 Lehi-search rows and 29 SLCo-search rows, part of them builder rows). |
| Daily search refresh | Each day at 04:30 America/Denver | About 15 each day, about 450 each month | Estimate |
| Details for new listings (rule A) | After each refresh | 2,190 to 3,070 each month | FRED turnover data (estimate) |
| Retries, repeats, 2-credit or 3-credit details | | 5% or less (estimate) | |
| Details for price or status changes | Never | 0 | The daily search already gives price, status and photos. |
| Ada County sold search | Weekly, only if T5 shows sold prices | About 4 each month | 1 credit for each request (measured for a search) |
| Realtor.com gap fills | Manual only | 0 at the start | |

### 5.3 Monthly cost

| Item | Credits each month | Cost at 0.005 USD (credits) | Cost at 0.0065 USD | PRO plan |
|---|---|---|---|---|
| Steady state (rule A) | 2,640 to 3,520 | 13.20 to 17.60 USD | 17.16 to 22.88 USD | 49 USD |
| Steady state with 5% repeats | about 2,770 to 3,700 | about 14 to 18.50 USD | about 18 to 24 USD | 49 USD |
| First load, one time | about 8,400 | about 42 USD | about 55 USD | Fits in the first PRO month with the steady state (about 12,100 of 19,000) |

All values are estimates. No search value in this table is measured, because the tile plan is new.

### 5.4 First load inside the monthly budget

The first load and the steady state together are about 12,100 credits. That is more than the cap at 0.005 USD (10,000). The code thus spreads the first load over the months.

- The code calculates the month cap from section 5.5. It reserves the forecast of the steady state (about 3,700) first. The first load gets the rest.
- At 0.005 USD: month 1 gives about 6,300 first-load details. Month 2 gives the remaining about 2,100, plus the steady state. Month 2 total is about 5,800 (estimate).
- At 0.0065 USD: the cap is 7,692. Month 1 gives about 4,000 first-load details. The rest needs month 2 and part of month 3 (estimate).
- Order of the first load: Utah listings first, newest first. Then Ada County.
- The counter uses the calendar month. Full detail data arrives in about 30 to 35 days at 0.005 USD (estimate). The start date in the month changes this.

### 5.5 Hard limits in the code

RealtyAPI has no hard stop on a subscription plan. A credit balance can also continue to pay if overage or automatic top-up is on (section 5.6, T1). The limits are thus in USD, in `jobs.provider` and in code.

Settings in `jobs.provider` (from T1):

- `billing_mode`: `credits` or `pro`.
- `credit_price_usd`: the measured price for each credit.
- `credits_per_request`: 1 for RealtyAPI, 10 for HasData.
- `plan_fee_usd`, `plan_included`, `overage_price_usd`: for PRO only (49 USD, 20,000, 0.004 USD).
- `monthly_cap_usd`: default 50.

Month spend formula:

- Credits mode: spend = credits used this month x `credit_price_usd`.
- PRO mode: spend = 49 USD + (credits used above `plan_included`) x `overage_price_usd`.

| Limit | Value | Effect at the limit |
|---|---|---|
| Monthly cap | `monthly_cap_usd`. In credits mode, the credit cap is floor(cap / price): 10,000 at 0.005 USD, 7,692 at 0.0065 USD. In PRO mode, the credit cap is 19,000 (1,000 below the plan, so no overage). | Each request is refused. Run outcome `budget`. Alert. |
| Absolute ceiling in code | 50 USD month spend. This constant is in code, not in a setting. | Same as the monthly cap. A wrong setting cannot pass it. |
| Price floors in code | `credit_price_usd` 0.005 USD or more. `overage_price_usd` 0.004 USD or more. `plan_included` 20,000 or less. | The provider does not start with a lower setting. A wrong price setting cannot raise the cap. |
| Monthly alert target | 4,000 credits after the first load | Alert at 50%, 80%, 95% of this target. |
| Daily limit, first-load period | 1,500 credits | Detail queue waits for the next day. |
| Daily limit, steady state | 300 credits | Same. |
| Each search run | Number of parts x 1.5, plus 2 | The run stops with outcome `error`. |
| Pace | 1 request each 2 seconds, one request at a time | |
| Manual "refresh now" (UI or MCP admin tool) | Counts against the same limits. Maximum 2 manual refreshes each day. | Refused with a message. |

The counter reserves 1 credit before each request, in the same transaction that checks the limits (section 8.1). After each response, it corrects the count from `x-credits-remaining`. All limits count credits, not requests.

### 5.6 Test before the decision is final

The route is selected. The billing method, the search parts and the picture path need one short test. The lead agent or the owner runs it. It uses at most 10 of the 233 free credits.

| # | Check | Who | Credits | Records |
|---|---|---|---|---|
| T1 | Dashboard: price list for credits, minimum purchase, the order of use for plan and credits, spend alerts. Also: (a) does overage apply to a credit balance, (b) is there an automatic top-up or recharge, (c) does Paddle keep a stored card that can pay again without a new action. | Owner | 0 | Values in this file, section 10 |
| T2 | One request with a wrong parameter (for example `resultCount=0`). Read `x-credits-remaining` before and after. | Lead agent | 0 or 1 | Does a failed request cost a credit? |
| T3 | One search with zero results (a tiny ZIP code with a very high minimum price). | Lead agent | 0 or 1 | Does an empty result cost a credit? |
| T4 | `GET /search/bypolygon` with the Lehi city polygon. Check the coordinate order. Then one SLCo tile. | Lead agent | 2 | Rows only inside the polygon? Lehi: same count as the filtered location search (558)? SLCo tile: fewer than 1,000 rows and `nextPage` false? |
| T5 | One Idaho sold search for Ada County, 50 results. | Lead agent | 1 | Are sold prices present in Idaho? |
| T6 | Deploy the image proxy Worker (section 7) to Cloudflare. Load 5 photo URLs from the test files and 20 old Redfin `thumbnail_url` values from the current database through the deployed Worker only. | Lead agent with owner approval | 0 | Status codes from the Redfin image host to Cloudflare. Old URL survival rate. |

Rules for T6 and all later picture checks:

1. Run the Worker only as a deployed Worker or with `wrangler dev --remote`. A plain `wrangler dev` runs the Worker on the Mac and contacts the Redfin image host from the home IP address.
2. Unit tests and CI use a mock origin. They never contact the Redfin image host.
3. No person and no agent opens a portal image URL in a browser on the home network for a check. Use only the proxy URL. The test of 2026-11-14 opened one picture this way (`realtyapi-test.md` section 7). Do not repeat it.

Rules that select the result:

| Test result | Decision |
|---|---|
| T1: (a), (b) and (c) are all off, or the stored card can be removed after each purchase | The zero balance is a vendor-side stop. |
| T1: one of (a), (b), (c) cannot be turned off | The app counter is the only guard. Set `monthly_cap_usd` at or below the purchased balance. Remove the stored card if possible. |
| T1: 3,700 x credit price is less than 49 USD, and the minimum purchase is 50 USD or less | **Prepaid credits.** Monthly cap from section 5.5. |
| T1: 3,700 x credit price is 49 USD or more | **PRO.** Credit cap 19,000, so no overage occurs. Cancel near the end of a cycle only (the refund policy says the plan ends immediately). |
| T2 or T3: a failed or empty request costs a credit | Keep the design. Add 5% to the forecast. |
| T4: polygon search returns only polygon rows, and the SLCo tile has fewer than 1,000 rows | Use `bypolygon` tiles for all areas (section 5.1). |
| T4: polygon search fails | Use `bylocation` parts (section 5.1, rule 4). |
| T5: sold prices present in Idaho | Add the weekly Ada County sold search (section 5.2). |
| T5: no sold prices | Record "no sold prices". `sold` stays unused in phase 2. |
| T6: 5 of 5 current URLs return HTTP 200 through the Worker | **Image proxy route.** |
| T6: current URLs fail through the Worker | Stop. Ask the owner to select a picture path from section 7.4. Do not link pictures directly without an owner yes. |
| T6: fewer than 15 of 20 old URLs load | Photos disappear after a sale or a change. Plan the cover-photo copy of section 7.3 for the next phase. |

## 6. Collector design

### 6.1 Placement

- The collector is one connector module in the `worker` container: `scout/connectors/realtyapi_redfin.py`.
- It uses the connector framework of `proposal-data-first.md` section 3.6: `plan(area)`, `fetch(ctx)`, `normalize(raw)`.
- It is a plain HTTP client (httpx through `scout.egress`). It has no browser, no Chromium, no Xvfb and no CAPTCHA relay.
- It adds no container. The old `scraper` container goes away.

### 6.2 Provider interface

Write one interface so that a source change is one new module.

```python
class ListingProvider(Protocol):
    key: str                                        # 'realtyapi-redfin', later 'redfin-direct', 'hasdata-redfin'
    def search(self, part: SearchPart) -> SearchPage: ...   # rows, next_page flag
    def detail(self, ref: ListingRef) -> DetailRecord: ...
    def usage(self, response_headers: Mapping[str, str]) -> UsageInfo: ...  # credits used and remaining
    credits_per_request: int                        # 1 for RealtyAPI, 10 for HasData
```

- `SearchPage` rows are already Scout candidates. No other module reads vendor JSON.
- The budget counts credits, not requests. One HasData request is 10 credits.

### 6.3 Jobs

| Job | Start | Steps |
|---|---|---|
| `listings.refresh` | `jobs.schedule`, daily at 04:30 | Take the database lock. For each search part: send one request (section 5.1). Validate, dedupe, filter, write raw, canonical and photo rows. Mark `complete_pull`. Reconcile. Queue details for new listings. |
| `listings.details` | After each refresh, and each hour until the queue is empty | Take queued rows, newest first, Utah first. Skip builder plans. Stop at the daily limit. |
| `listings.sold_ada` | `jobs.schedule`, weekly, only if T5 shows sold prices | One sold search for Ada County. Set `sold` and write `sold` events for matched rows. |
| `listings.reprocess` | Manual | Run `normalize` again on stored raw records. Sends 0 requests. |
| `listings.openapi_watch` | `jobs.schedule`, weekly | Get `https://redfin.realtyapi.io/openapi.json` (no credit). Alert if the hash changed. |

### 6.4 Outbound allowlist

`jobs.provider` rows for this subsystem:

| Provider key | Hosts | Class | Enabled at install |
|---|---|---|---|
| `realtyapi-redfin` | `redfin.realtyapi.io` | `licensed_api` | No |
| `realtyapi-realtor` | `realtor.realtyapi.io` | `licensed_api` | No |

Rules in `scout.egress`:

1. The module refuses a host that is not in an enabled provider row, before the DNS query.
2. The deny list in code is extended. The module always refuses connections to these domains and their subdomains: `redfin.com`, `zillow.com`, `realtor.com`, `homes.com`, `trulia.com`, `cdn-redfin.com`, `rdcpix.com`, `zillowstatic.com`. No setting can change this list. The fallback of section 9.2 does not change it.
3. The module sends no cookie. It sends a portal URL only in the request body to a provider of class `unblocker_api` (section 9.2). It sends the RealtyAPI key only in the `x-realtyapi-key` header.
4. `jobs.request_log` stores time, provider, run, host, status code, bytes and duration. It does not store the query text or the key.
5. A refused request writes a `jobs.request_log` row with outcome `denied`. It has the host and no other request data.

### 6.5 Reconcile

1. A run is complete for an area only if each part of the area returned 200, no part was "full" (section 5.1, rule 2), and the schema check passed.
2. Compare the row count of each part and each area with the last complete run. A change of more than 30% sets `complete_pull = false` for that area and sends an alert.
3. Check that the unique row count of an area equals the sum of the part counts minus the duplicates between tiles. A difference sets `complete_pull = false` for that area.
4. Only a complete run counts a miss. A run with duplicate rows between pages counts no miss for that area. The count applies only to rows of the same source and the same area.
5. Two misses in sequence set `off_market` and write an `off_market` event. The setting `listing_miss_limit` can change this to 3.
6. A row that comes back writes a `relisted` event.
7. `sold` comes only from the weekly Ada County sold search (section 4.6, rule 8).

### 6.6 Proof that the home IP address sends zero requests to a listing portal

| # | Proof | Pass condition |
|---|---|---|
| P1 | Unit test of `scout.egress` | A request to each denied domain fails. A request to a host outside the allowlist fails. |
| P2 | CI check | No module except `scout.egress` imports an HTTP client or a socket library. |
| P3 | Daily ledger query (below) | Result is 0 `sent` rows each day. `denied` rows show attempts. An alert goes to the owner if a `sent` row matches, or if `denied` rows appear. |
| P4 | Each host in `jobs.request_log` is in a provider host list | 0 unknown hosts. |
| P5 | Content Security Policy on all app pages: `img-src 'self' https://img.scoutguide.net data: blob:`, `connect-src 'self' https://tiles.openfreemap.org` plus the glyph and sprite hosts of the map style. Or serve tiles, glyphs and sprites from the app (the PMTiles file on disk) and keep `connect-src 'self'`. | (a) A test page with an image on a `.invalid` test host shows a CSP error and sends no request. (b) The map loads with the CSP in force. |
| P6 | Packet capture on the Docker bridge for 24 hours after the first refresh (owner runs `tcpdump` on Unraid) | Only the tunnel, DNS and allowlisted hosts appear. |
| P7 | Portal URL check on all outputs | No response of the listing API, no MCP tool result (including `get_record`, `query_data` and row tools), no mail template and no push payload contains a portal image URL. The rule in the next list applies. |
| P8 | Explorer render check | The explorer shows `url_medium`, `url_large`, raw payloads and legacy jsonb as plain text. The rendered page has no link and no image element with a portal host. |

Rule for portal image URLs in outputs:

- The app replaces each `ssl.cdn-redfin.com/photo/` URL with a signed proxy URL (section 7.1). It replaces each other portal image URL (`cdn-redfin.com`, `rdcpix.com`, `zillowstatic.com`) with the text `[portal image URL removed]`.
- This rule applies to the listing API, all MCP tools, mail templates and push payloads.
- The explorer is the only exception. It shows the stored text, because the owner wants to view all tables. It never shows these values as a link or a preview (P8). The CSP of P5 blocks an image load as a second guard.
- MCP tools return photo URLs only when the tool call asks for photos.

```sql
SELECT outcome, count(*) FROM jobs.request_log
WHERE host ~ '(^|\.)(redfin|zillow|realtor|homes|trulia|cdn-redfin|rdcpix|zillowstatic)\.com$'
  AND at >= now() - interval '1 day'
GROUP BY outcome;
```

Limits of this proof:

- P3 finds only a broken deny list or an attempt that the module refused. A request that skips `scout.egress` never reaches the log. P2 and P6 are the real proofs for that case.
- It covers Scout containers and Scout pages. It does not cover other programs on the home network.
- A person can tap "Open on Redfin" in the listing view. The phone browser then opens the Redfin page. That is one human page view, not automated traffic. The server never opens the link.
- The Cloudflare Worker contacts `ssl.cdn-redfin.com` from Cloudflare addresses, not from the home IP address.
- Local Worker runs and browser checks are a risk. Section 5.6 has the rules.

## 7. Pictures

### 7.1 How the app shows pictures

1. The database stores the source URLs in `core.listing_photo`.
2. The API never returns a source URL. It returns a proxy URL: `https://img.scoutguide.net/r/<size>/<path>?e=<expiry>&s=<signature>`.
3. `<path>` is the source path after `https://ssl.cdn-redfin.com`. `<expiry>` is a Unix time 7 days after the API response. `<signature>` is an HMAC-SHA256 of the size, the path and the expiry with a shared key, cut to 16 bytes.
4. The Cloudflare Worker on `img.scoutguide.net`:
   - Checks the signature and the expiry. A wrong signature or a past expiry returns 403.
   - Accepts only paths that start with `/photo/`.
   - Builds the source URL on `ssl.cdn-redfin.com` only. It accepts no other host. Step 0 of section 9.1 needs a second host rule.
   - Sends the request with no cookie and no referrer. Cloudflare adds a `CF-Worker` header with the zone name `scoutguide.net` to each Worker subrequest. The request is thus not anonymous.
   - Uses the size and the path, without `e` and `s`, as the cache key.
   - Caches only HTTP 200 responses with an `image/*` content type, for 30 days. The version number in the source path makes a long cache safe. It adds `Cache-Control: public, max-age=2592000, immutable` to these responses.
   - Caches error responses for 5 minutes at most.
5. The map pin popup and the card use the medium size. The gallery uses the large size.
6. HTML uses `loading="lazy"` and `referrerpolicy="no-referrer"`.

### 7.2 What the app stores

- All photo URLs for each listing (section 4.4). No image file at the start.
- Disk use for images: 0 at the start.

### 7.3 Optional later step: cover-photo copy

Do this only if test T6 shows that old URLs disappear.

- The Worker writes the cover photo (`seq = 0`, medium size) of each listing to a private Cloudflare R2 bucket on the first view.
- Size: about 0.7 GB for 11,000 cover photos (estimate). The R2 free quantity is 10 GB. Cost 0 USD (estimate).
- After a sale, the app can still show one picture.
- The R2 copy stores copies of copyrighted MLS photos. This is more than the link storage that the MLS notice was checked for. It is for private use of the two users only. The owner accepts this with O9.

### 7.4 Requests from the home network for each picture

| Path | What a phone on home Wi-Fi sends | Requests to a Redfin host from the home IP address |
|---|---|---|
| Selected: image proxy | One HTTPS request to `img.scoutguide.net` (Cloudflare) for each picture. A cache hit ends there. A cache miss makes the Worker send one request from Cloudflare to `ssl.cdn-redfin.com`. | 0 |
| Alternative A: direct link | One request to `ssl.cdn-redfin.com` for each picture. A list of 20 cards is 20 requests. A gallery is about 28. | Yes. Normal browser image traffic. Needs an owner yes. |
| Alternative B: download by the worker | The worker downloads each picture. About 240,000 to 300,000 downloads for all pictures (estimate). | Yes, unless it goes through a paid exit. Not recommended. |

Cost of the selected path:

- Workers Free plan: 100,000 requests each day. Two users use far less (estimate). 0 USD.
- Do not use Cloudflare Image Transformations. The free quantity is 5,000 unique transformations each month. Redfin already gives two sizes.

### 7.5 Weak point

- Redfin's image host can refuse requests from Cloudflare Worker addresses. Test T6 answers this before the build depends on it.
- Redfin can link each picture request to `scoutguide.net` through the `CF-Worker` header.
- A proxy URL works for anyone who has it, until its expiry (7 days). MCP results go to Anthropic and Google servers.
- If the host refuses, the owner must select alternative A, or accept listings with no pictures. No other free path keeps the home IP address out.

## 8. Guards

### 8.1 Request counter

1. Table `jobs.provider_usage`: provider, day, month, requests, credits, cost.
2. Before each request: in one transaction, read the counters, compare with the limits of section 5.5, and reserve 1 credit. Refuse if a limit is reached. Then send the request.
3. After each response: read `x-credits-remaining`. Store it in `jobs.provider_usage`. Correct the credit count to the real use of the request.
4. After each response, compare the total vendor balance change in the run with the credits that the counter recorded. At the first difference of more than 2 credits, stop all jobs of the provider. This shows a request that costs more than expected, or a second user of the key.
5. The RealtyAPI MCP server and the Watchlist are not used. Their calls would use credits outside this counter.

### 8.2 Stop rule for errors

| Response | Action |
|---|---|
| 401, 403 | Stop the provider. Alert. No retry. |
| 402 | Stop the provider. Alert "no credits". No retry. |
| 400, 404 | No retry. Record the parameters. Stop the run after 5 such errors. |
| 429 | Wait for `Retry-After`. Retry 2 times at most. Then pause the provider for 1 hour. |
| 500, 502, 503, timeout | Retry 3 times at most, with a longer delay each time (10 s, 60 s, 300 s). |
| 5 failures in sequence, or more than 20% failures in one run | Pause the provider until the next day. Alert. |
| 3 pauses in 7 days | Disable the provider. Alert. The owner enables it again. |
| 200 with zero rows for a part that had rows in the last complete run | Count it as an error. Do not change listings. |

- The pause state is in Postgres. It survives a restart.
- No job retries without a maximum. The old system made about 29,000 failed scrapes in 3 weeks (commit `06f8ae4`).

### 8.3 Schema check

1. Pydantic models for the fields of section 4.3 and 4.5. RealtyAPI publishes no response schema. The models come from the type list below and from the structure file of work package L4a.
2. Top level: `searchResults` is a list. `nextPage` is a boolean.
3. Each row: `propertyId`, `listingId` and coordinates are present.
4. Numeric strings: `priceInfo.amount`, `sqftInfo.amount`, `lotSize.amount` and `hoaDues.amount` are strings or null. The model parses a numeric string to a number. It accepts null. It rejects only text that is not numeric.
5. More than 2% of rows fail: the run is a "schema failure". Write no canonical rows. Keep the raw response. Alert.
6. An unknown status code, listing type or label, or a null status, is a warning. The row gets status `unknown`. The code does not guess.
7. Test fixtures: small synthetic files with the field names and the JSON types of the type list. Do not commit the raw test responses. They contain MLS content (`realtyapi-test.md` section 11).

Measured JSON types of the search rows (survey of all 11,191 rows in the 12 test pages):

| Path | Type | Null count (SLCo, Lehi, Ada) |
|---|---|---|
| `propertyId`, `listingId`, `mlsId` | string | 0 |
| `beds` | int | 288, 22, 214 |
| `baths` | float | 285, 22, 214 |
| `priceInfo.amount` | string | 12, 0, 19 |
| `sqftInfo.amount` | string | 295, 24, 252 |
| `lotSize.amount` | string | 695, 113, 1,031 |
| `hoaDues.amount` | string | 3,104, 244, 1,418 |
| `priceInfo.displayLevel`, `sqftInfo.displayLevel`, `lotSize.displayLevel`, `hoaDues.displayLevel`, `yearBuilt.displayLevel`, `daysOnMarket.displayLevel` | int | 0 |
| `yearBuilt.yearBuilt` | int | 704, 110, 982 |
| `addressInfo.unitNumber` | string | 4,267, 401, 4,417 |
| `addressInfo.centroid.centroid.latitude`, `.longitude` | float | 0 |
| `listingMetadata.listingType` | int | 0 |
| `listingMetadata.searchStatus` | int | 0, 0, 1 |
| `daysOnMarket.listingAddedDate` | ISO text | 0 |
| `daysOnMarket.daysOnMarket`, `daysOnMarket.timeOnRedfin` | string | some |
| `openHouses[].openHouseStart`, `.openHouseEnd` | ISO text | |
| `photoUrls.mediumRes`, `photoUrls.highRes` | list of strings | |
| `propertyType` | int | |
| `brokers.listingBrokerAndAgent.agentName`, `.brokerName` | string | |

Detail response types (raw detail response of the test): `numStories` float, `mortgageCalculatorInfo.propertyTaxRate` float, `homeInsuranceData.homeInsuranceYearlyEstimate` int.

### 8.4 Alerts to the owner

An alert goes to the in-app notification list and to push. A daily summary goes by mail when the mail subsystem works. Alerts contain no portal image URL (P7).

| Event | Alert |
|---|---|
| Use reaches 50%, 80% or 95% of the monthly target | Yes |
| Budget stop, error stop, schema failure | Yes, at once |
| Vendor balance and counter do not agree | Yes, at once |
| Vendor balance covers less than 7 days | Yes |
| Area or part count changes by more than 30% | Yes |
| A search part is "full" and needs a split | Yes |
| OpenAPI file changed | Yes |
| Ledger query of P3 shows a `sent` row | Yes, at once. Disable all providers. |
| Ledger query of P3 shows `denied` rows | Yes |
| Daily summary | Credits today, credits this month, forecast for the month end, cost in USD, balance |

## 9. Fallback routes

### 9.1 Conditions that start a fallback

Start the selected fallback if one condition is true. Do not start it for one bad day.

1. RealtyAPI gives no Redfin data for 48 hours, after the retry rules.
2. RealtyAPI fails for more than 24 hours, 3 times in 30 days.
3. RealtyAPI removes the Redfin API or announces the end of the service.
4. The necessary volume costs more than 50 USD each month at the current prices.
5. Photos, coordinates, price or status are missing for more than 10% of non-builder listings for 7 days.
6. The count for an area is less than 90% of the last good count for 14 days, and a manual phone check confirms it.
7. RealtyAPI terms prohibit storage, or require a business account.
8. The `realtyapi.io` domain is not renewed after 2026-12-20.

Step 0 (same vendor): if only the Redfin endpoints fail and the Realtor.com endpoints work, use `realtyapi-realtor` for at most 30 days. This step is untested.

- It needs a second field map (1 to 2 days, estimate).
- It needs about 1,730 search requests each month (estimate: about 57 requests for each refresh, from the page size of the Realtor.com endpoint in section 3, x 30.4 days).
- Pictures: Realtor.com pictures are on `ap.rdcpix.com`. The Worker and the photo URL check of section 4.4 then need a second host rule for each provider (`ap.rdcpix.com` with a path rule). Without that rule, step 0 gives no new pictures. Existing listings keep their stored Redfin photos.
- ID match: Realtor.com ids do not match Redfin ids. Match by MLS number from the Realtor.com search result, or by `address_key`. A detail request for the MLS number costs 1 credit each.

### 9.2 Fallback 1 (default): the project Redfin collector through an unblocker API

The owner proposed this route. It fits the budget. It is the default unless the owner selects otherwise in O10.

| Item | Value |
|---|---|
| Collector | New `redfin-direct` provider module in the worker. Plain HTTP client. No browser. |
| Endpoints | `gis-csv` for search (350 rows each request), the listing page for photos and details. Stored price bands. |
| Exit | **Unblocker API in direct-API mode.** First: Bright Data Web Unlocker through `https://api.brightdata.com/request` (5,000 free requests each month, then 1.50 USD for each 1,000 successful requests). Second: Zyte API, HTTP request mode (`api.zyte.com`). The worker sends the Redfin URL in the request body. The vendor servers contact Redfin. |
| Egress | Provider class `unblocker_api`. Hosts: `api.brightdata.com` or `api.zyte.com`. The deny list stays unchanged. The worker never opens a connection to a portal host. No `NET_ADMIN` and no `iptables` rule are necessary. |
| Pictures | The listing page gives `ssl.cdn-redfin.com/photo/` URLs. The image proxy of section 7 serves them with no change. |
| Requests | About 2,600 to 5,700 each month (estimate). |
| Cost | 0 to 13 USD each month (estimate). With Bright Data alone, 0 to 7.50 USD for 3,000 to 10,000 requests. |
| Work | 5.5 to 7.5 work days after a trigger (estimate). |
| Daily limit | 400 requests. Run only between 07:00 and 22:00. Stop at the first block. |
| Tests | Parts A to D of `research/egress.md` section 6, then the test ladder of `research/scrape-fallback.md` section 11 (maximum 800 requests). |
| Terms | The Redfin terms prohibit automated access. An unblocker does not change that. The owner must accept this in writing before the build. |

Open questions for Bright Data (`research/egress.md`, verification):

1. Bright Data has not confirmed that it accepts a personal account for Web Unlocker. Its index page says that residential proxies need a KYC-verified business account.
2. The free tier pool covers the Web Unlocker API. The free tier excludes the proxy products. Use of the free credits through native proxy access is not confirmed. Direct-API mode avoids this question (probable, not confirmed).
3. No test sent the Redfin `gis-csv` or listing page through an unblocker.

If one of these questions blocks Bright Data, use Zyte API. If proxy mode is necessary at a later time:

- Define an egress class `relay_only`. In that class, a portal host is permitted only through the configured proxy, and the exit check runs before each batch.
- Exit check: compare the exit address with the home address in `ops.home_ip_log`. Stop if they are equal.
- Use gluetun (method A of `research/scrape-fallback.md` section 8.1) for each VPN or ISP proxy test. Do not give `NET_ADMIN` to the container that holds the RealtyAPI key.

### 9.3 Fallback 2 (optional): HasData Startup

Use this only if the owner accepts 59 USD each month in writing (O10).

| Item | Value |
|---|---|
| Price | **59 USD each month with monthly payment. More than the budget.** 49 USD each month only with an annual payment of about 590 USD (estimate). |
| Volume | 200,000 credits. One Redfin request is 10 credits, so 20,000 requests. Failed requests are not charged. Empty results do use credits (Zillow page). |
| Requests | About 275 for one refresh (estimate, 40 rows each page). Daily refresh about 8,400 each month. With rule A about 11,400 (estimate). |
| Exit | HasData servers. The home IP address contacts `api.hasdata.com` only. |
| IDs | HasData Redfin rows have `id`, `mlsId`, `url`. The ids stay `redfin:<propertyId>`. |
| Weak point | Documentation shows one image URL for each row. A full photo list is not confirmed. |

Steps:

1. Make a HasData account. Use the 100 free requests.
2. Record one listing response and one property response. Check the photo list, coordinates and page size.
3. If the property response has no full photo list, stop. Do not buy a month. Use fallback 1.
4. Buy a HasData month only after step 2 shows a full photo list and the owner accepted 59 USD in writing.
5. Write the `hasdata-redfin` provider module (2 to 3 days, estimate).
6. Make the search list: one `keyword` for each ZIP code of Salt Lake County and Ada County, and one for Lehi.
7. Run one refresh in test mode. Compare the counts with the last RealtyAPI run.
8. Change the provider. Keep the off-market rule off for the first two runs.

### 9.4 Comparison for the owner decision (O10)

| Item | Fallback 1: project collector, unblocker | Fallback 2: HasData |
|---|---|---|
| Monthly cost | 0 to 13 USD (estimate) | 59 USD. More than the budget. |
| Full photo list | Yes, from the listing page (untested through an unblocker) | Not confirmed |
| Work days | 5.5 to 7.5 (estimate) | 2 to 3 (estimate) |
| Terms risk | Owner accepts the Redfin terms conflict directly | Vendor reads Redfin against the Redfin terms |
| Home IP address | Contacts the unblocker vendor only | Contacts `api.hasdata.com` only |
| Recommendation | Default | Only with a written yes for 59 USD |

### 9.5 Is a VPN adequate?

**No. A VPN is not adequate as the only exit path.**

Reasons:

1. Redfin's support page says that Redfin is not compatible with VPNs (read through a search summary only).
2. VPN exit addresses belong to hosting providers. Redfin runs on AWS CloudFront. AWS WAF has managed rules that block VPN and hosting addresses. No source shows that Redfin enables them.
3. The owner wants pictures. Pictures need the listing page or the detail endpoints. Public reports say these return HTTP 403 to clients that are not browsers.
4. A VPN gives one shared address. One block stops all work. Other VPN users can cause that block.
5. The cost is almost the same. Mullvad is 5 EUR each month. An unblocker is 0 to 13 USD each month.

A VPN has one use: step 1 of the test ladder (Mullvad through a gluetun container, maximum 200 requests). That test adds a temporary container. Do not keep it.

Counter-evidence: one public playbook (2026-04) says that `gis-csv` works from datacenter addresses. A VPN can thus be enough for rows with no pictures. The owner rejected a source with no pictures.

## 10. Owner actions

| # | Action | When | Cost |
|---|---|---|---|
| O1 | Open the RealtyAPI dashboard. Record the credit price list, the minimum purchase, the order of use for plan and credits, and any spend alert. Record if overage applies to a credit balance, if an automatic top-up exists, and if Paddle stores the card (test T1). Turn off each one that can be turned off. | Before the build | 0 |
| O2 | Generate a new API key in the dashboard. Delete the old key. Reason: the old key was used in test commands and sits in a working directory. | Before the first purchase | 0 |
| O3 | Move the new key to the server (section 10.1). | Before the first paid request | 0 |
| O4 | Buy prepaid credits through Paddle with a payment card. First purchase: about 50 USD or less, for month 1. Later: about one month of use at one time. Remove the stored card after each purchase if Paddle permits it. | After work packages L1 to L8 pass | About 50 USD, then about 14 to 18.50 USD each month (estimate) |
| O5 | Approve the Cloudflare Worker on `img.scoutguide.net`, with a proxied DNS record. Store the signing key as a Worker secret. | Before test T6 | 0 (Workers Free plan) |
| O6 | Enable the provider `realtyapi-redfin` in the Jobs page. The default after install is disabled. | After O4 | 0 |
| O7 | Run the 24-hour packet capture (P6) on Unraid after the first refresh. | After L14 | 0 |
| O8 | Check the `realtyapi.io` domain registration after 2026-12-20. | 2026-12-21 | 0 |
| O9 | Accept the terms risk of section 12 in writing (a note in this file is enough). This includes the R2 photo copy of section 7.3, if it is built. | Before O4 | 0 |
| O10 | Select the fallback route now, from the comparison of section 9.4. Default: fallback 1. HasData needs a written yes for 59 USD each month. Accept the Redfin terms conflict in writing if fallback 1 is selected. | Before the build | 0 now. Fallback 1: 0 to 13 USD each month at a trigger. Fallback 2: 59 USD each month at a trigger. |

Do not enable a PRO subscription unless the rule of section 5.6 selects it. Do not enable the RealtyAPI Watchlist or the RealtyAPI MCP server.

### 10.1 How the key moves to the server

The key is in the file `realtyapi` in the repository root. Git ignores it. No agent reads it.

1. After O2, put the new key in the file `realtyapi` on the Mac. Do not paste it into a chat, a commit, an issue or a URL.
2. On the Unraid server, create the folder `/mnt/user/appdata/scout/secrets` with mode `700`, owner `root`.
3. Copy the file to the server from the Mac terminal: `scp realtyapi root@<unraid address>:/mnt/user/appdata/scout/secrets/realtyapi_key`. The owner runs this command.
4. On the server, set mode `400` on the file, and the owner to the user id of the worker process.
5. The compose file mounts it into the `worker` container only, as a Docker secret at `/run/secrets/realtyapi_key`. The `app` container does not get it.
6. The worker reads the file at start. It never logs the value. It sends it only in the `x-realtyapi-key` header to `redfin.realtyapi.io` or `realtor.realtyapi.io`.
7. Check: the Jobs page shows "key present" and the last 4 characters only.
8. Delete the file `realtyapi` from the Mac repository folder. The backup copy of the key is in the RealtyAPI dashboard.
9. Include `/mnt/user/appdata/scout/secrets` in the encrypted backup, not in a plain backup.

## 11. Work packages

Each package has pass or fail checks. The packages fit phase 2 ("Listing platform") of `proposal-data-first.md` section 13. File paths follow the repository layout of proposal section 2.2.

| ID | Goal | Files | Depends on | Acceptance checks |
|---|---|---|---|---|
| L4a | Response structure file. Do this first, because the raw test responses are in a temporary folder. | `docs/rebuild/research/realtyapi-structure.md` | None | Each key path of the search and detail responses, with its JSON type, presence count and display-level flags. No listing values and no MLS text. |
| L0a | Pre-purchase test T1 to T5 | `docs/rebuild/research/realtyapi-test.md` (append) | O1 | T1 to T5 results recorded. At most 10 credits used for all of L0a and L0b. A billing method and a search part method are selected by the rules of section 5.6. |
| L1 | Schema additions | `db/migrations/<n>_listing_photo_detail.sql`, `db/schema.sql` | Proposal phase 1 schema | Migration applies on an empty database and on a copy of the migrated database. The new tables, columns and the `coming_soon` status exist. Each new table and column has a comment. |
| L1b | Area polygons | `db/migrations/<n>_listing_areas.sql`, `scout/connectors/area_polygons.py` | L1 | Salt Lake County and Ada County polygons (Census or UGRC), the Lehi municipal polygon (UGRC) and Southeast Boise (City of Boise neighborhood polygons) exist with `collect = true`. No Davis County or Weber County row has `collect = true`. Test points: an unincorporated SLCo point, Meridian, Eagle and Kuna are inside a collection area. A Saratoga Springs point is outside. |
| L1c | Search parts | `db/migrations/<n>_search_part.sql`, `scout/connectors/search_parts.py` | L1b, L4a, L0a (T4) | The tiles cover each collection polygon with no gap. Each tile holds fewer than 800 rows in the test coordinates. |
| L2 | Provider budget and counter | `scout/egress/budget.py`, `db/migrations/<n>_provider_usage.sql` | L1 | Test: credits mode at 0.005 USD with a 50 USD cap refuses credit 10,001. Test: at 0.0065 USD it refuses credit 7,693. Test: PRO mode refuses credit 19,001. Test: a `monthly_cap_usd` of 500 is cut to the 50 USD code ceiling. Test: a `credit_price_usd` of 0.001 stops the provider start. Test: 20 parallel reservations against a limit of 10 give exactly 10. Test: a response that uses 3 credits corrects the counter. |
| L3 | Egress allowlist and deny list | `scout/egress/http.py`, `scout/egress/deny.py` | L2 | P1 and P2 pass. Requests to each of the 8 denied domains fail before DNS and write a `denied` log row. The key does not appear in any log line (test with a fake key). |
| L4 | RealtyAPI client and schema models | `scout/connectors/realtyapi_redfin_client.py`, `scout/connectors/models_redfin.py`, `tests/fixtures/redfin_synthetic/*.json` | L3, L4a | The fixtures use the field names and the JSON types of L4a (price and square feet as strings). The parser reads them. A fixture with 3% bad rows gives a schema failure and writes no rows. A non-numeric price string fails. An unknown status code or a null status gives `unknown` and a warning. No raw test response is in git. |
| L5 | Normalize, area filter and dedupe | `scout/connectors/realtyapi_redfin.py` | L4, L1b | Fixture with duplicate `propertyId` gives one row. A Saratoga Springs point is skipped for Lehi. Builder plan rows (sash or type 5) get `is_builder_plan = true`. Type 4 gives `other` and a warning count. City comes from the polygon. |
| L6 | Raw records, merge, photos and events | same file, `scout/ingest/merge.py`, `scout/ingest/photos.py` | L5 | Same payload twice gives no new raw row and no event. A price change gives one `price_change` event. A change in day count only gives no new raw row. Locked fields survive. Hidden rows stay hidden. Photo upsert by `(listing_id, seq)` works. A photo that is absent from a complete run gets `gone_at`. |
| L7 | Reconcile | `scout/ingest/reconcile.py` | L6 | An incomplete run counts no miss. A run with a "full" part counts no miss for that area. Two complete misses give `off_market`. A 35% count drop sets `complete_pull = false` and sends an alert. A unique count that differs from the sum of the parts sets `complete_pull = false`. |
| L8 | Error stop rules and alerts | `scout/ingest/errors.py`, `scout/jobs/alerts.py` | L2, L7 | Simulated 401, 402, 429 and 500 responses give the actions of section 8.2. The pause survives a worker restart. A balance difference of 3 credits stops the provider after that response. |
| L9 | Detail job (rule A) | `scout/connectors/realtyapi_redfin_detail.py` | L6, L8 | Only new, non-builder listings are queued. The daily limit stops the queue. Utah rows go first. The detail fixture fills `insurance_estimate` and `property_tax_rate` from the `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo` paths. `listing_office` comes from `listingAgents[].brokerName`. History events are not duplicated. |
| L9b | Job registration | `scout/jobs/listings.py`, `db/migrations/<n>_listing_jobs.sql` | L5, L9 | `listings.refresh`, `listings.details`, `listings.openapi_watch` and (if T5 passes) `listings.sold_ada` exist in `jobs.schedule`, disabled at install. A disabled provider starts no job. |
| L10 | Image proxy Worker and URL signing | `cloudflare/img-proxy/worker.js`, `cloudflare/img-proxy/wrangler.toml`, `scout/api/photos.py` | O5 | Tests use a mock origin only. On the deployed Worker: a valid signed URL returns an image. A wrong signature or a past expiry returns 403. A host or path outside `ssl.cdn-redfin.com/photo/` returns 403. A second request is a cache hit. A mock 404 is not cached for more than 5 minutes. No check uses plain `wrangler dev` or a browser load of a portal URL. |
| L0b | Picture test T6 | `docs/rebuild/research/realtyapi-test.md` (append) | L10, O5 | T6 result recorded with the rules of section 5.6. A picture path is selected. |
| L11 | API, MCP, explorer and CSP | `scout/api/listings.py`, `scout/api/security.py`, `scout/mcp/output_filter.py`, `web/src/lib/explorer/cell.svelte` | L10 | P5, P7 and P8 pass. No listing API, MCP, mail template or push output contains a portal image URL. The explorer shows `url_medium` and raw payloads as plain text with no link. The map loads with the CSP in force. |
| L12 | Jobs page usage panel | `web/src/routes/jobs/+page.svelte`, `web/src/lib/jobs/usage-panel.svelte`, `scout/api/jobs.py` | L2, L8 | Shows credits today, this month, forecast, cost in USD, balance, and key presence (last 4 characters). Enable switch works. |
| L13 | Legacy match and picture cleanup | `db/migrate_legacy/listings.sql` | L1, migration of proposal section 4 | Each old Redfin row inside Ada County has a `core.listing_external_id` row. Old Redfin thumbnails become `listing_photo` rows. No migrated row contains a `zillowstatic.com` URL. The first refresh updates matched rows and creates no duplicate. |
| L14 | First live run | none | L0a to L13, O3, O4, O6 | One refresh uses the planned part count (about 15). No part is "full". Counts are within 10% of the test counts after the area filter. P3 gives 0 `sent` rows. P4 gives 0 unknown hosts. |

After L14, the owner runs P6 (O7).

Fallback packages are not built now. Only the provider interface (section 6.2), the `unblocker_api` egress class and the deny list prepare them.

## 12. Risks, terms of use and limits

### 12.1 Limits the owner must know

1. **RealtyAPI is young and unofficial.** Domain registered 2025-12-20. Its status page shows simulated data. No independent user reports were found. It can stop on any day.
2. **Either party may end the agreement at any time.** The refund policy does not cover prepaid credits. A credit balance can thus be lost. Buy credits one month at a time.
3. **Prices changed fast.** The PRO price is 49 USD now. An archived page shows 20 USD on 2026-04-30. The verifier could not read the archive, so this earlier price is not verified. Credits "start at" 0.005 USD. A small purchase can cost more.
4. **RealtyAPI removed Zillow from its public site.** The cause is not published. A similar removal of Redfin is possible.
5. **The data is collected against the portal terms.** Redfin's terms prohibit automated access. The home page of RealtyAPI says "No legal risks" and "Legal Compliance Guaranteed". The terms do not contain these words and give no protection against a portal claim. The legal exposure is probably mainly at RealtyAPI (estimate, not a legal opinion). The practical risk for the owner is a sudden stop.
6. **The MLS notice in the data says personal, non-commercial use by consumers who look for a home.** Scout fits this use. Keep the data and pictures private to the two users. Do not publish them. The R2 copy of section 7.3 stores copies of MLS photos for private use only.
7. **Pictures are not fully private.** A proxy URL works for anyone who has it, for 7 days. MCP results go to Anthropic and Google servers. Redfin sees the `CF-Worker` header with `scoutguide.net` on each picture request from the Worker.
8. **The RealtyAPI terms do not address storage.** They do not prohibit it. They prohibit resale of API access.
9. **RealtyAPI sees the home IP address and each query.** It keeps API logs for 90 days.
10. **No vendor spend limit on PRO.** The app counter is the only real guard on that plan. For credits, overage and automatic top-up are not checked yet (T1). The HTTP 402 stop for credits is documented, not tested.
11. **Untested costs.** Failed requests, empty results, detail requests that cost 2 or 3 credits, and the paid credit price are not measured.
12. **Status meanings are inferred.** Code 128 as "pending" rests on counts: 524 rows against 518 labels in Salt Lake County, 1,219 rows against 1,216 labels in Ada County. It is not documented.
13. **Utah sold prices do not exist** in any portal data. Idaho sold prices are not tested. In Utah, a sold listing and a withdrawn listing both become `off_market`.
14. **Ada County agent names are almost absent** in search results. The detail response has them.
15. **Pictures depend on Redfin's image host.** It can refuse the Cloudflare Worker. Photos can disappear after a sale. Both are untested until T6.
16. **First months cost.** The first load spreads over two months at 0.005 USD, or more months at a higher price, to stay at 50 USD or less each month. Full detail data arrives in about 30 to 35 days at 0.005 USD (estimate).
17. **Data age.** One refresh each day. A price change can be up to 24 hours old. Off-market needs two complete runs.
18. **Search parts are untested.** The tile plan replaces paging, because paging probably skipped about 4% of SLCo rows (estimate). T4 tests the polygon search.
19. **Fallback 1 needs 5.5 to 7.5 work days** and accepts the Redfin terms conflict. Fallback 2 (HasData) costs 59 USD each month, which is more than the budget.
20. **A VPN is not adequate** as the only exit path (section 9.5).

### 12.2 Risks and controls

| Risk | Probability (estimate) | Control |
|---|---|---|
| RealtyAPI stops | Medium in 12 months | All data stays in Scout. Provider interface. Fallback selected in advance (O10). Buy credits one month at a time. |
| Response structure changes | Medium | Schema check, raw records, reprocess job, OpenAPI watch, structure file (L4a). |
| Cost runaway | Low with credits, if T1 passes | USD cap and code ceiling, price floors, counter before each request, balance check after each response, alerts. |
| Missed listings from paging | Medium without search parts | Search parts with one page each, "full" part rule, count checks. |
| Image host refuses the Worker | Not known | Test T6 before the build. Owner decision for alternative A. |
| Home IP traffic to a portal | Low | Deny list, CSP, output filter, explorer plain text, Worker test rules, ledger query, packet capture. |
| False off-market marks | Low | Complete-run rule, no miss after a "full" part or page duplicates, two-miss rule, 30% count check, part sum check. |
| Key leak | Low | Key rotation, file secret in the worker only, no logging. |

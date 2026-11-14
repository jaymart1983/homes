# Subsystem design: local records and home insurance cost for each listing

Date: 2026-11-14. Status: design, revised after two critic reviews. This document changes no code.

Inputs:

- `research/local-records.md` and `research/home-insurance.md`, with their Verification sections.
- `research/realtyapi-test.md`, `research/slc.md`, `research/boise-compare.md`.
- `code/realestate.md`, `design/proposal-data-first.md`.
- Live read checks on 2026-11-14 (this revision): 1 query to SLCo `Land/MapServer/1`, 1 field-list read of the SLC city parcel layer, 1 OpenFEMA query for Utah County. The feasibility critic also made 9 read queries to SLCo, SLC and Ada ArcGIS on the same day. This design marks those facts "critic live check".

Where a verifier corrected a fact, this design uses the corrected fact.
Each value with the word "estimate" is not a measured value.
"Design value" means a value that this design selects. It has no source.

Areas: all of Salt Lake County, the city of Lehi, and the Boise area (Ada County, with southeast Boise as a separate area).

## Decision

- **Route (selected):** RealtyAPI detail fields plus free official county and city open data, plus a calibrated insurance estimate model. Extra cost: 0 USD each month. No new container.
- **Fallback (selected):** "RealtyAPI only". Show the RealtyAPI tax history, the Redfin insurance estimate and `floodInfo`, plus a link to each county and city search page. Use it if the county services stop or change, or if the model fails its calibration check (section 6.5).
  - Limit: the fallback covers only listings with a stored detail response (estimate: 2,000 to 4,000 each month, section 3).
  - For other listings the fallback panel shows "Insurance: no estimate available" and "Tax history: not available". It still shows the county and city links.
- **Test-gated add-on for permits:** the Shovels free plan. The app uses it in an area only if that area passes test T2 (section 4.4).

## 1. Direct answers to the two owner questions

1. **Apify or HasData for permits and real tax data?** HasData: no. It has no permit, tax or assessor product. Apify: only small community scrapers. None is proven for Salt Lake County, Lehi or Ada County. Two permit scrapers show 0 % run success. Do not use either.
2. Real tax data is already available at no extra cost. RealtyAPI gives the tax paid each year (2014 to 2025 in the test), but only for listings with a detail fetch. The county data differs for each area:
   - **Salt Lake County:** the county layer gives the market value, the taxable value and the tax rate free (live check 2026-11-14).
   - **Lehi:** the state LIR layer gives the market value for about 80 % of parcels. It has no taxable value and no tax rate. The rate comes from a manual table. The join from the LIR tax district to that table is not verified (test T3).
   - **Ada County:** the county layer gives the value and the seller's homeowner exemption. It has no tax rate. The rate comes from the manual Idaho TCA levy file. The code-format join is not verified (work package PC-11).
3. Permits are the weak point. No free or cheap source gives a full permit history for a house. The app shows partial data for Salt Lake City and Boise, and a link to each city permit search.
4. **A more accurate home insurance number by API?** This research found no API that gives a real quote to a private person. This is a negative result, checked only for the vendors in section 6.1. The quote APIs that the research found need a partner contract, and most need an agency license.
5. The app can show an estimate with stated inputs and sources: a range from public premium data and house and hazard facts. Its accuracy is not known until the section 6.5 check. Two or three real quotes from an independent agent in each area then correct the model.
6. Flood and earthquake are not in a standard home policy. The app shows them as separate lines.

**Not available (within the budget):**

- Complete permit histories for a house.
- Real insurance quotes by API.
- Earthquake premium data.
- Liquefaction data for Idaho.
- A carrier price table for Idaho.
- Taxable value and tax rate for Lehi in the LIR layer.
- A measured accuracy for any insurance number (before calibration).
- Tax history and the Redfin insurance value for listings with no detail fetch.
- Septic records and current house-level radon results.
- Sale prices in Utah.

## 2. Source table

"Attribute query" = one ArcGIS REST query with `where=<id field>='<apn>'`. "Point query" = one ArcGIS REST query at the listing coordinates (`inSR=4326`). The connector runs the query one time when the listing arrives. The result is stored.

| Data type | Source | Access method | Cost | Salt Lake County | Lehi | Ada County | Join key | Refresh |
|---|---|---|---|---|---|---|---|---|
| Tax paid | RealtyAPI Redfin detail `allTaxInfo[]` | Read from the stored detail response. No extra request. | 0 USD extra (in the 49 USD plan) | Yes (tested) | Probably (not tested) | Probably (not tested) | Listing id | With each detail fetch |
| Assessed value, taxable value, tax rate | SLCo GIS `Land/MapServer/1` (the only value source in Salt Lake County). SLC city parcel layer (zoning and flags only). SGID `Parcels_Utah_LIR` for Lehi. Ada County `Parcels/FeatureServer/5`. | Attribute query by APN first. Point query only when there is no APN or no hit. Attributes only. | 0 USD | Yes. 398,876 parcels (measured once by research, not verified). Fields and units confirmed by live checks on 2026-11-14. | About 80 % of parcels have a value (28,229 of 35,433) | Yes (240,910 rows, 236,127 distinct `PARCEL` values, critic live check). Value and exemption. No tax rate. | APN (normalized, with `county_fips`) | One time for each listing. Again each year after the new tax year. |
| Tax rate (manual table) | Utah State Tax Commission rate for each tax area. Idaho State Tax Commission levy for each TCA. | File, loaded one time each year (work package PC-11) | 0 USD | Not needed (the county layer has `tax_rate`) | Needed. Join not verified (test T3). | Needed. Code format not verified (PC-11). | Tax district or TCA code | Yearly |
| Building permits | SLC `Accela_Permits_v2/MapServer/1`. Boise `PDS_BuildingPermits_HighImpact`. City portal links for all others. | Layer pull. Portal link only. | 0 USD | Salt Lake City only, active permits only, no new permit since 2025-04-03 | None (portal link) | Boise only, 166 high-impact permits, mostly commercial | APN (`ParcelNumber`) | Weekly. Monthly for a layer with the state `stale`. |
| Flood | FEMA NFHL layer 28 (zone). RealtyAPI `/floodInfo` (Flood Factor and flood insurance range). OpenFEMA NFIP v3 (county quartiles). | Local polygon test. 1 credit for each `floodInfo` call. Yearly OpenFEMA query. | 0 USD extra | Yes | Yes (Utah County quartiles) | Yes | Point. `floodInfo` uses FIPS, APN and lat/lng. | Zone: yearly. `floodInfo`: daily batch for selected listings. |
| Wildfire | Utah: FFSL "High Risk WUI Properties" and SLC parcel `WUI` field. Idaho: Ada County `Wildland_Urban_Fire_Interface`, Boise `WildlandUrbanInterface`, National Risk Index tract rating. | Local polygon test | 0 USD | Yes | Yes | Yes | Point | Yearly |
| Earthquake | UGS fault rupture zones, SGID Wasatch Front liquefaction, UGS faults. Idaho: USGS Quaternary faults only. | Local polygon test | 0 USD | Yes | Yes | Faults only. No liquefaction data found. | Point | Yearly |
| Other local records | SLC parcel layer: `ZONING`, `OVERLAYS`, `FP100YR`, `WUI`, `Landmark_Site`. Ada layer: `ZONING`. | Same query as the value | 0 USD | Salt Lake City only | No (later: SGID zoning, fields not examined) | Yes (zoning code) | APN | With the value |
| Insurance estimate | Model in section 6 (NAIC 2023, Utah 2025 carrier table, ICC 2026 cost, hazard flags). Redfin `homeInsuranceYearlyEstimate` as a second value. | Pure function in the worker. No request. | 0 USD | Yes | Yes (Salt Lake County carrier spread used, an assumption) | Mid only from data. Low and high are guesses (estimate). | Listing id | When inputs change. Constants: yearly. |

The hazard layers are reference map layers. They are imported into `core.ref_feature` one time each year. The Utah layers come from `proposal-data-first.md` 7.5. The Idaho layers are not in 7.5, so work package PC-5 imports them (section 10). This subsystem reads them with SQL. It sends no request for each listing.

## 3. What RealtyAPI already gives, and which gaps stay

From `realtyapi-test.md` sections 8 and 12. Each item is in the detail response (1 credit), except where stated.

| Data | Path | Use in this subsystem |
|---|---|---|
| Tax paid each year | `belowTheFold.publicRecordsInfo.allTaxInfo[]` (`rollYear`, `taxesDue`) | `core.tax_history` |
| Old land and improvement values | `allTaxInfo[].taxableLandValue`, `.taxableImprovementValue` (older rows only) | `core.tax_history` |
| APN | `publicRecordsInfo.basicInfo.apn` | Join key |
| Year built, stories, finished square feet | `basicInfo` | Model inputs |
| Property tax rate | `mortgageCalculatorInfo.propertyTaxRate` (0.4326 = percent of price) | Second value next to the county rate |
| Redfin insurance estimate | `mortgageCalculatorInfo.homeInsuranceData.homeInsuranceYearlyEstimate` | Second value. Fallback. |
| Pool flag | `homeInsuranceData.hasPrivatePool` | Model factor |
| Roof, construction, heating (MLS text) | `amenities.superGroups[]` | Model factors when present |
| Flood | `GET /floodInfo` (1 extra credit). `lowInsurancePrice` and `highInsurancePrice` were 507 and 1,088 in the test. Unit: probably USD each year, not confirmed. | Flood line |
| Climate risk | `GET /climateRisk` (1 extra credit) | **Not used.** It is ZIP level, not house level. |

Gaps that stay after RealtyAPI:

- Building permits. RealtyAPI has no permit endpoint.
- Current market value and taxable value. The detail has only the tax amount for recent years.
- Tax district, tax rate of the district, zoning and overlays.
- Earthquake and liquefaction data.
- A real insurance quote.
- Sale prices in Utah. Utah does not publish them.

Important limit: the tax history and the Redfin insurance value exist only for listings with a stored detail response. The listing design fetches details only for some listings (estimate: 2,000 to 4,000 each month). Other listings show county data and the model estimate only.

## 4. Building permits

### 4.1 Coverage for each city

| City or area | Source | Usable in the app | Note |
|---|---|---|---|
| Salt Lake City | `maps.slc.gov/.../Accela/Accela_Permits_v2/MapServer/1` | Partial hint | 4,243 active permits. `OpenedDate` 2021-01-04 to 2025-04-03. Probably stopped updating. Active permits only. |
| Salt Lake City | Accela Citizen Access portal, monthly PDF reports | Link only | Full records. No API. |
| West Valley City, West Jordan, Sandy, South Jordan, Draper, Riverton, Murray, Taylorsville, Lehi | City portals (PLL, Cityworks, CityView, Onlama, eProcess360, Civic Access; most not verified) | Link only | Search pages. No API. |
| Unincorporated Salt Lake County and metro townships | Greater Salt Lake MSD portal | Link only | Software not verified |
| Herriman, Millcreek | Not found | No | Portal not found |
| Cottonwood Heights, Holladay, Midvale, South Salt Lake, Bluffdale, other SLCo towns | Not researched | No | Find the portal link in WP PC-6a |
| Boise | `PDS_BuildingPermits_HighImpact` layer | Partial hint | 166 permits, 2014 to 2026, mostly commercial |
| Boise | PDS Online reports (PDF or Excel) and permit portal | Link only | No API |
| Meridian | Accela Citizen Access | Link only | |
| Eagle, Star | iWorQ (contractor login) | Link only | |
| Kuna, unincorporated Ada County, Garden City | Not found or not researched | No | Find the portal link in WP PC-6a |

### 4.2 Collector design

1. One connector `permits_open_layers` in the `worker` container. It pulls each layer one time each week.
2. Each pull reads the full layer in pages of 2,000 records. Salt Lake City: 3 requests. Boise: 1 request.
3. The connector requests only these fields: permit number, permit type, parcel number, address, work description, type of work, job value, square feet, units, applied, issued, finaled or certificate date, status.
4. The connector never requests applicant name, phone, e-mail or owner fields. A unit test checks the `outFields` list.
5. The connector normalizes the parcel number to `apn_norm` (section 5.3).
6. A staleness check runs after each pull. If the newest opened or received date did not change in 90 days, the source gets the state `stale`. The UI then shows "This city layer may not be current".
7. The connector pulls a layer with the state `stale` one time each month, not each week. It returns to weekly pulls when the newest date changes.
8. Today the Salt Lake City layer is already stale by this rule.

### 4.3 Portal links

- A seed table `core.permit_portal` holds one row for each city: city name, portal URL, software name, verified flag.
- The listing panel shows "Search permits at <city> portal". It shows the APN with a copy button.
- The app never opens a portal page itself. Only the person opens it, by a tap.

### 4.4 Test T2: Shovels free plan (decision gate)

Facts: free plan, 500 credits each month, 1 year of history, 10 results for each query. The next plan costs 599 USD each month. Coverage of Salt Lake City, Lehi and Boise is not verified. The research reports "1 credit for each record", but no verifier checked this rule again. The credit cost of an address-to-ID lookup is not known.

The 1-year window matters. On 2026-11-14 the free plan shows only permits issued after about 2025-11-14. Many houses built in 2025 got their building permit in 2024 or early 2025, outside the window.

Test:

1. The owner creates a free Shovels account. Claude does not create the account.
2. The owner confirms the credit rule on the account page before the test starts. Record it in the test file.
3. Select 5 listings in each area (Salt Lake County, Lehi, Ada County) with a permit that is probably inside the window:
   - year built 2026, or
   - the status "under construction" or "to be built", or
   - an address from the SLC or Boise permit layer with an issue date after 2025-11-14.
4. Select 5 more listings in each area at random. These give the hit rate only.
5. Query Shovels for the first address only. Record the credits that this query used (lookup and results).
6. Calculate the cost of the remaining 29 queries. Continue only if the total stays at 400 credits or less.
7. Record each result in a test file `docs/rebuild/research/shovels-test.md`.

Rule:

- An area **passes** if Shovels returns a building permit for 4 or more of its 5 new houses, and each permit has an issue date and a description.
- If an area passes, enable the Shovels connector for that area only.
- If an area fails, the area keeps portal links only. Do not test again for 6 months.
- If an area had fewer than 5 houses that meet step 3, record "not tested". Do not record "fail".
- Never upgrade to a paid Shovels plan. It costs more than the budget.

Use after a pass:

- A daily worker batch queries Shovels for listings that a person saved as a favorite since the last batch. A tap never starts the request.
- A hard limit of 400 credits each month stops the connector before the 500-credit limit.

### 4.5 Cities with no usable source

All cities except Salt Lake City and Boise have no machine source. Salt Lake City and Boise have partial sources only. A complete permit history for a house is not available within the budget.

## 5. Tax and assessor data

### 5.1 Sources and queries

| Area | Query | Fields to request (no owner fields) |
|---|---|---|
| Salt Lake County | `apps.saltlakecounty.gov/slcogis/rest/services/Land/MapServer/1`. Attribute query on `parcel_id`, else point query. `returnGeometry=false`. | `parcel_id`, `tax_dist`, `tax_rate`, `tax_year`, `property_type`, `year_built`, `total_sq_ft`, `abv_grnd_sf`, `total_full_mkt`, `full_mkt_total_land`, `full_mkt_total_bldg`, `taxable_value` |
| Salt Lake City only | `maps.slc.gov/server/rest/services/Accela/AccelaPermit/FeatureServer/0`. Attribute query on `PARCEL_PIN`, else point query. | `PARCEL_PIN`, `UNIT`, `ZONING`, `OVERLAYS`, `FP100YR`, `WUI`, `Landmark_Site`, `ModDate`. Fallback fields (used only when the county layer fails): `TOTAL_FULL_MKT`, `FULL_MKT_TOTAL_LAND`, `TAXABLE_VALUE`, `TAX_RATE`. |
| Lehi | `services1.arcgis.com/99lidPhWCzftIe9K/.../Parcels_Utah_LIR/FeatureServer/0`. Attribute query on `PARCEL_ID`, else point query. | `PARCEL_ID`, `TOTAL_MKT_VALUE`, `LAND_MKT_VALUE`, `PROP_CLASS`, `PRIMARY_RES`, `BLDG_SQFT`, `BUILT_YR`, `CONST_MATERIAL`, `TAX_DISTRICT`, `CURRENT_ASOF` |
| Ada County | `services2.arcgis.com/dgGjZc6xAH5m5JyP/arcgis/rest/services/Parcels/FeatureServer/5`. Attribute query on `PARCEL`, else point query. | `PARCEL`, `PROPUNIT`, `PROPYEAR`, `PROPCODE`, `ZONING`, `CODEAREA`, `TOTALVALUE`, `HOMEEXEMPT` |

Live check of the test parcel `15134280190000` on 2026-11-14:

| Field | SLCo county layer | SLC city layer (critic live check) |
|---|---|---|
| Market value | `total_full_mkt` = 351,800 | `TOTAL_ASSESSED` = 355,000. `FULL_MKT_PRCL_TOTAL` = 82,700 (a part of the value, not the total). |
| Taxable value | `taxable_value` = 193,490 | 195,250 |
| Tax rate | `tax_rate` = 0.009611 (a fraction, not a percent) | `TAX_RATE` = 0.00924 |
| Tax year | 2026 | not stated |
| Other | `tax_dist` = 01V, `total_sq_ft` = 1,200, `year_built` = 1952 | |

The two layers give different values. The precedence rule in 5.2 selects one.

Fallback inside Salt Lake County: if `Land/MapServer/1` fails or changes, use the SLC city fallback fields for Salt Lake City parcels. For other parcels use SGID `Parcels_SaltLake_LIR`. It has value but no tax rate and no taxable value.

Rules for the query client:

- Read the JSON `error` object. ArcGIS can return an error with HTTP 200.
- When the listing has an APN (from RealtyAPI or an earlier match), send the attribute query first.
- Send a point query (`esriSpatialRelIntersects`, `inSR=4326`) only when there is no APN or the attribute query has no hit. Do not use a box. The old `assessor.py` used a box and could return a neighbor's parcel.
- Do not request owner names or mailing addresses. A unit test checks each `outFields` list.

### 5.2 Field map to the database

New table `core.parcel` (one row for each parcel and tax year):

| Column | SLCo county layer | SLC city layer | Lehi (LIR) | Ada County |
|---|---|---|---|---|
| `county_fips` | 49035 | 49035 | 49049 | 16001 |
| `apn_raw` | `parcel_id` | `PARCEL_PIN` | `PARCEL_ID` | `PARCEL` |
| `apn_norm` | rule in 5.3 | rule in 5.3 | rule in 5.3 | rule in 5.3 (keeps the letter prefix) |
| `unit` | | `UNIT` | | `PROPUNIT` |
| `tax_year` | `tax_year` | | year of `CURRENT_ASOF` | `PROPYEAR` |
| `market_value` | `total_full_mkt` | fallback only: `TOTAL_FULL_MKT` | `TOTAL_MKT_VALUE` | `TOTALVALUE` |
| `land_value` | `full_mkt_total_land` | fallback only: `FULL_MKT_TOTAL_LAND` | `LAND_MKT_VALUE` | |
| `building_value` | `full_mkt_total_bldg` | | | |
| `taxable_value` | `taxable_value` | fallback only: `TAXABLE_VALUE` | null | `TOTALVALUE` − `HOMEEXEMPT` (seller's value) |
| `exemption_amount` | | | | `HOMEEXEMPT` (seller's exemption) |
| `tax_district` | `tax_dist` | | `TAX_DISTRICT` | `CODEAREA` (raw, normalized in PC-11) |
| `tax_rate` | `tax_rate` (fraction) | fallback only: `TAX_RATE` | from `ref.tax_rate` | from `ref.tax_rate` |
| `year_built` | `year_built` | | `BUILT_YR` | null (use RealtyAPI) |
| `building_sqft` | `total_sq_ft` | | `BLDG_SQFT` | null (use RealtyAPI) |
| `construction` | null | | `CONST_MATERIAL` | null |
| `zoning` | | `ZONING` | | `ZONING` |
| `flags` (jsonb) | | `OVERLAYS`, `FP100YR`, `WUI`, `Landmark_Site` | `PRIMARY_RES`, `PROP_CLASS` | `PROPCODE` |
| `source_id`, `fetched_at` | provenance | provenance | provenance | provenance |

Precedence rule for Salt Lake City parcels:

1. Value, land value, taxable value and tax rate come only from the SLCo county layer. The panel shows its `tax_year`.
2. The SLC city layer gives only `ZONING`, `OVERLAYS`, `FP100YR`, `WUI` and `Landmark_Site`. The city row joins on `PARCEL_PIN`.
3. The city value fields are used only when the county layer fails. The panel then shows "value from Salt Lake City layer".
4. Never use `FULL_MKT_PRCL_TOTAL` as the market value.

Other new tables:

- `core.tax_history`: `listing_id`, `apn_norm`, `roll_year`, `taxes_due`, `land_value`, `improvement_value`, `source_id`. Filled from the stored RealtyAPI detail. No request.
- `ref.tax_rate`: `state`, `year`, `district_code`, `district_code_raw`, `rate`, `source_url`. Loaded one time each year for Lehi tax districts and Ada County TCAs (work package PC-11).
- `ref.tax_rule`: `state`, `year`, `residential_taxable_share` (Utah 0.55), `exemption_percent` and `exemption_cap` (Idaho), `source_url`.
- `core.listing_context` (from `proposal-data-first.md`) gets these columns: `parcel_id`, `parcel_match` (`apn`, `point`, `buffer`, `address`, `none`), `flood_zone`, `flood_factor`, `wui_flag`, `liquefaction_class`, `fault_rupture_zone`, `fault_distance_m`.

### 5.3 Join rule

1. Normalize the APN: change letters to uppercase. Keep letters and digits only. Remove spaces, dashes and dots.
   - Example: `07-25-301-003-0000` becomes `07253010030000`. Redfin gives `15134280190000`.
   - Ada example: `R0044300030` stays `R0044300030`. The letter prefix is a part of the key. Ada has `R` and `O` prefixes (critic live check).
2. The match key is (`county_fips`, `apn_norm`).
3. Remove duplicate rows with the same key. Ada has 240,910 rows but 236,127 distinct `PARCEL` values (critic live check). Keep the row with the newest `PROPYEAR`. If the rows still differ, keep the first and store `duplicate_rows` in the flags.
4. Send the attribute query by APN first (section 5.1). If it has a hit, store `parcel_match = apn`.
5. If there is no APN or no hit, use the point query. Store `parcel_match = point`.
6. If the point is in no parcel, query again with a 5 m buffer. Store `parcel_match = buffer`. The UI shows "matched by location, may be a neighbor parcel".
7. Condo or a stack of parcels at one point: compare the unit number in the listing address with `PROPUNIT` (Ada) or `UNIT` (SLC). If no unit matches, store `parcel_match = none` and show no parcel value.
8. The UI shows "matched by location" for `point`.

Test T1 (before the Ada and Lehi connectors are final):

- Read the APN of one Boise listing and one Lehi listing from a stored detail response.
- Compare each with `PARCEL` (Ada) or `PARCEL_ID` (Lehi LIR) at the same point.
- Utah County LIR uses 9-digit APNs (example `421231420`, `local-records.md`). The only Redfin APN seen so far is a 14-digit Salt Lake County number. The Lehi format is not verified.
- Rule: if the keys match after normalization, use the APN query for that county. If not, write a format map, or use the point query only.

Test T3 (before the Lehi tax estimate ships):

- Take the `TAX_DISTRICT` of one Lehi parcel.
- Find the same code in the Utah State Tax Commission tax-area rate file.
- Record the result and the rate in `docs/rebuild/research/tax-join-test.md`.
- If the codes do not match, write a format map in PC-11, or show "rate not available" for Lehi.

### 5.4 Estimated tax for the couple as new owners

The tax that the seller paid can differ from the tax of a new owner. The panel shows two lines.

- "Tax paid by the current owner, <year>": from `core.tax_history`.
- "Estimated tax for you (estimate)":
  - Salt Lake County and Lehi: `market_value × 0.55 × tax_rate`. Utah exempts 45 % of the market value of a primary residence, so 55 % is taxed. The SLCo `tax_rate` is a fraction (live check: 0.009611).
  - Check value for the test parcel: 351,800 × 0.55 × 0.009611 = 1,860 USD. The layer also gives `taxable_value` 193,490 × 0.009611 = 1,860 USD.
  - Ada County: `(market_value − exemption) × TCA levy rate`, with `exemption = min(exemption_percent × eligible value, exemption_cap)`. `boise-compare.md` quotes the Idaho State Tax Commission page: 50 % of the value of the home and up to one acre of land, maximum 125,000 USD, for 2021 to 2025. PC-11 verifies both values for the current year and stores them in `ref.tax_rule`.
  - Lehi: the same Utah formula. It shows "rate not available" until test T3 passes.
- The real bill comes from the county Treasurer. The panel links to the Treasurer search page.

## 6. Home insurance

### 6.1 Direct statement about real quotes

- This research found no API that gives a real home insurance quote to a private person. This is a negative result. It was checked only for the vendors in this list.
- Lemonade, Branch, Matic and Steadily need a partner contract. Most also need an agency license.
- Hippo: no public developer portal found (third-party review).
- Verisk: no published price. Insurer and policy-system integrations only.
- Cotality (CoreLogic): no published price, "Contact Sales" (secondary source).
- First Street: request form under MSCI terms. No published price. No free tier found. RealtyAPI already resells its flood values.
- Canopy Connect only reads existing policies. Price: 100 USD each month billed annually, or 120 USD billed monthly. Not useful.
- A real quote needs the credit-based insurance score and the claims history of the buyer. A listing does not have these.
- The app does not automate quote web forms. They collect personal data.

### 6.2 Estimate model: inputs

| Input | Source |
|---|---|
| `sqft` | Listing (RealtyAPI), else parcel `building_sqft` |
| `price` | Listing, for the fallback of `C` |
| Year built | Listing, else parcel |
| Construction | Lehi: `CONST_MATERIAL`. Others: MLS amenity text. Else "frame" (default). |
| Pool | RealtyAPI `hasPrivatePool` |
| Roof age | MLS text when it names a new roof. Else "unknown". |
| Utah wildfire | FFSL high-risk WUI polygon or SLC `WUI` field |
| Idaho wildfire | Ada County or Boise WUI polygon, or National Risk Index tract wildfire rating |
| Flood zone | NFHL polygon |
| Liquefaction, fault rupture | SGID and UGS polygons (Utah) |
| Constants | Seed file `ref.insurance_param`, with a version: NAIC 2023 HO-3 band table, Utah 2025 Taylorsville values, ICC 2026 cost, factors, `T_ID`, `k_area` |

Reference scenario of the Utah 2025 carrier table (Taylorsville 84123, `home-insurance.md` 5.2): HO-3, dwelling 450,000 USD, house 10 years old, fire protection class 1 to 6, liability 300,000 USD, deductible 1,000 USD, no discounts. 15 carriers.

| Taylorsville 2025 | Brick | Frame |
|---|---|---|
| 25th percentile | 939 | 956 |
| Median | 1,382 | 1,488 (a different carrier than the brick median) |
| 75th percentile | 3,057 | 2,652 |

Assumptions of the model (unsourced estimates):

1. The premium changes with `C` in the same shape as the NAIC 2023 Utah or Idaho band averages.
2. The Taylorsville spread (25th and 75th percentile relative to the median) is valid for all ZIP codes in Salt Lake County.
3. The same spread is valid for Lehi in Utah County.
4. The age factors in step 4 of 6.3 are relative to the 10-year-old reference house.
5. Idaho has the low and high factors 0.80 and 1.35 and the trend `T_ID` = 1.15. These have no data.

### 6.3 Estimate model: formula

All outputs are estimates.

Step 1, dwelling coverage:

```
C = sqft × 175.92 × k_region         # ICC 2026, R-3, type VB. k_region = 1.0 at the start.
C = 0.75 × price                     # only when sqft is missing (estimate)
```

ICC says that its table is for permit fees, not for construction estimates.

Step 2, the NAIC curve `N(C, state)`:

1. Each closed NAIC band gives one anchor point: x = band midpoint, y = band average.
   - Example: the band 400,000 to 449,999 gives (425,000, 984). The band 450,000 to 499,999 gives (475,000, 1,055).
2. The open top band (1,000,000 and over) gives the anchor (1,250,000, band average). 1,250,000 is a design value.
3. Between two anchors: linear interpolation.
4. Below the lowest anchor: use the y value of the lowest anchor (design value). The curve does not go down below the lowest band.
5. Above the top anchor: `N = y_top × C / 1,250,000` (estimate).

With the band rows in section 5.1 of `home-insurance.md`, the anchors are 262,500 / 312,500 / 375,000 / 425,000 / 475,000 / 550,000 / 650,000 / 850,000 / 1,250,000. PC-1 adds the anchors of any band that section 5.1 left out (section 10).

Step 3, base range:

```
S(C) = N(C, state) / N(450,000, state)     # shape factor. S(450,000) = 1.

Utah (Salt Lake County, Lehi), anchored at the Taylorsville 2025 values:
  brick:  low = 939 × S    mid = 1,382 × S          high = 3,057 × S
  frame:  low = 956 × S    mid = 1,382 × 1.02 × S   high = 2,652 × S
  # frame is also the default when the type is unknown.
  # 1.02 = median carrier frame/brick ratio. It applies to the mid only.

Idaho (Ada County):
  mid  = N(C, ID) × T_ID              # T_ID = 1.15, trend 2023 to 2026. Unsourced estimate.
  low  = mid × 0.80                   # estimate, no data
  high = mid × 1.35                   # estimate, no data
  frame (default): multiply low, mid and high by 1.02 (estimate)
```

Utah has no trend factor. The anchor at 450,000 USD is the 2025 market. The ratio 1,382 / 1,055 = 1.31 is the observed change from the 2023 state band average to the 2025 Taylorsville median. It comes from one ZIP code.

The ratio method keeps low / mid and high / mid fixed for all `C`. So the low value does not fall far below the market at small `C`.

Check values with the section 5.1 band rows only (roof age known, no other factors):

| Case | `N(C, UT)` | `S` | Low | Mid | High |
|---|---|---|---|---|---|
| Utah, C = 450,000, brick | 1,019.5 | 1.0000 | 939 | 1,382 | 3,057 |
| Utah, C = 450,000, frame | 1,019.5 | 1.0000 | 956 | 1,410 | 2,652 |
| Utah, C = 600,000, brick (inside a band span) | 1,211.0 | 1.1878 | 1,115 | 1,642 | 3,631 |
| Utah, C = 211,104, brick (below the lowest anchor) | 853.0 | 0.8367 | 786 | 1,156 | 2,558 |
| Idaho, C = 450,000, brick | 1,137.5 (ID) | | 1,046 | 1,308 | 1,766 |

C = 211,104 is the RealtyAPI test listing (1,200 sq ft × 175.92). Its result changes when PC-1 adds bands below 250,000 USD.

Step 4, house factors (multiply low, mid and high, except where stated):

| Factor | Value | Basis |
|---|---|---|
| Frame | Utah: frame column (step 3). Idaho: 1.02. | Median carrier frame/brick ratio in the Taylorsville table is about +2 % |
| Built before 1960 | 1.10 | Estimate |
| Built after 2015 | 0.90 | Estimate |
| Private pool | 1.05 | Estimate |
| Inside the Utah high-risk wildfire boundary | 1.25, plus the HB 48 fee as a note | Estimate. The fee depends on structure area. |
| Idaho: inside the Ada or Boise WUI polygon, or tract wildfire rating "Relatively High" or higher | 1.15 | Estimate |
| Roof age unknown | high × 1.15 only | Estimate. Example: Utah brick at 450,000 gives high 3,516. |

Step 5, calibration: multiply low, mid and high by `k_area` when the area is calibrated (section 6.4).

Step 6, separate lines (not added to the home policy):

- **Flood:** RealtyAPI `floodInfo` low and high, when the app called it. Unit: probably USD each year, not confirmed. Else the OpenFEMA NFIP quartiles for the county and zone group:

  | County | Zone group | Policies | 25th pct | Median | 75th pct |
  |---|---|---|---|---|---|
  | Salt Lake (49035) | A | 211 | 540 | 723 | 957 |
  | Salt Lake (49035) | X, B, C | 378 | 397 | 486 | 687 |
  | Utah County (49049), for Lehi | A | 200 | 609 | 783 | 983 |
  | Utah County (49049), for Lehi | X, B, C | 218 | 466 | 746 | 1,010 |
  | Ada (16001) | A | 695 | 762 | 1,082 | 1,324 |
  | Ada (16001) | X, B, C | 498 | 774 | 1,083 | 1,270 |

  - Filter: single-family (`occupancyType` 1 or 11), primary residence, policy effective date 2025-10-01 to 2026-09-30. Value: `policyCost` (premium plus fees), USD each year.
  - Median building coverage: 250,000 USD in each row.
  - The Utah County rows are from one query in this revision (2026-11-14). The quartile method can differ slightly from the other rows. They cover all of Utah County, not Lehi only.
  - These are costs of existing policies. They are not a price for a new buyer. A new buyer's premium can differ.
  - The X, B, C rows are the cost for owners who chose flood insurance.
  - Mark "required by lender" for zone A or V.
- **Earthquake:** "Quote required". Show the liquefaction class and the fault rupture flag. No primary source for earthquake premiums was found. Fill a value only after a real quote.

`floodInfo` rule:

1. A daily worker batch selects listings with no `floodInfo` result that are in a FEMA A or V zone, or that a person saved since the last batch.
2. The batch takes the APN from the detail response. If there is no detail, it takes the APN from the matched county parcel.
3. Each call costs 1 credit. A monthly cap of 200 calls stops the batch.
4. Before the first run, count the listings in A or V zones from the NFHL overlay. If the count is more than 200, spread the backfill over several months under the cap.
5. A tap never starts a call.

Estimate: fewer than 200 calls each month after the backfill.

Output row `core.insurance_estimate`: `listing_id`, `method_version`, `computed_at`, `ho3_low`, `ho3_mid`, `ho3_high`, `flood_low`, `flood_mid`, `flood_high`, `flood_required`, `flood_source`, `earthquake_note`, `redfin_estimate`, `inputs` (jsonb: C, N, S, construction column, factors), `calibrated`, `k_area`.

### 6.4 Calibration with real quotes

1. Select 3 listings in each area: one older house, one newer house, one house in a hazard zone.
2. The couple asks one independent agent in each area for an HO-3 quote on each house. Ask for liability 300,000 USD and deductible 1,000 USD. Agents normally use their own replacement-cost tool for the dwelling limit, so record the limit that the agent used.
3. In Utah, also ask for flood and earthquake quotes on the same houses.
4. Ask for several carriers. Note: Bear River Mutual is low in the Utah table partly because its row uses a 2,500 USD deductible.
5. Enter each quote in `core.insurance_quote`: listing, carrier, date, line (HO-3, flood, earthquake), dwelling limit, deductible, premium.
6. For each area with 3 or more HO-3 quotes, the app calculates `k_area = median( (premium / dwelling_limit) / (model_mid / C) )`. This compares the premium for each 1,000 USD of coverage, so a different dwelling limit does not change `k_area`.
7. Repeat each year, or when NAIC publishes a new report.

The quotes need the couple's personal data. The couple asks for them. The app only stores the results.

### 6.5 Check that keeps or drops the model

Run this check when an area has 3 or more HO-3 quotes.

1. For each quote, calculate `k_area` from the other quotes only (leave one out).
2. Calculate the error of the calibrated model mid against the quote.
3. Calculate the error of the Redfin estimate against the same quote. Use only quotes for listings with a stored detail response.

Rules, applied in this order. The first rule that is true selects the result:

1. If both median errors are more than 35 %, show only the real quotes and the fallback values. Label them "low confidence".
2. If the Redfin error is lower than the model error for most quotes, show the Redfin value as the primary value and the model range as a second value. Listings with no detail fetch show the model range only, labeled "second value".
3. If the median model error is 35 % or less, keep the model as the primary value.
4. Else, show the model range with the label "low confidence".

The 35 % limit is a design value. Carrier prices in one ZIP code differ by about 8 times, so 3 quotes give a noisy `k_area`.

### 6.6 Label in the UI

- Title: "Insurance estimate (not a quote)".
- Range (Utah example: C = 450,000 USD, frame, roof age known, no other factors): "About 960 to 2,650 USD each year (estimate). Half of the carriers in a 2025 Utah state sample priced a similar house in this range. Accuracy for this house is not known until calibration."
- Middle value, Utah: "Median carrier price, 2025 Taylorsville sample, scaled: 1,410 USD (estimate)."
- Middle value, Idaho: "State average (2023, trend-adjusted): <value> USD (estimate)."
- Status: "Calibrated with 3 quotes, 2026-12" or "Not calibrated".
- Second value: "Redfin estimate: 1,039 USD (method not published)". When there is no detail fetch: "Redfin estimate: not available".
- Separate lines: "Flood: not included in home insurance" and "Earthquake: not included. Quote required."
- Detail panel: the sources (NAIC 2023, Utah 2025 table, ICC 2026, OpenFEMA, hazard layers), the reference scenario of 6.2, each factor, and the assumption list of 6.2. It includes the note "Idaho: T = 1.15 is an unsourced estimate".

The MCP server returns the same row through one read tool `get_property_context(listing_id)`. The AI can then explain each factor.

## 7. Rules that protect the home IP address

All requests go through the egress module of `proposal-data-first.md` section 6: one path, an allowlist, a budget, a ledger and the block rule (a 403 or 429 pauses the provider).

| Host | Purpose | Rate limit | Volume (estimate) |
|---|---|---|---|
| `redfin.realtyapi.io` | Detail (already in the listing budget), `floodInfo` | Listing connector limit | Fewer than 200 extra credits each month |
| `apps.saltlakecounty.gov` | SLCo parcel query | 1 request each 2 s, 3,000 each day | Backfill about 5,700. Then about 1,500 each month. |
| `maps.slc.gov` | SLC parcel query, SLC permit layer | 1 request each 2 s, 2,000 each day | Backfill about 2,000. Then fewer than 1,000 each month. |
| `services1.arcgis.com` (path prefixes `/99lidPhWCzftIe9K/` and `/WHM6qC35aMtyAAlN/` only) | Lehi LIR query, Boise permit layer | 1 request each 2 s, 2,000 each day | Backfill about 650. Then fewer than 300 each month. |
| `services2.arcgis.com` (path prefix `/dgGjZc6xAH5m5JyP/` only) | Ada parcel query | 1 request each 2 s, 3,000 each day | Backfill about 4,600. Then about 1,000 each month. |
| `www.fema.gov` | OpenFEMA NFIP quartiles (3 counties × 2 zone groups) | 1 request each 5 s | 6 requests each year |
| Shovels API host (record the host at test T2) | Permits, only after a pass | 1 request each 5 s, 400 credits each month | 0 until T2 passes |

The egress module of `proposal-data-first.md` 6.2 has an allowlist by host only. This design needs an optional path-prefix list for each provider in `jobs.provider`. Work package PC-4 adds it, with an egress test.

Rules:

1. A UI tap or an MCP tool never starts a request. They read stored rows. Saved listings go into the next daily worker batch.
2. The hazard layers come from the yearly reference-layer import. This subsystem sends no hazard request for each listing.
3. The deny list in code stays: `redfin.com`, `zillow.com`, `realtor.com`, `homes.com`, `trulia.com`, and also each city permit portal host. The app never opens a portal.
4. `ffLink` (First Street) and the Treasurer pages are links for a person only. The worker never fetches them.
5. The connectors do not use Apify, HasData or any scraper.
6. After 3 blocks in sequence, the provider is disabled. The owner gets a notice.

The counts above are estimates from the RealtyAPI listing counts (10,946 unique properties).

## 8. Monthly cost

| Item | Cost |
|---|---|
| County and city open data | 0 USD |
| RealtyAPI detail and `floodInfo` | 0 USD extra. Inside the 49 USD PRO plan (20,000 requests). |
| OpenFEMA, NAIC, Utah table, ICC table | 0 USD |
| Shovels free plan (only after a pass) | 0 USD. Never upgrade (599 USD each month). |
| Agent quotes for calibration | 0 USD (assumption: agents do not charge for a quote) |
| New containers | None |
| **Total extra** | **0 USD each month** |

## 9. Owner actions

1. Approve one RealtyAPI detail call for one Boise listing and one Lehi listing for test T1, if no stored detail exists. Cost: 1 credit each.
2. Optional: create a free Shovels account for test T2. Confirm the credit rule on the account page. Store the key in the same way as the RealtyAPI key.
3. Get 2 or 3 HO-3 quotes in each area from an independent agent (section 6.4). Record the dwelling limit of each quote. In Utah, also ask for flood and earthquake quotes.
4. One time each year: download the Utah tax area rates and the Idaho TCA levy file, or ask the developer to do it. The app shows a reminder in January.
5. Optional: ask Salt Lake City if its "Active Building Permits" layer still updates.

## 10. Work packages

All code runs in the existing `worker` and `app` containers.

| ID | Goal | Files (planned) | Depends on | Acceptance checks (pass or fail) |
|---|---|---|---|---|
| PC-1 | Schema and seeds | `scout/db/migrations/*_property_context.sql`, `scout/data/insurance_params_2026.yaml`, `scout/data/permit_portals.csv`, `scout/data/tax_rules_2026.yaml` | Core schema of the rebuild | Migrations apply on an empty database. Seed loads. The seed has every HO-3 band for UT and ID from NAIC Table 4, including the bands below 250,000 USD and any band between 250,000 and 350,000 USD that `home-insurance.md` 5.1 left out. Each added row records the table page. The rows of 5.1 agree with the seed (unit test). The Taylorsville brick and frame values of 6.2 are in the seed. |
| PC-2 | APN normalizer and parcel matcher | `scout/records/apn.py`, `scout/records/match.py`, tests | PC-1 | `07-25-301-003-0000` gives `07253010030000`. `r0044300030` gives `R0044300030`. A fixture with two Ada rows for one `PARCEL` gives one parcel. A condo-stack fixture with 3 parcels at one point selects the unit from the address, or gives `none`. A fixture matches by APN, by point and by 5 m buffer. `parcel_match` is stored. |
| PC-3 | Map RealtyAPI detail fields | `scout/connectors/realtyapi/normalize_records.py`, tests | Listing connector, PC-1 | A synthetic detail fixture gives 12 `tax_history` rows (2014 to 2025) and `redfin_estimate` = 1039. Reprocess sends 0 requests. No MLS content in the repository. |
| PC-4 | Parcel connectors (4 sources) and the egress path rule | `scout/connectors/parcels/*.py`, egress path-prefix list, tests | PC-2, egress module | A unit test fails if `outFields` has an owner field. An HTTP 200 body with an `error` object gives a stored error, not a parcel. An attribute query is sent before a point query when an APN exists (mock). A point query states `inSR=4326`. Fixture of parcel `15134280190000` with the values of 5.1: `market_value` = 351,800, `taxable_value` = 193,490, `tax_rate` = 0.009611 from the county layer. The city value 82,700 is never stored as `market_value`. Check: `taxable_value × tax_rate` = 1,860 USD is within 10 % of the `allTaxInfo` 2025 value 1,804.11 USD (difference about 3 %). A request to `services1.arcgis.com` outside the path prefixes is refused (egress test). A manual test of 3 points in each area returns 1 parcel each. |
| PC-5 | Hazard flags for each listing, and the Idaho hazard import | `scout/records/hazards.sql`, `scout/connectors/ref_layers_idaho.py` | Reference-layer import | Import step for Idaho: Ada County `Wildland_Urban_Fire_Interface`, Boise `WildlandUrbanInterface`, FEMA National Risk Index tract table (v1.20, https://www.fema.gov/about/openfema/data-sets/national-risk-index-data), USGS Quaternary faults (https://www.usgs.gov/programs/earthquake-hazards/faults). Record each service URL in the seed. A known Utah point gets the correct flood zone, liquefaction class and WUI flag (fixtures from `slc.md` 10.2). A known Boise point gets the WUI flag and the tract rating (fixture). An empty NFHL result gives "unknown", not "X". |
| PC-6a | Permit portal research | `scout/data/permit_portals.csv` | None | A research task, not code. Each city in section 4.1 has a row with a portal URL and a verified flag, or the value "not found". Source: the city web pages. |
| PC-6b | Permit layer connector | `scout/connectors/permits_open_layers.py`, tests | PC-2, PC-6a | The pull stores no applicant or owner field (test). The staleness rule marks the SLC layer `stale`. A `stale` layer is pulled monthly (test with a clock mock). |
| PC-7 | Insurance model and flood line | `scout/records/insurance.py`, tests | PC-1, PC-3, PC-5 | Tests use a fixture with the band rows of `home-insurance.md` 5.1 only. Roof age known, no other factors: each row of the check table in 6.3 gives its low, mid and high (±1 USD). Utah brick, C = 450,000, roof age unknown: high 3,516. `floodInfo` is selected only for zone A or V or a saved listing, in the daily batch, under the cap of 200 (test with a mock). A Lehi listing with no `floodInfo` gets the Utah County row. |
| PC-8 | Quote entry and calibration | `scout/records/calibrate.py`, explorer form | PC-7 | With 3 fixture quotes with different dwelling limits, `k_area` equals the median of the ratios of 6.4 step 6. The rules of 6.5, in order, select the correct primary value in 4 fixture cases (one for each rule). |
| PC-9 | UI panel and MCP tool | `scout/web/listing/PropertyContext.*`, `scout/mcp/tools/property_context.py` | PC-4 to PC-8, PC-11 | The panel shows the label "Insurance estimate (not a quote)", the range text of 6.6, the status, and separate flood and earthquake lines. A listing with no detail shows "Redfin estimate: not available". The MCP tool returns the same values. A tap sends 0 outbound requests (ledger test). |
| PC-10 | Tests T1, T2 and T3 | `docs/rebuild/research/shovels-test.md`, `docs/rebuild/research/tax-join-test.md` | PC-2, owner actions 1 and 2 | T1 result for Ada and Lehi is recorded with a decision. T2 result is recorded for each area with pass, fail or "not tested" under the rule in section 4.4. T3 result is recorded with a decision. |
| PC-11 | Tax-rate loader and the new-owner tax estimate | `scout/records/tax_rates.py`, `scout/records/tax_estimate.py`, tests | PC-1, PC-4 | Loads the Utah tax-area rate file and the Idaho levy file into `ref.tax_rate`. Normalizes codes (trim spaces, format map). Ada `CODEAREA` such as `01-6  ` (with spaces, critic live check) finds its TCA rate. Each Lehi and Ada fixture listing finds a rate, or the panel shows "rate not available". Verifies the Idaho exemption percent and cap from the Idaho State Tax Commission page and stores them in `ref.tax_rule`. Tests: Salt Lake County 351,800 × 0.55 × 0.009611 = 1,860 USD (±1). Idaho uses `min(percent × eligible value, cap)`: with 50 % and 125,000, a 400,000 USD house gets 125,000 and a 200,000 USD house gets 100,000. |

## 11. Risks and limits that the owner must know

1. **Permits are mostly missing.** The Salt Lake City layer has no new permit since 2025-04-03 and holds active permits only. Boise publishes 166 mostly commercial permits. All other cities give a link only. For most houses the app shows no permit data.
2. **Shovels may not help.** Coverage is not verified. The free plan has only 1 year of history and 10 results for each query. A pass in test T2 does not give old permits. The credit rule is not verified.
3. **The insurance estimate is wide and its accuracy is not known.** In Utah the range at 450,000 USD is 956 to 2,652 USD for frame and 939 to 3,057 USD for brick. This is the 25th to 75th percentile of carrier prices for one scenario, so about half of carrier prices fall outside it. Carrier prices in one ZIP code differ by about 8 times. The model has no measured error before calibration.
4. **The model has unsourced assumptions.** The NAIC curve shape is used to scale the Taylorsville values with `C`. The Taylorsville spread is used for all Salt Lake County ZIP codes and for Lehi. The scenario is a 10-year-old house, protection class 1 to 6, liability 300,000 USD, deductible 1,000 USD. Below 250,000 USD the curve is held flat until PC-1 adds the lower NAIC bands.
5. **Before calibration, the middle value is not specific to the house.** In Utah it is the median of one 2025 ZIP sample, scaled. In Idaho it is the 2023 state average times `T_ID` = 1.15, which has no source.
6. **Calibration needs your personal data.** Agents may not quote a house that you do not plan to buy. A quote may check your insurance score. Three quotes give a noisy correction.
7. **Idaho has no carrier table.** The Idaho low and high factors (0.80 and 1.35) are estimates with no data.
8. **Earthquake cost is unknown.** No primary source was found. The app shows "quote required".
9. **The Redfin estimate method is not published.** Its inputs are the county, the year built and a pool flag. The field `homeInsuranceRate` = 0.31 does not agree with 1,039 / 430,000 = 0.24 %. Its meaning is not known.
10. **Tax history and the Redfin insurance value exist only for listings with a detail fetch.** Other listings show county values and the model only. The fallback route has no insurance value for them.
11. **Lehi data is weaker.** About 20 % of Lehi parcels have no market value in the SGID layer. The layer has no taxable value and no tax rate. The tax-district join (test T3) and the Lehi APN format (test T1) are not verified.
12. **The Ada County APN format in RealtyAPI is not verified** (test T1). Ada parcel keys have a letter prefix and some duplicate rows.
13. **Flood numbers are not prices for you.** The OpenFEMA values are costs of existing policies. The `floodInfo` unit is probably USD each year, not confirmed. The OpenFEMA zone X values for Ada County are high, and the research found no reason.
14. **The county services have no license text** (SLCo, SLC). Ada County says "Do not re-distribute this record". The app is personal and does not publish the data. A service can change or stop with no notice. The fallback then applies.
15. **Records that stay unavailable:** complete permit histories, real insurance quotes, earthquake premium data, Idaho liquefaction data, an Idaho carrier table, Lehi taxable value and tax rate in the layer, measured model accuracy, septic records, current house-level radon results, and county sale prices in Utah.
16. **Estimates are not advice.** The app shows each number with its source and the word "estimate". The real tax bill comes from the Treasurer. The real premium comes from an insurer.
17. **Other documents need an update.** `proposal-data-first.md` 7.5 still names the UGRC LIR layer for all Utah parcel facts and has no Idaho hazard layers. Section 6.2 of that proposal has no path-prefix rule. This design states the needed changes. It does not change that file.

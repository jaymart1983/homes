# Local records: permits, property tax and other public records

Areas: Salt Lake County (Utah), Lehi (Utah County), Ada County (Idaho).
Date of research: 2026-11-14.
Owner questions for this run:

- "Does apify or hasdata also cover any state/local information such as permits pulled, real tax information, etc?"
- "Also anyway we can get more accurate home insurance numbers via an api?"

## 1. Short answer

- **HasData:** no. HasData has no product for permits, tax, assessor or court records. Its 43 APIs include only Zillow and Redfin for real estate.
- **Apify:** some community actors claim assessor or permit data. None is proven for Salt Lake County, Utah County or Ada County. Most have few users and no stated update date. Do not use them.
- **Tax and assessed value:** free official sources cover all three areas. RealtyAPI already gives the tax paid each year. The county layers add the market value, the taxable value and the tax rate.
- **Building permits:** this is the main gap. No free, complete, address-level permit feed exists for the areas. Salt Lake City and Boise publish partial layers. Other cities have search portals only.
- **Commercial permit APIs** cost 500 USD or more each month, except the Shovels free plan (500 records each month). Shovels coverage for Utah and Idaho is not verified.
- **Home insurance:** I found no API that gives an insurer quote to a private person. Section 10 gives the best free inputs.
- **Recommendation:** official open data plus RealtyAPI. Extra monthly cost: 0 USD. Permits stay a gap. Show a link to each city portal.
- **Fallback for permits:** the Shovels free plan. Test coverage first. Cost: 0 USD.

## 2. Method and limits

- I read `realtyapi-test.md`, `slc.md`, `boise-compare.md` and `listing-apis.md`. I do not repeat their facts. I refer to their sections.
- I read vendor pages and Apify actor pages.
- I sent read queries to public ArcGIS services of Salt Lake City, Boise, UGRC (SGID) and the Salt Lake County layer list. Each host got fewer than 20 requests.
- I did not call RealtyAPI. I did not contact any real-estate portal.
- One query on the SGID host was blocked by the tool policy after about 10 requests. I did not examine the fields of the SGID tax-area and zoning layers.
- I did not open each city portal. Portal software names that come only from third-party permit guides are marked "not verified".

## 3. Question 1: HasData

- The HasData API list has 43 products. Real estate: "Zillow Scraper API" and "Redfin Scraper API" only.
- No product for permits, property tax, assessor, recorder or court records.
- The general "Web Scraping API" can read any page. That is not a records product. It would also scrape county sites, which is not necessary because the counties give free services.
- Source: https://hasdata.com/apis

## 4. Question 2: Apify actors

All actors below are from independent developers. Apify charges platform usage in addition to the actor price. The actor pages did not show a "last modified" date for any actor in this table.

| Actor | Claim | Utah / Idaho | Price | Users (total / monthly) | Note |
|---|---|---|---|---|---|
| `shelvick/county-property-records` | Assessor and tax data for 2,415 county routes in 51 states. Fields: owner, APN, assessed value, market value, land and improvement value, tax year, `tax_history`, `sale_history`. | Utah: 29 county routes. Idaho: 44 routes. Salt Lake, Utah and Ada counties are not named. "Other Utah routes use statewide parcel data." | From 42.50 USD for 1,000 records | 198 / 53 | 100 % run success. Probably reads the same public layers that this report lists. |
| `seibs.co/property-records-intel` | Owner, tax and deed records | "Salt Lake" is in the catalog only and returns no data. Utah County and Ada not listed. | From 8 USD for 1,000 records | 39 / 3 | Live only for NYC, DC, Los Angeles. |
| `seibs.co/building-permits-intel` | Permits and contractor licenses | Utah: only the state license board (DOPL), catalog only. No Idaho. | From 3 USD for 1,000 records (page conflict: 5 USD) | 2 / 1 | Live for 5 large cities only. |
| `paxiq/us-building-permit-scraper` | Permits from 248 cities | Lists Salt Lake City, Boise and Meridian | From 2 USD for 1,000 results | 36 / 1 | Page shows 0.0 % run success. |
| `velvety_bedbug/utah-building-permits` | "Statewide building permits from the Utah Open Data portal", 200,000 records | Utah | From 3 USD for 1,000 records | 3 / 0 | 0.0 % run success. The source dataset is not named. The domain `opendata.utah.gov` returned "Domain not found" from the Socrata catalog API on 2026-11-14. |
| `bakos_bence/accela-permits` | Reads Accela Citizen Access grids | Sample shows a Salt Lake City address | Not checked | Not checked | Salt Lake City and Meridian use Accela. |

Sources:

- https://apify.com/shelvick/county-property-records
- https://apify.com/seibs.co/property-records-intel
- https://apify.com/seibs.co/building-permits-intel
- https://apify.com/paxiq/us-building-permit-scraper
- https://apify.com/velvety_bedbug/utah-building-permits
- https://apify.com/bakos_bence/accela-permits

Result: no actor is reliable for the three areas. For tax and value data, the official services in section 5 are free and better. For permits, a working actor would scrape city portals. The owner gets the same data from the portal links at no cost.

## 5. Question 3: official tax and assessed-value sources

`slc.md` section 7 and `boise-compare.md` section 5.2 already describe the parcel layers. This table adds the tax facts and Lehi.

| Area | Source | Access | Tax and value fields | License or terms | Update |
|---|---|---|---|---|---|
| Salt Lake County | County GIS `Land/MapServer/1` (see `slc.md` 7.2) | ArcGIS REST, no token | `tax_dist`, `tax_rate`, `tax_year`, `total_full_mkt`, `full_mkt_total_land`, `full_mkt_total_bldg`, `taxable_value` | No license text found | Sample record tax year 2026 |
| Salt Lake County | SGID `Parcels_SaltLake_LIR` (see `slc.md` 7.3) | ArcGIS REST, Open SGID | `TOTAL_MKT_VALUE`, `LAND_MKT_VALUE`, `TAX_DISTRICT`, `TAXEXEMPT_TYPE`. No tax amount. | UGRC terms (see `slc.md` 6.1) | Yearly. Last edit 2026-10-14. |
| Salt Lake City only | City layer `Accela/AccelaPermit/FeatureServer/0` "Parcels" | ArcGIS REST, no token. 67,841 parcels. | `TAX_RATE`, `TAXABLE_VALUE`, `TOTAL_ASSESSED`, `FULL_MKT_PRCL_TOTAL`, `ZONING`, `OVERLAYS`, `FP100YR`, `WUI`, `Landmark_Site`, owner name and mailing address | No license text found | `ModDate` field. Not measured. |
| Salt Lake County | Treasurer "Find a Tax Notice" | Web search by parcel or address. No API found. | The tax bill and the amount due | Web page | Yearly bill |
| Lehi (Utah County) | SGID `Parcels_Utah_LIR` | ArcGIS REST, no token | Same LIR schema. Measured: 35,433 Lehi parcels, 28,229 with a market value (about 80 %). `CURRENT_ASOF` 2026-09-30. Last edit 2026-10-13. | UGRC terms | Yearly |
| Lehi (Utah County) | Utah County Assessor and Recorder web sites (`ASSESSOR_SRC` field: https://assessor.utahcounty.gov/) | Web search. No API found. | Tax and value history | Web page | Not verified |
| Utah | State Tax Commission tax rates by tax area (see `boise-compare.md` 7.1) | Files | Certified rate for each tax area | Public | Yearly |
| Utah | SGID layers `economy_tax_entities_2026`, `TaxAreas2024`, `TransitSpecialTaxAreas` | ArcGIS REST | Polygons of tax entities and tax areas. Fields not examined. | UGRC terms | Yearly (layer names have the year) |
| Ada County | Assessor parcel service and data files (see `boise-compare.md` 5.2) | ArcGIS REST and ZIP files | `TOTALVALUE`, `HOMEEXEMPT`, `CODEAREA`. `assrvals.dbf` has assessed value for each year (452,996 rows). | "Do not re-distribute this record." Not for mailing lists (Idaho Code 74-120). | Two times each month (layer). Last edit 2026-11-09. |
| Idaho | State Tax Commission tax code area (TCA) data and "Approved Levy Rates by County by District" | Files for each county and year | Levy rate for each TCA | Public | Yearly |
| Ada County | Treasurer tax bill search | Web search. No API found. | Tax bill | Web page | Yearly |

Calculation for an estimate of the tax (Utah): `taxable_value` × `tax_rate`. Utah taxes a primary residence on 55 % of its market value (see `boise-compare.md` 7.1 for the exemption page). For Idaho: (assessed value − homeowner exemption) × TCA levy rate. Each result is an estimate. The real bill comes from the Treasurer.

Sources:

- https://maps.slc.gov/server/rest/services/Accela/AccelaPermit/FeatureServer/0
- https://services1.arcgis.com/99lidPhWCzftIe9K/ArcGIS/rest/services/Parcels_Utah_LIR/FeatureServer/0
- https://services1.arcgis.com/99lidPhWCzftIe9K/ArcGIS/rest/services (service list with the tax layers)
- https://prod.saltlakecounty.gov/treasurer/property-taxes/find-a-tax-notice/
- https://tax.idaho.gov/search-category/property-tax/
- https://apps2-tax.idaho.gov/i-1073.cfm (Idaho TCA GIS data)

## 6. Questions 4 and 5: building permit sources

| Jurisdiction | Type | Software | Fields | Years | Source |
|---|---|---|---|---|---|
| Salt Lake City | Open layer with API (partial) | Accela. Layer `Accela/Accela_Permits_v2/MapServer/1` "Active Building Permits". | `PermitNumber`, `PermitType`, `ParcelNumber`, address, `WorkDescription`, `TypeOfWork`, `JobValue`, `TotalSqFt`, `NumberOfResidentialUnits`, `AppliedDate`, `PermitIssuance`, `CertificateIssuance`, `ApplicationStatus`, owner. Also applicant name, phone and e-mail. | Measured: 4,243 active permits (3,697 residential). `OpenedDate` from 2021-01-04 to 2025-04-03. **The layer probably stopped updating in April 2025.** Active permits only. | https://maps.slc.gov/server/rest/services/Accela/Accela_Permits_v2/MapServer/1 |
| Salt Lake City | Search portal, no API | Accela Citizen Access. The city moved Accela to the cloud. Certificates of occupancy back to 2007. | Full record | Not verified | https://www.slc.gov/buildingservices/ |
| Salt Lake City | Monthly PDF reports | PDF | Permit list | Example: "January Report 2025" | https://www.slcdocs.com/building/January%20Report%202025.pdf |
| Unincorporated county and metro townships | Portal | Greater Salt Lake Municipal Services District. Software not verified. | Not verified | Not verified | https://msd.utah.gov/205/Building-Permits-Inspections |
| West Valley City | Portal, no API found | "PLL Portal" (third-party guide, not verified) | Not verified | Not verified | https://permitmint.com/permits/utah/west-valley-city/adu/ |
| West Jordan | Portal, no API found | "West Jordan Public Portal". A guide names Cityworks. Not verified. | Not verified | Not verified | https://www.westjordan.utah.gov/permit-portal-guide/ |
| Sandy | Portal, no API found | Not found | Not verified | Not verified | https://permitsaige.com/directory/ut/sandy-ut |
| South Jordan | Portal with a public permit locator, no API found | CityView | Not verified | Not verified | https://cityview.southjordanutah.gov/CityViewPortal/Permit/Locator |
| Herriman | Not found | Not found | — | — | — |
| Draper | Portal, account needed | "Online Services Portal". A guide names Onlama. Not verified. | Not verified | Not verified | https://www.draperutah.gov/business-development/building-and-renovating/building-permits/ |
| Riverton | PDF application. Portal not confirmed. | Not found | — | — | https://www.rivertonutah.gov/building/applications.php |
| Murray | Portal | eProcess360 (city document) | Not verified | Not verified | https://www.murray.utah.gov/DocumentCenter/View/15705/e360-How-to-Application-Submittal |
| Millcreek | Not found | Not found | — | — | https://millcreekut.gov/165/Building-Department |
| Taylorsville | Portal | "Civic Access" (third-party guide, not verified) | — | — | https://www.jaspector.com/permits/utah/salt-lake/taylorsville |
| Lehi | Portal | "Building Permit Submittal Portal". Software not named. | Not verified | Not verified | https://www.lehi-ut.gov/departments/building-and-inspections/ |
| Boise | Open layer with API (partial) | Layer `PDS_BuildingPermits_HighImpact` | `RecordID`, address, `ParcelNumber`, `TypeOfWork`, `JobValue`, `IssuedDate`, `FinaledDate`, `Units`, `ZoningDistrict`, status | Measured: 166 records, received 2014 to 2026. **High-impact permits only.** Most are commercial. Last edit 2026-11-01. | https://services1.arcgis.com/WHM6qC35aMtyAAlN/ArcGIS/rest/services/PDS_BuildingPermits_HighImpact/FeatureServer/0 |
| Boise | Open layer (planning, not building) | `Development_Tracker_Open_Data`, `PDS_Planning_Permits`, `PDS_Zoning_Activities` | Planning record, status, hearing date, zoning | Measured: 984 tracker records | https://services1.arcgis.com/WHM6qC35aMtyAAlN/ArcGIS/rest/services/Development_Tracker_Open_Data/FeatureServer |
| Boise | Report download, no API | PDS Online reports: "Building Permits Issued", "Building Permits Issued over $5000.00", electrical, mechanical, plumbing, certificate of occupancy. PDF or Excel for a date range. | The page does not list the fields | The page does not state a range | https://pdsonline.cityofboise.org/pdsonline/Monthly.aspx |
| Boise | Search portal | permits.cityofboise.org. Software not verified. | Full record | Not verified | https://pdsonline.cityofboise.org/PDSOnline/Reports.aspx |
| Meridian | Search portal, no API found | Accela Citizen Access, with ProjectDox for plan review | Full record | Not verified | https://cloudflareapps.meridiancity.org/planning/files/Citizen%20Outreach%20-%20How%20to%20use%20Citizen%20Access%20(for%20Planning).pdf |
| Eagle | Portal, contractor login | iWorQ | Not verified | Not verified | https://www.jaspector.com/permits/idaho/ada/eagle/ |
| Star | Portal, contractor login | iWorQ | Not verified | Not verified | https://www.jaspector.com/permits/idaho/ada/star/ |
| Kuna | Not found | Not found | — | — | — |
| Ada County (unincorporated) | Not found | Not found | — | — | — |

Notes:

- The Salt Lake City layer has applicant names, phones and e-mails. The app must not store these fields.
- Accela, CityView, Cityworks and iWorQ portals are search pages. A scraper for them is fragile, and it would send traffic from the home IP address. The owner rule forbids that.
- The Utah State Archives holds old Salt Lake City permit registers (historic, not useful for current homes): https://archives.utah.gov/research/digital/salt-lake-building-permit

## 7. Question 6: commercial permit APIs

| Vendor | Lowest price for one person | Utah and Idaho coverage | Source |
|---|---|---|---|
| Shovels | Free plan: 0 USD, 500 credits each month, 1 credit for each record, 1 year of history, 10 results for each query, API included. Basic: 599 USD each month. | 1,800+ jurisdictions in the US (vendor claim). Salt Lake City, Lehi and Boise not verified. | https://www.shovels.ai/pricing |
| ATTOM | Permits are an add-on. Basic Property API "starting at 500 USD/month". A competitor page says the permit module costs 1,250 USD each month (not verified). 30-day trial. | National (claim). Not verified for the areas. | https://www.attomdata.com/solutions/delivery/property-data-api/pricing/ |
| BuildZoom | No public price. Access by application. Bulk files weekly or monthly. 350M+ permits (claim). | Not verified | https://buildzoomdata.com/ |
| BatchData | "Permit Summary" add-on: 1,250 USD each month, on top of the 1,000 USD Growth plan | Not verified | https://batchdata.io/pricing |
| Cotality (resells BuildZoom data) | No public price | Not verified | https://www.cotality.com/products/building-permits |

Only the Shovels free plan fits the budget. 500 records each month is enough for a check of the listings that the owner opens (estimate: fewer than 100 listings each month). It is not enough to load all permits for all listings.

## 8. Question 7: commercial tax and assessor APIs

| Vendor | Lowest paid price | Free use | Tax fields | Source |
|---|---|---|---|---|
| ATTOM | 500 USD each month | 30-day trial | Assessment in Basic. Assessment history in Premium. | https://www.attomdata.com/solutions/delivery/property-data-api/pricing/ |
| Regrid | Self-serve plans exist. The price page did not load. Over 10,000 records each month needs a license. | 30-day sandbox | Owner, zoning, parcel. Tax and assessed value not stated on the page. | https://regrid.com/api |
| Realie | 50 USD each month (1,250 tokens) | 25 tokens each month | Fields and coverage not stated on the price page or the v2 docs page | https://www.realie.ai/pricing |
| RentCast property records | 74 USD each month (1,000 requests) | 50 requests each month, then 0.20 USD each | Tax assessment history, tax amounts, sale history, owner | https://www.rentcast.io/api |
| BatchData | 1,000 USD each month | Not stated | "Assessor Data" is a separate product. Not priced. | https://batchdata.io/pricing |
| PropertyRadar | 99 USD each month (yearly) or 119 USD (monthly). API included. | Not stated | Not stated. Coverage "all 50 states". | https://www.propertyradar.com/pricing |

None of these is necessary. The free county data and RealtyAPI give the same tax facts for the three areas.

## 9. Question 8: what RealtyAPI already gives

From `realtyapi-test.md` sections 11 and 12, and from https://www.realtyapi.io/llms.txt:

| Data | RealtyAPI source | Status |
|---|---|---|
| Tax paid each year | Redfin detail `allTaxInfo[]` | Tested. 2014 to 2025. |
| Land and improvement value | Redfin detail, older `allTaxInfo` rows only | Tested. Not present for recent years. |
| Property tax rate | Redfin `mortgageCalculatorInfo.propertyTaxRate` | Tested |
| APN | Redfin `basicInfo.apn` | Tested. Example 15134280190000. |
| Insurance estimate | Redfin `homeInsuranceYearlyEstimate` | Tested. Method not stated. |
| Flood risk and flood insurance range | Redfin `/floodInfo` | Tested |
| Climate risk (First Street) | Redfin `/climateRisk` | Tested |
| Tax history, tax-assessment history, tax-paid history | Zillow `/taxinfo`, `/graph_charts` | Listed. Not tested. |
| Lot lines, lot id | Zillow `/lotlines`, `/lotid_from_address` | Listed. Not tested. |
| Owner, skip trace | Zillow `/ownerinfo`, `/skip/byaddress` | Listed. Not tested. The app does not need these. |
| Schools | Redfin `/schools` | Listed |

Gaps that stay after RealtyAPI:

- Building permits. No endpoint.
- Assessed market value and taxable value for the current year. The county layers fill this gap at no cost.
- The tax district and the special tax areas. The county layers and the SGID tax-area layers fill this gap.
- A real home insurance quote.

## 10. Owner question: more accurate home insurance numbers

- I found no public API that gives a bindable home insurance quote to a private person. Insurer quote APIs are for licensed agents and partners. This is a negative result. I did not examine each insurer.
- The Redfin estimate uses only the county, the year built and a pool flag (`realtyapi-test.md` 12.1). It does not use roof age, construction, square feet or hazards.
- The app can make a better estimate (estimate method) with free inputs that it already has:
  - Building area and construction material: SGID LIR `BLDG_SQFT`, `CONST_MATERIAL`, `BUILT_YR`.
  - Wildfire boundary: Salt Lake City parcel `WUI` field and the FFSL layer (`slc.md` 10.1). Ada County and Boise WUI layers (`boise-compare.md` 5.5).
  - Flood: RealtyAPI `/floodInfo` gives a flood insurance range. FEMA zone from the NFHL layer.
  - Earthquake: fault rupture and liquefaction (`slc.md` 10). Standard home policies exclude earthquake. A separate policy is necessary in Utah.
- Recommendation: show the Redfin number with the label "estimate". Add the flood range from `/floodInfo`. Add a flag for earthquake and wildfire. For a real number, the owner asks an agent for a quote on a selected house.

## 11. Question 9: how to join a record to a listing

| Key | Strength | Problem |
|---|---|---|
| APN | Exact. One parcel. RealtyAPI gives `apn`. Permit layers in Salt Lake City and Boise also have `ParcelNumber`. | Formats differ. Salt Lake City Accela uses `07-25-301-003-0000`. Redfin gives `15134280190000`. Utah County LIR uses 9 digits, for example `421231420`. Condos have one APN for each unit. |
| Coordinates | Works for all sources with geometry. PostGIS point-in-polygon. | A listing point can fall on a street or a common area. Condo buildings have many parcels at one point. |
| Address | Works for portals and PDF reports | Spelling, unit numbers and Utah grid addresses ("777 N 5600 W") differ between sources |

Method for the app:

1. Normalize the APN. Remove dashes, spaces and dots. Compare the digits. Store `apn_norm` on the listing.
2. If no APN match, find the parcel that contains the listing point. Use a 5 m buffer if no parcel contains the point.
3. If a condo, compare the unit number in the address.
4. Store the match method (`apn`, `point`, `address`) on each record.

The Ada County APN format in the Redfin response is not verified. Test one Boise listing.

## 12. Question 10: other open records that help a buyer

These items are not in `slc.md` or `boise-compare.md`, or those files list them without detail.

| Record | Area | Source | Access | Note |
|---|---|---|---|---|
| Zoning and overlays on each parcel | Salt Lake City | City parcel layer fields `ZONING`, `OVERLAYS`, `OVDIST1` to `OVDIST4`, `Landmark_Site`, `FP100YR`, `WUI` | ArcGIS REST, no token | One query gives many facts. Section 5 URL. |
| Zoning | Salt Lake City | `Hosted/Zoning`, `Hosted/Rezoned_Parcels` | ArcGIS REST | https://maps.slc.gov/server/rest/services/Hosted |
| Zoning, general | Utah | SGID `planning_generalized_zoning` | ArcGIS REST | Fields not examined |
| Code enforcement | Salt Lake City | `Hosted/Boarded_Vacant_Last5Years_Geocoded`, `Hosted/Weeds_Enforcement_Last5Years`, `Compliance/Compliance_Enforcement` | ArcGIS REST | Fields not examined. Shows problem houses near a listing. |
| Historic districts | Boise and Utah | Boise `HistoricDistricts`, `ZoningOverlayDesignReviewHistoric`. SGID `HistoricDistricts`. | ArcGIS REST | A historic district limits changes to a house |
| Special tax areas | Utah | SGID `economy_tax_entities_2026`, `TaxAreas2024`, `TransitSpecialTaxAreas` | ArcGIS REST | Shows each taxing entity for a point |
| Special districts | Boise | `UrbanRenewalDistricts`, `DrainageDistrict`, `MunicipalIrrigationDistricts`, `Downtown_Business_Improvement_District` | ArcGIS REST | Irrigation districts add a yearly charge in the Boise area |
| Water wells | Utah | Division of Water Rights: well logs and point of diversion (`WRPOD`, rebuilt each night). Also in Open SGID. | Download, Open SGID | https://waterrights.utah.gov/gisinfo/ |
| Water wells | Idaho | IDWR `Groundwater/Wells` | ArcGIS REST | https://gis.idwr.idaho.gov/hosting/rest/services/Groundwater/Wells/FeatureServer/0 |
| Septic systems | Both | Not found as open data. County health departments hold the records. | Request only | Gap |
| Radon test results | Utah | Utah DEQ "Short Term Radon Test Results by County and ZIP Code" (data as of June 2019) | PDF | Old. UGS radon hazard layer is in `slc.md` 10.1. |
| Radon test results | Idaho | Idaho radon program map by ZIP code (radonidaho.org) | Web map | No download found |
| Environmental incidents and storage tanks | Utah | SGID `ENVIRONMENT_USTRiskAssessment`, `DWQStormWaterDischargers`, `DAQPermitCompApproval` | ArcGIS REST | Fields not examined |
| Water service area | Utah | SGID `UtahWaterServiceAreas`, `Utah_DNR_Secondary_Water_Systems` | ArcGIS REST | Shows the water provider and secondary water |

Air quality is already in `slc.md` section 9 and `boise-compare.md` section 5.3. I do not repeat it.

## 13. Comparison of options

| Option | Monthly cost | Tax and value | Permits | Fit |
|---|---|---|---|---|
| A. RealtyAPI + official county and city layers | 0 USD extra | All three areas | Salt Lake City (old, active only) and Boise (high-impact only). Portal links for others. | Strong |
| B. Option A + Shovels free plan | 0 USD extra | All three areas | Coverage not verified. 500 records each month. | Possible (fallback) |
| C. Apify actors | Usage based. Estimate under 5 USD each month at low volume. | Duplicates free data | Unproven. 0 % run success on two permit actors. | Weak |
| D. HasData | — | No product | No product | Not viable |
| E. ATTOM, BatchData, BuildZoom | 500 to 2,250 USD each month | Yes | Yes (add-on) | Not viable. More than the budget. |
| F. Realie, RentCast records, PropertyRadar | 50 to 119 USD each month | Yes | No | Weak. Duplicates free data. More than the budget with RealtyAPI. |

## 14. Recommendation

For each area:

- **Salt Lake County:**
  - Tax paid: RealtyAPI Redfin detail.
  - Value, taxable value, tax rate: county GIS `Land/MapServer/1` at the listing point.
  - Zoning, overlays, flood and WUI flags inside Salt Lake City: city parcel layer.
  - Permits: Salt Lake City active layer as a hint only. Link to the Accela portal and other city portals.
- **Lehi:**
  - Tax paid: RealtyAPI.
  - Value and building facts: SGID `Parcels_Utah_LIR` (about 80 % of Lehi parcels have a value).
  - Permits: link to the Lehi portal.
- **Ada County:**
  - Tax paid: RealtyAPI.
  - Value, exemption, tax code area: Ada County parcel service and `assrvals.dbf`.
  - Levy rate: Idaho State Tax Commission TCA file, one time each year.
  - Permits: Boise high-impact layer as a hint. Link to the Boise, Meridian, Eagle and Star portals.

Monthly cost: 0 USD extra. RealtyAPI stays within the 49 USD plan (calls for detail are already in that budget).

Fallback: the Shovels free plan for permits, after a test of 10 listings in each area. Cost 0 USD. Upgrade is 599 USD each month. Do not upgrade.

Record types that are not available within the budget:

- A complete permit history for each house in all areas.
- Septic system records.
- Current radon test results at house level.
- A real home insurance quote.
- Sale prices from the county (Utah is a non-disclosure state. See `slc.md` 7.4).

## 15. Answers to the owner, in plain words

- **Apify and HasData:** HasData has nothing for permits or taxes. Apify has some small third-party scrapers. None is proven for Salt Lake, Lehi or Boise. The counties give the tax and value data free, and RealtyAPI already gives the tax paid each year.
- **Permits:** no free or cheap source gives all permits for a house. The app can show partial city data and a link to each city permit search.
- **Insurance:** no API gives a real quote to a private person. The app can show the Redfin estimate, the flood insurance range and risk flags. Ask an agent for a quote on a house you like.

## 16. Sources

- https://hasdata.com/apis
- https://www.realtyapi.io/llms.txt
- https://www.shovels.ai/pricing
- https://www.attomdata.com/solutions/delivery/property-data-api/pricing/
- https://batchdata.io/pricing
- https://www.propertyradar.com/pricing
- https://www.realie.ai/pricing
- https://regrid.com/api
- https://www.rentcast.io/api
- https://buildzoomdata.com/
- https://apify.com/shelvick/county-property-records
- https://apify.com/seibs.co/property-records-intel
- https://apify.com/seibs.co/building-permits-intel
- https://apify.com/paxiq/us-building-permit-scraper
- https://apify.com/velvety_bedbug/utah-building-permits
- https://maps.slc.gov/server/rest/services (Salt Lake City service list)
- https://maps.slc.gov/server/rest/services/Accela/Accela_Permits_v2/MapServer/1
- https://maps.slc.gov/server/rest/services/Accela/AccelaPermit/FeatureServer/0
- https://services1.arcgis.com/WHM6qC35aMtyAAlN/ArcGIS/rest/services (Boise service list)
- https://services1.arcgis.com/WHM6qC35aMtyAAlN/ArcGIS/rest/services/PDS_BuildingPermits_HighImpact/FeatureServer/0
- https://pdsonline.cityofboise.org/pdsonline/Monthly.aspx
- https://services1.arcgis.com/99lidPhWCzftIe9K/ArcGIS/rest/services/Parcels_Utah_LIR/FeatureServer/0
- https://prod.saltlakecounty.gov/treasurer/property-taxes/find-a-tax-notice/
- https://tax.idaho.gov/search-category/property-tax/
- https://waterrights.utah.gov/gisinfo/
- https://gis.idwr.idaho.gov/hosting/rest/services/Groundwater/Wells/FeatureServer/0
- https://documents.deq.utah.gov/waste-management-and-radiation-control/planning-technical-support/radon/DRC-2017-002146.pdf
- City permit pages listed in section 6

## Verification

Date: 2026-11-14. A second agent checked the claims below against the primary sources. The ArcGIS counts were measured again with REST queries.

| # | Claim | Verdict | Evidence |
|---|---|---|---|
| 1 | HasData has 43 APIs, only Zillow and Redfin for real estate, no permit, tax, assessor or court product | Confirmed | https://hasdata.com/apis (43 scraper APIs. The page also lists a Zillow MCP server, a no-code Zillow scraper and real-estate agent e-mail datasets. None of them is a records product.) |
| 2 | SLC "Active Building Permits": 4,243 records, `OpenedDate` 2021-01-04 to 2025-04-03 | Confirmed | https://maps.slc.gov/server/rest/services/Accela/Accela_Permits_v2/MapServer/1 (count 4,243. min 1609718400000, max 1743638401000) |
| 3 | Boise high-impact layer: 166 permits, received 2014 to 2026. Full lists only as PDF or Excel | Confirmed | https://services1.arcgis.com/WHM6qC35aMtyAAlN/ArcGIS/rest/services/PDS_BuildingPermits_HighImpact/FeatureServer/0 (count 166, `ReceivedYear` 2014 to 2026). https://pdsonline.cityofboise.org/pdsonline/Monthly.aspx (13 reports, PDF and Excel, no API). "Only" is a negative result. |
| 4 | SLC parcel layer: `TAX_RATE`, `TAXABLE_VALUE`, `TOTAL_ASSESSED`, `ZONING`, `OVERLAYS`, `FP100YR`, `WUI`, 67,841 parcels, no token | Confirmed | https://maps.slc.gov/server/rest/services/Accela/AccelaPermit/FeatureServer/0 (count 67,841. All fields present.) |
| 5 | Parcels_Utah_LIR: 35,433 Lehi parcels, 28,229 with a value, as-of 2026-09-30 | Confirmed | https://services1.arcgis.com/99lidPhWCzftIe9K/ArcGIS/rest/services/Parcels_Utah_LIR/FeatureServer/0 (`PARCEL_CITY='LEHI'`: 35,433. With `TOTAL_MKT_VALUE>0`: 28,229. One distinct `CURRENT_ASOF`: 1790726400000 = 2026-09-30.) |
| 6 | Shovels free plan: API, 500 credits, 1 year history, 10 results per query. Next plan 599 USD | Confirmed | https://www.shovels.ai/pricing. "1 credit for each record" was not checked again. |
| 7 | ATTOM starts at 500 USD each month. Permits are an add-on | Confirmed | https://www.attomdata.com/solutions/delivery/property-data-api/pricing/ |
| 8 | BatchData Permit Summary 1,250 USD each month on top of the 1,000 USD Growth plan | Corrected | https://batchdata.io/pricing. The add-on price (1,250 USD) and the Growth price (1,000 USD) are correct. The page does not say which plans can add Permit Summary. "Pricing varies by plan tier." The 2,250 USD total is an estimate. |
| 9 | RealtyAPI lists Zillow taxinfo, tax-assessment history and lotlines. No permit endpoint | Confirmed | https://www.realtyapi.io/llms.txt (`/taxinfo`, `/graph_charts`, `/lotlines`, `/lotid_from_address`. No permit endpoint.) |
| 10 | shelvick actor: 198 users, from 42.50 USD for 1,000 records, no Salt Lake, Utah or Ada county named | Confirmed | https://apify.com/shelvick/county-property-records (198 total, 53 monthly. 29 Utah and 44 Idaho routes.) "Most-used" was not checked against other actors. |

Calculations:

- 28,229 / 35,433 = 79.7 %. "About 80 %" is correct.
- Section 13 option E: "500 to 2,250 USD" uses the BatchData total, which is an estimate (claim 8). The ATTOM permit add-on price is not public. The upper bound can be higher.
- No other calculation error was found.

Other notes:

- The task summary said that the API test did not call `/floodInfo` and `/climateRisk`. `realtyapi-test.md` sections 12.2 and 12.3 show that the test did call them. Section 9 of this report agrees with the test file.
- `/climateRisk` gives data for a ZIP code or a region, not for one house. Do not show it as a house-level risk.

Weakest part of the recommendation:

- Permits. The Salt Lake City layer has had no new `OpenedDate` since 2025-04-03. For new listings it gives almost no data. The Boise layer has 166 mostly commercial permits. So the permit "hints" are close to empty. Shovels coverage for the three areas is not verified, and the free plan gives 10 results for each query.
- The Salt Lake County `Land/MapServer/1` layer was not checked again in this run. If its fields or its public access change, county-wide values outside Salt Lake City fall back to SGID `Parcels_SaltLake_LIR`, which has no tax rate or taxable value.

Result: the recommendation stays correct with the corrected facts. Extra monthly cost stays 0 USD.

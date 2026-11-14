# Official parcel and lot data for one listing, on request

Date: 2026-11-14. Areas: all of Salt Lake County, the city of Lehi (Utah County), and Ada County (Boise area).
Owner request: a button on a listing that gets "all of the official plot / lot data from the local GIS".

This report adds to `local-records.md`, `design/subsystem-property-context.md`, `slc.md` (sections 6, 7 and 10) and `boise-compare.md` (section 5.2). It does not repeat their facts. It refers to their sections.

## 1. Short answer

- **All three areas have free, public, no-key GIS services that return the parcel polygon and the main parcel facts for one point.** Each test query took 0.15 to 0.5 s. One Salt Lake City query took 2.4 to 2.7 s.
- **Salt Lake County:** the county service `Land/MapServer/1` gives the most facts: values, taxable value, tax rate, year built, building area, land use code. A second county service gives the full legal description (subdivision, lot, block and recorded book-page numbers).
- **APN join works in Salt Lake County.** The RealtyAPI APN `15134280190000` equals `parcel_id` in the county layer, `PARCEL_ID` in the UGRC LIR layer and `PARCEL_PIN` in the Salt Lake City layer. No conversion is necessary.
- **Lehi:** Utah County's own ArcGIS server returns HTTP 401 to a script. Use the UGRC `Parcels_Utah_LIR` layer plus the public Lehi City layers (zoning, general plan, subdivisions). Lehi LIR has a year built for 74 % of parcels.
- **Ada County:** the county parcel layer gives value, homeowner exemption, zoning, tax code area, subdivision and legal description. A separate subdivision layer gives the recorded plat instrument number and date. The ArcGIS item license is CC0.
- **Plats and recorded documents:** Utah County shows document images and plat images free on line. Salt Lake County gives a free document index, but images need a paid login (5 USD for 24 hours). Ada County sells copies (1 USD each page) and gives plat and survey files free through the Assessor (MaxView format).
- **One click = 5 to 7 requests**, sent in parallel, about 1 to 3 s in total (estimate from the measured times). Cost: 0 USD.
- **Recommendation:** Option A, an on-request parcel job that queries the official services and stores the result. **Fallback:** Option B, UGRC LIR (Utah) plus the Ada parcel layer only.

## 2. Method and limits

- I read the five input files first.
- I sent read-only ArcGIS REST queries to public government services. Request count for each host:
  - `apps.saltlakecounty.gov`: 13.
  - `services1.arcgis.com` (UGRC and City of Boise): 16.
  - `services2.arcgis.com` (Ada County): 15.
  - `services5.arcgis.com` (Lehi City): 7.
  - `maps.slc.gov`: 2. `hazards.fema.gov`: 3. `services.arcgis.com` (UGS, FFSL): 2. `central.udot.utah.gov`: 2.
  - `www.utahcounty.gov`: 1. `maps.utahcounty.gov`: 2 (both HTTP 401). `www.arcgis.com` search API: 3.
- I did not call RealtyAPI. I did not contact a listing portal.
- I read the RealtyAPI test files in the session scratchpad only to look for APN fields. Only the detail response `r2.json` has an APN. The search pages have no APN.
- Test points:
  - Salt Lake County: the test listing point 40.7319291, -111.8931668 (from `realtyapi-test.md`).
  - Lehi: Lehi City Hall (40.3893, -111.8485) and a rural-residential point (40.3800, -111.8560).
  - Boise: a downtown point (43.6153, -116.2024) and a residential point in southeast Boise (43.5700, -116.1600).
- The services return owner names. This report does not repeat any owner name. The app must not store them.
- Times are single measurements from this computer. They are not averages.

## 3. Question 1: services that give parcel polygons and attributes

| # | Service | Owner | URL | Key | Area | Polygon | Notes |
|---|---|---|---|---|---|---|---|
| S1 | SLCo Land, layer 1 "Parcels" | Salt Lake County | https://apps.saltlakecounty.gov/slcogis/rest/services/Land/MapServer/1 | No | Salt Lake County | Yes | 398,876 parcels (`slc.md` 7.2). Tax year 2026 in the test. Max 2,000 records each query. |
| S2 | SLCo Land, layer 7 "Zones" | Salt Lake County | https://apps.saltlakecounty.gov/slcogis/rest/services/Land/MapServer/7 | No | 23 municipalities, the metro townships and unincorporated land | Yes | Zoning code, a general class and a link to the city code |
| S3 | SLCo Recorder "ParcelLegalDesciptions", layer 0 | Salt Lake County Recorder | https://apps.saltlakecounty.gov/slcogis/rest/services/Recorder/ParcelLegalDesciptions/MapServer/0 | No | Salt Lake County | Yes | `parcel_id`, `LegalDescription`. The service name has the spelling "Desciptions". |
| S4 | SLCo Assessor "TaxDistricts" | Salt Lake County Assessor | https://apps.saltlakecounty.gov/slcogis/rest/services/Assessor/TaxDistricts/MapServer/0 | No | Salt Lake County | Yes | `tax_dist`, `NAME`, `CODES`, `REDEVELP`, `SCH_DIST`. Not queried by point. |
| S5 | UGRC `Parcels_SaltLake_LIR` | UGRC (data from the county) | https://services1.arcgis.com/99lidPhWCzftIe9K/ArcGIS/rest/services/Parcels_SaltLake_LIR/FeatureServer/0 | No | Salt Lake County | Yes | `CURRENT_ASOF` 2026-09-29. Yearly update. |
| S6 | UGRC `Parcels_Utah_LIR` | UGRC (data from Utah County) | https://services1.arcgis.com/99lidPhWCzftIe9K/ArcGIS/rest/services/Parcels_Utah_LIR/FeatureServer/0 | No | Utah County, includes Lehi | Yes | `CURRENT_ASOF` 2026-09-30. Last edit 2026-10-14. Yearly update. |
| S7 | UGRC `Parcels_Utah` (basic) | UGRC | https://services1.arcgis.com/99lidPhWCzftIe9K/ArcGIS/rest/services/Parcels_Utah/FeatureServer | No | Utah County | Yes | Monthly update (`slc.md` 6.3). Parcel ID and address only. Not queried in this run. Use it for new lots that the yearly LIR does not have yet. |
| S8 | Salt Lake City "Parcels" (Accela) | Salt Lake City | https://maps.slc.gov/server/rest/services/Accela/AccelaPermit/FeatureServer/0 | No | Salt Lake City only | Yes | 103 fields. `ModDate` 2026-10-01 in the test. |
| S9 | Utah County ArcGIS server | Utah County | https://maps.utahcounty.gov/arcgis/rest/services | **HTTP 401** | Utah County | — | The 401 page says "Access to this resource is restricted" and points to the download portal https://gis.utahcounty.gov/downloads. The Parcel Map app page also returned 401 to curl. I did not try to bypass it. |
| S10 | Utah County Land Records property page | Utah County | `https://www.utahcounty.gov/LandRecords/Property.asp?av_serial=<9 digits>` | No | Utah County | No | HTML page, not an API. 0.28 s, 37 KB. See section 4.4. |
| S11 | Lehi City layers | Lehi City (ArcGIS Online owner `lehicity`) | https://services5.arcgis.com/rObWD7PYeLl9jJPT/arcgis/rest/services | No | Lehi | Yes | 37 services. `Lehi_Zoning`, `Lehi_General_Plan`, `Lehi_Subdivisions`, `Parcels_for_AGOL`, `Road_Closures_view`, `Road_Encroachment_Permits_WFL1_view` and others. |
| S12 | Ada County `Parcels`, layer 5 | Ada County Assessor (`AdaCountyGIS`) | https://services2.arcgis.com/dgGjZc6xAH5m5JyP/arcgis/rest/services/Parcels/FeatureServer/5 | No | Ada County | Yes | 240,910 parcels. Last edit 2026-11-09 (`boise-compare.md` 5.2). |
| S13 | Ada County `Subdivisions`, layer 6 | Ada County | https://services2.arcgis.com/dgGjZc6xAH5m5JyP/arcgis/rest/services/Subdivisions/FeatureServer/6 | No | Ada County | Yes | Plat instrument number and recorded date |
| S14 | Ada County parcel files | Ada County Assessor | https://adacounty.id.gov/assessor/assessor-data-analytics/ada-county-assessor-data/ | No | Ada County | Yes (ZIP) | `resichar.dbf` (year built, rooms, floor areas), `landchar.dbf` (sewer, water source), `partrack.dbf` (transfer dates). See `boise-compare.md` 5.2. |

Other services that I examined and do not recommend for this job:

- UGRC `planning_generalized_zoning` (layer 1): it returned **no polygon** at the Salt Lake City point and at the Lehi point. Its coverage is not complete for these areas.
- UDOT `Biowest/Standardized_Zoning` (https://central.udot.utah.gov/server/rest/services/Biowest/Standardized_Zoning/MapServer/0): it returned a zone at the Lehi point, but the publication date of the layer is 2011-11-02. It is too old.

## 4. Question 2 and 3: fields and test results

Legend: "Yes" = the field exists and returned a value at a test point. "Field, empty" = the field exists but had no value at the test point. "No" = the layer has no such field.

### 4.1 Field matrix

| Fact | S1 SLCo county | S5 SLCo LIR | S8 SLC city | S6 Lehi LIR | S12 Ada parcels |
|---|---|---|---|---|---|
| Parcel number | `parcel_id` | `PARCEL_ID` | `PARCEL_PIN`, `PARCEL_SID` (dashed), `PARCEL_PIN10` | `PARCEL_ID` (9 digits) | `PARCEL` (letter + 10 digits) |
| Owner name | `own_name`, owner mail address (public, **do not store**) | No | `OWN_*` fields (public, **do not store**) | No | No |
| Acreage | `parcel_acres` | `PARCEL_ACRES` | `PARCEL_ACRES`, `GIS_ACRES` | `PARCEL_ACRES` | `ACRES` |
| Land use code | `property_type` (111), `lot_use` (R) | `PROP_CLASS`, `PRIMARY_RES`, `PROP_TYPE` | `LAND_USE_CODE`, `PROPERTY_TYPE` | `PROP_CLASS`, `PRIMARY_RES` | `PROPCODE` (R, C, L) |
| Market value | `total_full_mkt`, `full_mkt_total_land`, `full_mkt_total_bldg` | `TOTAL_MKT_VALUE`, `LAND_MKT_VALUE` | `TOTAL_FULL_MKT` and parts | `TOTAL_MKT_VALUE`, `LAND_MKT_VALUE` | `TOTALVALUE` |
| Taxable value, tax rate | `taxable_value`, `tax_rate`, `tax_year` | No | `TAXABLE_VALUE`, `TAX_RATE` | No | `HOMEEXEMPT` (negative number), `CODEAREA` |
| Year built | `year_built` | `BUILT_YR`, `EFFBUILT_YR` | `BLDG_YEAR_BUILT` (field, empty) | `BUILT_YR` (field, empty at both points) | No. Use `resichar.dbf`. |
| Building area | `total_sq_ft`, `abv_grnd_sf` | `BLDG_SQFT`, `FLOORS_CNT`, `CONST_MATERIAL` | `BLDG_ABOVE_GRAD_SF` | `BLDG_SQFT` | No. Use `resichar.dbf`. |
| Zoning | No. Use S2. | No | `ZONING` | No. Use Lehi layer. | `ZONING` |
| Subdivision | No. Use S3 legal description. | `SUBDIV_NAME` | `SUBDIVISION`, `BLOCK`, `Lot`, `LEGAL_DESC` | `SUBDIV_NAME` | `SUBNM`, `LEGAL1` to `LEGAL5` |
| Last sale date | No date. `last_vesting` is an integer (13313531). It is probably the Recorder entry number of the last vesting deed. This is an inference. | No | No | No | No. `partrack.dbf` has transfer dates. |
| Tax district | `tax_dist` | `TAX_DISTRICT` | `TAX_DIST`, `NEXT_TAX_DIST` | `TAX_DISTRICT` | `CODEAREA` |
| Other | `neighborhood_code`, `num_housing_units`, `exempt_type`, `date_created`, `parent_parcel` | `HOUSE_CNT` | `FP100YR`, `WUI`, `OVERLAYS`, `OVDIST1` to `4`, `Landmark_Site`, `COMCOUNCIL`, `CITYCOUNCIL`, `CENSUS_TRACT`, `PLAN_AREA`, `CPP_AREA` | `ASSESSOR_SRC`, `BOUNDARY_SRC` links | `SECTION`, `PROPYEAR`, `EditDate` |

No county layer gives a sale price. Utah does not publish sale prices (`slc.md` 7.4). RealtyAPI gives `lastSaleData.lastSoldDate` in the search result (`realtyapi-test.md` section 6).

### 4.2 Salt Lake County test (point 40.7319291, -111.8931668)

| Service | Time | Size | Values returned |
|---|---|---|---|
| S1 county parcels, 27 fields, with polygon | 0.24 s | 4.2 KB | `parcel_id` 15134280190000, 0.07 acres, `property_type` 111, `lot_use` R, tax year 2026, market 351,800 (land 85,400, building 266,400), taxable 193,490, `tax_rate` 0.009611, year built 1952, 1,200 sq ft, 1 housing unit, `tax_dist` 01V, `last_vesting` 13313531. Polygon: 1 ring, 7 vertices. |
| S1 by APN (`where=parcel_id='15134280190000'`) | 0.65 s | 0.5 KB | Same parcel |
| S3 legal description | 0.23 s | — | "W 61 FT OF LOTS 1 & 44 BLK 3 QUAYLES ADD." plus vacated alley text and six book-page numbers (for example 3827-0033, 9167-1581) |
| S2 zones | 0.24 s | — | `municipal_` R-2, `regional_c` "Single Family", authority link https://www.slc.gov/, ordinance link to Municode. `date_curre` is a 1900 placeholder (no date). |
| S5 SLCo LIR | 0.24 s | 5.6 KB | Same value as S1. Adds `SUBDIV_NAME` "Quayles Addn", `EFFBUILT_YR` 1997, `CONST_MATERIAL` Br, `FLOORS_CNT` 1, `PRIMARY_RES` Y. |
| S8 SLC city parcels, `outFields=*` | 2.4 to 2.7 s | — | `ZONING` R-2, `SUBDIVISION` "Quayles Addition", `COMCOUNCIL` Ballpark, `LEGAL_DESC` with two more book-page numbers than S3, market 355,000, taxable 195,250, `TAX_RATE` 0.00924. `FP100YR`, `WUI`, `OVERLAYS` empty. |

Findings:

- **S1 and S5 agree** on market value (351,800). S1 adds taxable value and tax rate.
- **S8 values differ from S1** (355,000 against 351,800, and rate 0.00924 against 0.009611). The S8 values are probably from the 2025 tax year. This is an estimate. The layer has no tax-year field. Use S1 for values. Use S8 only for city facts (zoning overlays, flood flag, WUI, council district).
- 193,490 = 0.55 × 351,800. This confirms the 55 % primary-residence rule of `subsystem-property-context.md` 5.4.
- 193,490 × 0.009611 = 1,859.63 USD. RealtyAPI gave 1,804.11 USD of tax for 2025. The difference is plausible for one year. This is a calculation, not a tax bill.
- **S8 rejected one query.** A query with an explicit `outFields` list returned HTTP 200 with error 400 "Unable to complete operation". The same point with `outFields=*` worked. I did not find the cause. The client must read the JSON `error` object (as `subsystem-property-context.md` 5.1 already says) and must drop owner fields before it stores the row.

### 4.3 Lehi test

| Point | Service | Time | Values returned |
|---|---|---|---|
| Lehi City Hall (40.3893, -111.8485) | S6 Lehi LIR | 0.21 s | `PARCEL_ID` 010440012, address 153 N 100 E. All value, class and building fields empty (tax-exempt public parcel). |
| Rural-residential point (40.3800, -111.8560) | S6 Lehi LIR | 0.20 s | `PARCEL_ID` 130230112, `PROP_CLASS` Residential, `PRIMARY_RES` N, 1.60 acres, market 213,700, land 196,500, `TAX_DISTRICT` 10. `BUILT_YR`, `BLDG_SQFT`, `SUBDIV_NAME` empty. |
| Same point, 150 m radius | Lehi_Zoning | 0.42 s | `Zone` R-1-8, R-1-10, RA-1 (three nearby polygons) |
| Same point, 150 m radius | Lehi_General_Plan | 0.44 s | "Very Low Density Residential Agriculture", "Low Density Residential", with a link to a land-use image on `gis.lehi-ut.gov` |
| Same point, 150 m radius | Lehi_Subdivisions | 0.51 s | Subdivision names (for example "Chappel Valley Plat B") with an effective date |
| Same point | Utah County property page (S10) | 0.28 s | Serial 13:023:0112, acreage, taxing (legal) description, value history 2015 to 2026, tax history 2015 to 2027, tax area "010 - LEHI CITY", last document "35321-2014", list of recorded documents with entry number, dates and type (QCD, R FARM, W FARM). Owner names are on the page. |

Fill rate of the Lehi LIR layer (one statistics query, `PARCEL_CITY='Lehi'`, 35,433 parcels):

| Field | Parcels with a value | Percent |
|---|---|---|
| `PROP_CLASS` | 33,335 | 94.1 % |
| `SUBDIV_NAME` | 30,689 | 86.6 % |
| `PARCEL_ADD` | 29,589 | 83.5 % |
| `BUILT_YR`, `BLDG_SQFT`, `CONST_MATERIAL` | 26,269 each | 74.1 % |

`local-records.md` measured 28,229 Lehi parcels with a market value (79.7 %).

Lehi layer dates: `Lehi_Zoning` last data edit 2026-04-16. `Road_Closures_view` and `Road_Encroachment_Permits` last edit 2026-11-02.

### 4.4 Ada County test

| Point | Service | Time | Values returned |
|---|---|---|---|
| Downtown Boise (43.6153, -116.2024) | S12 parcels | 0.21 s | `PARCEL` R1013000202, `PROPCODE` C, zoning MX-5/CD-O, `CODEAREA` 01-6, value 1,359,400, 0.26 acres, `SUBNM` "B C O T (BOISE CITY ORIGINAL TOWNSITE)", legal "E 43' OF LOT 05 & LOT 06 BLK 3" and an instrument number |
| Southeast Boise (43.5700, -116.1600), exact point | S12 parcels | 0.15 s | A private-lane parcel (`PROPCODE` L, value 0). The point fell on a lane, not a house lot. |
| Same point, 60 m radius | S12 parcels | 0.26 s | Five residential lots. Example: `PARCEL` R1523300005, `PROPCODE` R, zoning R-1C, value 454,400, `HOMEEXEMPT` -125,000, 0.2 acres, "LOT 10 BLK 4", "COLONIAL ESTATES SUB NO 03" |
| Same point, 60 m radius | S13 subdivisions | 0.33 s | Four plats. Example: "COLONIAL ESTATES NO 03 SUB", `Instrument` 7923260, recorded 1979-04-30, `RecorderPage` 3778, `InitialTaxYear` 1980 |
| Same point | `Zoning/FeatureServer/22` | 0.34 s | R-1C, City of Boise |
| Same point | `Ada_County_School_Zones/FeatureServer/0` | 0.37 s | District "Boise" only. No attendance school. |
| Same point | `Boise_Future_Land_Use/FeatureServer/0` | 0.45 s | "Suburban" |
| Same point | `Sewer_and_Water_Districts/FeatureServer/11` | 0.29 s | No polygon (the point is not in a district) |

Findings:

- The listing point can fall on a lane or a common area. The test shows this. The design rule "5 m buffer when no parcel contains the point" (`subsystem-property-context.md` 5.3) is necessary. A lane parcel can also contain the point, so the matcher must prefer a parcel with `PROPCODE` R, or the APN match.
- `HOMEEXEMPT` is stored as a negative number. The test value -125,000 is the seller's homeowner exemption. The design formula `TOTALVALUE − HOMEEXEMPT` must use the absolute value.
- Ada parcel numbers have a letter prefix (R or S in the tests). The design normalizer "keep digits only" (`subsystem-property-context.md` 5.3) would drop that letter. Use "uppercase, remove all characters that are not letters or digits" instead.

### 4.5 Speed summary

- 33 point or ID queries in this run. 31 took 0.15 to 0.65 s. The two Salt Lake City parcel queries took 2.4 and 2.7 s.
- With parallel requests, one click is limited by the slowest service. Estimate: under 1 s outside Salt Lake City, about 3 s inside Salt Lake City.

## 5. Question 4: join by APN

| Area | RealtyAPI APN (Redfin detail) | County format | Match |
|---|---|---|---|
| Salt Lake County | `15134280190000` (tested) | S1 `parcel_id` `15134280190000`. S5 `PARCEL_ID` `15134280190000`. S8 `PARCEL_PIN` `15134280190000`, `PARCEL_SID` `15-13-428-019-0000`. | **Exact match.** A query by APN returned the same parcel as the point query. |
| Lehi | Not tested. The RealtyAPI search pages have no APN. No Lehi detail response exists. | LIR `PARCEL_ID` 9 digits, for example `130230112`. Utah County shows the same serial as `13:023:0112`. | Not verified. A digit-only compare works for both county forms. |
| Ada County | Not tested (test T1 of `subsystem-property-context.md` 5.3) | `PARCEL` letter + 10 digits, for example `R1523300005` | Not verified. Normalize letters and digits, not digits only. |

Rule for the app:

1. Normalize: uppercase, remove spaces, dashes, dots and colons. Keep letters and digits.
2. Query the county layer by APN (`where` clause). This avoids the lane and common-area problem of section 4.4.
3. If the APN query returns no parcel, use the point query, then the 5 m buffer.
4. Store the match method (`apn`, `point`, `buffer`).
5. Do one Lehi detail and one Ada detail call (2 RealtyAPI credits) to verify the formats. This is test T1, extended to Lehi.

## 6. Question 5: other layers for the same parcel by a point query

| Layer | Salt Lake County | Lehi | Ada County | Tested here |
|---|---|---|---|---|
| Zoning district | S2 county "Zones" (all SLCo cities). S8 `ZONING` inside Salt Lake City. | `Lehi_Zoning` | `Zoning/FeatureServer/22`, or `ZONING` on the parcel | Yes, all three |
| Zoning overlays, historic site | S8 `OVERLAYS`, `OVDIST1` to `4`, `Landmark_Site` (Salt Lake City only) | `Lehi_General_Plan_Overlays` (not queried) | `Garden_City_Overlays` only (not queried) | SLC: fields empty at the test point |
| General plan / future land use (county and city plans) | Not found as a county layer in this run. S8 `PLAN_AREA`, `CPP_AREA` give the SLC plan area. | `Lehi_General_Plan` | `Boise_Future_Land_Use`, `Meridian_Future_Land_Use`, `Eagle_Future_Land_Use`, `Star_Future_Land_Use`, `Garden_City_Future_Land_Use`, `Ada_County_Future_Land_Use` | Lehi and Boise: yes |
| Flood zone | FEMA NFHL layer 28 | FEMA NFHL layer 28. Lehi also has `Lehi_Flood_Designations` and a FEMA BRIC flood study set. | FEMA NFHL layer 28 | SLC point: X, minimal. Boise point: X, minimal. 0.27 s each. |
| Liquefaction | UGRC `Utah_Potential_Liquefaction_Wasatch_Front` | Same | Not found (`boise-compare.md` 5.1) | SLC point: H, "study required", 0.24 s |
| Fault rupture zone | UGS `Utah_Earthquake_Hazards/FeatureServer/3` | Same | USGS Quaternary faults file only | SLC point: not in a zone |
| Wildfire boundary | FFSL `Utah_High_Risk_WUI_Properties/FeatureServer/1`, S8 `WUI` | FFSL layer | Ada `Wildland_Urban_Fire_Interface` | SLC point: not inside |
| Taxing entities and special districts | UGRC `economy_tax_entities_2026` | Same | Ada `Fire_Districts`, `Sewer_and_Water_Districts`. Boise special districts in `local-records.md` 12. | SLC point: 0.49 s. It returned each taxing entity with its 2026 rate: county, city, school district, water conservancy district, a community reinvestment area (State Street CRA) and others. |
| School boundaries | School district only: the tax entity list above, or UGRC `UtahSchoolDistrictBoundaries`. I found no attendance-boundary layer in the UGRC service list. | Same | `Ada_County_School_Zones` gives the district only | Boise: district "Boise" |
| City limits | UGRC `UtahMunicipalBoundaries`, `SLCo_Municipal_Boundaries` | `Lehi_City_Boundary` | `City_Limits` (layer id not found in this run) | No |
| Water provider | UGRC `UtahWaterServiceAreas` | Same | `Sewer_and_Water_Districts` | SLC point: "Salt Lake City Corp. Culinary Water", wholesaler MWDSLS |
| Sewer or septic | Not found as an open layer | Not found | `landchar.dbf` has a sewer field (`boise-compare.md` 5.2). `Sewer_and_Water_Districts` returned nothing at the test point. | — |
| Subdivision plat record | S3 legal description (subdivision, lot, block, book-page) | `Lehi_Subdivisions` (name, effective date). LIR `SUBDIV_NAME`. | S13 `Subdivisions` (instrument number, recorded date, page) | Yes, all three |
| Road work near the parcel | Not examined in this run | `Road_Closures_view`, `Road_Encroachment_Permits` (fields: project, contractor, work area, reason, road, begin date, end date) | Not examined | Fields only |

The hazard layers are already in the yearly reference import (`subsystem-property-context.md` 2 and 7). The parcel job does not need to query them again. It reads them from PostGIS.

## 7. Question 6: plats, recorded documents and surveys

| Area | Record | Access | Cost | Source |
|---|---|---|---|---|
| Salt Lake County | Index of recorded documents | Recorder "Free Search" | Free. "Free search of recorded documents, no login required." | https://www.saltlakecounty.gov/recorder/data-services/ |
| Salt Lake County | Document images, subdivision plat maps | Recorder Data Services | **5 USD for a 24-hour login (150 data units).** Packages: 300 USD for 10,000 units and more. The data units for one image are not stated on the page. Non-refundable. | https://www.saltlakecounty.gov/recorder/data-services/ , https://apps.saltlakecounty.gov/data-services/ |
| Salt Lake County | Legal description with book-page numbers | S3 GIS layer | Free | Section 3 |
| Salt Lake County | Historical subdivision plat scans (Surveyor) | Not on line. "Please contact us for documents, these are not available online." | Not stated | https://www.saltlakecounty.gov/surveyor/survey-recordation/survey-documents/ |
| Salt Lake County | Area reference plats, lot/block surveys, monument sheets | Surveyor pages | Not stated | Same page |
| Utah County (Lehi) | Document images, 1870 to now | Land Records "Document Image Display" | **Free.** The Recorder says the documents "can be conveniently accessed online at no charge". | https://recorder.utahcounty.gov/find-records , https://www.utahcounty.gov/LandRecords/Index.asp |
| Utah County (Lehi) | Subdivision plats, ownership plats | Land Records "Recorder Plat Map Images" and "Development/Subdivision Search" | Listed as on line. The page states no fee. | https://www.utahcounty.gov/LandRecords/Index.asp |
| Utah County (Lehi) | Abstract (chain of documents for a serial) | Land Records "Abstract Information" (May 1980 to now) | Not stated. Available on line. | https://recorder.utahcounty.gov/find-records |
| Lehi | Subdivision outlines | `Lehi_Subdivisions` layer | Free | Section 3 |
| Ada County | Recorded document index | Recorder search (Tyler host) | Search free. Copies 1.00 USD each page. Plats 11.00 USD for the first two pages, then 5.00 USD each page. Surveys 5.00 USD each page. | https://adacounty.id.gov/clerk/?p=88 , https://adacountyid-web.tylerhost.net/web/action/ACTIONGROUP49S2 |
| Ada County | Subdivision plats and records of survey | Assessor "Online Documents": `.maxFR` index files that open in the MaxView viewer (Windows) | The Assessor page lists the files with no fee. A search result quoted the Assessor: "This data is now available free". I did not open that page. | https://adacounty.id.gov/assessor/?p=61 |
| Ada County | Plat instrument number and date | S13 GIS layer | Free | Section 3 |

Effect for the app:

- The app can always show the subdivision name, lot, block and the recorded document numbers. These come free from GIS.
- The app shows a link to the plat image for Utah County. For Salt Lake County and Ada County it shows the document number and a link to the search page. The person opens the page.
- The app does not download plat images automatically. The volume is small, and two counties charge for images.

## 8. Question 7: terms of use and storage

| Service | Terms found | Can the app store the result? | Source |
|---|---|---|---|
| UGRC LIR and other SGID layers | CC BY 4.0, unless the dataset metadata says otherwise (`slc.md` 6.1). Item license text: data "as is" and "as available", for information only. UGRC can change or stop the service without notice. | Yes. Add the credit "UGRC SGID". | https://gis.utah.gov/documentation/policy/license/ , item metadata of `Parcels_Utah_LIR` on ArcGIS Online |
| Salt Lake County GIS (S1 to S4) | Maps-site terms: information only, no resale, no sublicense, no "service bureau", no commercial reproduction without written consent. Rights stay with the county. No rule on storage or automated access. | Yes, for personal use. Do not publish or resell. | https://apps.saltlakecounty.gov/assessor/new/disclaimer.html |
| Salt Lake City parcels (S8) | No license text found (`local-records.md` 5) | Probably yes for personal use. Not verified. | — |
| Utah County web pages (S10, Land Records) | Copy and distribute "for personal or informational use", if not modified. The county can charge or stop access. County systems are monitored. | Yes, for personal use. | https://www.utahcounty.gov/terms-of-use |
| Utah County ArcGIS server (S9) | Access restricted (HTTP 401) | Do not use | https://maps.utahcounty.gov/arcgis/rest/services |
| Lehi City layers (S11) | The ArcGIS item has an empty license field | Probably yes for personal use. Not verified. | Item 05dbc229349a4ac38fb263afb47d58d0 on ArcGIS Online |
| Ada County parcels (S12) | ArcGIS item license: "CC0 (Public Domain)". The Assessor download page says "Do not re-distribute this record" and forbids mailing-list use (Idaho Code 74-120). | Yes. Do not redistribute. | Item c3c3a02008e7433a860938d693eba7b0 on ArcGIS Online, https://adacounty.id.gov/assessor/assessor-data-analytics/ada-county-assessor-data/ |
| FEMA NFHL | Not read in this run (`slc.md` 10.1) | Not verified | — |

Rules for every source:

- Store no owner name, owner mail address or "care of" field. A unit test checks the stored columns.
- Keep the source URL, the request time and the license note on each stored row.
- The app is personal and has two users. It does not publish the data.

## 9. Question 8: request flow for one "Get parcel data" click

### 9.1 Change to the earlier design

`subsystem-property-context.md` section 7, rule 1, says: "A UI tap or an MCP tool never starts a request." The owner now asks for a button that requests data. Proposal:

- The button **creates a job**. It does not send a request itself.
- The worker runs the job through the egress module (allowlist, rate limit, ledger, block rule).
- The job runs only if no parcel row for that listing is newer than 30 days, or if the person selects "Refresh". The 30-day value is a design value, not a source fact.
- The same job runs automatically when a person saves a listing as a favorite (owner statement 4a).

### 9.2 Steps

1. Find the county from the listing point. Use a local county polygon. Send no request.
2. Normalize the APN from the stored RealtyAPI detail, if it exists (section 5).
3. Send the requests for that county in parallel. Each request uses `returnGeometry=false`, except the parcel request.
4. Read the JSON `error` object of each response. An error becomes a stored error, not a parcel.
5. Remove owner fields.
6. Store the rows (section 9.4). Mark the job done. The UI reads the stored rows.

### 9.3 Requests for each county

Salt Lake County:

| # | Request | Purpose | Measured time |
|---|---|---|---|
| 1 | S1 by APN, else by point. `returnGeometry=true`, `outSR=4326`. No owner fields. | Polygon, values, tax rate, year built, area, land use | 0.24 to 0.65 s |
| 2 | S3 by `parcel_id` | Legal description, subdivision, lot, block, book-page numbers | 0.23 s |
| 3 | S2 by point | Zoning code and class, city code link | 0.24 s |
| 4 | S5 by `PARCEL_ID` | Subdivision name, effective year built, construction, floors | 0.24 s |
| 5 | UGRC `economy_tax_entities_2026` by point | Each taxing entity and special district, with its rate | 0.49 s |
| 6 | Only inside Salt Lake City: S8 by point, `outFields=*`, owner fields removed before storage | Overlays, 100-year flood flag, WUI, council district, plan area | 2.4 to 2.7 s |

Lehi:

| # | Request | Purpose | Measured time |
|---|---|---|---|
| 1 | S6 Lehi LIR by `PARCEL_ID`, else by point. `returnGeometry=true`. | Polygon, value, class, year built, area, subdivision | 0.20 s |
| 2 | If S6 has no parcel: S7 `Parcels_Utah` (monthly) by point | Polygon of a new lot | Not measured |
| 3 | `Lehi_Zoning` by point | Zoning | 0.42 s |
| 4 | `Lehi_General_Plan` by point | Future land use | 0.44 s |
| 5 | `Lehi_Subdivisions` by point | Subdivision name and date | 0.51 s |
| 6 | UGRC `economy_tax_entities_2026` by point | Taxing entities and rates | about 0.5 s (SLC measurement) |
| 7 | Optional: S10 Utah County property page by serial | Value history, tax history, document list with entry numbers | 0.28 s |

Request 7 reads an HTML page. It is the only page read in this flow. It is one request for each click on a government site, not a portal. Parse only the value, tax, legal description and document tables. Drop all names. If the owner prefers no HTML parsing, show a link instead.

Ada County:

| # | Request | Purpose | Measured time |
|---|---|---|---|
| 1 | S12 by `PARCEL`, else by point, else 5 m buffer. `returnGeometry=true`. | Polygon, value, exemption, zoning, tax code area, subdivision, legal | 0.15 to 0.26 s |
| 2 | S13 by point | Plat instrument number, recorded date | 0.33 s |
| 3 | City future land use layer by point (Boise, Meridian, Eagle, Star, Garden City or county) | Future land use | 0.45 s |
| 4 | `Ada_County_School_Zones` by point | School district | 0.37 s |
| 5 | `Fire_Districts`, `Sewer_and_Water_Districts` by point (2 requests) | Special districts | 0.29 s |

Year built and building area for Ada come from `resichar.dbf`. Import that file one time each month into a local table (22 MB ZIP). Then the parcel job reads it with SQL and sends no request.

Summary of one click:

| Area | Requests | Time (estimate, parallel) | RealtyAPI credits |
|---|---|---|---|
| Salt Lake City | 6 | about 3 s | 0 |
| Other Salt Lake County | 5 | under 1 s | 0 |
| Lehi | 5 to 7 | under 1 s | 0 |
| Ada County | 6 | under 1 s | 0 |

Volume estimate: fewer than 100 clicks each month (estimate from `local-records.md` 7). That is fewer than 700 requests each month in total, spread over 6 hosts.

### 9.4 What the app stores

| Table | Content | Notes |
|---|---|---|
| `core.parcel` (from `subsystem-property-context.md` 5.2) | One row for each parcel and tax year. Add the columns `geom` (polygon, SRID 4326), `acres`, `land_use_code`, `subdivision`, `lot`, `block`, `legal_desc`, `zoning`, `zoning_class`, `future_land_use`, `last_vesting_entry` (SLCo only). | The polygon makes the lot visible on the map. |
| `core.parcel_fetch` (new) | One row for each request: listing id, source id, URL without the query string, HTTP status, time in ms, `error` text, the raw attributes as `jsonb` with owner fields removed, `fetched_at`. | Proof of source. A new parse needs no new request. |
| `core.parcel_district` (new) | One row for each taxing entity or district at the parcel: name, type, 2026 rate, source. | From `economy_tax_entities_2026` and the Ada district layers |
| `core.parcel_document` (new) | Recorded document numbers: SLCo book-page and `last_vesting` entry, Utah County entry number, date and type, Ada plat instrument number and date. A link to the county page. | No image download. No names. |
| `core.listing_context` | `parcel_id`, `parcel_match` (`apn`, `point`, `buffer`) | Already in the design |

Storage size estimate: under 20 KB for each parcel with its polygon. 1,000 parcels use under 20 MB.

### 9.5 UI and MCP

- Listing panel: a button "Get parcel data". A status line shows "Requested", "Done, 2026-11-14" or the error.
- The result panel shows: parcel number, acres, land use, values, taxable value and rate, year built, area, zoning and general plan, subdivision, lot and block, taxing entities, recorded documents with links, and the source of each line.
- The map draws the parcel polygon.
- MCP: one read tool returns the stored rows. One write tool creates the same job. The AI does not call the county services directly.

## 10. Options compared

| Option | What | Monthly cost | Fit |
|---|---|---|---|
| A. On-request job to the official services (sections 9.2 to 9.4) | County, UGRC and city layers at the listing point. Stored in PostGIS. | 0 USD | **Strong** |
| B. UGRC LIR (Utah) + Ada parcel layer only | 1 request for each click. Same LIR schema for Salt Lake County and Lehi. | 0 USD | Possible (fallback). No taxable value, no tax rate, no legal description, no zoning. |
| C. Bulk import of all parcels | Load about 675,000 polygons (398,876 SLCo + 35,433 Lehi + 240,910 Ada) from UGRC files or Open SGID and the Ada ZIP. Refresh yearly or monthly. | 0 USD | Possible. It removes all requests for each click. It also gives the land-use class of every parcel for the owner's cluster rule ("residential within 1 block"). Disk use: estimate 300 to 500 MB with polygons. Open SGID terms permit a bulk import but not live use (`slc.md` 6.2). |
| D. Commercial parcel API (Regrid, ATTOM, Realie) | Paid national parcel data | 50 to 500+ USD (`local-records.md` 8) | Weak. It duplicates free data and passes the budget. |
| E. RealtyAPI Zillow `/lotlines` | Lot lines from a listing portal | 1 credit for each call (not tested) | Weak. Not official. No county attributes. |
| F. Scrape county web pages for all data | HTML pages of SLCo, Utah County and Ada | 0 USD | Weak. Fragile. Only the Utah County page (request 7 of Lehi) is worth reading, and only on request. |

## 11. Recommendation

- **Recommended: Option A.** Build one `parcel_context` job in the worker. Use the request sets of section 9.3. Store the rows of section 9.4. Cost: 0 USD each month. No new container.
- **Fallback: Option B.** If a county service changes or stops, query UGRC `Parcels_SaltLake_LIR` or `Parcels_Utah_LIR`, and the Ada `Parcels` layer only. The panel then shows fewer facts.
- **Later, separate decision: Option C.** The owner's cluster rule needs the land-use class of many parcels, not one. A bulk import of parcel centroids with the class field serves that rule. Decide it with the cluster design, not with this button.

Owner actions:

1. Approve 2 RealtyAPI detail calls (one Lehi listing, one Ada listing) to verify the APN formats (section 5).
2. Decide if the app may read the Utah County property HTML page on request (Lehi request 7), or only show a link.
3. Accept the change to design rule 1 (section 9.1): a button creates a job.

## 12. Items not found or not verified

- The RealtyAPI APN format for Lehi and Ada County.
- The meaning of SLCo `last_vesting`. "Recorder entry number of the last vesting deed" is an inference.
- The tax year of the Salt Lake City parcel layer values.
- The data units that one Salt Lake County document image costs.
- A free on-line source for Salt Lake County plat images.
- A school attendance-boundary layer for Utah or Ada County.
- An open sewer or septic layer for Salt Lake County and Lehi.
- A general plan layer for Salt Lake County cities other than Salt Lake City.
- The license text of the Salt Lake City and Lehi City layers, and FEMA terms.
- The cause of the Salt Lake City query error with an explicit field list.
- The layer id of the Ada `City_Limits` service.

## 13. Sources

Services (queried on 2026-11-14):

- https://apps.saltlakecounty.gov/slcogis/rest/services/Land/MapServer/1
- https://apps.saltlakecounty.gov/slcogis/rest/services/Land/MapServer/7
- https://apps.saltlakecounty.gov/slcogis/rest/services/Recorder/ParcelLegalDesciptions/MapServer/0
- https://apps.saltlakecounty.gov/slcogis/rest/services/Assessor/TaxDistricts/MapServer/0
- https://services1.arcgis.com/99lidPhWCzftIe9K/ArcGIS/rest/services/Parcels_SaltLake_LIR/FeatureServer/0
- https://services1.arcgis.com/99lidPhWCzftIe9K/ArcGIS/rest/services/Parcels_Utah_LIR/FeatureServer/0
- https://services1.arcgis.com/99lidPhWCzftIe9K/ArcGIS/rest/services/economy_tax_entities_2026/FeatureServer/0
- https://services1.arcgis.com/99lidPhWCzftIe9K/ArcGIS/rest/services/UtahWaterServiceAreas/FeatureServer/0
- https://services1.arcgis.com/99lidPhWCzftIe9K/ArcGIS/rest/services/planning_generalized_zoning/FeatureServer/1
- https://services1.arcgis.com/99lidPhWCzftIe9K/arcgis/rest/services/Utah_Potential_Liquefaction_Wasatch_Front/FeatureServer/0
- https://maps.slc.gov/server/rest/services/Accela/AccelaPermit/FeatureServer/0
- https://maps.utahcounty.gov/arcgis/rest/services (HTTP 401)
- https://www.utahcounty.gov/LandRecords/Property.asp?av_serial=130230112
- https://services5.arcgis.com/rObWD7PYeLl9jJPT/arcgis/rest/services (Lehi City)
- https://services5.arcgis.com/rObWD7PYeLl9jJPT/arcgis/rest/services/Lehi_Zoning/FeatureServer/0
- https://services5.arcgis.com/rObWD7PYeLl9jJPT/arcgis/rest/services/Lehi_General_Plan/FeatureServer/0
- https://services5.arcgis.com/rObWD7PYeLl9jJPT/arcgis/rest/services/Lehi_Subdivisions/FeatureServer/0
- https://services5.arcgis.com/rObWD7PYeLl9jJPT/arcgis/rest/services/Road_Encroachment_Permits_WFL1_view/FeatureServer
- https://services2.arcgis.com/dgGjZc6xAH5m5JyP/arcgis/rest/services/Parcels/FeatureServer/5
- https://services2.arcgis.com/dgGjZc6xAH5m5JyP/arcgis/rest/services/Subdivisions/FeatureServer/6
- https://services2.arcgis.com/dgGjZc6xAH5m5JyP/arcgis/rest/services/Zoning/FeatureServer/22
- https://services2.arcgis.com/dgGjZc6xAH5m5JyP/arcgis/rest/services/Ada_County_School_Zones/FeatureServer/0
- https://services2.arcgis.com/dgGjZc6xAH5m5JyP/arcgis/rest/services/Boise_Future_Land_Use/FeatureServer/0
- https://services1.arcgis.com/WHM6qC35aMtyAAlN/ArcGIS/rest/services/RecordOfSurvey/FeatureServer/94 (Boise record of survey outlines: `ROSNumber` only, 107 within 300 m of the Boise test point)
- https://hazards.fema.gov/arcgis/rest/services/public/NFHL/MapServer/28
- https://services.arcgis.com/ZzrwjTRez6FJiOq4/arcgis/rest/services/Utah_Earthquake_Hazards/FeatureServer/3
- https://services.arcgis.com/ZzrwjTRez6FJiOq4/arcgis/rest/services/Utah_High_Risk_WUI_Properties/FeatureServer/1
- https://central.udot.utah.gov/server/rest/services/Biowest/Standardized_Zoning/MapServer/0
- https://www.arcgis.com/sharing/rest/search (item license fields)

Pages:

- https://gis.utahcounty.gov/ (download portal and map list)
- https://www.utahcounty.gov/LandRecords/Index.asp
- https://recorder.utahcounty.gov/find-records
- https://www.utahcounty.gov/terms-of-use
- https://www.saltlakecounty.gov/recorder/data-services/
- https://apps.saltlakecounty.gov/data-services/
- https://www.saltlakecounty.gov/surveyor/survey-recordation/survey-documents/
- https://apps.saltlakecounty.gov/assessor/new/disclaimer.html
- https://adacounty.id.gov/assessor/?p=61
- https://adacounty.id.gov/clerk/?p=88
- https://adacounty.id.gov/assessor/assessor-data-analytics/ada-county-assessor-data/
- https://gis.utah.gov/documentation/policy/license/
- https://lehi-gis-maps-lehi.hub.arcgis.com/ (Lehi maps hub, redirect target of the Lehi maps page)

## Verification

Date: 2026-11-14. A second agent checked each claim against the primary service or page. It sent read-only queries to public government GIS services (fewer than 20 to each host). It did not call RealtyAPI or a listing portal.

### Verdicts

| # | Claim | Verdict | Evidence |
|---|---|---|---|
| 1 | SLCo `Land/MapServer/1` point query: parcel 15134280190000, tax year 2026, market 351,800, taxable 193,490, rate 0.009611, built 1952, 1,200 sq ft, polygon | Confirmed. Same values. 0.30 s. 1 ring, 7 vertices. No key. | https://apps.saltlakecounty.gov/slcogis/rest/services/Land/MapServer/1 |
| 2 | APN 15134280190000 = county `parcel_id` = UGRC LIR `PARCEL_ID` = SLC `PARCEL_PIN`. APN query returns the same parcel | Confirmed. All three `where` queries returned the parcel. LIR market 351,800. SLC market 355,000. RealtyAPI `basicInfo.apn` is 15134280190000 (`realtyapi-test.md`). | https://services1.arcgis.com/99lidPhWCzftIe9K/ArcGIS/rest/services/Parcels_SaltLake_LIR/FeatureServer/0 |
| 3 | SLCo Recorder `ParcelLegalDesciptions` gives subdivision, lot, block and book-page numbers | Confirmed. Note: it is one free-text field (`LegalDescription`). The app must parse lot, block and book-page from the text. | https://apps.saltlakecounty.gov/slcogis/rest/services/Recorder/ParcelLegalDesciptions/MapServer/0 |
| 4 | Utah County ArcGIS server returns HTTP 401 "Access to this resource is restricted" | Confirmed. A layer URL (`Parcels/TaxParcels_Simple_wgs84/MapServer/0`) also returns 401. Small error: the 401 page links to `https://is.utahcounty.gov/gis/downloads`, not `gis.utahcounty.gov/downloads`. | https://maps.utahcounty.gov/arcgis/rest/services |
| 5 | Lehi LIR: 26,269 of 35,433 (74.1 %) have `BUILT_YR` and `BLDG_SQFT`. 30,689 (86.6 %) have `SUBDIV_NAME` | Confirmed. Same counts. | https://services1.arcgis.com/99lidPhWCzftIe9K/ArcGIS/rest/services/Parcels_Utah_LIR/FeatureServer/0 |
| 6 | Lehi City publishes public zoning, general plan, subdivisions, parcels, road closures, encroachment permits | Confirmed. 37 services. Note the layer ids: `Road_Closures_view` is layer 1 (301 records). `Parcels_for_AGOL` is layer 51 (35,732 records). `Road_Encroachment_Permits_WFL1_view` is layer 0 (267 records). Layer 0 of the first two returns "Invalid URL". | https://services5.arcgis.com/rObWD7PYeLl9jJPT/arcgis/rest/services |
| 7 | Ada `Parcels` layer 5: `PARCEL` with letter, `ZONING`, `CODEAREA`, `TOTALVALUE`, negative `HOMEEXEMPT`, `SUBNM`, legal lines. License CC0 | Confirmed. Item c3c3a02008e7433a860938d693eba7b0 license is "CC0 (Public Domain)". Note: `CODEAREA`, `SUBNM` and `LEGAL*` have trailing spaces. Trim them. | https://services2.arcgis.com/dgGjZc6xAH5m5JyP/arcgis/rest/services/Parcels/FeatureServer/5 |
| 8 | Ada `Subdivisions` layer 6 gives instrument number, recorded date, recorder page for each subdivision | Corrected. The fields exist. 95 of 7,680 subdivisions have no `Instrument` value. 7,585 (98.8 %) have one. | https://services2.arcgis.com/dgGjZc6xAH5m5JyP/arcgis/rest/services/Subdivisions/FeatureServer/6 |
| 9 | Utah County recorded documents on line at no charge, 1870 to now. Plats on line | Confirmed. Page text: "can be conveniently accessed online at no charge". Official subdivision plat: "Available online". | https://recorder.utahcounty.gov/find-records |
| 10 | SLCo document images need Data Services: 5 USD 24-hour login, 150 data units. Only the index search is free | Confirmed. "24 Hour Access - $5 - 150 Data Units". Free search gives a list of documents. No page states that images are free. | https://www.saltlakecounty.gov/recorder/data-services/ |
| 11 | UGRC `economy_tax_entities_2026` returns every taxing entity at a point with its 2026 rate | Corrected. The point query returns 10 entities with `ENT_RATE`. Two rates are 0 (Salt Lake Library, State Street CRA). The sum of the 10 rates is 0.010237. The county parcel `tax_rate` is 0.009611. The list does not add up to the parcel rate. Show the list as information only. Use the county `tax_rate` as the rate. | https://services1.arcgis.com/99lidPhWCzftIe9K/ArcGIS/rest/services/economy_tax_entities_2026/FeatureServer/0 |
| 12 | SLCo maps terms forbid resale, sublicense, commercial reproduction without consent. No rule on storage or automated access | Confirmed. Note: the page is the Assessor site disclaimer. The REST services show only the copyright text "Salt Lake County Assessor, Clerk, Mayor, Recorder, and Surveyor". | https://apps.saltlakecounty.gov/assessor/new/disclaimer.html |

### Calculation check

- 0.55 × 351,800 = 193,490. Correct.
- 193,490 × 0.009611 = 1,859.63. Correct.
- Lehi fill rates 94.1 %, 86.6 %, 83.5 %, 74.1 % and 79.7 %. Correct.
- 398,876 + 35,433 + 240,910 = 675,219. "About 675,000" is correct.
- Requests for each click: SLC 6, other SLCo 5, Lehi 5 to 7, Ada 6. Correct for the tables in 9.3.
- Error: section 1 says each test query took 0.15 to 0.5 s. Section 4.5 says 0.15 to 0.65 s. The APN query took 0.65 s.

### Results that did not repeat

- Ada test point 43.5700, -116.1600: the exact point now returns `R1523280470`, `PROPCODE` R, 0.25 acres. The report says a lane parcel (`PROPCODE` L). The point query did not repeat.
- Same point with a 60 m buffer (`units=esriSRUnit_Meter`): the service returned 101 parcels, not five. A 5 m buffer returned 3 parcels. The buffer result depends on the request form. The matcher must sort by containment and distance, and must prefer the APN match.

### New fact: Lehi City parcel layer

- `Parcels_for_AGOL/FeatureServer/51` (Lehi City) has Utah County Assessor fields. Examples: `TXBL_CUR_VALUE`, `TOT_CUR_TAXES`, `YEARBLT_RES`, `GLA_RES`, `GLA_BEDROOMS_RES`, `BATHROOMS_RES`, `VESTING_DOC`, `BOOK_PAGE`, `LEGAL_DESCR`, `SUB_NAME`, `ASMT_YEAR`.
- Last data edit: 2026-11-14. The UGRC LIR layer is yearly.
- Counts: 35,732 parcels. 26,956 with `YEARBLT_RES`. 29,778 with taxable value. 31,396 with `SUB_NAME`.
- At the rural test point it returned parcel 130230112, `VESTING_DOC` 35321-2014. This is the same last document as the Utah County HTML page.
- It has owner fields (`OWNER_NAME`, `CARE_NAME`, `OWN_*`). Drop them before storage.
- License: not checked.

### Weakest part of the recommendation

- Option A depends on about 15 different layers on 6 hosts. Each has its own schema and layer id. A renamed service or a changed layer id stops one part of the job. The SLCo service name has a spelling error, so a later correction can change the URL.
- The APN formats for Lehi and Ada are not verified.
- The SLC city layer is slow (2.4 to 2.7 s) and fails with an explicit field list.
- Mitigation: store each request with its error. Show a partial result. Use Option B when the main parcel layer fails.

### Decision

- The recommendation stays correct, with three changes:
  1. Lehi: use the Lehi City `Parcels_for_AGOL` layer 51 as the first parcel source. Use UGRC LIR as fallback. Owner action 2 (read the Utah County HTML page) is then not necessary. Show a link only.
  2. Tax: store the entity list from `economy_tax_entities_2026` as information. Do not sum it. Use the county `tax_rate`.
  3. Ada: query by APN first. Do not trust a buffer result without a sort by distance.

# Compare the Boise area with the Utah area of interest

Date: 2026-11-14. Topic: data and views for a Boise and Utah comparison in the Scout Guide rebuild.

## 1. Summary

- **Free data is sufficient for this comparison.** The cost is 0 USD each month.
- **Recommended:** load free public files into one area table and one metrics table. Use Redfin Data Center files as the primary market source.
- **Fallback:** use the Realtor.com ZIP file and the Zillow files with no Redfin data.
- Redfin moved its bulk files. The old file addresses return HTTP 403. The new files are CSV files below `redfin_data_center/`.
- The new Redfin files have ZIP, city and neighborhood rows for the two areas. I measured this on 2026-11-14.
- Redfin and Zillow each have a neighborhood with the name "Southeast Boise". The City of Boise publishes the official polygon.
- The Utah area of interest is in three metro areas in the market files: Salt Lake City, Ogden and Provo. Metro numbers do not match the owner's area.
- Ada County publishes a public parcel service that needs no token. The two parcel addresses in `assessor.py` do not work.
- The Census API needs a key. A request with no key gets a redirect to `missing_key.html`.
- Federal data sets give the same measure for the two states: air quality, climate, hazards, taxes paid, commute time and price level.
- State school tests are different in Idaho and Utah. A direct comparison of school scores between the states is not correct.

## 2. Method and limits

- **Web search was not available.** The shared search budget of this workflow run was at its limit. Each search call returned an error.
- I did not use a different search engine. I read primary pages and primary data files directly at addresses that I knew or found in those pages.
- I measured data files with HEAD requests, byte range requests and small downloads. All requests went to public file hosts and government hosts.
- I made one request to a `redfin.com` page with `curl`. All other Redfin requests went to the public Amazon S3 file host.
- The page reader tool could not read `www.realtor.com`. `www.zillow.com/research/data/` returned HTTP 403. I did not try to bypass these blocks.
- I did not read `.env` files or `CREDENTIALS.local.txt`. I did not use SSH. I did not change source code.
- I did not find a Utah layer report in `docs/rebuild/research/`. I took the Utah layer list from the question text.
- Each number has a source and a date. Each estimate has the label "estimate".

## 3. Findings in the repository

### 3.1 `scout/backend/app/services/assessor.py`

- The file queries one parcel record at a point. It has two sources: Meridian city GIS and an "Ada County" ArcGIS service.
- The Meridian address returned `{"error":{"code":404,"message":"Service not found"}}` on 2026-11-14.
  - Address: `https://gis.meridiancity.org/server/rest/services/CD/AGOL_Parcels/FeatureServer/0`
- The "Ada County" address returned `Token Required` (code 499).
  - Address: `https://services3.arcgis.com/hrGHbYKdjpN9Dagg/ArcGIS/rest/services/Parcels/FeatureServer/0`
  - The public service list of that ArcGIS organization shows layers such as `Keizer_City_Limits` and `MarionCountySoils`.
  - Keizer is a city in Oregon. This address probably does not belong to Ada County.
- The official Ada County service is at a different address. It needs no token. See section 5.1.
- The file maps field names "best-effort". The field names of the official layer are constant. The rebuild can use exact names.

### 3.2 `scout/backend/app/services/census.py`

- The file reads ACS 5-year data for 2022 (`/data/2022/acs/acs5`) for one census tract.
- The ACS 5-year endpoint for 2024 exists. `https://api.census.gov/data/2024/acs/acs5.json` returned HTTP 200.
- A request with no key returned HTTP 302 to `https://api.census.gov/data/missing_key.html`. The code comment says the same.
- The file gets the tract from the FCC block API. That method is correct for the two states.
- The cache is in memory. The rebuild must store ACS values in the database.

### 3.3 `scout/backend/app/services/area_context.py`

- The flood zone lookup uses the FEMA NFHL service. It is a national service. It works for the two states with no change.
- Walk Score and GreatSchools need a key for each service. I did not examine their prices.

## 4. Question 1: free market data sets

### 4.1 Redfin Data Center

- Download hub: https://www.redfin.com/news/data-center/downloads/
- Methods: https://www.redfin.com/news/data-center/methodology/
- File base: `https://redfin-public-data.s3.us-west-2.amazonaws.com/redfin_data_center/`
- File list: `index.json` below the file base (10,174 bytes, last change 2026-11-14).
- Format: CSV with a header row. One row is one region for one period. Missing values are `NA`.

| File (below the file base) | Level | Size on 2026-11-14 | Last change |
|---|---|---|---|
| `housing_market/monthly/all_zips.csv` | ZIP code | 2,036 MB | 2026-11-12 |
| `housing_market/monthly/all_cities.csv` | City | 1,742 MB | 2026-11-12 |
| `housing_market/monthly/all_neighborhoods.csv` | Neighborhood | 2,445 MB | 2026-11-12 |
| `housing_market/monthly/all_counties.csv` | County | 225 MB | 2026-11-12 |
| `housing_market/monthly/all_metros.csv` | Metro | 80 MB | 2026-11-12 |
| `housing_market/weekly/all_metros.csv` | Metro, four-week windows | 141 MB | 2026-11-12 |

Measured facts:

- The old addresses return HTTP 403. Example: `redfin_market_tracker/zip_code_market_tracker.tsv000.gz`. Old scripts and old guides do not work.
- ZIP, city and neighborhood rows have the frequency `Rolling 3 Months`. The newest period was 2026-08-01 to 2026-10-31. `LAST UPDATED` was 2026-11-03.
- The weekly metro file had `LAST UPDATED` 2026-11-10 and the period 2026-10-12 to 2026-11-08.
- The page script gives the start years: 2012 for monthly data and 2016 for four-week data.
- Columns include:
  - `MEDIAN SALE PRICE NSA ($)` and `MEDIAN SALE PRICE PER SQ.FT. ($)`
  - `INVENTORY`, `ACTIVE LISTINGS`, `NEW LISTINGS`, `PENDING SALES`, `HOMES SOLD`
  - `MEDIAN DAYS ON MARKET (DAYS)`, `MONTHS OF SUPPLY`, `AGE OF INVENTORY (DAYS)`
  - `AVERAGE SALE TO LIST RATIO (%)`, `PERCENT OFF MARKET IN TWO WEEKS (%)`
  - Month-on-month and year-on-year columns for each measure
- Key columns: `REGION ID`, `REGION TYPE`, `REGION NAME`, `METRO`, `PERIOD BEGIN`, `PERIOD END`.
- The S3 host accepts HTTP Range requests. The newest periods were at the start of each file.
  - The first 30 MB of the ZIP file held the two newest periods. Each period had about 29,700 ZIP rows.
  - Redfin does not document this sort order. The loader must read the period of each row.
- The same file base has more data sets: price drops, property types, home price index, affordability and others.
- The methods page gives `economics@rocket.com` as the contact for data questions.

Coverage test (first part of each file, newest period):

| Metro name in the file | ZIP rows | Neighborhood rows |
|---|---|---|
| Boise City, ID metro area | 44 | 52 |
| Salt Lake City, UT metro area | 51 | 171 |
| Ogden, UT metro area (includes Davis County) | 40 | 32 |
| Provo, UT metro area (includes Lehi) | 28 | 83 |

- The city file has rows for all 10 Idaho cities and all 42 Utah cities that I tested.
- Redfin neighborhood rows for Boise include `Southeast Boise` (region id 503904), `Barber Valley` (767849), `South Boise Village` (503903), `North End` (503898) and `East End` (503890).

Licence:

- The hub page and the methods page state no licence and no citation rule. The footer says "© 2026 Redfin. All rights reserved."
- The Redfin Terms of Use have the update date 2025-09-29.
- Section 2.3.5 says: "You may not automatedly crawl or query the Services for any purpose or by any means". Written permission is the exception.
- The part of the terms that I read does not mention the Data Center. I do not know if the terms apply to the S3 files.
- Source: https://www.redfin.com/about/terms-of-use

### 4.2 Zillow Research

- Data page: https://www.zillow.com/research/data/ (HTTP 403 to the page reader tool)
- Terms summary: https://www.zillowgroup.com/developers/api/public-data/real-estate-metrics/
- File base: `https://files.zillowstatic.com/research/public_csvs/`
- Format: CSV in wide form. One row is one region. One column is one month.
- All files had the last change date 2026-10-16. The newest month was 2026-09-30. For sale price it was 2026-08-31.

| File (below the file base) | Measure | Size | Regions in file |
|---|---|---|---|
| `zhvi/Zip_zhvi_uc_sfrcondo_tier_0.33_0.67_sm_sa_month.csv` | Home value index, ZIP | 124 MB | not counted |
| `zhvi/City_zhvi_...csv` and `zhvi/County_zhvi_...csv` | Home value index, city and county | 94 MB and 14 MB | not counted |
| `zhvi/Neighborhood_zhvi_uc_sfrcondo_tier_0.33_0.67_sm_sa_month.csv` | Home value index, neighborhood | 104 MB | 38 Boise neighborhoods |
| `invt_fs/Zip_invt_fs_uc_sfrcondo_sm_month.csv` | For-sale inventory, ZIP | 10 MB | 21,513 ZIP codes |
| `mean_doz_pending/Zip_mean_doz_pending_uc_sfrcondo_sm_month.csv` | Mean days to pending, ZIP | 1.3 MB | 4,093 ZIP codes |
| `median_sale_price/Zip_median_sale_price_uc_sfrcondo_month.csv` | Median sale price, ZIP | 4.6 MB | 5,105 ZIP codes |
| `zori/Zip_zori_uc_sfrcondomfr_sm_month.csv` | Rent index, ZIP | 10 MB | not counted |
| `zhvf_growth/Zip_zhvf_growth_...csv` | Home value forecast, ZIP | 2.1 MB | not counted |
| `new_listings/Metro_...`, `perc_listings_price_cut/Metro_...`, `mlp/Metro_...`, `market_temp_index/Metro_...` | New listings, price cuts, list price, market heat | 0.5 to 1.9 MB each | Metro level only tested |

- The Zillow neighborhood file has `Southeast Boise` (RegionID 269548), `Harris Ranch` (269532) and `North End` (269539).
- The neighborhood file has 46 rows for the Salt Lake City metro, 6 for Ogden-Clearfield and 56 for Provo-Orem.
- The days-to-pending file and the sale price file have rows for only some ZIP codes. For example, `83712`, `84105` and `84108` have no days-to-pending row.
- Zillow has no price for each square foot in these files.
- Zillow labels ZIP code 83716 with the city "Idaho City". The ZIP code also covers a part of southeast Boise.

Licence (text on the Zillow Group page):

- "All data accessed and downloaded from this page is free for public use by consumers, media, analysts, academics and policymakers."
- "Proper and clear attribution of all data to Zillow is required."

### 4.3 Realtor.com data library

- Data page: https://www.realtor.com/research/data/ (the page reader tool could not read this host)
- File base: `https://econdata.s3-us-west-2.amazonaws.com/Reports/`
- Format: CSV in long form. One row is one region for one month.

| File (below the file base) | Level | Size | Last change |
|---|---|---|---|
| `Core/RDC_Inventory_Core_Metrics_Zip.csv` | ZIP, newest month only | 7.5 MB | 2026-11-04 |
| `Core/RDC_Inventory_Core_Metrics_Zip_History.csv` | ZIP, all months | 838 MB | 2026-11-05 |
| `Core/RDC_Inventory_Core_Metrics_County.csv` and `..._County_History.csv` | County | 0.9 MB and 104 MB | 2026-11-04 |
| `Core/RDC_Inventory_Core_Metrics_Metro.csv` and `..._Metro_History.csv` | Metro | 0.3 MB and 34 MB | 2026-11-04 |
| `Hotness/RDC_Inventory_Hotness_Metrics_Zip_History.csv` | ZIP, demand rank | 377 MB | 2026-11-13 |

- The newest month in the ZIP file was `202610`. The file had about 29,000 ZIP rows.
- Columns include `median_listing_price`, `active_listing_count`, `median_days_on_market`, `new_listing_count`, `price_reduced_count`, `price_reduced_share`, `pending_listing_count`, `median_listing_price_per_square_foot`, `median_square_feet`, `total_listing_count` and `quality_flag`.
- Each measure has a month-on-month column (`_mm`) and a year-on-year column (`_yy`).
- These are listing measures. The file has no sale price.
- The file has rows for each Boise and Utah ZIP code that I tested.
- Licence: I did not verify the attribution text. The owner must read it on the data page in a browser.

### 4.4 FHFA House Price Index (extra source)

- Page: https://www.fhfa.gov/data/hpi/datasets?tab=additional-data
- Annual files: 5-digit ZIP, county and census tract (`/hpi/download/annual/hpi_at_zip5.xlsx`, `hpi_at_county.xlsx`, `hpi_at_tract.csv`).
- Quarterly files: metro and state (`/hpi/download/quarterly_datasets/hpi_at_metro.csv`). The tables showed 2026Q2.
- FHFA labels the annual files "Developmental Index; Not Seasonally Adjusted".
- Use: long price history that does not depend on one company. It is an index. It is not a price.

### 4.5 Which source gives which measure

| Measure | Redfin | Zillow | Realtor.com |
|---|---|---|---|
| Median sale price | ZIP, city, neighborhood, county, metro | ZIP (5,105 ZIP codes), county, metro | no |
| Sale price for each square foot | ZIP, city, neighborhood, county, metro | no | no |
| List price for each square foot | ZIP and larger (new listings) | no | ZIP, county, metro |
| Inventory or active listings | ZIP, city, neighborhood, county, metro | ZIP, city, county, metro | ZIP, county, metro |
| Days on market | ZIP, city, neighborhood (median, to contract) | ZIP for 4,093 ZIP codes (mean, to pending) | ZIP (median, active listings) |
| Months of supply | ZIP and larger | no | no |
| Price cuts | separate data set | metro tested | ZIP |
| Typical home value index | separate data set (metro tested) | ZIP, city, neighborhood, county, metro | no |
| Rent index | no | ZIP, city | no |
| Update interval | Monthly. Weekly for metros. | Monthly, near day 16 (one observation) | Monthly, near day 4 (one observation) |
| History | From 2012 | Zillow says that many data sets go back to the late 1990s | From 2016-07 (not verified in this run) |

- The three sources define "days on market" differently. Do not mix them in one chart.

### 4.6 Sample values (proof that the files cover the two areas)

Redfin, rolling 3 months 2026-08-01 to 2026-10-31:

| Region | Homes sold | Median sale price (USD) | Sale price for each sq ft (USD) | Median days on market | Inventory | Months of supply |
|---|---|---|---|---|---|---|
| Boise, ID (city) | 864 | 544,621 | 318.30 | 20 | 399 | 1.4 |
| Southeast Boise (neighborhood) | 138 | 549,737 | 334.33 | 17 | 25 | not read |
| Barber Valley (neighborhood) | 50 | 699,165 | 355.96 | 28 | 33 | not read |
| ZIP 83706 | 126 | 574,705 | 334.42 | 14 | 30 | 0.7 |
| ZIP 83716 | 125 | 599,593 | 335.21 | 33 | 65 | 1.6 |
| Meridian, ID | 698 | 566,506 | 278.65 | 39 | 393 | 1.7 |
| Eagle, ID | 283 | 899,274 | 347.12 | 72 | 307 | 3.3 |
| Salt Lake City, UT (city) | 397 | 609,576 | 355.14 | 48 | 728 | 5.6 |
| Millcreek, UT | 157 | 649,548 | 304.35 | 46 | 271 | 5.3 |
| Sandy, UT | 185 | 679,427 | 259.83 | 43 | 259 | 4.3 |
| Lehi, UT | 237 | 584,583 | 225.53 | 51 | 318 | 4.1 |
| Bountiful, UT | 89 | 549,618 | 236.20 | 55 | 151 | 5.2 |
| Layton, UT | 184 | 514,637 | 221.37 | 52 | 228 | 3.8 |
| Roy, UT | 94 | 428,652 | 233.86 | 46 | 130 | 4.2 |

Realtor.com, month 2026-10:

| ZIP | Median list price (USD) | Active listings | Median days on market | List price for each sq ft (USD) |
|---|---|---|---|---|
| 83706 Boise | 559,800 | 35 | 34 | 337 |
| 83716 Boise | 719,000 | 107 | 57 | 349 |
| 84106 Salt Lake City | 599,900 | 114 | 55 | 316 |
| 84105 Salt Lake City | 787,000 | 54 | 45 | 401 |

Zillow home value index, 2026-09-30: Southeast Boise 538,636 USD. North End 732,438 USD. Harris Ranch 780,358 USD.

## 5. Question 2: Idaho open data that matches the Utah layers

### 5.1 Match table

| Layer | Utah source | Idaho match | Result |
|---|---|---|---|
| Parcels | UGRC SGID parcels for each county | Ada County `Parcels` feature service | Match. See 5.2. |
| Assessor attributes | UGRC LIR parcels: `TOTAL_MKT_VALUE`, `BUILT_YR`, `BLDG_SQFT`, `PROP_CLASS` | Ada County parcel layer and characteristics tables | Match. Ada has more detail. |
| Air quality, live | Utah DEQ (not examined) and EPA AirNow | Idaho DEQ real-time map and EPA AirNow | Use AirNow for the two states. |
| Air quality, history | EPA AQS files | EPA AQS files | Same source. |
| Transit | UTA GTFS | Valley Regional Transit GTFS and GTFS-realtime | Match. |
| Flood zones | FEMA NFHL | FEMA NFHL | Same source. Already in the code. |
| Earthquake faults | Utah Geological Survey and USGS | USGS Quaternary faults | Use USGS for the two states. |
| Liquefaction | Utah Geological Survey | Not found for Idaho | No match found. |
| Landslides | Utah Geological Survey | Idaho Geological Survey landslide inventory (DD-10) | Not examined in detail. |
| Wildfire | Wildfire Risk to Communities | Same, and two local wildland-urban interface layers | Match. |
| All hazards, one score | FEMA National Risk Index | FEMA National Risk Index | Same source. |
| Schools | Utah State Board of Education (not examined) and NCES | Idaho Report Card, Ada County school zones, NCES | Scores do not compare between states. |
| Neighborhood polygons | Not examined | City of Boise `Neighborhood Associations` | Idaho has an official layer. |
| Trails | Not examined | City of Boise Ridge to Rivers trails layer | Idaho has an official layer. |

- UGRC parcel page: https://gis.utah.gov/products/sgid/cadastre/parcels/
- UGRC says: "There are no constraints or warranties with regard to the use of this dataset." It asks for attribution to "State of Utah, SGID".
- UGRC updates basic parcels each month for Davis, Salt Lake, Utah and Weber counties. It updates LIR parcels one time each year.

### 5.2 Ada County parcels and assessor data

Feature service (live query):

- Address: `https://services2.arcgis.com/dgGjZc6xAH5m5JyP/arcgis/rest/services/Parcels/FeatureServer/5`
- Owner account: `AdaCountyGIS`. Access: public. No token.
- The layer id is 5. It is not 0.
- Count: 240,910 parcels. Maximum 2,000 records for each query. The last data edit was 2026-11-09.
- Fields: `PARCEL`, `PROPYEAR`, `PROPCODE`, `ADDRESS`, `CITY_STATE`, `LEGAL1` to `LEGAL5`, `ZONING`, `CODEAREA`, `TOTALVALUE`, `HOMEEXEMPT`, `ACRES`, `SECTION`, `SUBNM`.
- A point query in southeast Boise returned one parcel with `PROPYEAR` 2026, a zoning code, a tax code area and a total value.
- The layer has no owner name, no sale price, no year built and no building area.

Download files:

- Page: https://adacounty.id.gov/assessor/assessor-data-analytics/ada-county-assessor-data/
- `https://adacountyassessor.org/public/parcelspublic.zip` (33 MB, polygons)
- `https://adacountyassessor.org/public/parcelpointspublic.zip` (11 MB, points)
- `https://adacountyassessor.org/public/parcelCharacteristics.zip` (22 MB, DBF tables)
- Update interval: "These datasets are updated on the second and last Wednesday of each month."
- Terms on the page: the record is "as-is". "Do not re-distribute this record." Idaho Code 74-120 does not permit use as a mailing list.

Tables in `parcelCharacteristics.zip` (measured):

| Table | Records | Important fields |
|---|---|---|
| `resichar.dbf` | 185,840 | `PARCEL`, `YEARBUILT`, `YEARREM`, `BEDROOMS`, `BATHROOMS`, floor areas for each level, garage, pool |
| `assrvals.dbf` | 452,996 | `PMPARCEL`, `PMYEAR`, `CVASSMTAMT`, category description, acreage |
| `landchar.dbf` | 218,903 | `PARCEL`, view, water influence, sewer, water source, topography, frontage |
| `partrack.dbf` | 1,064,758 | `PTPARCEL`, transfer date, document type. No price. |
| `commchar.dbf` | 11,866 | Commercial buildings |

More public layers in the Ada County ArcGIS organization: `Zoning`, `Subdivisions`, `Address_Points`, `City_Limits`, `Impact_Areas`, `Ada_County_School_Zones`, `Wildland_Urban_Fire_Interface`, `Neighborhood_Associations`, `Fire_Districts`.

- I did not examine Canyon County (Nampa, Caldwell). It is necessary only if the owner includes those cities.
- Sale prices: the Ada files have no sale price. I believe that Idaho and Utah do not put sale prices in public records. I did not verify this in this run.

### 5.3 Idaho air quality

- Idaho DEQ real-time map: https://www.deq.idaho.gov/air-quality/air-quality-index/real-time-map/
- Idaho DEQ current data site: https://airquality.deq.idaho.gov/
- Idaho DEQ forecasts: https://www.deq.idaho.gov/air-quality/air-quality-index/air-quality-forecasts/
- The DEQ air quality page lists no download and no API.
- EPA AirNow API: https://docs.airnowapi.org/ . It needs an account. It gives current observations and forecasts by ZIP code or by coordinates.
- AirNow says its data "are not fully verified or validated". EPA AQS is the official record.
- EPA AQS files: https://aqs.epa.gov/aqsweb/airdata/download_files.html . Format: CSV in ZIP files. No key.
  - `annual_aqi_by_county_YYYY.zip`, `daily_88101_YYYY.zip` (PM2.5), `daily_44201_YYYY.zip` (ozone).
  - EPA updates the files two times each year. The page gives two different month pairs.

### 5.4 Valley Regional Transit GTFS

- Static feed: `https://www.valleyregionaltransit.org/GTFS/vrt_transit1.zip` (1.2 MB, last change 2026-10-14, HTTP 200).
- Realtime feeds: `https://s3.amazonaws.com/etatransit.gtfs/valleyregionaltransit.etaspot.net/trip_updates.pb`, `position_updates.pb` and `alerts.pb`.
- I found these addresses in the Mobility Database catalog file. The VRT pages that I read do not list them.
- The catalog gives https://www.valleyregionaltransit.org/about-us/resources/ as the licence page. I did not read that page.
- Utah match: `https://gtfsfeed.rideuta.com/GTFS.zip` (4.4 MB, last change 2026-11-05, HTTP 200).
- Catalog file: `https://storage.googleapis.com/storage/v1/b/mdb-csv/o/sources.csv?alt=media`

### 5.5 Hazard data

- FEMA National Risk Index, version 1.20 (December 2025): https://www.fema.gov/about/openfema/data-sets/national-risk-index-data
  - County and census tract tables, shapefiles and geodatabases. 18 hazards.
  - County table: `https://www.fema.gov/about/reports-and-data/openfema/nri/v120/NRI_Table_Counties.zip` (25 MB, CSV inside).
  - FEMA retired the National Risk Index map application. The data is still available.
- FEMA NFHL flood zones: the service in `area_context.py`. It covers the two states.
- USGS Quaternary faults: https://www.usgs.gov/programs/earthquake-hazards/faults
  - `https://earthquake.usgs.gov/static/lfs/nshm/qfaults/Qfaults_GIS.zip` (16 MB).
- Wildfire Risk to Communities: https://wildfirerisk.org/download/ . One spreadsheet has all communities and counties. GIS files are by state.
- Ada County layer `Wildland_Urban_Fire_Interface` and City of Boise layer `WildlandUrbanInterface` (feature services).
- Idaho Geological Survey: https://www.idahogeology.org/geologic-hazards . The page lists a landslide inventory (DD-10). It lists no liquefaction data and no radon data.
- Utah Geological Survey: https://geology.utah.gov/hazards/ . The site has pages for faults, liquefaction, landslides and radon. I did not find the download addresses.

### 5.6 School data

- Idaho Report Card: https://www.idahoreportcard.org/ . Data files: https://www.idahoreportcard.org/datafiles
  - Measures: ISAT proficiency in English, mathematics and science. Idaho Reading Indicator results.
  - Publisher: Idaho Department of Education. The page states no update interval. It links to a release calendar.
- Ada County school attendance zones: `https://services2.arcgis.com/dgGjZc6xAH5m5JyP/arcgis/rest/services/Ada_County_School_Zones/FeatureServer/0`
- NCES EDGE school points: https://nces.ed.gov/programs/edge/Geographic/SchoolLocations
  - Public schools 2024-25: `/programs/edge/data/EDGE_GEOCODE_PUBLICSCH_2425.zip` (29 MB, shapefile). Private schools 2023-24.
  - One file covers the two states with one school id system.
- Urban Institute Education Data API: `https://educationdata.urban.org/api/v1/` . Licence: ODC-By 1.0. I did not verify that it has test results for each school.
- I did not examine the Utah State Board of Education data.

### 5.7 Other Idaho layers

- City of Boise open data portal: https://opendata.cityofboise.org/
- Neighborhood associations: `https://services1.arcgis.com/WHM6qC35aMtyAAlN/arcgis/rest/services/BoiseNeighborhoodAssociations/FeatureServer/0` (35 polygons).
- Trails: `https://services1.arcgis.com/WHM6qC35aMtyAAlN/arcgis/rest/services/Boise_Parks_Trails_Open_Data/FeatureServer`
- Police calls: `https://services1.arcgis.com/WHM6qC35aMtyAAlN/arcgis/rest/services/BPD_CallsForService/FeatureServer`
- The portal lists a "custom" licence for these layers. I did not read the licence text.

## 6. Question 3: measures that help a couple compare two areas

| Group | Measure | Why it helps |
|---|---|---|
| Market | Median sale price | Shows the usual cost of a home. |
| Market | Sale price for each square foot | Removes the effect of home size. |
| Market | Inventory and months of supply | Shows how much choice a buyer has. |
| Market | Median days on market | Shows how fast a buyer must decide. |
| Market | Sale-to-list ratio and price cuts | Shows how much room there is to negotiate. |
| Market | Home value index, 1-year and 5-year change | Shows the price trend without the effect of the sales mix. |
| Market | Rent index | Helps the decision to rent first. |
| Cost | Property tax for one home | Depends on the exemption and the local rate. See 7.3. |
| Cost | State income tax | One flat rate in each state. |
| Cost | Sales tax | Not verified in this run. |
| Cost | Regional price parity | One federal index for the general price level. |
| Cost | Median household income | Gives context for prices. |
| Climate | Normal temperature for each month, hot days, freeze days | Shows summer heat and winter cold. |
| Climate | Normal precipitation and snowfall | Shows the snow load in the valley. |
| Air | Days in each AQI category for each year | Shows smoke, ozone and winter inversion effects. |
| Air | Current AQI | Helps a visit or a drive day. |
| Travel | Mean travel time to work (census) | One comparable number for each area. |
| Travel | Drive time to the couple's own places | Work, airport, ski area, trailhead, family. |
| Travel | Transit stops near a home | From GTFS. |
| Schools | Proficiency rank inside the state | Compare rank, not raw score. |
| Outdoor | Distance to the nearest trailhead, ski area, river path and public land | Shows daily outdoor access. |
| Outdoor | Count of campgrounds in a drive radius | Uses the campground layer of the app. |
| Hazard | FEMA risk rating for each hazard | Earthquake, wildfire, flood, winter weather. |
| Hazard | Flood zone and wildfire interface for one home | Affects insurance and safety. |

Measures that I did not research: home insurance cost, utility cost, health care, airport routes and crime.

## 7. Question 4: sources and update intervals, with sample values

### 7.1 Source table

| Measure | Source | Address | Smallest area | Update interval | Key |
|---|---|---|---|---|---|
| Sale price, price for each sq ft, inventory, days on market, months of supply | Redfin Data Center | `redfin-public-data.s3.us-west-2.amazonaws.com/redfin_data_center/index.json` | ZIP, neighborhood | Monthly. Weekly for metros. | No |
| List price, active listings, days on market, price cuts | Realtor.com | `econdata.s3-us-west-2.amazonaws.com/Reports/Core/RDC_Inventory_Core_Metrics_Zip.csv` | ZIP | Monthly | No |
| Home value index, rent index, forecast | Zillow Research | `files.zillowstatic.com/research/public_csvs/` | ZIP, neighborhood | Monthly | No |
| Long price index | FHFA | https://www.fhfa.gov/data/hpi/datasets | ZIP (annual), metro (quarterly) | Quarterly and annual | No |
| Property taxes paid, home value, income, commute time | Census ACS | `https://api.census.gov/data/2024/acs/acs5` | Census tract | Annual | Free key |
| Property tax by county, ready table | Tax Foundation | https://taxfoundation.org/data/all/state/property-taxes-by-state-county/ | County | Annual (published 2026-03-16) | No |
| Idaho income tax rate | Idaho State Tax Commission | https://tax.idaho.gov/taxes/income-tax/individual-income/individual-income-tax-rate-schedule/ | State | When the law changes | No |
| Utah income tax rate | Utah State Tax Commission | https://incometax.utah.gov/paying/tax-rates | State | When the law changes | No |
| Idaho homeowner exemption | Idaho State Tax Commission | https://tax.idaho.gov/taxes/property/homeowners/exemption/ | State | When the law changes | No |
| Utah residential exemption and certified tax rates | Utah State Tax Commission | https://tax.utah.gov/propertytax/tax-relief/primary-residential-exemption/ and https://tax.utah.gov/propertytax/rates | Tax area | Annual | No |
| General price level | BEA regional price parities | https://www.bea.gov/data/prices-inflation/regional-price-parities-state-and-metro-area | Metro | Annual. Next release 2026-12-10. | Free key for the API |
| Climate normals 1991 to 2020 | NOAA NCEI | `https://www.ncei.noaa.gov/access/services/data/v1?dataset=normals-annualseasonal-1991-2020` | Weather station | One time each 10 years | No |
| Weather history and forecast | Open-Meteo | https://open-meteo.com/en/terms | Grid point | Hourly | No |
| AQI days for each year | EPA AQS | https://aqs.epa.gov/aqsweb/airdata/download_files.html | County, monitor | Two times each year | No |
| Current AQI and forecast | EPA AirNow | https://docs.airnowapi.org/webservices | ZIP, coordinates | Hourly | Free account |
| Hazard ratings | FEMA National Risk Index | https://www.fema.gov/about/openfema/data-sets/national-risk-index-data | Census tract | Irregular. Version 1.20 is from December 2025. | No |
| Flood zone at a point | FEMA NFHL | `https://hazards.fema.gov/arcgis/rest/services/public/NFHL/MapServer/28` | Point | Continuous | No |
| Faults | USGS | https://www.usgs.gov/programs/earthquake-hazards/faults | Line | Irregular | No |
| Wildfire risk | USDA Forest Service | https://wildfirerisk.org/download/ | Community | Irregular. File date 2026-04-15. | No |
| School points | NCES EDGE | https://nces.ed.gov/programs/edge/Geographic/SchoolLocations | School | Annual | No |
| Idaho school results | Idaho Report Card | https://www.idahoreportcard.org/datafiles | School | Annual (not verified) | No |
| Parcels, Idaho | Ada County Assessor | section 5.2 | Parcel | Two times each month | No |
| Parcels, Utah | UGRC | https://gis.utah.gov/products/sgid/cadastre/parcels/ | Parcel | Monthly. LIR annual. | No |
| Transit | VRT and UTA GTFS | section 5.4 | Stop | When the schedule changes | No |
| Area polygons | Census TIGER and gazetteer, City of Boise | `https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2024_Gazetteer/` | Place, ZIP area | Annual | No |

- Open-Meteo free terms: non-commercial use only. Fewer than 10,000 calls each day. Licence CC BY 4.0. "Personal home automation purposes" is an approved example.
- I did not find a free source for home insurance cost.
- I did not research a drive-time service. The report `map-ui.md` covers that part.

### 7.2 Climate normals 1991 to 2020 (NOAA NCEI, read on 2026-11-14)

| Measure | Boise Air Terminal (USW00024131) | Salt Lake City Intl Airport (USW00024127) |
|---|---|---|
| Annual mean temperature | 53.2 F | 54.7 F |
| Winter mean temperature (December to February) | 33.9 F | 33.4 F |
| Summer mean temperature (June to August) | 73.6 F | 77.3 F |
| Days each year with a maximum of 90 F or more | 54.9 | 62.2 |
| Days each year with a minimum of 32 F or less | 108.2 | 111.8 |
| Annual precipitation | 11.51 in | 15.52 in |
| Annual snowfall | 17.6 in | 51.9 in |

- These are airport stations on the valley floor. I believe that homes on the benches and in the foothills get more snow. I did not verify this.

### 7.3 Air quality, taxes, commute, price level and hazards

EPA AQS, days in each AQI category (files dated 2026-06-25):

| County | Year | Good | Moderate | Unhealthy for sensitive groups | Unhealthy or worse | Median AQI | Maximum AQI |
|---|---|---|---|---|---|---|---|
| Ada, ID | 2025 | 270 | 95 | 0 | 0 | 42 | 97 |
| Canyon, ID | 2025 | 280 | 83 | 0 | 0 | 36 | 91 |
| Salt Lake, UT | 2025 | 121 | 228 | 15 | 1 | 57 | 175 |
| Davis, UT | 2025 | 231 | 127 | 7 | 0 | 46 | 119 |
| Weber, UT | 2025 | 240 | 123 | 2 | 0 | 45 | 119 |
| Utah, UT | 2025 | 206 | 158 | 1 | 0 | 48 | 109 |
| Ada, ID | 2024 | 230 | 101 | 28 | 7 | 44 | 214 |
| Salt Lake, UT | 2024 | 150 | 173 | 38 | 5 | 54 | 230 |

- One year is not sufficient. 2024 was much worse than 2025 in Ada County. The app must show many years.

Census ACS 2024 1-year values (read through the Census Reporter API, because the Census API needs a key):

| Area | Median home value (USD) | Median real estate tax (USD) | Tax divided by value | Mean travel time to work | Median household income (USD) |
|---|---|---|---|---|---|
| Ada County, ID | 541,300 | 2,403 | 0.44 % | 22.1 min | 91,725 |
| Canyon County, ID | 413,100 | 1,943 | 0.47 % | 25.8 min | 86,018 |
| Boise city, ID | 498,500 | 2,674 | 0.54 % | 20.0 min | 81,102 |
| Salt Lake County, UT | 583,600 | 2,948 | 0.51 % | 23.0 min | 99,353 |
| Davis County, UT | 562,600 | 2,726 | 0.48 % | 23.5 min | 106,486 |
| Weber County, UT | 448,700 | 2,715 | 0.61 % | 23.6 min | 88,515 |
| Utah County, UT | 587,300 | 2,537 | 0.43 % | 25.1 min | 100,592 |
| Salt Lake City, UT | 620,100 | 2,847 | 0.46 % | 19.6 min | 77,186 |

- "Tax divided by value" is my calculation from two medians. It is an estimate of the effective rate.
- I calculated the mean travel time as table B08013 divided by table B08303.
- Tax Foundation gives 0.53 % for Ada County and 0.50 % for Canyon County from 2024 five-year estimates. I could not read its Utah rows.
- API address: `https://api.censusreporter.org/1.0/data/show/latest`. The rebuild must use the official Census API with a free key.

Tax rules (state pages, read on 2026-11-14):

- Idaho income tax: 5.3 % for 2025 on taxable income above 4,812 USD (single) or 9,623 USD (married). The page lists no 2026 rate.
- Utah income tax: 4.5 %, "January 1, 2025 - current".
- Idaho homeowner exemption: "50% of the value of your home and up to one acre of land (maximum: $125,000)". The page lists this maximum for 2021 to 2025.
- Utah: "a 45% exemption on the market value of qualifying primary residential property". From 2027-01-01 some owners must file Form TC-473A.
- The two exemptions work differently. The app must calculate the tax for one home with the rule of its state.
- I did not find the Ada County levy rate for each tax code area. The parcel layer gives the code area (`CODEAREA`).

BEA regional price parities, all items, 2024 (read on FRED, United States = 100):

- Boise City, ID metro: 98.391. Salt Lake City, UT metro: 100.868.
- 2023 values: Boise City 94.244. Salt Lake City 97.145.
- Sources: https://fred.stlouisfed.org/series/RPPALL14260 and https://fred.stlouisfed.org/series/RPPALL41620
- Davis County and Weber County are in the Ogden metro. Lehi is in the Provo metro. I did not read those two values.

FEMA National Risk Index 1.20, county table:

| County | Risk rating | Earthquake | Wildfire | Inland flood | Winter weather | Avalanche |
|---|---|---|---|---|---|---|
| Ada, ID | Relatively Moderate | Relatively Low | Relatively High | Relatively Moderate | Very High | Very Low |
| Canyon, ID | Relatively Low | Relatively Low | Relatively Moderate | Relatively Moderate | Very High | Very Low |
| Salt Lake, UT | Relatively High | Relatively High | Relatively High | Relatively Moderate | Very High | Very High |
| Davis, UT | Relatively Moderate | Relatively Moderate | Relatively Moderate | Relatively Low | Relatively High | Relatively High |
| Weber, UT | Relatively Moderate | Relatively Moderate | Relatively Moderate | Relatively Low | Relatively High | Relatively High |
| Utah, UT | Relatively High | Relatively High | Relatively High | Relatively Moderate | Relatively High | Relatively High |

- The ratings compare each county with all United States counties.
- The score uses expected annual loss. I believe that a county with more people and buildings usually gets a higher score.
- The census tract table gives the same ratings for small areas. Use the tract table in the app.

## 8. Question 5: the Boise comparison area

### 8.1 Rules

- An area is a polygon. The current `locations` table holds a point and a radius. That shape cannot describe southeast Boise.
- Coordinates in 8.2 are Census 2024 gazetteer internal points, if the table does not say a different source.
- Coordinates in 8.3 are centroids of the official City of Boise polygons. I read them from the feature service on 2026-11-14.
- The app must calculate the label point from each polygon. Do not type coordinates by hand.

### 8.2 Cities

| Entry | County | Census place id | Latitude | Longitude | Note |
|---|---|---|---|---|---|
| Boise (city) | Ada | 1608830 | 43.5993 | -116.2298 | Downtown is near 43.615, -116.202 (estimate). |
| Meridian | Ada | 1652120 | 43.6115 | -116.4007 | |
| Eagle | Ada | 1623410 | 43.7776 | -116.4160 | The point is north of the town center. Town center is near 43.695, -116.354 (estimate). |
| Garden City | Ada | 1629620 | 43.6683 | -116.2944 | |
| Star | Ada | 1676870 | 43.7042 | -116.4878 | |
| Kuna | Ada | 1644290 | 43.5248 | -116.4036 | |
| Hidden Springs (census place) | Ada | 1637500 | 43.7165 | -116.2594 | Small foothill community. Optional. |
| Nampa | Canyon | 1656260 | 43.5850 | -116.5629 | Optional. See open question 1. |
| Caldwell | Canyon | 1612250 | 43.6459 | -116.6593 | Optional. |
| Middleton | Canyon | 1652660 | 43.7099 | -116.6148 | Optional. |

- All 10 entries have a city row in the Redfin file.
- Recommended core: the six Ada County cities. Add the three Canyon County cities only if the couple can live there.

### 8.3 Southeast Boise (separate entry) and other Boise neighborhoods

Southeast Boise:

| Entry | Source of the polygon | Latitude | Longitude | Market data key |
|---|---|---|---|---|
| **Southeast Boise** | City of Boise neighborhood association `Southeast Boise` | 43.5523 | -116.1462 | Redfin neighborhood 503904. Zillow neighborhood 269548. |
| Barber Valley (Harris Ranch) | City of Boise association `Barber Valley` | 43.5729 | -116.1209 | Redfin neighborhood 767849. Zillow `Harris Ranch` 269532. |
| South Boise Village | City of Boise association | 43.5898 | -116.1993 | Redfin neighborhood 503903. |
| Warm Springs Mesa | City of Boise association | 43.5865 | -116.1465 | Redfin neighborhood 503911. |
| South Eisenman | City of Boise association | 43.5242 | -116.1633 | No Redfin row found. |
| ZIP 83706 | Census ZIP area | 43.5914 | -116.1942 | ZIP rows in all three sources. |
| ZIP 83716 | Census ZIP area | not usable | not usable | ZIP rows in all three sources. |

- ZIP 83716 has an area of 1,039 square miles. Its internal point is in the mountains (43.876, -115.160). Do not use that point.
- ZIP 83716 covers the east part of southeast Boise, Barber Valley and land outside Boise.
- The Redfin and Zillow polygons for "Southeast Boise" are possibly different from the City of Boise polygon. I did not compare them.
- Recommended definition: the City of Boise polygon `Southeast Boise` is the entry. Show Barber Valley as a second entry next to it.
- Possible wider definition: ZIP 83706 and the part of ZIP 83716 inside the Boise city limits.

Other Boise neighborhood associations (centroids of the official polygons):

| Group | Associations (latitude, longitude) |
|---|---|
| Downtown | Downtown Boise (43.6135, -116.2102). West Downtown (43.6219, -116.2146). Lusk District (43.6072, -116.2129). |
| North and east | North End (43.6320, -116.2088). East End (43.6058, -116.1691). West End (43.6272, -116.2270). Sunset (43.6438, -116.2284). Veterans Park (43.6434, -116.2433). |
| Foothills | Highlands (43.6533, -116.1897). Boise Heights (43.6301, -116.1831). Central Foothills (43.6700, -116.2066). |
| Bench | Central Rim (43.6147, -116.2366). Depot Bench (43.5987, -116.2217). Central Bench (43.5971, -116.2436). Vista (43.5802, -116.2131). Hillcrest (43.5812, -116.2395). Morris Hill (43.6100, -116.2450). Borah (43.5953, -116.2667). Liberty Park (43.6088, -116.2618). |
| Northwest | Collister (43.6776, -116.2421). Pierce Park (43.6731, -116.2739). Northwest (43.6825, -116.2958). Glenwood Rim (43.6487, -116.2874). |
| West | West Bench (43.6333, -116.2822). Winstead Park (43.6256, -116.2612). West Valley (43.6396, -116.3154). West Boise (43.6096, -116.3044). Centennial (43.6478, -116.3472). |
| Southwest | South Cole (43.5578, -116.2686). Southwest Ada County Alliance (43.5634, -116.3168). |

- The layer has 35 associations. All have the status "Active".
- The app does not need all 35 as separate comparison entries. The seven groups are sufficient for a first version.

### 8.4 ZIP codes for the Boise area

| ZIP | Main place | Internal point |
|---|---|---|
| 83702 | Boise, downtown and North End | 43.6655, -116.1444 |
| 83703 | Boise, northwest | 43.6641, -116.2415 |
| 83704 | Boise, west | 43.6272, -116.2877 |
| 83705 | Boise, bench and south | 43.5548, -116.2214 |
| 83706 | Boise, southeast | 43.5914, -116.1942 |
| 83709 | Boise, southwest | 43.5484, -116.2852 |
| 83712 | Boise, east | 43.6172, -116.0932 |
| 83713 | Boise, west | 43.6390, -116.3375 |
| 83714 | Garden City and northwest | 43.7065, -116.2767 |
| 83716 | Boise, southeast and east | see 8.3 |
| 83616 | Eagle | 43.7756, -116.3950 |
| 83642, 83646 | Meridian | 43.5736, -116.4009 and 43.6496, -116.4318 |
| 83669 | Star | 43.7248, -116.4886 |
| 83634 | Kuna | 43.4465, -116.3277 |
| 83651, 83686, 83687 | Nampa (optional) | not listed |
| 83605, 83607 | Caldwell (optional) | not listed |
| 83644 | Middleton (optional) | 43.7472, -116.5841 |

- The "main place" text is my description. The internal points are from the Census 2024 ZIP gazetteer file.

### 8.5 The Utah side (short)

- Redfin and Zillow put the Utah area in three metros. Salt Lake County is in "Salt Lake City". Davis County and Weber County are in "Ogden". Lehi is in "Provo".
- Use counties, cities and ZIP codes for the Utah side. Do not use one metro number for the Utah area.
- Example city points (Census gazetteer): Salt Lake City 40.7769, -111.9310. Sandy 40.5717, -111.8499. Lehi 40.4171, -111.8711. Bountiful 40.8725, -111.8612. Layton 41.0774, -111.9607. Roy 41.1715, -112.0485.
- The Salt Lake City internal point is west of downtown. The probable cause is the large west part of the city limits.

## 9. Question 6: comparison views and stored data

### 9.1 Views

1. **Split map.** Two map panels with the same zoom scale. Boise is on the left. Utah is on the right.
   - Area polygons have a fill color for one measure. The user selects the measure.
   - All other layers stay available: listings, events, campgrounds and points of interest.
2. **Area cards.** The user selects two to four areas. The default is Southeast Boise and one Utah area.
   - Rows are the measures of section 6 in groups: market, cost, climate, air, travel, schools, outdoor, hazard.
   - Each cell shows the value, the period and the source name.
3. **Trend chart.** One measure for the selected areas from 2012 to the newest month.
   - Do not mix sources in one line. Show the source name in the chart title.
4. **Same budget view.** The user gives a price range and a bedroom count.
   - The view shows the count of active listings, the median area and sample listings for each area.
   - This view uses the listing table. It needs current listings for the two areas.
5. **Cost calculator.** The user gives income and a home price.
   - The view shows state income tax and property tax for each area. It shows the rule and the rate that it used.
   - Each result has the label "estimate".
6. **Air and climate page.** Bars show the days in each AQI category for each year. Lines show the monthly normals.
7. **Similar areas.** For one Boise area, the app lists the Utah areas with the nearest price for each square foot.
   - Example from the Redfin sample: Southeast Boise 334 USD. Millcreek 304 USD. ZIP 84106 326 USD. Holladay 325 USD.
8. **Listing page context.** Each listing page shows the measures of its area. The layout is the same in the two states.
9. **AI tools.** `list_areas`, `area_metrics(area, measures, period)`, `compare_areas(areas, measures)` and `add_area_note(area, text)`.
10. **Raw data explorer.** It shows `areas`, `market_stats`, `area_metrics`, `metric_defs` and `data_sources` as normal tables.

### 9.2 Tables

| Table | Content | Rows (estimate) |
|---|---|---|
| `areas` | `id`, `name`, `kind` (county, city, zip, neighborhood, custom), `state`, `region_group` (boise or utah), `parent_id`, `geom`, `label_point`, `compare_default` | 300 |
| `area_external_ids` | `area_id`, `source`, `external_id`, `external_name`. Example: Redfin 503904, Zillow 269548, Census 1608830. | 900 |
| `data_sources` | `id`, `name`, `url`, `licence`, `attribution`, `cadence`, `last_load_at`, `last_modified`, `last_status` | 20 |
| `metric_defs` | `key`, `label`, `unit`, `source_id`, `definition`, `higher_is_better` | 60 |
| `market_stats` | One row for each area, source and period. Typed columns for 10 key measures. One JSONB column for the other measures. | 50,000 for Redfin history |
| `area_metrics` | `area_id`, `metric_key`, `period_start`, `period_end`, `value`, `source_id`, `loaded_at`. For annual and static measures. | 20,000 |
| `air_daily` | County or monitor, date, AQI, category, main pollutant | 2,200 for each year |
| `climate_normals` | Station, month, mean, maximum and minimum temperature, precipitation, snowfall | 26 |
| `listing_parcel` | One cached parcel record for each listing: parcel id, zoning, tax code area, total value, exemption, acres, source, date | One for each listing |
| `transit_stops` | Stop id, name, point, agency, routes | 5,000 to 8,000 |
| `schools` | NCES id, name, level, point, district, state, state results (JSONB), rank inside the state | 600 |
| `anchors` and `area_anchor_travel` | The couple's places. Drive time and distance from each area to each place. | 10 and 3,000 |
| `area_notes` | Notes from the two users and from the AI | small |

Rules for the data:

- Store each value with its period, its source and the load time.
- Store the polygon of each area one time. Calculate the label point from the polygon.
- Keep market rows only for areas in the `areas` table. Discard all other rows during the load.
- Do not copy all parcels at the start. Query the county parcel service for one listing and store the result.
  - Reason: 240,910 Ada parcels and the Utah county parcels add much storage. Two users open few listings.
  - Ada County says "Do not re-distribute this record". A private cache for two users is not a public copy. This is my reading, not legal advice.
- A custom area such as "Southeast Boise (wide)" has no row in a market file. Calculate its values from the listing table.
- Show the attribution text of each source next to the value.

### 9.3 Load jobs

| Job | Interval | Requests (estimate) | Note |
|---|---|---|---|
| Redfin ZIP, city, neighborhood, county files | Monthly | 4 to 8 | Read with Range requests. Stop at the first period that is already in the database. |
| Redfin first load of history | One time | 4 | Full files: 6.4 GB in total. Stream the rows. Do not store the files. |
| Realtor.com ZIP, county, metro files | Monthly | 3 | 9 MB in total. |
| Zillow value, rent and inventory files | Monthly | 6 to 8 | 250 MB in total with the neighborhood and ZIP value files. |
| EPA AQS files | Two times each year | 6 | |
| AirNow current AQI | Hourly, for 6 points | 150 each day | Needs a free account. |
| ACS, NRI, NCES, normals, gazetteer | Annual | 20 | ACS needs a free key. |
| GTFS feeds | Monthly | 2 | |
| Parcel lookup | When a user opens a listing | 1 for each listing | Cache the result. |

- All hosts in this table are public file hosts or government services. None of them is a listing site.
- The request counts are small. I estimate that the risk to the home IP address is low.
- These jobs are plain Python functions in the app scheduler. They do not need n8n. They do not need a browser.

## 10. Options

| Option | What | Cost each month | Fit |
|---|---|---|---|
| A. Open data pack | Redfin, Realtor.com and Zillow files. Federal data. Ada County, UGRC, City of Boise and GTFS layers. One area table and one metrics table. | 0 USD | Strong |
| B. Realtor.com and Zillow only | The same design with no Redfin files. | 0 USD | Possible |
| C. Statistics from the app's listing table | The app calculates medians and counts from its own listings for each polygon. | 0 USD more than the listing source | Possible as an addition |
| D. Paid market statistics API | A vendor gives the statistics for each ZIP code. | Not verified in this run | Weak |
| E. Metro numbers only | One number for each metro from BEA, ACS and Zillow. | 0 USD | Weak |
| F. Keep the current design | Point and radius areas. Live lookups with memory caches. | 0 USD | Not viable |

Notes:

- **A.** It gives sale prices, price for each square foot, inventory and days on market for each ZIP code and neighborhood. It has history from 2012.
  - Risk: Redfin states no licence, and it moved the files one time already.
- **B.** It has no sale price for each square foot and no months of supply. Days to pending is absent for some ZIP codes.
  - Zillow states a clear rule: free for public use with attribution.
- **C.** It works for custom polygons. It has no sale prices. The history starts on the first day of collection.
  - It needs listings for the Boise area also. That affects the listing budget of 50 USD each month.
- **D.** I could not verify vendor prices, because web search was not available. The free files already give the necessary measures.
- **E.** The Utah area is in three metros. A metro number hides southeast Boise.
- **F.** The two parcel addresses fail. The area shape cannot describe the owner's areas. The caches empty at each restart.

## 11. Recommendation

**Use option A.**

1. Create the `areas` table first. Load polygons from the Census files, the City of Boise layer and the UGRC layers.
2. Load the Redfin files each month as the primary market source.
3. Load the Realtor.com ZIP file and the Zillow value index each month as a second view for comparison.
4. Load the federal measures one time each year.
5. Replace the two parcel addresses in `assessor.py` with the Ada County service and the UGRC services.
6. Get a free Census API key and a free AirNow account.
7. Add option C later for custom areas, after the listing source for the two areas is in operation.

**Fallback: option B.** Use it if Redfin refuses automated downloads, removes the files or moves them again.

- The design does not change. Only the `market_stats` rows from Redfin stop.
- Keep the Redfin loader behind one source record in `data_sources`, so that the owner can stop it with one setting.

Cost: 0 USD each month for this topic. No option in the recommendation is more than the budget.

## 12. Open questions

1. Does the Boise area include Nampa, Caldwell and Middleton (Canyon County)? The owner said "the Boise area".
2. Which definition of southeast Boise does the owner want: the City of Boise association polygon, or ZIP 83706 with a part of ZIP 83716?
3. Does Redfin permit a monthly automated download of the Data Center files? The pages state no licence. A message to `economics@rocket.com` can answer this.
4. Which attribution text does Realtor.com require? I could not read the data page.
5. Where does Ada County publish the levy rate for each tax code area? I did not find the address.
6. Which Utah school data set has results for each school? I did not examine it.
7. Does outdoor access for Boise need campgrounds outside the Boise area? The owner stopped all other Idaho data collection.
8. Which drive-time service will the rebuild use for the couple's own places? See `map-ui.md`.
9. Do the Redfin and Zillow "Southeast Boise" polygons match the City of Boise polygon? I did not compare them.
10. Which sales tax rates apply in each city? I did not verify them.

## 13. Sources

Market data:

- https://www.redfin.com/news/data-center/
- https://www.redfin.com/news/data-center/downloads/
- https://www.redfin.com/news/data-center/methodology/
- https://www.redfin.com/about/terms-of-use
- https://redfin-public-data.s3.us-west-2.amazonaws.com/redfin_data_center/index.json
- https://redfin-public-data.s3.us-west-2.amazonaws.com/redfin_data_center/housing_market/monthly/all_zips.csv
- https://redfin-public-data.s3.us-west-2.amazonaws.com/redfin_data_center/housing_market/monthly/all_cities.csv
- https://redfin-public-data.s3.us-west-2.amazonaws.com/redfin_data_center/housing_market/monthly/all_neighborhoods.csv
- https://www.zillowgroup.com/developers/api/public-data/real-estate-metrics/
- https://www.zillow.com/research/data/ (not readable by the page reader tool)
- https://files.zillowstatic.com/research/public_csvs/zhvi/Neighborhood_zhvi_uc_sfrcondo_tier_0.33_0.67_sm_sa_month.csv
- https://files.zillowstatic.com/research/public_csvs/invt_fs/Zip_invt_fs_uc_sfrcondo_sm_month.csv
- https://files.zillowstatic.com/research/public_csvs/mean_doz_pending/Zip_mean_doz_pending_uc_sfrcondo_sm_month.csv
- https://files.zillowstatic.com/research/public_csvs/median_sale_price/Zip_median_sale_price_uc_sfrcondo_month.csv
- https://www.realtor.com/research/data/ (not readable by the page reader tool)
- https://econdata.s3-us-west-2.amazonaws.com/Reports/Core/RDC_Inventory_Core_Metrics_Zip.csv
- https://www.fhfa.gov/data/hpi/datasets?tab=additional-data

Idaho and Utah layers:

- https://adacounty.id.gov/assessor/
- https://adacounty.id.gov/assessor/assessor-data-analytics/ada-county-assessor-data/
- https://services2.arcgis.com/dgGjZc6xAH5m5JyP/arcgis/rest/services/Parcels/FeatureServer
- https://adacountyassessor.org/public/parcelCharacteristics.zip
- https://opendata.cityofboise.org/
- https://services1.arcgis.com/WHM6qC35aMtyAAlN/arcgis/rest/services/BoiseNeighborhoodAssociations/FeatureServer
- https://services1.arcgis.com/WHM6qC35aMtyAAlN/arcgis/rest/services/Boise_Parks_Trails_Open_Data/FeatureServer
- https://gis.utah.gov/products/sgid/cadastre/parcels/
- https://www.valleyregionaltransit.org/GTFS/vrt_transit1.zip
- https://www.valleyregionaltransit.org/tools-and-apps/
- https://gtfsfeed.rideuta.com/GTFS.zip
- https://storage.googleapis.com/storage/v1/b/mdb-csv/o/sources.csv?alt=media
- https://www.deq.idaho.gov/air-quality/
- https://www.idahogeology.org/geologic-hazards
- https://geology.utah.gov/hazards/
- https://www.idahoreportcard.org/

Federal and national data:

- https://api.census.gov/data/2024/acs/acs5.json
- https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2024_Gazetteer/
- https://api.censusreporter.org/1.0/data/show/latest
- https://taxfoundation.org/data/all/state/property-taxes-by-state-county/
- https://www.bea.gov/data/prices-inflation/regional-price-parities-state-and-metro-area
- https://fred.stlouisfed.org/series/RPPALL14260
- https://fred.stlouisfed.org/series/RPPALL41620
- https://aqs.epa.gov/aqsweb/airdata/download_files.html
- https://docs.airnowapi.org/
- https://docs.airnowapi.org/webservices
- https://www.ncei.noaa.gov/access/services/data/v1?dataset=normals-annualseasonal-1991-2020&stations=USW00024131,USW00024127
- https://open-meteo.com/en/terms
- https://www.fema.gov/flood-maps/products-tools/national-risk-index
- https://www.fema.gov/about/openfema/data-sets/national-risk-index-data
- https://www.usgs.gov/programs/earthquake-hazards/faults
- https://wildfirerisk.org/download/
- https://nces.ed.gov/programs/edge/Geographic/SchoolLocations
- https://educationdata.urban.org/documentation/

Tax rules:

- https://tax.idaho.gov/taxes/income-tax/individual-income/individual-income-tax-rate-schedule/
- https://tax.idaho.gov/taxes/property/homeowners/exemption/
- https://incometax.utah.gov/paying/tax-rates
- https://tax.utah.gov/propertytax
- https://tax.utah.gov/propertytax/tax-relief/primary-residential-exemption/

Repository files:

- `scout/backend/app/services/assessor.py`
- `scout/backend/app/services/census.py`
- `scout/backend/app/services/area_context.py`
- `docs/rebuild/code/db-schema.md` and `docs/rebuild/code/realestate.md`

## Verification

Date: 2026-11-14. A second agent checked the ten primary claims of this report. The agent tried to prove that each claim is wrong.

### Method and limits

- Web search was not available. The shared search budget of this workflow run was at its limit.
- I read each primary source directly. I did not use the numbers of this report as evidence.
- I downloaded the first 40 MB of the Redfin ZIP file, the first 50 MB of the Redfin neighborhood file and the first 20 MB of the Redfin city file.
- I downloaded the full Zillow neighborhood file, the full Zillow county file and the full Realtor.com ZIP file.
- I queried the Ada County, City of Boise, Meridian, Keizer and UGRC ArcGIS services. I queried the Census API with no key.
- I sent no request from this computer to `redfin.com`. The page reader tool read the Redfin pages.
- The page reader tool removes page scripts. I read the hub page script in an Internet Archive copy with the date 2026-11-10.
- I could not read `www.realtor.com`. I could not read the Zillow Terms of Use (HTTP 403).
- I did not read `.env` files or `CREDENTIALS.local.txt`. I did not use SSH. I did not change source code.

### Verdicts

| # | Claim (short) | Verdict | Evidence | Evidence URL |
|---|---|---|---|---|
| 1 | Redfin publishes CSV files for ZIP, city, neighborhood, county and metro level below `redfin_data_center/`. 44 Boise ZIP rows, 51 Salt Lake City ZIP rows, "Southeast Boise" is region id 503904. | confirmed | `index.json` has 10,174 bytes and lists the five files. Each file returned HTTP 200. The newest period (2026-08-01 to 2026-10-31) has 44 Boise City rows and 51 Salt Lake City rows. The neighborhood file has `Southeast Boise` with id 503904 in three periods. The header has the five measures. | https://redfin-public-data.s3.us-west-2.amazonaws.com/redfin_data_center/index.json |
| 2 | The old Redfin addresses return HTTP 403. The hub page script uses the new base. | confirmed | Six `redfin_market_tracker/*.tsv000.gz` addresses returned HTTP 403. The hub page script has `const S3 = 'https://redfin-public-data.s3.us-west-2.amazonaws.com/redfin_data_center'`. | https://www.redfin.com/news/data-center/downloads/ |
| 3 | Redfin states no licence on the hub and methods pages. Section 2.3.5 forbids automated queries of "the Services" without written permission. | confirmed | The hub page, the methods page and the Data Center main page have no licence text. Section 2.3.5 has the quoted text. The terms have the date 2025-09-29. See addition 2 below. | https://www.redfin.com/about/terms-of-use |
| 4 | Zillow data is "free for public use by consumers, media, analysts, academics and policymakers" with attribution. "Southeast Boise" is RegionID 269548. | corrected | The two quotes and the RegionID are correct. The first sentence continues: "consistent with our published Terms of Use." The report did not include this condition. | https://www.zillowgroup.com/developers/api/public-data/real-estate-metrics/ |
| 5 | The Realtor.com ZIP file is a 7.5 MB CSV for 2026-10 with listing measures and no sale price. | confirmed | The file has 7,450,596 bytes and 29,063 rows. All rows have the month `202610`. No column has a sale price. All 48 Boise and Utah ZIP codes that I tested have a row. The attribution text stays not verified. | https://econdata.s3-us-west-2.amazonaws.com/Reports/Core/RDC_Inventory_Core_Metrics_Zip.csv |
| 6 | The Utah area is in three metros in the Redfin and Zillow files. | confirmed | Redfin: ZIP 84043 (Lehi) is in "Provo, UT metro area". Davis County and Weber County ZIP codes are in "Ogden, UT metro area". Zillow: Davis and Weber are in "Ogden-Clearfield, UT". Utah County is in "Provo-Orem, UT". | https://redfin-public-data.s3.us-west-2.amazonaws.com/redfin_data_center/housing_market/monthly/all_zips.csv |
| 7 | Ada County has a public parcel service (layer id 5, 240,910 parcels, no token). The assessor page has free downloads with the term "Do not re-distribute this record." | confirmed | The service has one layer with id 5. The count query returned 240,910. No token was necessary. The fields include `ZONING`, `CODEAREA`, `TOTALVALUE` and `HOMEEXEMPT`. The page has the quoted terms and the update sentence. | https://adacounty.id.gov/assessor/assessor-data-analytics/ada-county-assessor-data/ |
| 8 | The two parcel addresses in `assessor.py` fail. | confirmed | The Meridian address returned the JSON error 404 "Service not found". The second address returned the JSON error 499 "Token Required". Its organization lists 76 services, such as `Keizer_City_Limits` and `MarionCountySoils`. | https://services3.arcgis.com/hrGHbYKdjpN9Dagg/ArcGIS/rest/services?f=json |
| 9 | The City of Boise publishes 35 neighborhood association polygons. Southeast Boise centroid 43.5523, -116.1462. Barber Valley centroid 43.5729, -116.1209. | confirmed | The count query returned 35. I calculated each centroid from the GeoJSON polygons. All 35 centroids agree with section 8.3 to four decimal places. | https://services1.arcgis.com/WHM6qC35aMtyAAlN/arcgis/rest/services/BoiseNeighborhoodAssociations/FeatureServer |
| 10 | The Census API sends a request with no key to `missing_key.html` (HTTP 302). The ACS 2024 5-year endpoint exists. `census.py` reads 2022 data. | confirmed | Two requests with no key returned HTTP 302 to `missing_key.html`. `acs5.json` for 2024 returned HTTP 200. Line 46 of `census.py` uses `/data/2022/acs/acs5`. | https://api.census.gov/data/2024/acs/acs5.json |

### Corrections and additions

1. **Zillow terms.** The full sentence ends with "consistent with our published Terms of Use." I could not read those terms. The owner must read them in a browser before the Zillow loader starts.
2. **Redfin terms, section 2.9.4.** This section also forbids "scraping" and "data mining" of "any information provided through the Services". The report did not mention it. The licence risk for option A is possibly higher than the report states.
3. **Redfin file columns.** The ZIP, neighborhood and county files have a `METRO` column. The city file and the metro file do not have it. The loader must select city rows by `REGION ID` or `REGION NAME`.
4. **Redfin lookup files.** `index.json` lists five lookup files, for example `housing_market/zip_lookup.csv`. Each one returned HTTP 403. The loader must not depend on them.
5. **ArcGIS error format.** The two failed parcel addresses return HTTP 200. The error code (404 or 499) is in the JSON body. The new code must read the JSON `error` object.
6. **Newer Census data.** The ACS 2025 1-year endpoint exists (HTTP 200). The ACS 2025 5-year endpoint returned HTTP 404. A `2025_Gazetteer` folder exists. The sample values in section 7.3 use 2024 data.
7. **UGRC services.** Four UGRC LIR parcel services answered with no token: Salt Lake (399,432 parcels), Davis (152,563), Weber (153,163) and Utah (289,858). Address pattern: `https://services1.arcgis.com/99lidPhWCzftIe9K/arcgis/rest/services/Parcels_SaltLake_LIR/FeatureServer/0`.
8. **Meridian.** The Meridian server still lists a service with the name `CD/Parcel_public_Webservice`. The Ada County service includes Meridian, so this service is not necessary.
9. **Metro areas.** Zillow puts Tooele County in the Salt Lake City metro and Box Elder and Morgan counties in the Ogden metro. This supports the rule in section 8.5.

### Effect on the recommendation

- The recommendation stays correct. Option A is possible at 0 USD each month.
- All files and services in the recommendation exist. None needs a payment. None needs a request to a listing site.
- Add three conditions to option A:
  1. Send the question about automated downloads to `economics@rocket.com` before the first scheduled Redfin load.
  2. Read the Zillow Terms of Use and the Realtor.com data page in a browser. Record the attribution text in `data_sources`.
  3. Use the corrections 3, 4 and 5 in the loader design.
- The Census API key and the AirNow account are free from my knowledge. The two pages that I read state no cost and no price.

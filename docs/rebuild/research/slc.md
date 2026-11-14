# Salt Lake City relocation data and map layers

Research date: 2026-11-14.
Topic: the public data that helps a couple decide where to live in the Salt Lake City area, and the map layers that show it.
Scope: analysis and plan only. This report changes no code.

## 1. Short answer

- **Cost: 0 USD each month.** Each layer that this report recommends comes from a free public source. No source needs a paid plan.
- **Recommended design:** plain scheduled code imports each public layer into PostGIS. The map and the MCP server read only the local database.
- **Fallback design:** the app queries the same public services at view time and stores each answer for one day. The current file `assessor.py` already uses this pattern.
- **Area of interest:** 45 municipalities. They are Lehi, 23 in Salt Lake County, 15 in Davis County and 6 in Weber County south of Ogden. Section 4 lists each one with coordinates.
- **Primary source:** the Utah Geospatial Resource Center (UGRC). Its SGID data has the license CC BY 4.0. It gives parcels, address points, city limits, school districts, trails and ski areas.
- **Parcel values are free.** The SGID "LIR" parcel layer gives market value, building area and year built for Salt Lake County without a key. The Assessor sells its full database for 1,500 USD. Do not buy it.
- **Hazard layers are free and work now.** I tested fault zones, liquefaction, flood zones and the wildfire boundary at sample points. Section 10 gives the results.
- **Air quality:** the Utah Division of Air Quality (DAQ) gives hourly station data without a key. Davis County and Weber County have one DAQ station each. PurpleAir fills the gaps and has a cost after 1 million free points.
- **Crime:** Salt Lake City publishes a public crime point layer. I found no incident data for the other cities. The FBI API gives totals for each police agency.
- **School ratings:** the state gives free proficiency files for each school. The GreatSchools API costs 52.50 USD or 97.50 USD each month. **This is more than the budget.** Do not buy it.
- **Alcohol:** Utah limits bar licenses by population. Many venues that look like bars are restaurants by license. The map category must come from the license type.
- **Home IP risk:** low. Each source is an official open-data service. The plan has no scrape traffic for these layers.
- **Owner question:** map tiles cost 0 USD. Full mailboxes cost a small amount. Section 15 gives the answer.

## 2. Method and limits

- I read `scout/backend/app/services/neighborhoods.py` and `scout/backend/app/services/assessor.py`.
- **The web search tool had no budget left for this workflow run.** Each of my five searches returned no result. I did not use a different search path.
- I read primary pages directly. Section 18 lists each address. The publishers are:
  - UGRC, Salt Lake County and Salt Lake City.
  - UTA.
  - Utah DAQ, AirNow, EPA and PurpleAir.
  - The Utah Geological Survey, Utah FFSL and FEMA.
  - Utah BCI, the FBI and the Utah State Board of Education.
  - Utah DABS and the Utah Code.
- I sent read-only queries to public ArcGIS REST services and public feeds on 2026-11-14. Each "measured" value in this report comes from such a query.
- I sent no paid API call. I created no account. I downloaded no bulk data file and no GTFS file.
- One FBI query used the public demonstration key of api.data.gov.
- Section 17 lists each item that I did not find or did not verify.
- Coordinates are decimal degrees (WGS84), rounded to four decimals.

## 3. What the two current files do

### 3.1 `neighborhoods.py`

- The file gives a "vibrancy" count for a point. It counts cafes, restaurants, bars, shops and parks within 1,500 m.
- It sends an OpenStreetMap Overpass query with `out count;` to two public Overpass hosts.
- It keeps each answer in process memory for one week. A restart of the container removes the cache.
- A semaphore permits two concurrent calls, because the public Overpass servers limit each client.
- Each failure returns `None`.

Effect on the rebuild: a local table of places in PostGIS can give the same count with one SQL query. This removes the Overpass calls from the home IP address. The report `poi.md` covers the place sources.

### 3.2 `assessor.py`

- The file finds the parcel at a point. It queries an ArcGIS feature service with a small envelope around the point.
- It covers Meridian, Idaho without a token. It covers Ada County only if the secret `ada_arcgis_token` exists.
- It returns the parcel number, address, zoning, acreage, assessed value, last sale and year built. Most Meridian fields are `None`.
- It keeps each answer in process memory for one day.
- It has no Utah coverage.

Effect on the rebuild: the same `_query` pattern works with the SGID parcel services for Utah. Those services need no token. Section 7 gives the field names.

## 4. Questions 9 and 1: the Utah area of interest

### 4.1 Rule

The owner said: "basically Lehi north to Ogden but not Ogden itself". The workflow assumes:

- Lehi.
- All of Salt Lake County.
- All of Davis County.
- The part of Weber County south of Ogden.
- The area does not include Ogden.

### 4.2 Sources for the table

- **City list and population:** the SGID layer "Utah Municipal Boundaries". I queried it on 2026-11-14. The population is the field `POPLASTCENSUS`.
- **Town center:** the SGID copy of the federal Geographic Names Information System (GNIS), type "Populated Place". This point is the traditional center of the town.
- **Polygon centroid:** the centroid that the ArcGIS service calculates from the city polygon.

Use the town center for map labels. Use the city polygon, not a circle, for area filters. A polygon centroid can be far from the homes. Examples are Salt Lake City (the polygon includes the airport) and Hooper (the polygon includes part of the lake).

Measured extent of the area of interest:

- Latitude 40.355 to 41.205.
- Longitude -112.260 to -111.553 without Hooper. Hooper moves the west edge to -112.494.
- The distance from south to north is about 59 miles (estimate from the latitudes).

### 4.3 Salt Lake County (23 municipalities)

| City | Town center (GNIS) | Polygon centroid (SGID) | Population 2020 |
|---|---|---|---|
| Salt Lake City | 40.7608, -111.8910 | 40.7778, -111.9308 | 199,723 |
| West Valley City | 40.6916, -112.0011 | 40.6885, -112.0124 | 140,230 |
| West Jordan | 40.6097, -111.9391 | 40.6029, -112.0016 | 116,961 |
| Sandy | 40.5916, -111.8841 | 40.5710, -111.8503 | 96,904 |
| South Jordan | 40.5622, -111.9297 | 40.5546, -111.9918 | 77,487 |
| Millcreek | 40.6869, -111.8755 | 40.6890, -111.8296 | 63,380 |
| Taylorsville | 40.6677, -111.9388 | 40.6570, -111.9493 | 60,448 |
| Herriman | 40.5141, -112.0330 | 40.4919, -112.0206 | 55,144 |
| Draper (part is in Utah County) | 40.5247, -111.8638 | 40.5055, -111.8736 | 51,017 |
| Murray | 40.6669, -111.8880 | 40.6498, -111.8874 | 50,637 |
| Riverton | 40.5219, -111.9391 | 40.5176, -111.9635 | 45,285 |
| Kearns | 40.6599, -111.9963 | 40.6519, -112.0094 | 36,723 |
| Midvale | 40.6111, -111.8999 | 40.6147, -111.8929 | 36,028 |
| Cottonwood Heights | 40.6197, -111.8102 | 40.6138, -111.8142 | 33,617 |
| Holladay | 40.6688, -111.8247 | 40.6600, -111.8228 | 31,965 |
| South Salt Lake | 40.7188, -111.8883 | 40.7056, -111.8988 | 26,777 |
| Magna | 40.7091, -112.1016 | 40.7633, -112.1598 | not in the layer |
| Bluffdale (part is in Utah County) | 40.4897, -111.9388 | 40.4772, -111.9387 | 17,014 |
| White City | 40.5658, -111.8644 | 40.5667, -111.8637 | 5,522 |
| Emigration Canyon | 40.7894, -111.7411 | 40.7886, -111.7414 | 1,466 |
| Copperton | 40.5647, -112.0974 | 40.5661, -112.0980 | 829 |
| Brighton | 40.6038, -111.5821 | 40.6196, -111.6006 | 432 |
| Alta | 40.5888, -111.6380 | 40.5818, -111.6226 | 228 |

Notes:

- The GNIS name for Sandy is "Sandy City". The GNIS record for Emigration Canyon is a census place.
- Alta and Brighton are ski towns in the canyons. They have few homes.
- Unincorporated county land also exists. The county parcel layers cover it.

### 4.4 Davis County (15 municipalities)

| City | Town center (GNIS) | Polygon centroid (SGID) | Population 2020 |
|---|---|---|---|
| Layton | 41.0602, -111.9711 | 41.0770, -111.9626 | 81,773 |
| Bountiful | 40.8894, -111.8808 | 40.8722, -111.8647 | 45,762 |
| Kaysville | 41.0352, -111.9386 | 41.0293, -111.9452 | 32,945 |
| Syracuse | 41.0894, -112.0647 | 41.0858, -112.0702 | 32,141 |
| Clearfield | 41.1108, -112.0261 | 41.1030, -112.0238 | 31,909 |
| Farmington | 40.9805, -111.8874 | 40.9846, -111.9064 | 24,531 |
| Clinton | 41.1397, -112.0505 | 41.1395, -112.0658 | 23,386 |
| North Salt Lake | 40.8486, -111.9069 | 40.8440, -111.9184 | 21,907 |
| Centerville | 40.9180, -111.8722 | 40.9283, -111.8848 | 16,884 |
| Woods Cross | 40.8716, -111.8922 | 40.8731, -111.9170 | 11,410 |
| West Point | 41.1183, -112.0841 | 41.1235, -112.1011 | 10,963 |
| South Weber | 41.1324, -111.9302 | 41.1336, -111.9397 | 7,867 |
| Fruit Heights | 41.0322, -111.9022 | 41.0276, -111.9080 | 6,101 |
| West Bountiful | 40.8938, -111.9019 | 40.8983, -111.9084 | 5,917 |
| Sunset | 41.1363, -112.0311 | 41.1392, -112.0285 | 5,475 |

### 4.5 Weber County south of Ogden (6 municipalities)

| City | Town center (GNIS) | Polygon centroid (SGID) | Population 2020 |
|---|---|---|---|
| Roy | 41.1616, -112.0263 | 41.1715, -112.0485 | 39,306 |
| South Ogden | 41.1919, -111.9713 | 41.1722, -111.9577 | 17,488 |
| Riverdale | 41.1769, -112.0038 | 41.1732, -112.0023 | 9,343 |
| Washington Terrace | 41.1727, -111.9766 | 41.1683, -111.9782 | 9,267 |
| Hooper | 41.1638, -112.1224 | 41.1599, -112.2870 | 9,087 |
| Uintah | 41.1441, -111.9233 | 41.1427, -111.9331 | 1,454 |

Excluded or not decided:

- The owner excludes **Ogden**. Its town center is 41.2230, -111.9738.
- **West Haven** is west of Ogden, not south of it. Its town center is 41.2030, -112.0511. Its 2020 population is 16,739. This report excludes it. The owner can add it.
- This report excludes the Weber County cities north of Ogden. Examples are North Ogden, Harrisville, Pleasant View and Farr West.

### 4.6 Utah County (1 municipality)

| City | Town center (GNIS) | Polygon centroid (SGID) | Population 2020 |
|---|---|---|---|
| Lehi | 40.3916, -111.8508 | 40.4157, -111.8708 | 75,907 |

The Utah County parts of Draper and Bluffdale are between Salt Lake County and Lehi. Include them with their cities.

## 5. Question 1: neighborhoods and the Wasatch Back

### 5.1 What the app must track

- **Must track:** the 45 municipalities in section 4.
- **Must track as sub-areas:** the Salt Lake City community council districts in section 5.2. Salt Lake City is large, and its districts differ in price and in hazard.
- **Useful named sub-areas:** section 5.3.
- **Not in the owner's area:** the Wasatch Back and the other Wasatch Front cities. Section 5.4 gives their coordinates for reference layers such as ski areas and trails.

### 5.2 Salt Lake City community council districts

Source: the Salt Lake City service `BOUNDARIES/Salt_Lake_City_Community_Councils/FeatureServer/4`. It has 23 polygons. I calculated each centroid from the polygon on 2026-11-14. The crime layer in section 11 uses the same district names.

| District | Polygon centroid | Note |
|---|---|---|
| Downtown Community | 40.7628, -111.9010 | |
| Central City | 40.7579, -111.8790 | |
| Greater Avenues | 40.8074, -111.8143 | The polygon includes foothill land. The homes are near 40.776, -111.870 (estimate). |
| Capitol Hill | 40.7990, -111.9006 | GNIS point: 40.7844, -111.8674 |
| East Central | 40.7596, -111.8613 | |
| Ninth & 9th | 40.7509, -111.8653 | |
| East Liberty Park | 40.7431, -111.8640 | |
| Liberty Wells | 40.7376, -111.8796 | |
| Central 9th | 40.7504, -111.8956 | |
| Ballpark | 40.7406, -111.8972 | |
| Granary District Alliance | 40.7545, -111.9055 | |
| Midtown Business | 40.7450, -111.8897 | |
| Sugar House Community | 40.7215, -111.8473 | GNIS point: 40.7258, -111.8652 |
| Wasatch Hollow | 40.7376, -111.8452 | |
| Yalecrest | 40.7463, -111.8453 | A second polygon, "KEEP Yalecrest", has the same centroid. |
| Foothill/Sunnyside | 40.7451, -111.8334 | |
| East Bench | 40.7316, -111.8075 | |
| Fairpark | 40.7739, -111.9226 | |
| Rose Park | 40.8007, -111.9283 | GNIS point: 40.7902, -111.9238 |
| Westpointe | 40.8062, -112.0166 | GNIS point: 40.7986, -111.9466 |
| Poplar Grove | 40.7609, -111.9992 | The polygon includes industrial land in the west. |
| Glendale | 40.7374, -111.9851 | The polygon includes industrial land in the west. |

The crime layer also uses the name "Jordan Meadows". That name is not in the boundary layer. I did not find the reason.

### 5.3 Other named sub-areas

| Sub-area | City | Coordinates | Source |
|---|---|---|---|
| Federal Heights | Salt Lake City | 40.7758, -111.8447 | GNIS |
| East Millcreek | Millcreek | 40.6999, -111.8105 | GNIS |
| Canyon Rim | Millcreek | 40.7066, -111.8219 | GNIS |
| Mount Olympus | Millcreek | 40.6855, -111.7885 | GNIS |
| Union (Fort Union) | Midvale and Cottonwood Heights | 40.6205, -111.8722 | GNIS |
| Granite | Sandy area | 40.5694, -111.7848 | GNIS (census place) |
| Daybreak | South Jordan | 40.546, -112.005 | Estimate |
| SunCrest | Draper | 40.475, -111.840 | Estimate |
| Thanksgiving Point | Lehi | 40.4253, -111.8965 | The Lehi FrontRunner station (UTA layer) |
| Station Park | Farmington | 40.9873, -111.9037 | The Farmington FrontRunner station (UTA layer) |

Caution: GNIS has a "Daybreak" at 40.5847, -111.8258 and a "Suncrest" at 40.6472, -112.0263. They are different subdivisions. Do not use them for the two communities above.

### 5.4 Wasatch Back and other places (reference only)

The owner's area does not include these places. Do not collect listings for them unless the owner changes the area.

| Place | County | Town center (GNIS) |
|---|---|---|
| Park City | Summit | 40.6461, -111.4980 |
| Kimball Junction | Summit | 40.7272, -111.5441 |
| Snyderville | Summit | 40.6944, -111.5438 |
| Jeremy Ranch | Summit | 40.7541, -111.5594 |
| Summit Park | Summit | 40.7458, -111.6116 |
| Kamas | Summit | 40.6430, -111.2807 |
| Oakley | Summit | 40.7147, -111.3007 |
| Francis | Summit | 40.6105, -111.2807 |
| Coalville | Summit | 40.9177, -111.3994 |
| Heber City | Wasatch | 40.5069, -111.4132 |
| Midway | Wasatch | 40.5122, -111.4744 |
| Hideout | Wasatch | 40.6380, -111.4108 |
| Morgan | Morgan | 41.0361, -111.6769 |
| Mountain Green | Morgan | 41.1430, -111.7916 |
| American Fork | Utah | 40.3769, -111.7958 |
| Saratoga Springs | Utah | 40.3491, -111.9047 |
| Eagle Mountain | Utah | 40.3141, -112.0069 |
| Alpine | Utah | 40.4533, -111.7780 |
| Tooele | Tooele | 40.5308, -112.2983 |

Ski areas near the owner's area (SGID layer `SkiAreaLocations`, 15 points in the state):

| Ski area | Coordinates |
|---|---|
| Alta Ski Area | 40.5892, -111.6388 |
| Snowbird | 40.5800, -111.6621 |
| Brighton Ski Resort | 40.5992, -111.5842 |
| Solitude Mountain Resort | 40.6238, -111.5976 |
| Park City Mountain | 40.6529, -111.5072 |
| Park City, Canyons side | 40.6848, -111.5543 |
| Deer Valley Resort | 40.6381, -111.4786 |
| Snowbasin | 41.2178, -111.8559 |
| Powder Mountain | 41.3797, -111.7816 |
| Nordic Valley | 41.3099, -111.8643 |
| Sundance Resort | 40.3910, -111.5776 |

## 6. Question 2: UGRC open data (SGID)

### 6.1 License

- UGRC says: "UGRC licenses our data and services under a Creative Commons Attribution 4.0 International License".
- The data comes "as is" and "as available". UGRC gives no guarantee of accuracy.
- UGRC asks for a "Sources" line on each map. An example is: "Data Sources: UGRC SGID (data modified)".
- Some dataset pages also say: "There are no constraints or warranties with regard to the use of this dataset."
- Source: https://gis.utah.gov/documentation/policy/license/

### 6.2 Access paths

| Path | Address | Format | Rule |
|---|---|---|---|
| ArcGIS feature services | `https://services1.arcgis.com/99lidPhWCzftIe9K/arcgis/rest/services/<Name>/FeatureServer/0` | JSON, GeoJSON, PBF. 2,000 records each page. | No key. |
| Service export | Same services | CSV, Shapefile, SQLite, GeoPackage, File Geodatabase, GeoJSON, KML, Excel (the service metadata lists them) | I did not test an export. |
| ArcGIS Hub | https://opendata.gis.utah.gov | Dataset pages | The pages need JavaScript. I did not verify the download buttons. |
| Open SGID | Host `opensgid.ugrc.utah.gov`, port 5432, database `opensgid`. The UGRC page publishes one shared public login. | PostgreSQL with PostGIS | See the terms below. |
| UGRC API | https://api.mapserv.utah.gov | Geocode and search | Free. It needs an account and a key. |
| Discover | https://gis.utah.gov/products/discover/ | WMTS and WMS base maps and imagery | Free general access after registration. |

Open SGID terms of use (https://gis.utah.gov/documentation/policy/open-sgid/):

- It is free. UGRC asks for responsible use.
- Do not create web services or map services from Open SGID tables.
- Do not create processes that make excessive database calls.
- Do not keep a connection open for multiple days.

Effect: use Open SGID or the feature services for a scheduled bulk import. Do not make the app read Open SGID for each map view.

### 6.3 Datasets

Counts and dates are measurements from 2026-11-14.

| Dataset | Feature service name | Open SGID table | Content | Count and date |
|---|---|---|---|---|
| Parcels, basic | `Parcels_SaltLake`, `Parcels_Davis`, `Parcels_Weber`, `Parcels_Utah` | `cadastre.<county>_county_parcels` | Polygon, parcel ID, address, city, ownership type | The page says monthly updates for these four counties. |
| Parcels, LIR | `Parcels_SaltLake_LIR`, `Parcels_Davis_LIR`, `Parcels_Weber_LIR`, `Parcels_Utah_LIR` | `cadastre.<county>_county_parcels_lir` | Polygon plus tax roll fields. See section 7. | Salt Lake 399,432. Davis 152,563. Weber 153,163. Utah 289,858. The page says yearly updates. |
| Address points | `UtahAddressPoints` | `location.address_points` | Point, full address, city, ZIP code, county | The page says monthly updates for the large counties. Last update October 2026. |
| City limits | `UtahMunicipalBoundaries` | `boundaries.municipal_boundaries` | Polygon, name, county number, population | 47 polygons for the area of interest |
| County limits | `UtahCountyBoundaries` | `boundaries.county_boundaries` (name not verified) | Polygon | |
| ZIP code areas | `UtahZipCodeAreas` | not verified | Polygon, ZIP5 | 302 in the state |
| School districts | `UtahSchoolDistrictBoundaries` | `boundaries.school_district_boundaries` | Polygon, name. The enrollment field is from October 2015. | 41 in the state. Last update June 2025. |
| Schools, PreK to 12 | `Schools_PreKto12` | not verified | Point, name, district, grades, type, enrollment | Last update August 2020 (school year 2019-2020). **Old.** |
| Trails and pathways | `TrailsAndPathways` | `recreation.trails_and_pathways` | Line, name, class, surface, permitted uses, difficulty | 48,116 in the state. Last data edit 2026-11-12. |
| Trailheads | `UtahTrailheads` | `recreation.trailheads` | Point, name | 568 in the state. Last update July 2014. **Old and not complete.** |
| Ski area boundaries | `SkiAreaBoundaries` | `recreation.ski_area_boundaries` | Polygon. Approximate. | Last update August 2015. |
| Ski area points | `SkiAreaLocations` | not verified | Point, name | 15 |
| Ski lifts | `UtahSkiLifts` | not verified | Line, resort, lift name, type, elevations | 142 |
| Local parks | `UtahParksLocal` | not verified | Polygon, name, city, acres, type | 2,104. Last data edit 2026-08-31. |
| Places from OpenStreetMap | `OpenSourcePlaces` | not verified | Point, category, name, address, cuisine, hours, website | Last update 2026-08-11. See below. |
| State liquor outlets | `UtahLiquorStores` | not verified | Point, type, name, address | 111 (51 stores, 60 package agencies). Last edit 2026-03-07. |
| DAQ air monitor stations | `DAQAirMonitorByStation` | not verified | Point, station name, EPA ID | See section 9. |
| Quaternary faults | Utah Geological Survey service. See section 10. | `geoscience.quaternary_faults` | Line | Last update October 2025. |
| Liquefaction, Wasatch Front | `Utah_Potential_Liquefaction_Wasatch_Front` | not verified | Polygon, county, relative hazard | See section 10. |

Dataset pages:

- Parcels: https://gis.utah.gov/products/sgid/cadastre/parcels/
- Address points: https://gis.utah.gov/products/sgid/location/address-points/
- City limits: https://gis.utah.gov/products/sgid/boundaries/municipal/
- School districts: https://gis.utah.gov/products/sgid/boundaries/school-districts/
- Trails: https://gis.utah.gov/products/sgid/recreation/trails-pathways/
- Trailheads: https://gis.utah.gov/products/sgid/recreation/trailheads/
- Ski areas: https://gis.utah.gov/products/sgid/recreation/ski-areas/
- Recreation index: https://gis.utah.gov/products/sgid/recreation/
- Geoscience index: https://gis.utah.gov/products/sgid/geoscience/
- Quaternary faults: https://gis.utah.gov/products/sgid/geoscience/quaternary-faults/

`OpenSourcePlaces` counts for Salt Lake, Davis, Weber and Utah counties together:

- Restaurant: 2,038.
- Fast food: 1,580.
- Cafe: 452.
- Supermarket: 210.
- Bar: 150.
- Pub: 46.
- Brewery: 0. Winery: 0. The layer has no such category.

The copyright text of this layer is "OpenStreetMap contributors and UGRC". The OpenStreetMap license applies to it. The report `poi.md` recommends a different primary place source.

## 7. Question 3: Salt Lake County Assessor data

### 7.1 What the Assessor gives

| Form | Content | Cost | Source |
|---|---|---|---|
| Web search | "Find a Parcel" by owner, address or parcel number. A property valuation page. | Free | https://www.saltlakecounty.gov/assessor/ |
| Parcel map | An interactive parcel viewer | Free | Linked from the page above |
| CAMA database for sale | The 2026 appraisal database. It has 15 tables: parcel, land, valuation, valuation history, commercial, condo, detached structure, porch and code tables. | **List price 1,500 USD.** Custom queries cost more. **This is more than the budget.** | https://www.saltlakecounty.gov/assessor/parcel-data/ |
| County GIS service | Layer "Parcels" in `Land/MapServer` | Free. No token. | https://apps.saltlakecounty.gov/slcogis/rest/services/Land/MapServer/1 |
| SGID LIR parcels | The tax roll fields that the county sends to UGRC | Free. No token. | https://services1.arcgis.com/99lidPhWCzftIe9K/ArcGIS/rest/services/Parcels_SaltLake_LIR/FeatureServer/0 |

### 7.2 County GIS service (measured)

- 398,876 parcels.
- Formats: JSON, GeoJSON and PBF. 2,000 records each page.
- A sample record has the tax year 2026.
- Useful fields: `parcel_id`, `prop_location`, `tax_dist`, `tax_rate`, `tax_year`, `property_type`, `lot_use`, `parcel_acres`, `year_built`, `total_sq_ft`, `abv_grnd_sf`, `num_housing_units`, `total_full_mkt`, `full_mkt_total_land`, `full_mkt_total_bldg`, `taxable_value`, `neighborhood_code`.
- The layer also has owner name fields and owner mail address fields. These are personal data of other persons. **Do not import them.**
- The fields `nbhrd_low_sale`, `nbhrd_high_sale` and `nbhrd_av_sale` were zero in my two sample records.

### 7.3 SGID LIR layer (measured)

- 399,432 parcels for Salt Lake County.
- A sample record has `CURRENT_ASOF` = 2026-09-29. The last edit of the layer was 2026-10-14.
- Fields: `PARCEL_ID`, `PARCEL_ADD`, `PARCEL_CITY`, `TOTAL_MKT_VALUE`, `LAND_MKT_VALUE`, `PARCEL_ACRES`, `PROP_CLASS`, `PRIMARY_RES`, `HOUSE_CNT`, `SUBDIV_NAME`, `BLDG_SQFT`, `FLOORS_CNT`, `BUILT_YR`, `EFFBUILT_YR`, `CONST_MATERIAL`, `TAX_DISTRICT`, `TAXEXEMPT_TYPE`.
- The layer has no owner name.
- Davis, Weber and Utah counties have the same schema. The UGRC page says that each county decides which fields it fills.

### 7.4 What I did not find

- I found no sale price in the public county data. The table list of the CAMA database has no sales table.
- I did not verify the legal reason in this session.
- Effect: listing data is the only source of prices. The assessor data gives market value, size and age.

### 7.5 Recommendation for parcels

- Use the SGID LIR layer as the standard source. One schema covers the four Utah counties.
- Do not import 995,016 parcel polygons at the start. Query the parcel at the point of each listing, as `assessor.py` does now. Store the result in the listing row.
- Use the county GIS service only when the app needs the tax rate or the taxable value.

## 8. Question 4: transit data

### 8.1 UTA GTFS (measured)

| Feed | Address | Result on 2026-11-14 |
|---|---|---|
| GTFS static | https://gtfsfeed.rideuta.com/GTFS.zip | HTTP 200. ZIP file, 4,379,971 bytes. Last modified 2026-11-05. |
| GTFS-realtime vehicle positions | https://apps.rideuta.com/tms/gtfs/Vehicle | HTTP 200. Binary. No key. |
| GTFS-realtime trip updates | https://apps.rideuta.com/tms/gtfs/TripUpdate | HTTP 200. Binary. No key. |
| GTFS-realtime alerts | https://apps.rideuta.com/tms/gtfs/Alert | HTTP 200. Binary. No key. |

I did not find the UTA developer page or the UTA terms of use. The old page address returns a "not found" page. I did not open the ZIP file.

### 8.2 UTA map services (measured)

UTA has a public ArcGIS server at `https://maps.rideuta.com/server/rest/services/Hosted`. It needs no key.

| Layer | Content | Count |
|---|---|---|
| `TRAX_Light_Rail_Stations` | Point, station name, address, park and ride, line | 58 |
| `FrontRunnerStations` | Point, name, address, park and ride | 17 |
| `UTA_TRAX_Light_Rail_Routes` | Line, line number, line name, frequency | 4 |
| `FrontRunner_Centerline` | Line | not counted |
| `UTA_Routes_and_Most_Recent_Ridership` | Line, route, frequency, average boardings | 90 |
| `UTA_Stops_and_Most_Recent_Ridership` | Point, stop name, route, mode, city, boardings | 5,502 |
| `Park_and_Ride_Polygons` | Polygon, name, stalls, routes | 157 |

Rail lines in the route layer:

- 701 TRAX Blue Line (Salt Lake Central to Draper).
- 703 TRAX Red Line (University Medical Center to Daybreak).
- 704 TRAX Green Line (Airport to West Valley).
- 720 S Line (Sugar House streetcar).
- Each line shows a frequency of 15 minutes.

The owner's area has 11 FrontRunner stations. From north to south, they are:

- Weber County: Roy.
- Davis County: Clearfield, Layton, Farmington and Woods Cross.
- Salt Lake County: North Temple, Salt Lake Central, Murray Central, South Jordan and Draper.
- Utah County: Lehi.

The Ogden Central station is in Ogden.

### 8.3 Recommendation for transit

- Import the rail stations, the rail lines and the park-and-ride polygons as a static layer. Refresh them one time each month.
- Calculate the distance from each listing to the nearest TRAX station and the nearest FrontRunner station. Store the two values in the listing row.
- Do not import the realtime feeds at the start. A home decision does not need live vehicle positions.

## 9. Question 5: air quality data

### 9.1 Sources

| Source | Content | Access | Cost and limits |
|---|---|---|---|
| Utah DAQ feeds | Hourly values for each station: PM2.5, PM10, ozone, NO2, CO, temperature and wind. A three-day forecast for each county. | XML, CSV and RSS. No key. One XML address returns all stations: `https://air.utah.gov/xmlFeed.php` | Free. The page states no limit. The recent data is not quality assured. |
| Utah DAQ archive | Hourly PM2.5 values as CSV files for 2003 to 2025. PDF reports for 2000 to 2026. | Files on `air.utah.gov/dataarchive/` | Free |
| AirNow API | Current values and forecasts by ZIP code or by latitude and longitude. Contour maps as KML. Hourly station data by bounding box. | Account and API key | The pages state no price. Each key has an hourly limit. The data is preliminary. |
| EPA AQS API | Quality-assured daily and annual data by site or county | Free key by email | 10 requests each minute. Data can be 6 months late or more. |
| PurpleAir API | Many low-cost sensors at homes. PM2.5, temperature and humidity. | API key and points | 1 million free points for a new account. Then 10 USD for 1 million points at the smallest purchase. |

Sources:

- https://air.utah.gov/airapi.html
- https://air.utah.gov/dataarchive/archpm25.htm
- https://docs.airnowapi.org/webservices and https://docs.airnowapi.org/faq
- https://aqs.epa.gov/aqsweb/documents/data_api.html
- https://community.purpleair.com/t/api-pricing/4523

### 9.2 DAQ stations in and near the area (SGID layer, measured)

| County | Station | Coordinates |
|---|---|---|
| Salt Lake | Hawthorne (Salt Lake City) | 40.7344, -111.8722 |
| Salt Lake | Rose Park | 40.7955, -111.9310 |
| Salt Lake | Utah Air Monitoring Station (Salt Lake City) | 40.7770, -111.9459 |
| Salt Lake | Red Butte Garden | 40.7665, -111.8284 |
| Salt Lake | Near Road Murray | 40.6629, -111.9019 |
| Salt Lake | Copper View (Midvale) | 40.5979, -111.8942 |
| Salt Lake | Herriman #3 | 40.4964, -112.0363 |
| Salt Lake | Magna #2 | 40.7121, -112.1111 |
| Salt Lake | Beach #4 (Magna) | 40.7343, -112.2103 |
| Salt Lake | Utah State Correctional Facility | 40.8079, -112.0878 |
| Davis | Bountiful #2 | 40.9029, -111.8845 |
| Weber | Harrisville | 41.3027, -111.9865 |
| Utah | Lindon | 40.3395, -111.7135 |

Findings:

- Salt Lake County has 10 station sites in the layer.
- Davis County has one station, in Bountiful. The north part of Davis County has none.
- The only Weber County station is in Harrisville, north of Ogden. The owner's part of Weber County has none.
- Lehi has none. The nearest station is Lindon.

### 9.3 Winter inversion

- The DAQ page lists three action categories: Unrestricted, Voluntary and Mandatory.
- The DAQ archive gives the hourly PM2.5 history for each station. The app can count the bad winter days for each station and each year.
- DAQ stations are few outside Salt Lake County. A station value does not show the difference between a valley floor home and a bench home.
- PurpleAir sensors can show that difference. I did not count the sensors in the area. I did not verify the point cost of each field.
- PurpleAir cost (estimate): 500 sensors, 3 points for each sensor row and one query each hour use about 1.1 million points each month. That is about 11 USD each month. One query each 6 hours uses about 0.18 million points each month. Each number in this estimate is an assumption.

### 9.4 Recommendation for air quality

1. Import the DAQ station list one time.
2. Read the DAQ XML feed for all stations one time each hour. This is one request each hour.
3. Import the DAQ hourly PM2.5 CSV files for the last five winters. Calculate a "winter air" score for each station.
4. Show the nearest station and its score on each listing.
5. Add PurpleAir later, only if the owner wants detail for each neighborhood. Use the free points first.

## 10. Question 6: hazard data

### 10.1 Sources

| Hazard | Layer | Owner | Access |
|---|---|---|---|
| Fault lines | Utah Quaternary Faults | Utah Geological Survey (UGS) | `https://services.arcgis.com/ZzrwjTRez6FJiOq4/arcgis/rest/services/Utah_Quaternary_Faults_20201207/FeatureServer/1` and Open SGID `geoscience.quaternary_faults` |
| Surface fault rupture zones | "Surface Fault Rupture Hazard Special Study Zone" | UGS | `.../Utah_Earthquake_Hazards/FeatureServer/3` |
| Liquefaction, detailed | "Liquefaction Susceptibility" | UGS | `.../Utah_Earthquake_Hazards/FeatureServer/2` |
| Liquefaction, Wasatch Front | `Utah_Potential_Liquefaction_Wasatch_Front` | SGID | `https://services1.arcgis.com/99lidPhWCzftIe9K/arcgis/rest/services/Utah_Potential_Liquefaction_Wasatch_Front/FeatureServer/0` |
| Ground shaking | "Groundshaking Polygons" | UGS | `.../Utah_Earthquake_Hazards/FeatureServer/5` |
| Landslide, rockfall, radon, shallow groundwater, collapsible soil, flood | 20 layers in `Utah_Geologic_Hazards` | UGS | `https://services.arcgis.com/ZzrwjTRez6FJiOq4/arcgis/rest/services/Utah_Geologic_Hazards/FeatureServer` |
| Debris flow | `DebrisFlow_WasatchFront` | SGID | SGID feature service. Not tested. |
| Wildfire boundary | "Utah High Risk WUI Properties" | Utah Division of Forestry, Fire and State Lands (FFSL) | `https://services.arcgis.com/ZzrwjTRez6FJiOq4/arcgis/rest/services/Utah_High_Risk_WUI_Properties/FeatureServer/1` |
| Flood zones | National Flood Hazard Layer, layer 28 "Flood Hazard Zones" | FEMA | `https://hazards.fema.gov/arcgis/rest/services/public/NFHL/MapServer/28` |
| Avalanche forecast zones | `recreation_avalanche_center_forecast_zones` | SGID | SGID feature service. Not tested. |

The UGS hazards map is at https://maps.geology.utah.gov/hazards/. The page needs JavaScript. I found the services in the public service list of the Utah Department of Natural Resources.

License facts:

- The SGID fault page says: "There are no constraints or warranties with regard to the use of this dataset." It asks for the credit "Utah Geological Survey, State of Utah, SGID".
- The two UGS hazard services have no license text in their metadata. I did not find terms for them.
- The FFSL layer has an "as is" disclaimer. It says that the data is for information and reference only.
- I did not read FEMA terms in this session.

### 10.2 Test results (point queries on 2026-11-14)

| Test point | Liquefaction (SGID layer) | Fault rupture zone (UGS) | FEMA flood zone | High risk wildfire boundary |
|---|---|---|---|---|
| Salt Lake City center | High | not tested | X, minimal | No |
| Rose Park | High | not tested | X, minimal | not tested |
| Sugar House | High | not tested | not tested | not tested |
| Salt Lake City east bench (40.7500, -111.8540) | not tested | **Yes** | not tested | not tested |
| Holladay center | Very low | **Yes** | not tested | not tested |
| Daybreak (estimate point) | Very low | not tested | not tested | not tested |
| Bountiful center | Very low | not tested | not tested | not tested |
| Bountiful bench (40.8800, -111.8500) | not tested | **Yes** | not tested | not tested |
| Layton center | High | not tested | not tested | not tested |
| Syracuse center | High | not tested | not tested | not tested |
| Roy center | Moderate | not tested | not tested | not tested |
| Lehi center | Moderate | not tested | not tested | not tested |
| Emigration Canyon | not tested | not tested | not tested | **Yes** |

Findings:

- The pattern is a trade. The valley floor has high liquefaction hazard at each point that I tested. The east bench has fault rupture zones at each point that I tested. A map layer makes this trade visible.
- The detailed UGS liquefaction layer returned nothing at five valley points. Its coverage is not complete. Use the SGID Wasatch Front layer for liquefaction.
- The SGID liquefaction layer has the classes VL, L, M and H for Salt Lake, Davis, Weber and Utah counties.
- The wildfire layer has 2,002 polygons. Its last change was 2025-12-29.

### 10.3 Wildfire law

- FFSL says that HB 48 (2025) takes effect on 2026-01-01.
- The law adds a fee for properties inside the high risk boundary. FFSL says that the fee depends on the structure area in 2026 and 2027.
- FFSL says that insurers must use the boundary after it is final.
- Source: https://ffsl.utah.gov/wildland-fire/prevention-preparedness/community-preparedness/
- Effect: "inside the high risk wildfire boundary" is a cost fact for a home. Store it as a field of each listing.
- The state risk portal is https://wildfirerisk.utah.gov. The fetch tool could not read it (HTTP 403).

### 10.4 Recommendation for hazards

- Import these five layers for the four counties: faults, fault rupture zones, liquefaction (SGID), FEMA flood zones and the wildfire boundary.
- Add radon, landslide and rockfall later. I did not test their coverage.
- Calculate these values for each listing at import time:
  - Liquefaction class.
  - Inside a fault rupture zone: yes or no.
  - Distance to the nearest fault line.
  - FEMA flood zone code.
  - Inside the wildfire boundary: yes or no.
- Show a short note on each hazard layer: "For reference only. Not a site study."

## 11. Question 7: crime data and school ratings

### 11.1 Crime data

| Source | Content | Access | Limits |
|---|---|---|---|
| Salt Lake City Police, public crime layer | Points at street intersections. Fields: crime type (Violent or Property), crime name, date, hour, community council, police division. | `https://maps.slc.gov/server/rest/services/Hosted/PublicCrime_At_Intersections/FeatureServer/0`. No key. | Measured: 4,866 records from 2026-05-01 to 2026-10-31. Refresh date 2026-11-04. Salt Lake City only. Six months only. |
| Salt Lake City Police dashboards | Crime statistics, calls for service, response times | https://police.slc.gov/information/ | Dashboards. No file download found. |
| FBI Crime Data Explorer API | Totals for each police agency | `https://api.usa.gov/crime/fbi/cde/`. An api.data.gov key. | Measured: the agency list shows 19 agencies in Salt Lake County, 14 in Davis, 10 in Weber and 18 in Utah County. Each one has the NIBRS flag. I did not read the price page or the limits. |
| Utah BCI "Crime in Utah" dashboard | State statistics. All agencies report in NIBRS format from 2021-01-01. | https://bci.utah.gov/crime-stats/ | Dashboard. Old yearly reports are PDF files. |
| SGID law enforcement boundaries | Polygon for each agency | SGID service `LawEnforcementBoundaries`. Not tested. | |

Findings:

- I found incident points only for Salt Lake City.
- I found no incident data for the other 44 municipalities. Examples are West Valley City, Sandy and the Unified Police Department area.
- The FBI data permits a comparison of cities. It also covers Boise. It does not show a difference between two streets.

Recommendation:

1. Import the Salt Lake City crime layer one time each week. Keep each record, because the source keeps only six months.
2. Show the points as a heat layer inside Salt Lake City.
3. Import yearly agency totals from the FBI API. Show a rate for each city. Use the same source for Boise.
4. Label the difference clearly on the map: "points" for Salt Lake City, "city total" for all other cities.

### 11.2 School ratings

| Source | Content | Access | Cost |
|---|---|---|---|
| Utah State Board of Education data files | Proficiency rates for each school (RISE and Utah Aspire Plus), ACT grade 11 results, graduation rates, enrollment | XLSX files. Example: `https://schools.utah.gov/datastatistics/_datastatisticsfiles_/_reports_/_assessments_/RISEAspireProficiencyRates2026.xlsx` | Free |
| Utah School Report Card | A state page for each school. School year 2025-2026. | https://reportcard.schools.utah.gov/ | Free. I found no file download. |
| SGID school district boundaries | 41 district polygons | Section 6 | Free |
| SGID school points | Location, grades, type | Section 6. From 2020. | Free |
| GreatSchools NearbySchools API | "School Essentials": school details, no rating. "School Quality": three rating bands. | https://www.greatschools.org/api/ | **52.50 USD or 97.50 USD each month. This is more than the budget.** The page says that the 1 to 10 rating needs an enterprise license. |

School districts in the area. I verified each one with a point query on the SGID layer:

| District | Cities that I tested |
|---|---|
| Salt Lake City | Salt Lake City |
| Granite | Millcreek, West Valley City |
| Murray City | Murray |
| Canyons | Sandy, Cottonwood Heights, Draper |
| Jordan | South Jordan, Herriman |
| Davis County | Bountiful, Layton |
| Weber County | Roy, South Ogden |
| Alpine | Lehi |

Ogden has its own district, "Ogden City".

Findings:

- The state files give a number for each school. They do not give a single 1 to 10 rating.
- I did not find a public layer of school attendance zones. Without it, the app cannot say which school belongs to an address.
- I did not verify the indicators that the state report card shows.
- I did not verify a possible change to the Alpine district. Verify it before the owner compares Lehi schools.

Recommendation:

1. Import the proficiency file and the ACT file one time each year.
2. Join them to school points. Use fresh school locations from the place import, not the 2020 layer.
3. Show schools as points with the proficiency rate. Show district limits as lines.
4. Give each listing its school district by a polygon join.
5. Add a link from each school to its state report card page.

## 12. Question 8: Utah alcohol rules and map categories

### 12.1 Rules from the Utah DABS pages and the Utah Code

Where a person can buy packaged alcohol:

- Grocery stores and convenience stores sell beer up to 5.0% alcohol by volume, each day of the week.
- State liquor stores and package agencies sell liquor, wine, flavored malt beverages and heavy beer. Heavy beer is beer above 5.0%.
- DABS says that it operates 52 state stores. It says that state stores are generally open Monday through Saturday.
- DABS says that more than 100 package agencies exist. A second DABS page says more than 130.
- Heavy beer is not sold on draft.

Where a person can drink:

| Venue type by license | Who can enter | Food rule | Hours for alcohol | Products |
|---|---|---|---|---|
| Bar (bar establishment license, bar type) | 21 or older only. The entrance must show a sign. | Food must be available. | 10:00 to 01:00 | All |
| Dining club (bar establishment license) | A minor can enter with an adult. | Food must be available. | 10:00 to 01:00 | All |
| Equity club or fraternal club | Members and guests | Food must be available. | 10:00 to 01:00 | All |
| Tavern (on-premise beer license) | 21 or older only | Not stated in the section that I read | 10:00 to 01:00 | Beer only |
| Full-service restaurant | The pages that I read state no age limit for the restaurant. | The patron must dine. Food must be at least 70% of revenue. | 11:30 to 24:00. Beer to 01:00. | All |
| Limited-service restaurant | Same | The patron must dine. | Same | Wine, heavy beer and beer. No spirits. |
| Beer-only restaurant | Same | The patron must dine. | 11:30 to 01:00 | Beer only |

Other rules:

- A mixed drink has at most 1.5 oz of the primary spirit and at most 2.5 oz of spirits in total.
- A patron can have at most two drinks at one time in a bar.
- DABS states a DUI limit of 0.05%.
- On weekends and legal holidays, restaurants can start service at 10:30.

License quotas (Utah Code 32B-6-403 and 32B-6-203):

- Bar licenses: at most 15 plus the state population divided by a number. The number is 9,356 for fiscal year 2026 and 8,934 for fiscal year 2027. It falls each year to 7,246 in fiscal year 2031.
- Full-service restaurant licenses: at most 30 plus the state population divided by a number. The number is 4,095 for fiscal year 2026 and 3,909 for fiscal year 2027. It falls to 3,167 in fiscal year 2031.

Breweries, wineries and distilleries:

- DABS says that they "can sell alcohol daily". To-go containers must stay closed on the premises.
- The brewery manufacturing section (32B-11-503) does not permit general drinking on the premises. It permits tastings and a separate retail facility.
- Effect: a taproom operates under a separate retail license. The same brewery brand can be a bar at one address and a restaurant at a different address.

### 12.2 Effect on map categories

1. **Do not use one "bar" category.** An OpenStreetMap tag such as `amenity=bar` does not show the license.
2. Store two facts for each venue that serves alcohol:
   - `age_21_only`: yes for a bar and a tavern.
   - `food_order_required`: yes for each restaurant license.
3. Use these map categories:
   - Bar or tavern (21 or older).
   - Restaurant with alcohol.
   - Brewery. Winery. Distillery. Add the two facts above from the retail license of the address.
   - State liquor store. Package agency.
4. Add the state liquor stores as a layer. For many homes, the nearest wine shop is a state store. The SGID layer has 51 stores and 60 package agencies. It is probably not complete for package agencies.
5. For the Boise comparison, count "venues that serve alcohol". Do not compare the number of bars. The Utah quota makes that number low by law.
6. I found no file of DABS licensees. The owner or the AI can set the two facts by hand in the raw data explorer. The MCP server can also write them.

## 13. Question 10: default locations and map layers

### 13.1 Default locations

The current `locations` table has 10 Idaho rows. Each row is a center with a 25-mile radius. This model does not fit the Utah area. The area is long and thin, and a circle includes the lake and the mountains.

Recommendation:

1. Give each location a polygon geometry in PostGIS. Keep the center point for the map label.
2. Create each polygon from the SGID city polygons.
3. Use these 11 default locations:

| # | Location | Members | Label point |
|---|---|---|---|
| 1 | Salt Lake City | Salt Lake City. Sub-areas: the community council districts. | 40.7608, -111.8910 |
| 2 | East Bench | Millcreek, Holladay, Cottonwood Heights, Emigration Canyon | 40.6688, -111.8247 |
| 3 | Mid Valley | South Salt Lake, Murray, Midvale, Taylorsville, West Valley City, Kearns, Magna | 40.6669, -111.8880 |
| 4 | Southeast Valley | Sandy, Draper, White City, Alta, Brighton | 40.5916, -111.8841 |
| 5 | Southwest Valley | West Jordan, South Jordan, Riverton, Herriman, Bluffdale, Copperton | 40.5622, -111.9297 |
| 6 | Lehi | Lehi | 40.3916, -111.8508 |
| 7 | South Davis | North Salt Lake, Woods Cross, West Bountiful, Bountiful, Centerville, Farmington | 40.8894, -111.8808 |
| 8 | North Davis | Kaysville, Fruit Heights, Layton, Syracuse, Clearfield, Clinton, West Point, Sunset, South Weber | 41.0602, -111.9711 |
| 9 | South Weber County | Roy, Riverdale, South Ogden, Washington Terrace, Uintah, Hooper | 41.1616, -112.0263 |
| 10 | Boise | The Boise area. A different report defines it. | not in this topic |
| 11 | Southeast Boise | The owner's separate comparison area | not in this topic |

The groups are my proposal. They are not official areas. The owner can change them in the raw data explorer.

If the code must keep circles at the start, use one circle for each city. The center is the town center from section 4. The radius is 3 miles (estimate).

### 13.2 Map layers

Default view: listings, city limits and rail lines. All other layers are switches in groups.

| Group | Layer | Source | Refresh |
|---|---|---|---|
| Homes | Listings | The listing source (a different report) | Daily |
| Homes | Parcel facts on click: market value, year built, building area | SGID LIR | On demand, stored |
| Areas | City limits, ZIP codes, school districts, community council districts | SGID, Salt Lake City | Yearly |
| Transit | TRAX and FrontRunner lines and stations, park and ride | UTA map services | Monthly |
| Risk | Fault lines and fault rupture zones | UGS | Yearly |
| Risk | Liquefaction class | SGID | Yearly |
| Risk | FEMA flood zones | FEMA | Yearly |
| Risk | High risk wildfire boundary | FFSL | Yearly |
| Air | DAQ stations with the current PM2.5 value | Utah DAQ XML feed | Hourly |
| Air | Winter air score for each station | Utah DAQ archive | Yearly |
| Safety | Crime heat layer (Salt Lake City only) | Salt Lake City Police layer | Weekly |
| Safety | Crime rate for each city | FBI API | Yearly |
| Schools | School points with the proficiency rate | Utah State Board of Education files | Yearly |
| Daily life | Restaurants, coffee, shopping, entertainment | The place source in `poi.md` | Monthly |
| Daily life | Bars, breweries, wineries, state liquor stores | Section 12 | Monthly |
| Daily life | Grocery stores, parks, libraries, hospitals | Place source, SGID | Monthly |
| Outdoors | Trails, ski areas, ski lifts, campgrounds | SGID, the current `campgrounds` table | Yearly |
| Events | Events | The current `events` table | Daily |

News is a feed, not a layer. This is the owner's decision.

### 13.3 Values to store on each listing

Calculate these values one time when a listing arrives. Then the map filter and the AI can use them without a new query.

- City, ZIP code and school district.
- Community council district, for Salt Lake City.
- Liquefaction class.
- Inside a fault rupture zone. Distance to the nearest fault line.
- FEMA flood zone code.
- Inside the high risk wildfire boundary.
- Distance to the nearest TRAX station and the nearest FrontRunner station.
- Nearest DAQ station and its winter air score.
- Parcel market value, year built and building area from the LIR layer.
- Count of places within 1,500 m. This replaces the Overpass call in `neighborhoods.py`.

The AI can then answer a question such as this one through the MCP server:

> "Show homes below 700,000 USD with low liquefaction hazard, outside the wildfire boundary, less than one mile from a TRAX station."

### 13.4 Boise comparison

- The Utah state layers have no equal for Boise in this research.
- These sources cover both areas with the same method: FEMA flood zones, AirNow, the EPA AQS API, the FBI crime API and the place source.
- Use only those sources in a side-by-side comparison view. Show the Utah-only layers on the Utah map.

## 14. Options compared

| Option | What it is | Monthly cost | Fit |
|---|---|---|---|
| A. Local import | Plain scheduled code imports each public layer into PostGIS. The map and the MCP server read only the database. | 0 USD | Strong |
| B. Live query | The app queries the public services at view time. It stores each answer for one day. | 0 USD | Possible |
| C. Open SGID as the live database | The app reads the UGRC PostgreSQL server for each view. | 0 USD | Not viable |
| D. PurpleAir add-on | Sensor data for each neighborhood | 0 USD at the start. About 2 to 11 USD later (estimate). | Possible |
| E. Paid data | GreatSchools API, the Assessor database, commercial crime data | 52.50 USD each month or more. 1,500 USD one time for the Assessor database. | Weak |

### Option A: local import (recommended)

Pros:

- It fits the owner's rule: one central database.
- The MCP server can filter listings by hazard, transit and school district with one SQL query.
- The map works when a public service does not respond.
- The traffic from the home IP address is small and planned. A monthly import of all layers is fewer than 2,000 requests (estimate).
- It needs no new container. The scrape container or the app container runs the jobs.

Cons:

- It needs import code for each source. The ArcGIS sources share one small client.
- The data has an age. Each layer needs a "last import" date in the UI.
- All parcels of four counties are about 1 million polygons. The plan avoids this import.

### Option B: live query (fallback)

Pros:

- It needs the least code. `assessor.py` already has the pattern.
- It stores almost nothing.

Cons:

- A full hazard layer on the map needs many queries or a proxy.
- The AI cannot filter listings by a layer that is not in the database.
- Each map view depends on the public services.

### Option C: Open SGID as the live database

- The Open SGID terms forbid web services from its tables and connections that stay open for days.
- Use Open SGID only for a bulk import.

### Option D: PurpleAir add-on

- It gives the valley and bench difference that the DAQ stations do not show.
- The cost depends on the number of sensors and fields. I did not verify the field costs.
- Add it after the first release.

### Option E: paid data

- GreatSchools costs more than the full budget, and the two plans give no 1 to 10 rating.
- The Assessor database costs 1,500 USD. The free LIR layer gives the fields that a buyer needs.
- I did not find a commercial crime source in this session.

### Recommendation

Use **Option A**. Start with these imports in this sequence:

1. City limits, ZIP codes, school districts and community council districts.
2. Rail stations and rail lines.
3. Faults, fault rupture zones, liquefaction, flood zones and the wildfire boundary.
4. DAQ stations and the hourly DAQ feed.
5. Parcel facts for each listing (point query, stored).
6. Salt Lake City crime points and FBI agency totals.
7. School proficiency files.

Rules for the import jobs:

- Send a clear User-Agent text that identifies the client as a personal app. Do not include personal data.
- Send at most one request each second to each host.
- Obey the stated limits: 10 requests each minute for the EPA AQS API, the hourly limit of the AirNow key, and the Open SGID terms.
- Write the UGRC credit on the map: "Data sources: UGRC SGID (data modified)".

### Fallback

Use **Option B** for a layer when its import does not work. Query the service at view time and store the answer for one day. Keep the stored answer in a database table, not in process memory.

## 15. Owner question: do map tiles and email cost money?

**Map tiles: no.**

- The report `map-ui.md` recommends MapLibre with the OpenFreeMap public tiles. The cost is 0 USD.
- I verified the same facts. OpenFreeMap says that its public instance is free, has no request limit and needs no key.
- The fallback is one Protomaps file on Cloudflare R2. R2 has 10 GB of free storage and no egress fee. The owner already has a Cloudflare account.
- UGRC also gives free base maps for Utah after registration.

**Email: yes, a small amount.**

- Cloudflare Email Routing is free, but it only forwards mail or sends it to a Worker. Its documentation describes no mailbox.
- A full mailbox for a phone mail app needs a mailbox provider.
- The report `email.md` found a smallest price of 10 USD each year (about 0.83 USD each month) for the full account. I did not verify that price.
- The owner's domain and the Cloudflare DNS stay free.

**The data layers in this report: no.** Each recommended source is free.

## 16. Key claims

| # | Claim | Source | Confidence |
|---|---|---|---|
| 1 | UGRC licenses SGID data and services under CC BY 4.0. | https://gis.utah.gov/documentation/policy/license/ | High |
| 2 | The SGID LIR parcel layer for Salt Lake County gives market value, building area and year built without a token. It had 399,432 parcels on 2026-11-14. | https://gis.utah.gov/products/sgid/cadastre/parcels/ | High |
| 3 | The Salt Lake County Assessor sells its CAMA database at a list price of 1,500 USD. | https://www.saltlakecounty.gov/assessor/parcel-data/ | High |
| 4 | The Open SGID terms forbid web services from its tables and connections that stay open for days. | https://gis.utah.gov/documentation/policy/open-sgid/ | High |
| 5 | The UTA GTFS file and three GTFS-realtime feeds respond without a key. | https://gtfsfeed.rideuta.com/GTFS.zip | High |
| 6 | Utah DAQ gives hourly station data as XML, CSV and RSS without a key. | https://air.utah.gov/airapi.html | High |
| 7 | PurpleAir gives 1 million free points. Then the smallest purchase is 10 USD for 1 million points. | https://community.purpleair.com/t/api-pricing/4523 | Medium |
| 8 | Public services give fault rupture zones, liquefaction, FEMA flood zones and the wildfire boundary for the area. Point tests returned values. | https://services.arcgis.com/ZzrwjTRez6FJiOq4/arcgis/rest/services/Utah_Earthquake_Hazards/FeatureServer | High |
| 9 | The GreatSchools API costs 52.50 USD or 97.50 USD each month. | https://www.greatschools.org/api/ | High |
| 10 | Utah limits bar licenses to 15 plus the state population divided by 8,934 in fiscal year 2027. A bar admits no person below 21. | https://le.utah.gov/xcode/Title32B/Chapter6/C32B-6-S403_2025050720250507.html | High |

## 17. Items that I did not find or did not verify

- The web search tool had no budget. I made no web search. More search can find the items below.
- UTA: the developer page and the terms of use for the feeds.
- The ArcGIS Hub download buttons on `opendata.gis.utah.gov`. The pages need JavaScript.
- The update interval of Open SGID.
- The Open SGID table names that the tables in this report mark as "not verified".
- AirNow: the price, the exact hourly limit and the data use document.
- PurpleAir: the point cost of each field, the terms of service and the number of sensors in the area.
- The Utah wildfire risk portal (HTTP 403) and the federal "Wildfire Risk to Communities" data.
- Coverage of the UGS layers for radon, landslide and rockfall in the area.
- License terms for the two UGS hazard services and for the FEMA service.
- Incident crime data for each city except Salt Lake City.
- The price page and the limits of the FBI crime API.
- The indicators on the Utah School Report Card.
- A layer of school attendance zones.
- A possible change to the Alpine school district.
- A file of Utah DABS licensees with the license type.
- An age rule for restaurants in the Utah Code.
- The reason that the county data has no sale prices.
- The reason that "Jordan Meadows" is in the crime layer but not in the district layer.
- The Boise layers. They are not part of this topic.

## 18. Sources

UGRC and SGID:

- https://gis.utah.gov/documentation/policy/license/
- https://gis.utah.gov/documentation/policy/open-sgid/
- https://gis.utah.gov/documentation/sgid/open-sgid/
- https://gis.utah.gov/products/sgid/
- https://gis.utah.gov/products/sgid/cadastre/parcels/
- https://gis.utah.gov/products/sgid/location/address-points/
- https://gis.utah.gov/products/sgid/boundaries/municipal/
- https://gis.utah.gov/products/sgid/boundaries/school-districts/
- https://gis.utah.gov/products/sgid/recreation/
- https://gis.utah.gov/products/sgid/recreation/trails-pathways/
- https://gis.utah.gov/products/sgid/recreation/trailheads/
- https://gis.utah.gov/products/sgid/recreation/ski-areas/
- https://gis.utah.gov/products/sgid/geoscience/
- https://gis.utah.gov/products/sgid/geoscience/quaternary-faults/
- https://gis.utah.gov/products/sgid/transportation/
- https://gis.utah.gov/products/api/
- https://gis.utah.gov/products/discover/
- https://services1.arcgis.com/99lidPhWCzftIe9K/arcgis/rest/services (service list)

Salt Lake County and Salt Lake City:

- https://www.saltlakecounty.gov/assessor/
- https://www.saltlakecounty.gov/assessor/parcel-data/
- https://apps.saltlakecounty.gov/slcogis/rest/services (service list)
- https://apps.saltlakecounty.gov/slcogis/rest/services/Land/MapServer/1
- https://maps.slc.gov/server/rest/services/BOUNDARIES/Salt_Lake_City_Community_Councils/FeatureServer/4
- https://maps.slc.gov/server/rest/services/Hosted/PublicCrime_At_Intersections/FeatureServer/0
- https://police.slc.gov/information/

Transit:

- https://gtfsfeed.rideuta.com/GTFS.zip
- https://apps.rideuta.com/tms/gtfs/Vehicle
- https://apps.rideuta.com/tms/gtfs/TripUpdate
- https://apps.rideuta.com/tms/gtfs/Alert
- https://maps.rideuta.com/server/rest/services/Hosted (service list)

Air quality:

- https://air.utah.gov/
- https://air.utah.gov/airapi.html
- https://air.utah.gov/dataarchive/index.htm
- https://air.utah.gov/dataarchive/archpm25.htm
- https://docs.airnowapi.org/
- https://docs.airnowapi.org/webservices
- https://docs.airnowapi.org/faq
- https://aqs.epa.gov/aqsweb/documents/data_api.html
- https://community.purpleair.com/t/api-pricing/4523

Hazards:

- https://maps.geology.utah.gov/hazards/
- https://services.arcgis.com/ZzrwjTRez6FJiOq4/arcgis/rest/services/Utah_Earthquake_Hazards/FeatureServer
- https://services.arcgis.com/ZzrwjTRez6FJiOq4/arcgis/rest/services/Utah_Geologic_Hazards/FeatureServer
- https://services.arcgis.com/ZzrwjTRez6FJiOq4/arcgis/rest/services/Utah_High_Risk_WUI_Properties/FeatureServer
- https://services1.arcgis.com/99lidPhWCzftIe9K/arcgis/rest/services/Utah_Potential_Liquefaction_Wasatch_Front/FeatureServer/0
- https://hazards.fema.gov/arcgis/rest/services/public/NFHL/MapServer
- https://ffsl.utah.gov/wildland-fire/prevention-preparedness/community-preparedness/
- https://ffsl.utah.gov/wildland-fire/prevention-preparedness/wildfire-risk/

Crime and schools:

- https://bci.utah.gov/utah-crime-statistics/
- https://bci.utah.gov/crime-stats/
- https://api.usa.gov/crime/fbi/cde/agency/byStateAbbr/UT (needs a key)
- https://schools.utah.gov/datastatistics/reports
- https://reportcard.schools.utah.gov/
- https://www.greatschools.org/api/

Alcohol:

- https://abs.utah.gov/laws-policies/statutes-rules/
- https://abs.utah.gov/about-dabs/residents-visitors/
- https://abs.utah.gov/about-dabs/faq/
- https://abs.utah.gov/shop-products/find-store/
- https://abs.utah.gov/licenses-permits/license-information/
- https://le.utah.gov/xcode/Title32B/Chapter6/C32B-6-S403_2025050720250507.html
- https://le.utah.gov/xcode/Title32B/Chapter6/C32B-6-S203_2026050620260506.html
- https://le.utah.gov/xcode/Title32B/Chapter6/C32B-6-S406_2023050320230503.html
- https://le.utah.gov/xcode/Title32B/Chapter6/C32B-6-S706_2023050320230503.html
- https://le.utah.gov/xcode/Title32B/Chapter11/C32B-11-S503_2022050420220601.html

Map tiles and email:

- https://openfreemap.org/
- https://docs.protomaps.com/basemaps/downloads
- https://developers.cloudflare.com/r2/pricing/
- https://developers.cloudflare.com/email-routing/

## Verification

Verification date: 2026-11-14.

### Method and limits

- A second agent checked the 11 key claims. The agent tried to prove that each claim is wrong.
- The agent opened each primary page again. It sent new read-only queries to the public services.
- **This workflow run had no web search budget left.** One search returned no result. The agent made no other search.
- The agent downloaded no file. It read only the HTTP headers of the GTFS file and of the school proficiency file.
- The agent used no key and created no account.
- Each "measured" value below comes from a query on 2026-11-14.

### Verdicts

| # | Claim | Verdict | Evidence | Evidence URL |
|---|---|---|---|---|
| 1 | UGRC licenses SGID data and services under CC BY 4.0. | Confirmed | The page says: "Unless otherwise stated in a dataset's metadata, UGRC licenses our data and services under a Creative Commons Attribution 4.0 International License." The metadata of one dataset can state a different rule. | https://gis.utah.gov/documentation/policy/license/ |
| 2 | The SGID LIR layer for Salt Lake County gives market value, building area and year built without a token. It had 399,432 parcels. | Confirmed | Measured without a token: 399,432 parcels. The fields `TOTAL_MKT_VALUE`, `BLDG_SQFT` and `BUILT_YR` exist. 351,495 parcels (88%) have all three values above zero. Last edit: 2026-10-14. | https://services1.arcgis.com/99lidPhWCzftIe9K/ArcGIS/rest/services/Parcels_SaltLake_LIR/FeatureServer/0 |
| 3 | The Assessor sells its CAMA database at a list price of 1,500 USD. | Confirmed | The page says: "Value List Price: $1,500". Custom queries cost more. The free LIR layer gives the three fields of claim 2. | https://www.saltlakecounty.gov/assessor/parcel-data/ |
| 4 | The Open SGID terms forbid web services from its tables and connections that stay open for multiple days. | Confirmed | The "Do not" list has three items. They are web or map services from the tables, excessive database calls, and a connection that stays open for multiple days. | https://gis.utah.gov/documentation/policy/open-sgid/ |
| 5a | The UTA GTFS file (4.38 MB, changed 2026-11-05) and three GTFS-realtime feeds respond without a key. | Confirmed | Measured: HTTP 200, 4,379,971 bytes, `last-modified: Thu, 05 Nov 2026 03:46:02 GMT`. The three realtime feeds returned HTTP 200 with binary data. No key was necessary. | https://gtfsfeed.rideuta.com/GTFS.zip |
| 5b | "I did not find the UTA terms of use." | Corrected | UTA publishes a Terms of Use page. See the correction below this table. | https://www.rideuta.com/About-UTA/Terms-of-Use |
| 6 | Utah DAQ gives hourly station data as XML, CSV and RSS without a key. Davis County and Weber County have one DAQ station each. | Confirmed | The page lists XML, CSV and RSS feeds. It says that the data are 1 hour averages. Measured: the XML feed and the CSV feed returned data without a key. The DAQ page and the SGID layer each show only Bountiful for Davis County and only Harrisville for Weber County. | https://air.utah.gov/airapi.html |
| 7 | PurpleAir gives 1 million free points to a new account. The smallest purchase is 10 USD for 1 million points. The values can change. | Confirmed | The page says: "New users start with one million points." The 10 USD to 49 USD band gives 100,000 points for each USD. The page says: "These values are subject to change." | https://community.purpleair.com/t/api-pricing/4523 |
| 8 | Public services give fault rupture zones, liquefaction, FEMA flood zones and the high risk wildfire boundary. Point tests returned values. | Confirmed | New point tests returned values from each of the four services. See the test table below. | https://services.arcgis.com/ZzrwjTRez6FJiOq4/arcgis/rest/services/Utah_Earthquake_Hazards/FeatureServer |
| 9a | Salt Lake City publishes a public crime point layer (4,866 records, 2026-05-01 to 2026-10-31). | Confirmed | Measured: 4,866 records. First date 2026-05-01. Last date 2026-10-31. Refresh date 2026-11-04. 4,066 records are Property and 800 are Violent. | https://maps.slc.gov/server/rest/services/Hosted/PublicCrime_At_Intersections/FeatureServer/0 |
| 9b | "I found no incident data for the other cities." | Unverifiable | This is a statement that something does not exist. A check needs a web search. The workflow run had no search budget left. | none |
| 10 | The GreatSchools NearbySchools API costs 52.50 USD or 97.50 USD each month. | Confirmed | The page shows "$52.50 /mo" for School Essentials and "$97.50 /mo" for School Quality. Each plan includes 15,000 calls each month and a 14-day free trial. The 1 to 10 rating needs the Enterprise Data License. | https://www.greatschools.org/api/ |
| 11 | Utah limits bar licenses to 15 plus the state population divided by 8,934 in fiscal year 2027. A bar admits no person below 21. | Confirmed | Section 32B-6-403 says: "in fiscal year 2027, 8,934". The version of 2025-05-07 is the current version on the legislature site. Section 32B-6-406 forbids a minor on the premises of a bar licensee. It has one narrow exception. See the note below this table. | https://le.utah.gov/xcode/Title32B/Chapter6/C32B-6-S403_2025050720250507.html |

### Correction for claim 5b: UTA terms of use

- The UTA Terms of Use page is at https://www.rideuta.com/About-UTA/Terms-of-Use.
- The page lists maps, schedules and arrival information as content. It says: "You may use the Content displayed on the Site for personal, non-commercial use only."
- The page says: "The use of UTA's data by developers is governed by separate Terms of Use." The agent did not find those separate terms.
- The page says that the data in the UTA Open Data Portal is "a public service" and is available "as is".
- Effect: Scout Guide is a personal app with no commercial use. The plan agrees with the terms that the agent found.
- Do not publish the UTA data again to other persons. Show the credit "UTA" on the transit layer.
- The old developer page address `https://www.rideuta.com/Developer-Resources` returns a "not found" page. This agrees with section 8.1.

### Note for claim 11: the exception for minors in a bar

- Section 32B-6-406 says that a minor may not be on the premises of a bar licensee, "except to the extent provided for under Section 32B-6-406.1".
- The same section says that the entrance sign must state "that no one under 21 years old is allowed".
- Section 32B-6-406.1 permits a minor in a dance hall or concert hall on bar premises. The licensee must hold a permit from 2009-05-11 or before.
- Effect: the field `age_21_only` stays correct as a default for a bar. A small number of old concert venues can be exceptions.
- Evidence: https://le.utah.gov/xcode/Title32B/Chapter6/C32B-6-S406_2023050320230503.html and https://le.utah.gov/xcode/Title32B/Chapter6/C32B-6-S406.1_2026050620260506.html

### New point tests for claim 8 (2026-11-14)

| Layer | Test point | Result |
|---|---|---|
| Surface fault rupture zone (UGS, layer 3) | Salt Lake City east bench (40.7500, -111.8540) | Inside a zone |
| Surface fault rupture zone (UGS, layer 3) | Holladay center (40.6688, -111.8247) | Inside a zone |
| Surface fault rupture zone (UGS, layer 3) | Bountiful bench (40.8800, -111.8500) | Inside a zone |
| Surface fault rupture zone (UGS, layer 3) | Salt Lake City center (40.7608, -111.8910) | Not inside a zone |
| Liquefaction (SGID Wasatch Front layer) | Salt Lake City center | H |
| Liquefaction (SGID Wasatch Front layer) | Holladay center | VL |
| Liquefaction (SGID Wasatch Front layer) | Roy center | M |
| Liquefaction (SGID Wasatch Front layer) | Lehi center | M |
| FEMA flood zone (NFHL layer 28) | Salt Lake City center, Layton center, Roy center, Lehi center | X, area of minimal flood hazard, at each point |
| FEMA flood zone (NFHL layer 28) | Jordan River near 1700 South (40.7335, -111.9235) | AE, floodway |
| High risk wildfire boundary (FFSL, layer 1) | Emigration Canyon (40.7894, -111.7411) | Inside the boundary |
| High risk wildfire boundary (FFSL, layer 1) | Salt Lake City center | Not inside the boundary |

The wildfire layer has 2,002 polygons. This agrees with section 10.2.

Evidence URLs:

- https://services.arcgis.com/ZzrwjTRez6FJiOq4/arcgis/rest/services/Utah_Earthquake_Hazards/FeatureServer/3
- https://services1.arcgis.com/99lidPhWCzftIe9K/arcgis/rest/services/Utah_Potential_Liquefaction_Wasatch_Front/FeatureServer/0
- https://hazards.fema.gov/arcgis/rest/services/public/NFHL/MapServer/28
- https://services.arcgis.com/ZzrwjTRez6FJiOq4/arcgis/rest/services/Utah_High_Risk_WUI_Properties/FeatureServer/1

### Other findings from the check

These items are not in the claim list. They change details of the plan.

1. **Section 9.2 omits one DAQ station.** The SGID layer has "Lake Park at Monticello Academy" (LP) in West Valley City at 40.7099, -112.0087. The layer writes its county as "Salt Lake County", not "Salt Lake". Salt Lake County thus has 11 station sites in the layer, not 10. Evidence: https://services1.arcgis.com/99lidPhWCzftIe9K/ArcGIS/rest/services/DAQAirMonitorByStation/FeatureServer/0
2. **The crime layer does not use the same district names as the boundary layer.** Section 5.2 says that it does. The field `com_council` contains combined values such as "Downtown Community/Downtown Alliance". It also has names that are not in the table of section 5.2. Examples are "Sugar House", "Bonneville Hills", "Downtown Alliance" and "Preserve our Avenues". 15 records have no value. Use a spatial join of the crime points to the district polygons. Do not join on the name.
3. **The community council service rejects some query forms.** An ID query returned 23 polygons. A count query and an attribute query without geometry each returned HTTP 500. The import code must tolerate this error and try a different query form. Evidence: https://maps.slc.gov/server/rest/services/BOUNDARIES/Salt_Lake_City_Community_Councils/FeatureServer/4
4. **The Davis County LIR layer can be one year older.** The UGRC parcel page shows "Last update" 2025 for Davis and 2026 for Salt Lake, Utah and Weber. Evidence: https://gis.utah.gov/products/sgid/cadastre/parcels/
5. **The DAQ CSV feed uses tab characters, not commas.** The import code must read it as a tab-delimited file.
6. The counts of sections 6.3 and 8.2 agree with new measurements. LIR parcels: 153,163 for Weber, 152,563 for Davis and 289,858 for Utah. The state has 302 ZIP code areas and 41 school districts. UTA has 58 TRAX stations and 17 FrontRunner stations.
7. The address of the school proficiency file returned HTTP 200 with an XLSX content type (1,029,070 bytes). The agent did not open the file.

### Items that this check did not verify

- Incident crime data for the cities other than Salt Lake City (claim 9b).
- The separate UTA terms of use for developers.
- The FBI crime API: its limits and its cost.
- The GTFS file content. The agent did not download the file.
- The point cost of each PurpleAir field.

### Effect on the recommendation

**The recommendation stays correct.** No corrected fact changes Option A or its cost of 0 USD each month.

Make these four small changes to the plan:

1. Transit: obey the UTA terms. Use the data only in the personal app. Add the credit "UTA".
2. Crime: join the Salt Lake City crime points to the districts by geometry, not by name.
3. Air: add the Lake Park station to the station import. Filter the station layer by coordinates, not by the county text.
4. Imports: make the ArcGIS client tolerate an HTTP 500 answer from one query form. Read the DAQ CSV feed as tab-delimited text.

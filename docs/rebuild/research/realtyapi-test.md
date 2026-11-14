# RealtyAPI test results

Date: 2026-11-14. The lead agent made this test. The owner selected RealtyAPI as the listing source on the same day.

## 1. Summary

- The test confirms that RealtyAPI gives full listing data with pictures for the three areas.
- The Redfin search endpoint returns up to 1,000 listings for one request. One request cost 1 credit.
- Each search result contains all photo URLs, the coordinates, the price and the main facts.
- The Redfin detail endpoint cost 1 credit. It adds the description, the event history, schools, tax data and MLS amenities.
- One full search refresh of Salt Lake County, Lehi and Ada County needed 12 requests.
- A daily full search refresh thus needs about 365 requests each month.
- The test used 17 of the 250 free credits. The last response header showed 233 credits remaining.

## 2. Method

- Account: RealtyAPI Free plan, 250 requests each month.
- Authentication: the header `x-realtyapi-key`.
- The API key is in the file `realtyapi` in the repository root. Git ignores this file.
- All requests went to `redfin.realtyapi.io`. No request went to a listing portal.
- One picture was opened in a browser from the Redfin image host. See section 7.
- Response headers report the quota: `x-credits-limit` and `x-credits-remaining`.
- Zillow, Realtor.com and Homes.com endpoints were not tested.

## 3. Requests and results

| # | Endpoint | Parameters | Results | Credits | Time | Size |
|---|---|---|---|---|---|---|
| 1 | `GET /search/bylocation` | `locationName=Salt Lake City, UT`, `resultCount=20`, `searchType=For_Sale`, `status=Active` | 20 | 1 | 1.9 s | 144 KB |
| 2 | `GET /detailsbyid` | `property_id`, `listing_id` from request 1 | 1 | 1 | 2.3 s | 291 KB |
| 3 to 8 | `GET /search/bylocation` | `locationName=Salt Lake County, UT`, `resultCount=1000`, `status=Active_ComingSoon_UnderContract`, `page=1` to `6` | 5,943 rows | 6 | about 4 s each | 4.9 to 7.1 MB each |
| 9 | `GET /search/bylocation` | `locationName=Lehi, UT`, same status, `page=1` | 653 rows | 1 | | 3.9 MB |
| 10 to 14 | `GET /search/bylocation` | `locationName=Ada County, ID`, same status, `page=1` to `5` | 4,595 rows | 5 | | 3.2 to 7.0 MB each |
| 15 | `GET /search/bylocation` | `locationName=Lehi, UT`, `searchType=Sold`, `soldWithin=Last_1_Month`, `resultCount=50` | 50 | 1 | | 333 KB |

Each response has these top-level fields: `message`, `source`, `nextPage`, `resultCount`, `searchResults`. Each item of `searchResults` has a `homeData` object.

Paging: send `page=1`, then the next page number, until `nextPage` is false.

## 4. Listing counts (measured 2026-11-14)

| Area | Rows | Unique `propertyId` | Requests |
|---|---|---|---|
| Salt Lake County | 5,943 | 5,702 | 6 |
| Lehi | 653 | 653 | 1 |
| Ada County | 4,595 | 4,591 | 5 |
| **Total** | **11,191** | **10,946** | **12** |

The counts include active listings, coming-soon listings and listings under contract or pending.

## 5. Data quality findings

1. **Duplicate rows between pages.** Salt Lake County had 241 duplicate rows. Ada County had 4. The collector must remove duplicates by `propertyId`.
2. **A page set can also miss rows.** The sort sequence can change between page requests. The collector must not mark a listing as removed after one missed refresh. Use a rule of two or three missed refreshes.
3. **A location search includes rows outside the area.**
   - The Lehi search returned Lehi 558, Saratoga Springs 91, Eagle Mountain 2 and American Fork 1.
   - The Salt Lake County search returned 6 rows for Park City and 23 rows with the city "Outside Washington County".
   - The collector must filter by city, by ZIP code or by polygon. The API also has `search/bypolygon` and `search/byregionid`, which the test did not use.
4. **City names are not clean.** Examples: "West Valley" and "West Valley City", "Cottonwd Hts" and "Cottonwood Heights", "Uvd7n8 Boise". The collector must normalize city names. A point-in-polygon check with the coordinates is more reliable.
5. **Builder floor plans are in the results.** Sash names show "FLOOR PLAN" (847 in Salt Lake County) and "Ready to Build" (400 in Salt Lake County, 748 in Ada County). `listingMetadata.listingType = 5` has the same counts as "Ready to Build". The app must mark these rows or hide them by default.
6. **Sold prices are hidden in Utah.** The sold search returns the sale date but no price (`priceInfo.displayLevel = 5`). Utah does not publish sale prices. The Idaho sold search was not tested.
7. **Agent names are almost absent in the Ada County search results** (9 of 4,591). They are present for 89 percent of Salt Lake County rows.
8. **Responses are large.** One page of 1,000 rows is 5 to 7 MB. One full refresh is about 70 MB. The collector must read one page at a time.

## 6. Field coverage in search results

Counts are for unique properties.

| Field | Path in `homeData` | Salt Lake County (5,702) | Lehi (653) | Ada County (4,591) |
|---|---|---|---|---|
| Property ID | `propertyId` | 5,702 | 653 | 4,591 |
| Listing ID | `listingId` | 5,702 | 653 | 4,591 |
| MLS ID | `mlsId` | 5,702 | 653 | 4,590 |
| Redfin path | `url` (path only, for example `/UT/Salt-Lake-City/.../home/91726399`) | 5,702 | 653 | 4,591 |
| Coordinates | `addressInfo.centroid.centroid.latitude`, `.longitude` | 5,702 | 653 | 4,591 |
| Street | `addressInfo.formattedStreetLine` (also `city`, `state`, `zip`) | 5,701 | 652 | 4,591 |
| Price | `priceInfo.amount` | 5,690 | 653 | 4,572 |
| Beds | `beds` | 5,419 | 631 | 4,378 |
| Baths | `baths` (also `bathInfo`) | 5,422 | 631 | 4,378 |
| Living area | `sqftInfo.amount` | 5,413 | 629 | 4,340 |
| Year built | `yearBuilt.yearBuilt` | 5,004 | 543 | 3,611 |
| Lot size | `lotSize.amount` (square feet) | 5,018 | 540 | 3,561 |
| HOA fee | `hoaDues.amount` | 2,726 | 409 | 3,174 |
| Listing date | `daysOnMarket.listingAddedDate`, `daysOnMarket.daysOnMarket` | 5,702 | 653 | 4,591 |
| Agent and broker | `brokers.listingBrokerAndAgent.agentName`, `.brokerName` | 5,099 | 532 | 9 |
| Open houses | `openHouses[].openHouseStart`, `.openHouseEnd` | 565 | 48 | 419 |
| Photos | `photoUrls.highRes[]`, `photoUrls.mediumRes[]` | 5,690 | 651 | 4,580 |
| Status labels | `sashes[].sashTypeName` | 3,295 | 476 | 3,806 |
| Last sale date | `lastSaleData.lastSoldDate` | 2,697 | 171 | 1,439 |

Photos: 99.8 percent of the properties have one or more photos. The median is 28 photos in Salt Lake County, 25 in Lehi and 28 in Ada County.

The search result has no description text. The description is in the detail response.

### Status codes (inferred from counts, not from documentation)

| Field | Value | Probable meaning | Evidence |
|---|---|---|---|
| `listingMetadata.searchStatus` | 1 | Active | Most rows |
| | 128 | Under contract or pending | 524 rows against 518 "Under Contract" labels. In Ada County 1,219 rows against 1,216 "Pending" labels. |
| | 2 | Active with backup offers | 239 rows against 239 "Backup Offers" labels |
| | 8 | Coming soon | 9 rows against 9 "Coming Soon" labels in Ada County |
| `listingMetadata.listingType` | 1 | MLS listing | Most rows |
| | 5 | Builder plan ("Ready to Build") | Same counts as the label |
| | 2 | Probably for sale by owner | 33 rows against 29 labels |
| | 4 | Not known | |
| `propertyType` | 6, 13, 3, 8 and others | Not confirmed. 6 is probably a single-family house. | 6 is the most frequent value |

Label names found: New, Open House, 3D Walkthrough, Video Tour, Under Contract, Pending, Backup Offers, Coming Soon, New Construction, Ready to Build, FLOOR PLAN, Short Sale, For Sale By Owner, For Sale, Sold.

## 7. Photos

- Photo host: `ssl.cdn-redfin.com`.
- Medium size: `https://ssl.cdn-redfin.com/photo/<dataSourceId>/islphoto/<3 digits>/genIslnoResize.<mlsId>_<n>_<version>.jpg`. The test picture was 640 x 460 pixels.
- Large size: `https://ssl.cdn-redfin.com/photo/<dataSourceId>/bigphoto/<3 digits>/<mlsId>_<n>_<version>.jpg`.
- One medium picture loaded in a browser with no login and no referrer from Redfin.
- The test did not check if the URLs expire. The URL contains the MLS ID and a version number, and no signature or time value.
- If the app links pictures directly, the browser of the user requests them from the Redfin image host. On the home network this request comes from the home IP address. It is a normal picture request from a browser, not an API request.

## 8. Detail response (`GET /detailsbyid`)

Parameters: `property_id` and `listing_id`. The search result supplies the two values. Cost in the test: 1 credit.

| Data | Path in `details` |
|---|---|
| Description | `aboveTheFold.mainHouseInfo.marketingRemarks[].marketingRemark` |
| Status text | `aboveTheFold.mainHouseInfo.mlsStatusDisplay.displayValue` |
| Listing agents | `aboveTheFold.mainHouseInfo.listingAgents[].agentInfo.agentName`, `.brokerName` |
| Highlights | `aboveTheFold.mainHouseInfo.selectedAmenities[].header`, `.content` |
| Open houses | `aboveTheFold.openHouseInfo.openHouseList[]` |
| Videos and 3D scans | `aboveTheFold.mediaBrowserInfo.videos[]`, `.scans[]` |
| Event history | `belowTheFold.propertyHistoryInfo.events[]` with `eventDescription`, `eventDate` (milliseconds), `price`, `source`, `mlsDescription` |
| Public record facts | `belowTheFold.publicRecordsInfo.basicInfo` with `beds`, `baths`, `numStories`, `yearBuilt`, `yearRenovated`, `sqFtFinished`, `lotSqFt`, `apn`, `propertyTypeName` |
| Tax | `belowTheFold.publicRecordsInfo.taxInfo.rollYear`, `.taxesDue` |
| Schools | `belowTheFold.schoolsInfo.servingThisHomeSchools[]` with `name`, `gradeRanges`, `greatSchoolsRating`, `distanceInMiles` |
| Walk, bike and transit scores | `neighborhoodStats.walkScoreData` |
| MLS amenities | `amenities.superGroups[].amenityGroups[].amenityEntries[]` (parking, heating, cooling, flooring, basement, roof, lot, zoning, utilities) |
| MLS source and update time | `mainHouseInfoPanelInfo.mainHouseInfo.source.dataSourceName`, `.lastUpdatedDate` |
| MLS notice | `belowTheFold.mlsDisclaimerInfo.mlsDislcaimerPlainText` |
| Views | `popularityInfo.numHomeViews` |

The test listing had 26 history events. Sale events from public records had no price, which agrees with finding 6.

The MLS notice of the test listing says that the information is for the personal, non-commercial use of consumers, to identify properties that they may want to buy.

Other detail sections exist that the app probably does not need: `tourInsights`, `avm`, `customerQualificationsForTouring`, `getDatePickerData`, `agenInfo`, `customerConversionInfo`, `hotMarketInfo`.

## 9. Request budget

| Part | Requests | Basis |
|---|---|---|
| One full search refresh | 12 | Measured: 6 + 1 + 5 |
| Daily full search refresh | about 365 each month | 12 x 30.4 |
| Detail data for the first load | about 10,900 one time | One request for each property. Fewer if the app excludes builder plans. |
| Detail data for new and changed listings | Not measured | Estimate: 2,000 to 4,000 each month |

Cost at the prices of 2026-11-14:

| Method | Daily search refresh only | With 3,000 detail requests each month |
|---|---|---|
| Free plan (250 requests) | Not adequate. A refresh on 20 days uses 240 requests. | Not adequate |
| Credits with no subscription (0.005 USD for each request, credits do not expire) | about 1.83 USD each month | about 16.83 USD each month |
| PRO plan (49 USD, 20,000 requests) | 49 USD | 49 USD, with about 16,600 requests not used |

- The search result alone gives the map, the cards and the pictures. The app can request detail data only when a user opens a listing, or only for listings that match a saved filter. This decreases the cost.
- These numbers assume 1 credit for each request on a paid account also. The test measured this only on the Free plan.
- The first load of detail data for all properties costs about 54.50 USD with credits, or it fits in one month of the PRO plan.

## 10. Items not tested

- The credit cost of each endpoint on a paid account.
- Zillow, Realtor.com and Homes.com endpoints.
- `search/bypolygon` and `search/byregionid`.
- A sold search in Idaho.
- The rate limit. The test sent one request each 1.2 seconds with no error.
- Expiry of photo URLs.
- The behavior of the Free plan after 250 requests.

## 11. Raw files

The raw responses are in the repository folder `.realtyapi-samples/`. Git ignores this folder. A first copy was in the session scratchpad.

`/private/tmp/claude-501/-Users-jason-Downloads-Code-scout-guide/f1890052-204d-473a-baa0-b1ff5e2a9669/scratchpad/realtyapi-test/`

- `r1.json`: search with 20 results. `r2.json`: one detail response. `r4.json`: sold search.
- `slco_p1.json` to `slco_p6.json`, `lehi_p1.json`, `ada_p1.json` to `ada_p5.json`: the full search pages.
- `detail_paths.txt`: the field paths of the detail response.

Do not copy these files into the repository. They contain MLS listing content.

## 12. Tax, insurance and risk data (added after the first test)

These fields answer two owner questions: real tax data, and home insurance cost.

### 12.1 Fields in the detail response (no extra request)

| Data | Path in `details.belowTheFold.publicRecordsInfo` | Value for the test listing |
|---|---|---|
| Tax paid for each year | `allTaxInfo[]` with `rollYear`, `taxesDue`. Older rows also have `taxableLandValue` and `taxableImprovementValue`. | 2014 to 2025. 2025: 1,804.11 USD |
| Parcel number | `basicInfo.apn` | 15134280190000 |
| Home insurance estimate from Redfin | `mortgageCalculatorInfo.homeInsuranceData.homeInsuranceYearlyEstimate` | 1,039 USD each year for a 430,000 USD house |
| Inputs of that estimate that the response shows | `homeInsuranceData.countyName`, `.hasPrivatePool`, `.yearBuilt` | Salt Lake County, false, 1952 |
| Insurance rate | `mortgageCalculatorInfo.homeInsuranceRate` | 0.31 |
| Property tax rate | `mortgageCalculatorInfo.propertyTaxRate` | 0.4326 (percent of the price) |
| Mortgage rates | `mortgageCalculatorInfo.mortgageRateInfo` | 30-year fixed 7.375 |

The response does not say how Redfin calculates the insurance estimate.

### 12.2 `GET /floodInfo` (1 credit)

Parameters: `fipsCode` (county FIPS code, 49035 for Salt Lake County), `apn`, `lat`, `lng`.

Response for the test listing:

| Field | Value |
|---|---|
| `floodFactor` | 1 ("Flood Factor - Minimal") |
| `femaZones` | "X (unshaded)" |
| `lowInsurancePrice`, `highInsurancePrice` | 507 and 1,088 (flood insurance, probably USD each year) |
| `numberOfProviders` | 5 |
| `fsid` | First Street property ID |
| `ffLink` | Link to the First Street page of the property |
| `chance[]`, `cumulative[]`, `depth` | Flood probability and depth values |

The data comes from First Street, as shown by the links in the response.

### 12.3 `GET /climateRisk` (1 credit)

Parameter: `location` (a ZIP code, a city or a region ID). The response is for the region, not for one house.

Response for ZIP code 84115: scores and labels for flood (2, Moderate), fire (0, Minimal), heat (2, Moderate) and wind (0, Minimal), with the count and the percent of properties at risk. The data comes from First Street.

### 12.4 Not found in the test

- Building permits.
- Assessed market value for recent years. Only the tax amount is present for 2018 to 2025.
- Earthquake risk and liquefaction risk.
- A home insurance quote from an insurer.

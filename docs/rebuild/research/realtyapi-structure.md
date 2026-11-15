# RealtyAPI response structure (Redfin endpoints)

Work package: L4a. Date: 2026-11-14. Source: the raw test responses in the local folder `.realtyapi-samples/` (see `realtyapi-test.md` section 11).

This file records the structure of the RealtyAPI Redfin responses: each key path, its JSON type, its presence count and the display-level flags. It holds no listing values and no MLS text. It holds no address, price, URL, agent name or ID. The models of work package L4 (`scout/scout/connectors/models_redfin.py`) and the synthetic fixtures (`scout/tests/fixtures/redfin_synthetic/*.json`) use this file. The owner deletes the sample folder after L4a and L1c pass. After that, this file is the only record of the structure.

## 1. Sources

| File | Request (`realtyapi-test.md` section 3) | Use in this file |
|---|---|---|
| `slco_p1.json` to `slco_p6.json` | `GET /search/bylocation`, Salt Lake County, pages 1 to 6 | Main search survey, 5,943 rows |
| `lehi_p1.json` | `GET /search/bylocation`, Lehi, page 1 | Main search survey, 653 rows |
| `ada_p1.json` to `ada_p5.json` | `GET /search/bylocation`, Ada County, pages 1 to 5 | Main search survey, 4,595 rows |
| `r1.json` | `GET /search/bylocation`, Salt Lake City, 20 results | Differences only (section 6) |
| `r3.json` | Same bytes as `slco_p1.json` | Not counted a second time |
| `r4.json` | `GET /search/bylocation`, Lehi, `searchType=Sold`, 50 results | Sold search (section 6) |
| `r2.json` | `GET /detailsbyid`, one listing | Detail survey (section 7) |
| `r5.json` | `GET /floodInfo`, one house | Section 8 |
| `r6.json` | `GET /climateRisk`, one ZIP code | Section 8 |
| `detail_paths.txt` | Path list of `r2.json` from the first test | Cross-check of section 7. Each path in it is in section 7. |

The main search survey has 12 pages and 11,191 rows (row counts include the page duplicates of `realtyapi-test.md` section 5). It has 130 distinct row paths. The detail survey has one response and 1,226 distinct paths.

## 2. How to read the tables

- A path starts at one row of `searchResults` (search) or at the `details` object (detail). A path that starts with `$.` starts at the response root.
- `[]` is each element of an array. `a.b[].c` is the key `c` in each element of the array `a.b`.
- `{*}` replaces a key that is a data value, for example a photo ID or a source ID. This file never shows such a key.
- JSON types: `string`, `int` (a JSON number with no decimal point), `float` (a JSON number with a decimal point), `bool`, `object`, `array`, `null`.
- "Rows present" counts the rows that have the key, with any value. A key that is not in a row is "absent". Absent is not the same as JSON `null`.
- "Elements" counts the array elements in all rows. "In X of Y elements" counts the elements of the nearest array that have the key.
- String formats:
  - `digits`: only the characters 0 to 9 (a minus sign is permitted).
  - `decimal`: digits with one decimal point.
  - `iso-datetime+offset`: ISO 8601 date and time with a time-zone offset.
  - `path`: starts with `/`.
  - `url`: starts with `http://` or `https://`. The host is shown only for service hosts (photo CDN, 3D tour host, school and score sites). Other hosts show as "other host".
  - `text`: any other string.
  - `empty`: the empty string.
- Display level: Redfin sends an int `displayLevel` next to many values. The samples have only the values 1 and 5. Section 4 shows what each value does to the data.

## 3. Findings for the models (L4) and the normalizer (L5)

### 3.1 Search rows

1. The search rows contain no JSON `null`. A missing value is an absent key. The "null count" of design section 8.3 is an absent-key count. The L4 models must accept an absent key and a `null` value. Both give `None`.
2. The search rows contain no empty array. An array with no elements is an absent key (for example `openHouses`, `sashes`, `photoUrls`).
3. All four amount strings (`priceInfo.amount`, `sqftInfo.amount`, `lotSize.amount`, `hoaDues.amount`) have the format `digits` in each row. No amount has a decimal point, a comma or a currency sign. The rule of design section 8.3 item 4 stays: reject only text that is not numeric.
4. `priceInfo.homePrice.int64Value` is a string with the same value as `priceInfo.amount` in each of the 11,191 rows. Scout reads `priceInfo.amount` only.
5. Display level 5 hides the value. In each row where `priceInfo.displayLevel`, `hoaDues.displayLevel` or `daysOnMarket.displayLevel` is 5, the matching value key is absent. No row has display level 5 and a value. Display level 1 can also have an absent value (for example 12 SLCo rows and 18 Ada rows with no price).
6. Exceptions to item 5:
   - `addressInfo.centroid.displayLevel` is 5 on 684 rows (SLCo 308, Lehi 61, Ada 315). These rows still have `latitude` and `longitude`. The samples do not show if these coordinates are exact. An L5 rule for these rows is an open item (section 9).
   - In the sold search, 49 of 50 rows have `photosInfo.primaryPhotoDisplayLevel` 5 and still have `photoUrls`.
7. One Ada row has no `mlsId` and no `listingMetadata.searchStatus`. The same row has display level 5 on `priceInfo`, `hoaDues`, `listingDisplayLevel` and both photo display levels. It has no price and no `photoUrls`. Design section 8.3 gives a null count of 0 for `mlsId`. The measured absent count is 0, 0, 1.
8. `mlsId` is not always digits. 1,543 of 11,190 values have other characters. The model must keep it as a string.
9. `addressInfo.zip` is `digits` in 11,187 rows and other text in 2 rows. `formattedStreetLine` is absent in 2 rows (SLCo 1, Lehi 1). `zip` is absent in 2 other rows (SLCo 1, Lehi 1). L5 must accept a row with no street line or no ZIP code.
10. `baths` and `bathInfo.computedTotalBaths` differ in 1,830 rows. These are exactly the rows that have `bathInfo.rawThreeQuarterBaths`. In each of these rows, `baths` equals `rawFullBaths + 0.5 x rawHalfBaths + 0.75 x rawThreeQuarterBaths`. `computedTotalBaths` equals `computedFullBaths + 0.5 x computedPartialBaths`, which counts a three-quarter bath as a full bath. Thus `baths` can have a fraction of .25 or .75. The design maps `baths` to `core.listing.baths` (numeric). Keep that map.
11. `beds` and `baths` are present together, except in 5 rows.
12. `fullBaths` equals `bathInfo.computedFullBaths` in each row. `partialBaths` is a different count (4,156 rows against 3,660).
13. `photoUrls.mediumRes` and `photoUrls.highRes` have the same length in each row. The sum of `endPos - startPos + 1` over `photosInfo.photoRanges[]` equals that length in each row. Photo count per row: median 28 (SLCo), 25 (Lehi), 28 (Ada). Minimum 1. Maximum 293.
14. Each photo URL in the search rows has the host `ssl.cdn-redfin.com`. `photosInfo.scanUrl` and `photosInfo.posterFrameUrl` (5 rows) have the host `my.matterport.com`. The image proxy must not accept that host.
15. `url` is a path (starts with `/`), not a full URL.
16. `daysOnMarket.listingAddedDate`, `lastSaleData.lastSoldDate`, `openHouses[].openHouseStart` and `.openHouseEnd` are ISO 8601 strings with an offset in each row.
17. `daysOnMarket.daysOnMarket` is a `digits` string. `daysOnMarket.timeOnRedfin` is text. Both change each day. The content hash of design section 4.6 excludes them.
18. `brokers.listingBrokerAndAgent` differs by area:
    - `agentName` is present in SLCo 5,340, Lehi 532 and Ada 9 rows.
    - `brokerName` is present in SLCo 5,340, Lehi 532 and Ada 0 rows.
    - `brokerPhone` is present only in Ada (3,731 rows).
19. `defaultExtension` (row level) and `homeData.personalization` are objects with no keys in each row.
20. `listingMetadata.searchStatus` has the codes 1, 2, 8 and 128 in the main survey. The sold search has code 4 on each row. Code 4 is not in the status map of design section 4.3. The L5 rule gives `unknown` and a warning for it.
21. `sashes[].sashTypeId` and `sashes[].sashTypeName` agree one to one in the samples (section 5.4).
22. Most boolean keys occur only with the value `true` (section 5.3). Only `isEarlyAccess` and `showMlsId` occur with `false`. An absent boolean key probably means `false` (inferred, not documented). The models must give `false` for an absent boolean key.

### 3.2 Detail response

1. The detail response contains JSON `null` only inside `avm` and `customerConversionInfo` (positional `__atts` arrays). The paths of design section 4.5 contain no `null`.
2. The detail response sends empty arrays as `[]` (for example `aboveTheFold.openHouseInfo.openHouseList`, `aboveTheFold.mainHouseInfo.buyingAgents`). The search rows do not. The models must accept both forms.
3. IDs have a different JSON type in the detail response. `aboveTheFold.mainHouseInfo.listingId`, `mainHouseInfoPanelInfo.mainHouseInfo.listingId`, `aboveTheFold.homeViewFactsDTO.propertyId` and `tourInsights.primaryListingId` are `int`. In the search rows, `propertyId` and `listingId` are `string`. L9 must convert the detail IDs to strings before a compare.
4. `mainHouseInfoPanelInfo.mainHouseInfo.mlsId` is a `string`.
5. `belowTheFold.propertyHistoryInfo.events[].price` is an `int` (not a string). It is present in 9 of 26 events. `priceDisplayLevel` is present in 12 events. It is 5 in 3 events. These 3 events have no `price`.
6. `events[].eventDate` is an `int`. `realtyapi-test.md` section 8 says that it is in milliseconds.
7. `belowTheFold.publicRecordsInfo.allTaxInfo[].taxesDue` is a `float`. `taxableLandValue` and `taxableImprovementValue` are `int` and are present in 3 of 11 elements.
8. `belowTheFold.publicRecordsInfo.basicInfo.numStories` is a `float`. `yearRenovated` is an `int`. `apn` is a `digits` string.
9. Open house times of the detail response are in `aboveTheFold.openHouseInfo.openHouseList` and `mainHouseInfoPanelInfo.openHouseInfo.openHouseList`. The list was empty in the sample, so the element keys are not known.
10. The MLS update time is `mainHouseInfoPanelInfo.mainHouseInfo.lastUpdatedDate` (`int`). It is not under `.source`, as `realtyapi-test.md` section 8 implies.
11. `neighborhoodStats.walkScoreData` has `walkScore`, `bikeScore` and `transitScore`. Each has `value` (`float`) and `link` (`url`).
12. The paths of design section 4.5 are all present in the sample (section 7.3).

## 4. Search response

### 4.1 Envelope

| Path | JSON type | Pages present (of 12) | Notes |
|---|---|---|---|
| `$.message` | string | 12 | format: text |
| `$.source` | string | 12 | format: text |
| `$.nextPage` | bool | 12 |  |
| `$.resultCount` | int | 12 |  |
| `$.searchResults` | array | 12 | One element for each row. Each element is an object. |

Each page in the samples has `nextPage` and `resultCount`. The responses give no total count of matches.

### 4.2 Row paths

Base: 5,943 SLCo rows, 653 Lehi rows, 4,595 Ada rows (11,191 in all).

| Path | JSON type | Rows present (SLCo / Lehi / Ada) | Rows present, all | Notes |
|---|---|---|---|---|
| `defaultExtension` | object | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData` | object | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.addressInfo` | object | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.addressInfo.centroid` | object | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.addressInfo.centroid.centroid` | object | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.addressInfo.centroid.centroid.latitude` | float | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.addressInfo.centroid.centroid.longitude` | float | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.addressInfo.centroid.displayLevel` | int | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.addressInfo.city` | string | 5,943 / 653 / 4,595 | 11,191 (100.0%) | format: text |
| `homeData.addressInfo.countryCode` | int | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.addressInfo.formattedStreetLine` | string | 5,942 / 652 / 4,595 | 11,189 (100.0%) | format: text 11,187, digits 2 |
| `homeData.addressInfo.location` | string | 5,942 / 653 / 4,594 | 11,189 (100.0%) | format: text |
| `homeData.addressInfo.locationDisplayLevel` | int | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.addressInfo.postalCodeDisplayLevel` | int | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.addressInfo.state` | string | 5,943 / 653 / 4,595 | 11,191 (100.0%) | format: text |
| `homeData.addressInfo.streetlineDisplayLevel` | int | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.addressInfo.unitNumber` | string | 1,676 / 252 / 178 | 2,106 (18.8%) | format: text |
| `homeData.addressInfo.unitNumberDisplayLevel` | int | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.addressInfo.zip` | string | 5,942 / 652 / 4,595 | 11,189 (100.0%) | format: digits 11,187, text 2 |
| `homeData.bathInfo` | object | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.bathInfo.computedFullBaths` | int | 5,399 / 627 / 826 | 6,852 (61.2%) |  |
| `homeData.bathInfo.computedPartialBaths` | int | 2,753 / 456 / 451 | 3,660 (32.7%) |  |
| `homeData.bathInfo.computedTotalBaths` | float | 5,658 / 631 / 4,381 | 10,670 (95.3%) |  |
| `homeData.bathInfo.rawFullBaths` | int | 5,292 / 627 / 826 | 6,745 (60.3%) |  |
| `homeData.bathInfo.rawHalfBaths` | int | 2,753 / 456 / 451 | 3,660 (32.7%) |  |
| `homeData.bathInfo.rawThreeQuarterBaths` | int | 1,787 / 40 / 3 | 1,830 (16.4%) |  |
| `homeData.baths` | float | 5,658 / 631 / 4,381 | 10,670 (95.3%) |  |
| `homeData.beds` | int | 5,655 / 631 / 4,381 | 10,667 (95.3%) |  |
| `homeData.brokers` | object | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.brokers.listingBrokerAndAgent` | object | 5,344 / 532 / 3,732 | 9,608 (85.9%) |  |
| `homeData.brokers.listingBrokerAndAgent.agentName` | string | 5,340 / 532 / 9 | 5,881 (52.6%) | format: text |
| `homeData.brokers.listingBrokerAndAgent.brokerName` | string | 5,340 / 532 / 0 | 5,872 (52.5%) | format: text |
| `homeData.brokers.listingBrokerAndAgent.brokerPhone` | string | 0 / 0 / 3,731 | 3,731 (33.3%) | format: text |
| `homeData.brokers.listingBrokerAndAgent.isRedfin` | bool | 23 / 0 / 0 | 23 (0.2%) |  |
| `homeData.brokers.listingBrokerAndAgent.redfinAgentId` | string | 23 / 0 / 9 | 32 (0.3%) | format: digits |
| `homeData.businessMarketId` | string | 5,943 / 653 / 4,594 | 11,190 (100.0%) | format: digits |
| `homeData.dataSourceId` | string | 5,943 / 653 / 4,595 | 11,191 (100.0%) | format: digits |
| `homeData.daysOnMarket` | object | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.daysOnMarket.daysOnMarket` | string | 5,926 / 639 / 4,190 | 10,755 (96.1%) | format: digits |
| `homeData.daysOnMarket.displayLevel` | int | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.daysOnMarket.listingAddedDate` | string | 5,943 / 653 / 4,595 | 11,191 (100.0%) | format: iso-datetime+offset |
| `homeData.daysOnMarket.timeOnRedfin` | string | 5,926 / 639 / 4,190 | 10,755 (96.1%) | format: text |
| `homeData.directAccessInfo` | object | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.directAccessInfo.supportPhoneNumber` | string | 5,943 / 653 / 4,595 | 11,191 (100.0%) | format: text |
| `homeData.directAccessInfo.timeZone` | object | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.directAccessInfo.timeZone.description` | string | 5,943 / 653 / 4,595 | 11,191 (100.0%) | format: text |
| `homeData.directAccessInfo.timeZone.id` | int | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.directAccessInfo.timeZone.olsonTimeZoneIdString` | string | 5,943 / 653 / 4,595 | 11,191 (100.0%) | format: text |
| `homeData.directAccessInfo.timeZone.timeZoneIdString` | string | 5,943 / 653 / 4,595 | 11,191 (100.0%) | format: text |
| `homeData.fullBaths` | int | 5,399 / 627 / 826 | 6,852 (61.2%) |  |
| `homeData.hoaDues` | object | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.hoaDues.amount` | string | 2,839 / 409 / 3,177 | 6,425 (57.4%) | format: digits |
| `homeData.hoaDues.displayLevel` | int | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.hotnessData` | object | 2 / 0 / 0 | 2 (0.0%) |  |
| `homeData.hotnessData.isHot` | bool | 2 / 0 / 0 | 2 (0.0%) |  |
| `homeData.insights` | object | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.insights.displayLevel` | int | 78 / 8 / 25 | 111 (1.0%) |  |
| `homeData.insights.hasInsight` | bool | 78 / 8 / 25 | 111 (1.0%) |  |
| `homeData.isEarlyAccess` | bool | 5,942 / 652 / 4,594 | 11,188 (100.0%) |  |
| `homeData.lastSaleData` | object | 2,831 / 171 / 1,440 | 4,442 (39.7%) |  |
| `homeData.lastSaleData.lastSoldDate` | string | 2,831 / 171 / 1,440 | 4,442 (39.7%) | format: iso-datetime+offset |
| `homeData.listingDisplayLevel` | int | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.listingId` | string | 5,943 / 653 / 4,595 | 11,191 (100.0%) | format: digits |
| `homeData.listingMetadata` | object | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.listingMetadata.hasVirtualTour` | bool | 699 / 64 / 597 | 1,360 (12.2%) |  |
| `homeData.listingMetadata.isNewConstruction` | bool | 979 / 277 / 2,734 | 3,990 (35.7%) |  |
| `homeData.listingMetadata.isRedfin` | bool | 23 / 0 / 9 | 32 (0.3%) |  |
| `homeData.listingMetadata.listingType` | int | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.listingMetadata.searchStatus` | int | 5,943 / 653 / 4,594 | 11,190 (100.0%) |  |
| `homeData.lotSize` | object | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.lotSize.amount` | string | 5,248 / 540 / 3,564 | 9,352 (83.6%) | format: digits |
| `homeData.lotSize.displayLevel` | int | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.marketId` | string | 5,943 / 653 / 4,595 | 11,191 (100.0%) | format: digits |
| `homeData.mlsId` | string | 5,943 / 653 / 4,594 | 11,190 (100.0%) | format: digits 9,647, text 1,543 |
| `homeData.mlsStatusId` | string | 5,943 / 653 / 4,594 | 11,190 (100.0%) | format: digits |
| `homeData.openHouses` | array | 598 / 48 / 420 | 1,066 (9.5%) |  |
| `homeData.openHouses[]` | object | 598 / 48 / 420 | 1,066 (9.5%) | 1,066 elements |
| `homeData.openHouses[].openHouseEnd` | string | 598 / 48 / 420 | 1,066 (9.5%) | format: iso-datetime+offset; in 1,066 of 1,066 elements |
| `homeData.openHouses[].openHouseStart` | string | 598 / 48 / 420 | 1,066 (9.5%) | format: iso-datetime+offset; in 1,066 of 1,066 elements |
| `homeData.partialBaths` | int | 3,225 / 480 / 451 | 4,156 (37.1%) |  |
| `homeData.personalization` | object | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.photoUrls` | object | 5,931 / 651 / 4,584 | 11,166 (99.8%) |  |
| `homeData.photoUrls.highRes` | array | 5,931 / 651 / 4,584 | 11,166 (99.8%) |  |
| `homeData.photoUrls.highRes[]` | string | 5,931 / 651 / 4,584 | 11,166 (99.8%) | format: url (host: `ssl.cdn-redfin.com`); 323,139 elements |
| `homeData.photoUrls.mediumRes` | array | 5,931 / 651 / 4,584 | 11,166 (99.8%) |  |
| `homeData.photoUrls.mediumRes[]` | string | 5,931 / 651 / 4,584 | 11,166 (99.8%) | format: url (host: `ssl.cdn-redfin.com`); 323,139 elements |
| `homeData.photosInfo` | object | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.photosInfo.alternatePhotosInfo` | array | 23 / 0 / 9 | 32 (0.3%) |  |
| `homeData.photosInfo.alternatePhotosInfo[]` | object | 23 / 0 / 9 | 32 (0.3%) | 32 elements |
| `homeData.photosInfo.alternatePhotosInfo[].groupCode` | string | 23 / 0 / 9 | 32 (0.3%) | format: text; in 32 of 32 elements |
| `homeData.photosInfo.alternatePhotosInfo[].mediaListType` | string | 23 / 0 / 9 | 32 (0.3%) | format: digits; in 32 of 32 elements |
| `homeData.photosInfo.alternatePhotosInfo[].photoType` | int | 23 / 0 / 9 | 32 (0.3%) | in 32 of 32 elements |
| `homeData.photosInfo.alternatePhotosInfo[].positionSpec` | array | 23 / 0 / 9 | 32 (0.3%) | in 32 of 32 elements |
| `homeData.photosInfo.alternatePhotosInfo[].positionSpec[]` | int | 23 / 0 / 9 | 32 (0.3%) | 1,174 elements |
| `homeData.photosInfo.photoRanges` | array | 5,931 / 651 / 4,585 | 11,167 (99.8%) |  |
| `homeData.photosInfo.photoRanges[]` | object | 5,931 / 651 / 4,585 | 11,167 (99.8%) | 18,400 elements |
| `homeData.photosInfo.photoRanges[].endPos` | int | 5,931 / 651 / 4,585 | 11,167 (99.8%) | in 18,400 of 18,400 elements |
| `homeData.photosInfo.photoRanges[].startPos` | int | 5,931 / 651 / 4,585 | 11,167 (99.8%) | in 18,400 of 18,400 elements |
| `homeData.photosInfo.photoRanges[].version` | string | 5,931 / 651 / 4,585 | 11,167 (99.8%) | format: digits 14,340, text 4,060; in 18,400 of 18,400 elements |
| `homeData.photosInfo.posterFrameUrl` | string | 1 / 0 / 4 | 5 (0.0%) | format: url (host: `my.matterport.com`) |
| `homeData.photosInfo.primaryPhotoDisplayLevel` | int | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.photosInfo.scanUrl` | string | 1 / 0 / 4 | 5 (0.0%) | format: url (host: `my.matterport.com`) |
| `homeData.photosInfo.secondaryPhotoDisplayLevel` | int | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.priceInfo` | object | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.priceInfo.amount` | string | 5,931 / 653 / 4,576 | 11,160 (99.7%) | format: digits |
| `homeData.priceInfo.displayLevel` | int | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.priceInfo.homePrice` | object | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.priceInfo.homePrice.displayLevel` | int | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.priceInfo.homePrice.int64Value` | string | 5,931 / 653 / 4,576 | 11,160 (99.7%) | format: digits |
| `homeData.priceInfo.priceType` | int | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.propertyId` | string | 5,943 / 653 / 4,595 | 11,191 (100.0%) | format: digits |
| `homeData.propertyType` | int | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.sashes` | array | 3,401 / 476 / 3,810 | 7,687 (68.7%) |  |
| `homeData.sashes[]` | object | 3,401 / 476 / 3,810 | 7,687 (68.7%) | 8,842 elements |
| `homeData.sashes[].isRedfin` | bool | 23 / 0 / 9 | 32 (0.3%) | in 32 of 8,842 elements |
| `homeData.sashes[].openHouseText` | string | 581 / 45 / 416 | 1,042 (9.3%) | format: text; in 1,042 of 8,842 elements |
| `homeData.sashes[].sashTypeColor` | string | 3,401 / 476 / 3,810 | 7,687 (68.7%) | format: text; in 8,842 of 8,842 elements |
| `homeData.sashes[].sashTypeId` | int | 3,401 / 476 / 3,810 | 7,687 (68.7%) | in 8,842 of 8,842 elements |
| `homeData.sashes[].sashTypeName` | string | 3,401 / 476 / 3,810 | 7,687 (68.7%) | format: text; in 8,842 of 8,842 elements |
| `homeData.sashes[].timeOnRedfin` | string | 45 / 1 / 34 | 80 (0.7%) | format: digits; in 80 of 8,842 elements |
| `homeData.servicePolicyId` | string | 5,943 / 653 / 4,595 | 11,191 (100.0%) | format: digits |
| `homeData.showMlsId` | bool | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.sqftInfo` | object | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.sqftInfo.amount` | string | 5,648 / 629 / 4,343 | 10,620 (94.9%) | format: digits |
| `homeData.sqftInfo.displayLevel` | int | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.timezone` | string | 5,943 / 653 / 4,595 | 11,191 (100.0%) | format: text |
| `homeData.url` | string | 5,943 / 653 / 4,595 | 11,191 (100.0%) | format: path |
| `homeData.yearBuilt` | object | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.yearBuilt.displayLevel` | int | 5,943 / 653 / 4,595 | 11,191 (100.0%) |  |
| `homeData.yearBuilt.yearBuilt` | int | 5,239 / 543 / 3,613 | 9,395 (84.0%) |  |

## 5. Display levels, codes and flags of the search rows

### 5.1 Display-level flags

Each display-level key is present in each row, except `insights.displayLevel` (111 rows).

| Path | Value | SLCo | Lehi | Ada |
|---|---|---|---|---|
| `homeData.addressInfo.centroid.displayLevel` | 1 | 5,635 | 592 | 4,280 |
| `homeData.addressInfo.centroid.displayLevel` | 5 | 308 | 61 | 315 |
| `homeData.addressInfo.locationDisplayLevel` | 1 | 5,942 | 653 | 4,594 |
| `homeData.addressInfo.locationDisplayLevel` | 5 | 1 | 0 | 1 |
| `homeData.addressInfo.postalCodeDisplayLevel` | 1 | 5,943 | 653 | 4,595 |
| `homeData.addressInfo.streetlineDisplayLevel` | 1 | 5,942 | 653 | 4,595 |
| `homeData.addressInfo.streetlineDisplayLevel` | 5 | 1 | 0 | 0 |
| `homeData.addressInfo.unitNumberDisplayLevel` | 1 | 5,943 | 653 | 4,595 |
| `homeData.daysOnMarket.displayLevel` | 1 | 5,926 | 650 | 4,585 |
| `homeData.daysOnMarket.displayLevel` | 5 | 17 | 3 | 10 |
| `homeData.hoaDues.displayLevel` | 1 | 5,943 | 653 | 4,594 |
| `homeData.hoaDues.displayLevel` | 5 | 0 | 0 | 1 |
| `homeData.insights.displayLevel` | 1 | 78 | 8 | 25 |
| `homeData.listingDisplayLevel` | 1 | 5,943 | 653 | 4,594 |
| `homeData.listingDisplayLevel` | 5 | 0 | 0 | 1 |
| `homeData.lotSize.displayLevel` | 1 | 5,943 | 653 | 4,595 |
| `homeData.photosInfo.primaryPhotoDisplayLevel` | 1 | 5,943 | 653 | 4,594 |
| `homeData.photosInfo.primaryPhotoDisplayLevel` | 5 | 0 | 0 | 1 |
| `homeData.photosInfo.secondaryPhotoDisplayLevel` | 1 | 5,943 | 653 | 4,594 |
| `homeData.photosInfo.secondaryPhotoDisplayLevel` | 5 | 0 | 0 | 1 |
| `homeData.priceInfo.displayLevel` | 1 | 5,943 | 653 | 4,594 |
| `homeData.priceInfo.displayLevel` | 5 | 0 | 0 | 1 |
| `homeData.priceInfo.homePrice.displayLevel` | 1 | 5,943 | 653 | 4,594 |
| `homeData.priceInfo.homePrice.displayLevel` | 5 | 0 | 0 | 1 |
| `homeData.sqftInfo.displayLevel` | 1 | 5,943 | 653 | 4,595 |
| `homeData.yearBuilt.displayLevel` | 1 | 5,943 | 653 | 4,595 |

Relation between the display level and the value key (main survey):

| Value key | Display level 1, value present | Display level 1, value absent | Display level 5, value present | Display level 5, value absent |
|---|---|---|---|---|
| `priceInfo.amount` | 11,160 | 30 | 0 | 1 |
| `sqftInfo.amount` | 10,620 | 571 | 0 | 0 |
| `lotSize.amount` | 9,352 | 1,839 | 0 | 0 |
| `hoaDues.amount` | 6,425 | 4,765 | 0 | 1 |
| `yearBuilt.yearBuilt` | 9,395 | 1,796 | 0 | 0 |
| `daysOnMarket.daysOnMarket` | 10,755 | 406 | 0 | 30 |
| `addressInfo.centroid.centroid.latitude` | 10,507 | 0 | 684 | 0 |
| `photoUrls` (with `photosInfo.primaryPhotoDisplayLevel`) | 11,166 | 24 | 0 | 1 |

### 5.2 Code fields

The meanings are in `realtyapi-test.md` section 6 and design section 4.3. They are inferred, not documented.

| Path | Value | SLCo | Lehi | Ada |
|---|---|---|---|---|
| `homeData.addressInfo.countryCode` | 1 | 5,943 | 653 | 4,595 |
| `homeData.listingMetadata.listingType` | 1 | 5,388 | 533 | 3,733 |
| `homeData.listingMetadata.listingType` | 2 | 33 | 2 | 23 |
| `homeData.listingMetadata.listingType` | 4 | 122 | 32 | 90 |
| `homeData.listingMetadata.listingType` | 5 | 400 | 86 | 749 |
| `homeData.listingMetadata.searchStatus` | 1 | 5,163 | 529 | 3,364 |
| `homeData.listingMetadata.searchStatus` | 2 | 239 | 15 | 1 |
| `homeData.listingMetadata.searchStatus` | 8 | 17 | 3 | 9 |
| `homeData.listingMetadata.searchStatus` | 128 | 524 | 106 | 1,220 |
| `homeData.photosInfo.alternatePhotosInfo[].photoType` | 1 | 23 | 0 | 9 |
| `homeData.priceInfo.priceType` | 1 | 5,943 | 653 | 4,595 |
| `homeData.propertyType` | 1 | 25 | 2 | 15 |
| `homeData.propertyType` | 2 | 5 | 0 | 0 |
| `homeData.propertyType` | 3 | 744 | 29 | 80 |
| `homeData.propertyType` | 4 | 165 | 1 | 44 |
| `homeData.propertyType` | 5 | 46 | 0 | 4 |
| `homeData.propertyType` | 6 | 3,358 | 439 | 3,775 |
| `homeData.propertyType` | 7 | 0 | 0 | 9 |
| `homeData.propertyType` | 8 | 300 | 23 | 221 |
| `homeData.propertyType` | 10 | 184 | 1 | 105 |
| `homeData.propertyType` | 13 | 1,116 | 158 | 342 |

### 5.3 Boolean flags

Only the value `true` or `false` that occurs is shown. An absent key is not counted.

| Path | Value | SLCo | Lehi | Ada |
|---|---|---|---|---|
| `homeData.brokers.listingBrokerAndAgent.isRedfin` | true | 23 | 0 | 0 |
| `homeData.hotnessData.isHot` | true | 2 | 0 | 0 |
| `homeData.insights.hasInsight` | true | 78 | 8 | 25 |
| `homeData.isEarlyAccess` | false | 5,942 | 652 | 4,594 |
| `homeData.listingMetadata.hasVirtualTour` | true | 699 | 64 | 597 |
| `homeData.listingMetadata.isNewConstruction` | true | 979 | 277 | 2,734 |
| `homeData.listingMetadata.isRedfin` | true | 23 | 0 | 9 |
| `homeData.sashes[].isRedfin` | true | 23 | 0 | 9 |
| `homeData.showMlsId` | false | 5,943 | 653 | 4,595 |

### 5.4 Sash types

`sashes[].sashTypeId` and `sashes[].sashTypeName` (element counts). The names are Redfin labels, not listing values.

| `sashTypeId` | `sashTypeName` | SLCo | Lehi | Ada | Sold search | `r1` |
|---|---|---|---|---|---|---|
| 1 | Sold | 0 | 0 | 0 | 50 | 0 |
| 2 | Pending | 6 | 1 | 1,217 | 0 | 0 |
| 4 | Under Contract | 518 | 105 | 4 | 0 | 0 |
| 5 | Backup Offers | 239 | 15 | 0 | 0 | 0 |
| 7 | New | 45 | 1 | 34 | 0 | 7 |
| 9 | For Sale By Owner | 29 | 2 | 19 | 0 | 0 |
| 10 | Open House | 579 | 45 | 416 | 0 | 10 |
| 11 | Short Sale | 77 | 4 | 6 | 0 | 0 |
| 13 | For Sale | 17 | 0 | 7 | 0 | 0 |
| 15 | Hot Home | 2 | 0 | 0 | 0 | 0 |
| 17 | Ready to Build | 400 | 86 | 749 | 0 | 0 |
| 18 | New Construction | 412 | 136 | 1,072 | 0 | 0 |
| 20 | Coming Soon | 17 | 3 | 9 | 0 | 0 |
| 27 | Live Open House | 2 | 0 | 0 | 0 | 0 |
| 31 | 3D Walkthrough | 567 | 50 | 541 | 3 | 1 |
| 32 | Video Tour | 116 | 14 | 48 | 1 | 0 |
| 33 | 3D & Video Tour | 16 | 0 | 8 | 0 | 0 |
| 99 | FLOOR PLAN | 884 | 60 | 264 | 0 | 3 |

## 6. Sold search and small search

### 6.1 Sold search (`r4.json`, 50 rows)

The envelope is the same as section 4.1. Differences from the main survey:

- Key only in the sold search: `homeData.sashes[].lastSaleDate` (string, format `text`, in 50 of 50 elements). It is not an ISO date.
- Keys of the main survey that are absent in each sold row: `brokers.listingBrokerAndAgent.brokerPhone`, `.isRedfin`, `.redfinAgentId`, `businessMarketId`, `daysOnMarket.daysOnMarket`, `daysOnMarket.timeOnRedfin`, `hotnessData` (and `.isHot`), `insights.displayLevel`, `insights.hasInsight`, `listingMetadata.isNewConstruction`, `listingMetadata.isRedfin`, `openHouses` (and its keys), `photosInfo.alternatePhotosInfo` (and its keys), `photosInfo.posterFrameUrl`, `photosInfo.scanUrl`, `sashes[].isRedfin`, `sashes[].openHouseText`, `sashes[].timeOnRedfin`.
- 49 of 50 rows have `priceInfo.displayLevel` 5 and no `priceInfo.amount` (Utah hides sold prices). 1 row has display level 1 and a price.

| Path | Value | Rows |
|---|---|---|
| `homeData.addressInfo.centroid.displayLevel` | 1 | 49 |
| `homeData.addressInfo.centroid.displayLevel` | 5 | 1 |
| `homeData.addressInfo.locationDisplayLevel` | 1 | 50 |
| `homeData.addressInfo.postalCodeDisplayLevel` | 1 | 50 |
| `homeData.addressInfo.streetlineDisplayLevel` | 1 | 50 |
| `homeData.addressInfo.unitNumberDisplayLevel` | 1 | 50 |
| `homeData.daysOnMarket.displayLevel` | 1 | 1 |
| `homeData.daysOnMarket.displayLevel` | 5 | 49 |
| `homeData.hoaDues.displayLevel` | 1 | 1 |
| `homeData.hoaDues.displayLevel` | 5 | 49 |
| `homeData.listingDisplayLevel` | 1 | 50 |
| `homeData.listingMetadata.listingType` | 1 | 50 |
| `homeData.listingMetadata.searchStatus` | 4 | 50 |
| `homeData.lotSize.displayLevel` | 1 | 50 |
| `homeData.photosInfo.primaryPhotoDisplayLevel` | 1 | 1 |
| `homeData.photosInfo.primaryPhotoDisplayLevel` | 5 | 49 |
| `homeData.photosInfo.secondaryPhotoDisplayLevel` | 1 | 1 |
| `homeData.photosInfo.secondaryPhotoDisplayLevel` | 5 | 49 |
| `homeData.priceInfo.displayLevel` | 1 | 1 |
| `homeData.priceInfo.displayLevel` | 5 | 49 |
| `homeData.priceInfo.homePrice.displayLevel` | 1 | 1 |
| `homeData.priceInfo.homePrice.displayLevel` | 5 | 49 |
| `homeData.sqftInfo.displayLevel` | 1 | 50 |
| `homeData.yearBuilt.displayLevel` | 1 | 50 |

### 6.2 Small search (`r1.json`, 20 rows)

The envelope is the same as section 4.1. Each key of `r1.json` is in the main survey. Keys of the main survey that are absent in each `r1.json` row: `brokers.listingBrokerAndAgent.brokerPhone`, `.isRedfin`, `.redfinAgentId`, `hotnessData` (and `.isHot`), `listingMetadata.isNewConstruction`, `listingMetadata.isRedfin`, `photosInfo.alternatePhotosInfo` (and its keys), `photosInfo.posterFrameUrl`, `photosInfo.scanUrl`, `sashes[].isRedfin`.

| Path | Value | Rows |
|---|---|---|
| `homeData.addressInfo.centroid.displayLevel` | 1 | 19 |
| `homeData.addressInfo.centroid.displayLevel` | 5 | 1 |
| `homeData.addressInfo.locationDisplayLevel` | 1 | 20 |
| `homeData.addressInfo.postalCodeDisplayLevel` | 1 | 20 |
| `homeData.addressInfo.streetlineDisplayLevel` | 1 | 20 |
| `homeData.addressInfo.unitNumberDisplayLevel` | 1 | 20 |
| `homeData.daysOnMarket.displayLevel` | 1 | 20 |
| `homeData.hoaDues.displayLevel` | 1 | 20 |
| `homeData.insights.displayLevel` | 1 | 2 |
| `homeData.listingDisplayLevel` | 1 | 20 |
| `homeData.listingMetadata.listingType` | 1 | 20 |
| `homeData.listingMetadata.searchStatus` | 1 | 20 |
| `homeData.lotSize.displayLevel` | 1 | 20 |
| `homeData.photosInfo.primaryPhotoDisplayLevel` | 1 | 20 |
| `homeData.photosInfo.secondaryPhotoDisplayLevel` | 1 | 20 |
| `homeData.priceInfo.displayLevel` | 1 | 20 |
| `homeData.priceInfo.homePrice.displayLevel` | 1 | 20 |
| `homeData.sqftInfo.displayLevel` | 1 | 20 |
| `homeData.yearBuilt.displayLevel` | 1 | 20 |

## 7. Detail response (`GET /detailsbyid`)

Only one detail response exists. Thus each path has a presence of 1 of 1 responses. The "Occurrences" column counts each occurrence of the path in the response, with all array elements. A path that is absent in this response can occur in another response. The L4 and L9 models must treat each detail key as optional.

### 7.1 Envelope

| Path | JSON type |
|---|---|
| `$` | object |
| `$.status` | string |
| `$.message` | string |
| `$.details` | object |

### 7.2 Display-level flags

| Path | Value | Occurrences |
|---|---|---|
| `aboveTheFold.mainHouseInfo.marketingRemarks[].displayLevel` | 1 | 1 |
| `aboveTheFold.mainHouseInfo.openHousesDisplayLevel` | 1 | 1 |
| `aboveTheFold.mainHouseInfo.remarksDisplayLevel` | 1 | 1 |
| `aboveTheFold.mainHouseInfo.selectedAmenities[].displayLevel` | 1 | 1 |
| `amenities.superGroups[].amenityGroups[].amenityEntries[].displayLevel` | 1 | 54 |
| `avm.__root.avmInfo.displayLevel` | 1 | 1 |
| `belowTheFold.propertyHistoryInfo.events[].marketingRemarks[].displayLevel` | 1 | 12 |
| `belowTheFold.propertyHistoryInfo.events[].priceDisplayLevel` | 1 | 9 |
| `belowTheFold.propertyHistoryInfo.events[].priceDisplayLevel` | 5 | 3 |
| `belowTheFold.propertyHistoryInfo.mediaBrowserInfoBySourceId.{*}.streetView.displayLevel` | 1 | 2 |
| `belowTheFold.propertyHistoryInfo.priceEstimates.displayLevel` | 1 | 1 |
| `belowTheFold.propertyHistoryInfo.timelineDisplayLevel` | 1 | 1 |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.displayLevel` | 1 | 1 |
| `mainHouseInfoPanelInfo.mainHouseInfo.marketingRemarks[].displayLevel` | 1 | 1 |
| `mainHouseInfoPanelInfo.mainHouseInfo.mlsIdDisplayLevel` | 1 | 1 |
| `mainHouseInfoPanelInfo.mainHouseInfo.openHousesDisplayLevel` | 1 | 1 |
| `mainHouseInfoPanelInfo.mainHouseInfo.remarksDisplayLevel` | 1 | 1 |
| `mainHouseInfoPanelInfo.mainHouseInfo.selectedAmenities[].displayLevel` | 1 | 1 |
| `tourInsights.displayLevel` | 1 | 1 |
| `tourInsights.previousTourInsights[].displayLevel` | 1 | 1 |

### 7.3 Check of the design paths (design section 4.5)

| Design column | Path in `details` | Measured JSON type | Result |
|---|---|---|---|
| `description` | `aboveTheFold.mainHouseInfo.marketingRemarks[].marketingRemark` | string | Present |
| `listing_agent` | `aboveTheFold.mainHouseInfo.listingAgents[].agentInfo.agentName` | string | Present |
| `listing_office` | `aboveTheFold.mainHouseInfo.listingAgents[].brokerName` | string | Present |
| `parcel_apn` | `belowTheFold.publicRecordsInfo.basicInfo.apn` | string (`digits`) | Present |
| `stories` | `belowTheFold.publicRecordsInfo.basicInfo.numStories` | float | Present |
| `year_renovated` | `belowTheFold.publicRecordsInfo.basicInfo.yearRenovated` | int | Present |
| `tax_history` | `belowTheFold.publicRecordsInfo.allTaxInfo[]` (`rollYear` int, `taxesDue` float) | array of objects | Present |
| `insurance_estimate` | `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.homeInsuranceData.homeInsuranceYearlyEstimate` | int | Present |
| `property_tax_rate` | `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.propertyTaxRate` | float | Present |
| `schools` | `belowTheFold.schoolsInfo.servingThisHomeSchools[]` | array of objects | Present |
| `amenities` | `amenities.superGroups[].amenityGroups[].amenityEntries[]` | array of objects | Present |
| `walk_score` | `neighborhoodStats.walkScoreData` | object | Present |
| `mls_source_name` | `mainHouseInfoPanelInfo.mainHouseInfo.source.dataSourceName` | string | Present |
| `mls_disclaimer` | `belowTheFold.mlsDisclaimerInfo.mlsDislcaimerPlainText` | string | Present (the key name has the Redfin spelling "Dislcaimer") |
| `listing_event` | `belowTheFold.propertyHistoryInfo.events[]` (`eventDate` int, `eventDescription` string, `price` int, `source` string) | array of objects | Present |
| `property_type` check | `belowTheFold.publicRecordsInfo.basicInfo.propertyTypeName` | string | Present |

### 7.4 All detail paths

The tables are grouped by the first key under `details`.

#### `aboveTheFold` (101 paths)

Type of `aboveTheFold`: object.

| Path | JSON type | Occurrences | Notes |
|---|---|---|---|
| `aboveTheFold.homeViewFactsDTO` | object | 1 |  |
| `aboveTheFold.homeViewFactsDTO.favoriteCount` | int | 1 |  |
| `aboveTheFold.homeViewFactsDTO.listingDate` | string | 1 | format: iso-datetime+offset |
| `aboveTheFold.homeViewFactsDTO.propertyId` | int | 1 |  |
| `aboveTheFold.homeViewFactsDTO.totalViews` | int | 1 |  |
| `aboveTheFold.mainHouseInfo` | object | 1 |  |
| `aboveTheFold.mainHouseInfo.alwaysShowAgentAttribution` | bool | 1 |  |
| `aboveTheFold.mainHouseInfo.buyingAgents` | array | 1 | empty array in 1 of 1 |
| `aboveTheFold.mainHouseInfo.customerAgentIsPremier` | bool | 1 |  |
| `aboveTheFold.mainHouseInfo.customerAgentStatus` | int | 1 |  |
| `aboveTheFold.mainHouseInfo.doNotElevatePremierAgentCard` | bool | 1 |  |
| `aboveTheFold.mainHouseInfo.hasOfferDeadlineInEffect` | bool | 1 |  |
| `aboveTheFold.mainHouseInfo.hotnessInfo` | object | 1 |  |
| `aboveTheFold.mainHouseInfo.hotnessInfo.hotnessMessageInfoWithTourLink` | object | 1 |  |
| `aboveTheFold.mainHouseInfo.hotnessInfo.hotnessMessageInfoWithTourLink.hotnessMessageAction` | string | 1 | format: text |
| `aboveTheFold.mainHouseInfo.hotnessInfo.isHot` | bool | 1 |  |
| `aboveTheFold.mainHouseInfo.isAiChatEligible` | bool | 1 |  |
| `aboveTheFold.mainHouseInfo.isBDXEligible` | bool | 1 |  |
| `aboveTheFold.mainHouseInfo.isComingSoonListing` | bool | 1 |  |
| `aboveTheFold.mainHouseInfo.isDirectNewConstruction` | bool | 1 |  |
| `aboveTheFold.mainHouseInfo.isFMLS` | bool | 1 |  |
| `aboveTheFold.mainHouseInfo.isKeyListingEligible` | bool | 1 |  |
| `aboveTheFold.mainHouseInfo.isLikelyUnderContractOrRecentlySold` | bool | 1 |  |
| `aboveTheFold.mainHouseInfo.isNewConstruction` | bool | 1 |  |
| `aboveTheFold.mainHouseInfo.isOpendoorEligible` | bool | 1 |  |
| `aboveTheFold.mainHouseInfo.isRedesignEligible` | bool | 1 |  |
| `aboveTheFold.mainHouseInfo.isRedfinDirectSaleEligible` | bool | 1 |  |
| `aboveTheFold.mainHouseInfo.isRedfinDirectSaleListing` | bool | 1 |  |
| `aboveTheFold.mainHouseInfo.listingAgents` | array | 1 |  |
| `aboveTheFold.mainHouseInfo.listingAgents[]` | object | 1 |  |
| `aboveTheFold.mainHouseInfo.listingAgents[].agentInfo` | object | 1 | in 1 of 1 elements |
| `aboveTheFold.mainHouseInfo.listingAgents[].agentInfo.agentName` | string | 1 | format: text; in 1 of 1 elements |
| `aboveTheFold.mainHouseInfo.listingAgents[].agentInfo.isAgentNameBlank` | bool | 1 | in 1 of 1 elements |
| `aboveTheFold.mainHouseInfo.listingAgents[].agentInfo.isExternalAgent` | bool | 1 | in 1 of 1 elements |
| `aboveTheFold.mainHouseInfo.listingAgents[].agentInfo.isPartnerAgent` | bool | 1 | in 1 of 1 elements |
| `aboveTheFold.mainHouseInfo.listingAgents[].agentInfo.isRedfinAgent` | bool | 1 | in 1 of 1 elements |
| `aboveTheFold.mainHouseInfo.listingAgents[].brokerName` | string | 1 | format: text; in 1 of 1 elements |
| `aboveTheFold.mainHouseInfo.listingAgents[].isOpendoor` | bool | 1 | in 1 of 1 elements |
| `aboveTheFold.mainHouseInfo.listingId` | int | 1 |  |
| `aboveTheFold.mainHouseInfo.marketingRemarks` | array | 1 |  |
| `aboveTheFold.mainHouseInfo.marketingRemarks[]` | object | 1 |  |
| `aboveTheFold.mainHouseInfo.marketingRemarks[].displayLevel` | int | 1 | in 1 of 1 elements |
| `aboveTheFold.mainHouseInfo.marketingRemarks[].marketingRemark` | string | 1 | format: text; in 1 of 1 elements |
| `aboveTheFold.mainHouseInfo.mlsStatusDisplay` | object | 1 |  |
| `aboveTheFold.mainHouseInfo.mlsStatusDisplay.definition` | string | 1 | format: text |
| `aboveTheFold.mainHouseInfo.mlsStatusDisplay.displayValue` | string | 1 | format: text |
| `aboveTheFold.mainHouseInfo.mlsStatusDisplay.longerDefinitionToken` | string | 1 | format: text |
| `aboveTheFold.mainHouseInfo.openHousesDisplayLevel` | int | 1 |  |
| `aboveTheFold.mainHouseInfo.propertyAddress` | object | 1 |  |
| `aboveTheFold.mainHouseInfo.propertyAddress.city` | string | 1 | format: text |
| `aboveTheFold.mainHouseInfo.propertyAddress.countryCode` | string | 1 | format: text |
| `aboveTheFold.mainHouseInfo.propertyAddress.directionalPrefix` | string | 1 | format: text |
| `aboveTheFold.mainHouseInfo.propertyAddress.directionalSuffix` | string | 1 | format: empty |
| `aboveTheFold.mainHouseInfo.propertyAddress.postalCode` | string | 1 | format: digits |
| `aboveTheFold.mainHouseInfo.propertyAddress.stateOrProvinceCode` | string | 1 | format: text |
| `aboveTheFold.mainHouseInfo.propertyAddress.streetName` | string | 1 | format: text |
| `aboveTheFold.mainHouseInfo.propertyAddress.streetNumber` | string | 1 | format: digits |
| `aboveTheFold.mainHouseInfo.propertyAddress.streetType` | string | 1 | format: text |
| `aboveTheFold.mainHouseInfo.propertyAddress.unitType` | string | 1 | format: empty |
| `aboveTheFold.mainHouseInfo.propertyAddress.unitValue` | string | 1 | format: empty |
| `aboveTheFold.mainHouseInfo.propertyIsActivish` | bool | 1 |  |
| `aboveTheFold.mainHouseInfo.propertyIsPremier` | bool | 1 |  |
| `aboveTheFold.mainHouseInfo.remarksDisplayLevel` | int | 1 |  |
| `aboveTheFold.mainHouseInfo.searchStatus` | int | 1 |  |
| `aboveTheFold.mainHouseInfo.selectedAmenities` | array | 1 |  |
| `aboveTheFold.mainHouseInfo.selectedAmenities[]` | object | 11 |  |
| `aboveTheFold.mainHouseInfo.selectedAmenities[].content` | string | 11 | format: text 8, digits 3; in 11 of 11 elements |
| `aboveTheFold.mainHouseInfo.selectedAmenities[].displayLevel` | int | 1 | in 1 of 11 elements |
| `aboveTheFold.mainHouseInfo.selectedAmenities[].header` | string | 11 | format: text; in 11 of 11 elements |
| `aboveTheFold.mainHouseInfo.selectedAmenities[].url` | string | 1 | format: path; in 1 of 11 elements |
| `aboveTheFold.mainHouseInfo.showClaimHomeLink` | bool | 1 |  |
| `aboveTheFold.mainHouseInfo.showKeyListing` | bool | 1 |  |
| `aboveTheFold.mainHouseInfo.showOffMarketWarning` | bool | 1 |  |
| `aboveTheFold.mainHouseInfo.showPriceHomeLink` | bool | 1 |  |
| `aboveTheFold.mainHouseInfo.videoOpenHouses` | array | 1 | empty array in 1 of 1 |
| `aboveTheFold.mediaBrowserInfo` | object | 1 |  |
| `aboveTheFold.mediaBrowserInfo.isHot` | bool | 1 |  |
| `aboveTheFold.mediaBrowserInfo.previousListingPhotosCount` | int | 1 |  |
| `aboveTheFold.mediaBrowserInfo.scans` | array | 1 | empty array in 1 of 1 |
| `aboveTheFold.mediaBrowserInfo.videos` | array | 1 | empty array in 1 of 1 |
| `aboveTheFold.openHouseInfo` | object | 1 |  |
| `aboveTheFold.openHouseInfo.openHouseCalendarInformationMap` | object | 1 |  |
| `aboveTheFold.openHouseInfo.openHouseConfirmationIdMap` | object | 1 |  |
| `aboveTheFold.openHouseInfo.openHouseList` | array | 1 | empty array in 1 of 1 |
| `aboveTheFold.photoTags` | object | 1 |  |
| `aboveTheFold.photoTags.includedFilterTags` | object | 1 |  |
| `aboveTheFold.photoTags.includedFilterTags.All` | int | 1 |  |
| `aboveTheFold.photoTags.includedFilterTags.Bath` | int | 1 |  |
| `aboveTheFold.photoTags.includedFilterTags.Bed` | int | 1 |  |
| `aboveTheFold.photoTags.includedFilterTags.Exterior` | int | 1 |  |
| `aboveTheFold.photoTags.includedFilterTags.Kitchen` | int | 1 |  |
| `aboveTheFold.photoTags.includedFilterTags.Living` | int | 1 |  |
| `aboveTheFold.photoTags.listingId` | int | 1 |  |
| `aboveTheFold.photoTags.tagsByPhotoId` | object | 1 |  |
| `aboveTheFold.photoTags.tagsByPhotoId.{*}` | object | 19 |  |
| `aboveTheFold.photoTags.tagsByPhotoId.{*}.photoId` | int | 19 |  |
| `aboveTheFold.photoTags.tagsByPhotoId.{*}.photoUrl` | string | 19 | format: url (host: `ssl.cdn-redfin.com`) |
| `aboveTheFold.photoTags.tagsByPhotoId.{*}.tags` | array | 19 |  |
| `aboveTheFold.photoTags.tagsByPhotoId.{*}.tags[]` | string | 52 | format: text |
| `aboveTheFold.photoTags.tagsByPhotoId.{*}.thumbnailphotoUrl` | string | 19 | format: url (host: `ssl.cdn-redfin.com`) |

#### `agenInfo` (48 paths)

Type of `agenInfo`: object.

| Path | JSON type | Occurrences | Notes |
|---|---|---|---|
| `agenInfo.agent` | object | 1 |  |
| `agenInfo.agent.agent_stat_display_group` | object | 1 |  |
| `agenInfo.agent.agent_stat_display_group.statDisplayList` | array | 1 |  |
| `agenInfo.agent.agent_stat_display_group.statDisplayList[]` | object | 3 |  |
| `agenInfo.agent.agent_stat_display_group.statDisplayList[].title` | string | 3 | format: text; in 3 of 3 elements |
| `agenInfo.agent.agent_stat_display_group.statDisplayList[].value` | string | 3 | format: text 2, digits 1; in 3 of 3 elements |
| `agenInfo.agent.agent_type` | int | 1 |  |
| `agenInfo.agent.business_card_photo_url_nonsecure` | string | 1 | format: url (host: `ssl.cdn-redfin.com`) |
| `agenInfo.agent.business_card_photo_url_secure` | string | 1 | format: url (host: `ssl.cdn-redfin.com`) |
| `agenInfo.agent.business_market` | string | 1 | format: text |
| `agenInfo.agent.business_market_id` | int | 1 |  |
| `agenInfo.agent.displayName` | string | 1 | format: text |
| `agenInfo.agent.displayNamePossessive` | string | 1 | format: text |
| `agenInfo.agent.first_name` | string | 1 | format: text |
| `agenInfo.agent.id` | int | 1 |  |
| `agenInfo.agent.isActive` | bool | 1 |  |
| `agenInfo.agent.is_premier` | bool | 1 |  |
| `agenInfo.agent.large_rect_photo_url_nonsecure` | string | 1 | format: url (host: `ssl.cdn-redfin.com`) |
| `agenInfo.agent.large_rect_photo_url_secure` | string | 1 | format: url (host: `ssl.cdn-redfin.com`) |
| `agenInfo.agent.last_name` | string | 1 | format: text |
| `agenInfo.agent.loginId` | int | 1 |  |
| `agenInfo.agent.name` | string | 1 | format: text |
| `agenInfo.agent.numReviews` | int | 1 |  |
| `agenInfo.agent.past_year_deal_avg_price` | float | 1 |  |
| `agenInfo.agent.past_year_deal_count` | int | 1 |  |
| `agenInfo.agent.past_year_deal_volume` | float | 1 |  |
| `agenInfo.agent.rating` | float | 1 |  |
| `agenInfo.agent.servicing` | string | 1 | format: text |
| `agenInfo.agent.slug` | string | 1 | format: text |
| `agenInfo.agent.small_square_photo_url_nonsecure` | string | 1 | format: url (host: `ssl.cdn-redfin.com`) |
| `agenInfo.agent.small_square_photo_url_secure` | string | 1 | format: url (host: `ssl.cdn-redfin.com`) |
| `agenInfo.agent.trading_photo_url_nonsecure` | string | 1 | format: url (host: `ssl.cdn-redfin.com`) |
| `agenInfo.agent.trading_photo_url_secure` | string | 1 | format: url (host: `ssl.cdn-redfin.com`) |
| `agenInfo.agent.url` | string | 1 | format: path |
| `agenInfo.agentCardPhoto` | string | 1 | format: url (host: `ssl.cdn-redfin.com`) |
| `agenInfo.agentHeroPhoto` | string | 1 | format: url (host: `ssl.cdn-redfin.com`) |
| `agenInfo.avgResponseMinutes` | int | 1 |  |
| `agenInfo.buySellOrHybrid` | string | 1 | format: text |
| `agenInfo.city` | string | 1 | format: text |
| `agenInfo.cityCount` | int | 1 |  |
| `agenInfo.customerAgentStatus` | int | 1 |  |
| `agenInfo.estimatedSalePriceRange` | object | 1 |  |
| `agenInfo.isOnePercentListingFee` | bool | 1 |  |
| `agenInfo.numReviews` | int | 1 |  |
| `agenInfo.phoneNumber` | string | 1 | format: text |
| `agenInfo.profilePhoneNumber` | string | 1 | format: text |
| `agenInfo.showAskAnAgent` | bool | 1 |  |

#### `amenities` (24 paths)

Type of `amenities`: object.

| Path | JSON type | Occurrences | Notes |
|---|---|---|---|
| `amenities.amenitiesLocked` | bool | 1 |  |
| `amenities.isFMLS` | bool | 1 |  |
| `amenities.showGhostTown` | bool | 1 |  |
| `amenities.showListingVOW` | bool | 1 |  |
| `amenities.superGroups` | array | 1 |  |
| `amenities.superGroups[]` | object | 6 |  |
| `amenities.superGroups[].amenityGroups` | array | 6 | in 6 of 6 elements |
| `amenities.superGroups[].amenityGroups[]` | object | 15 |  |
| `amenities.superGroups[].amenityGroups[].amenityEntries` | array | 15 | in 15 of 15 elements |
| `amenities.superGroups[].amenityGroups[].amenityEntries[]` | object | 54 |  |
| `amenities.superGroups[].amenityGroups[].amenityEntries[].accessLevel` | int | 54 | in 54 of 54 elements |
| `amenities.superGroups[].amenityGroups[].amenityEntries[].amenityName` | string | 50 | format: text; in 50 of 54 elements |
| `amenities.superGroups[].amenityGroups[].amenityEntries[].amenityValues` | array | 54 | in 54 of 54 elements |
| `amenities.superGroups[].amenityGroups[].amenityEntries[].amenityValues[]` | string | 62 | format: text 48, digits 11, decimal 3 |
| `amenities.superGroups[].amenityGroups[].amenityEntries[].displayLevel` | int | 54 | in 54 of 54 elements |
| `amenities.superGroups[].amenityGroups[].amenityEntries[].referenceName` | string | 54 | format: text; in 54 of 54 elements |
| `amenities.superGroups[].amenityGroups[].groupTitle` | string | 15 | format: text; in 15 of 15 elements |
| `amenities.superGroups[].amenityGroups[].referenceName` | string | 15 | format: text; in 15 of 15 elements |
| `amenities.superGroups[].titleString` | string | 6 | format: text; in 6 of 6 elements |
| `amenities.superGroups[].types` | array | 6 | in 6 of 6 elements |
| `amenities.superGroups[].types[]` | int | 7 |  |
| `amenities.totalAmenities` | int | 1 |  |
| `amenities.userHasAccess` | bool | 1 |  |

#### `avm` (62 paths)

Type of `avm`: object.

| Path | JSON type | Occurrences | Notes |
|---|---|---|---|
| `avm.__att_names` | array | 1 |  |
| `avm.__att_names[]` | array | 10 |  |
| `avm.__att_names[][]` | string | 311 | format: text |
| `avm.__root` | object | 1 |  |
| `avm.__root.__g_id` | string | 1 | format: digits |
| `avm.__root.avmInfo` | object | 1 |  |
| `avm.__root.avmInfo.__g_id` | string | 1 | format: digits |
| `avm.__root.avmInfo.dataSources` | array | 1 | empty array in 1 of 1 |
| `avm.__root.avmInfo.displayLevel` | int | 1 |  |
| `avm.__root.avmInfo.historicalGraphEnabled` | bool | 1 |  |
| `avm.__root.avmInfo.isActivish` | bool | 1 |  |
| `avm.__root.avmInfo.isHidden` | bool | 1 |  |
| `avm.__root.avmInfo.isServiced` | bool | 1 |  |
| `avm.__root.avmInfo.isVisibilityRestricted` | bool | 1 |  |
| `avm.__root.avmInfo.lastSoldDate` | int | 1 |  |
| `avm.__root.avmInfo.listingPrice` | int | 1 |  |
| `avm.__root.avmInfo.listingTimezone` | string | 1 | format: text |
| `avm.__root.avmInfo.predictedValue` | float | 1 |  |
| `avm.__root.avmInfo.propertyId` | int | 1 |  |
| `avm.__root.comparables` | array | 1 |  |
| `avm.__root.comparables[]` | object | 6 |  |
| `avm.__root.comparables[].__atts` | array | 6 | in 6 of 6 elements |
| `avm.__root.comparables[].__atts[]` | bool 6, object 24, array 6, null 12 | 48 | empty array in 6 of 48 |
| `avm.__root.comparables[].__atts[].__atts` | array | 18 | in 18 of 24 elements |
| `avm.__root.comparables[].__atts[].__atts[]` | string 163, int 156, float 24, bool 60, object 66, null 143 | 612 | format: text 97, digits 42, empty 18, path 6 |
| `avm.__root.comparables[].__atts[].__atts[].__atts` | array | 11 | in 11 of 66 elements |
| `avm.__root.comparables[].__atts[].__atts[].__atts[]` | string 18, int 133, float 3, bool 41, object 6, null 30 | 231 | format: text |
| `avm.__root.comparables[].__atts[].__atts[].__atts[].{*}` | string | 6 | format: text; in 6 of 6 elements |
| `avm.__root.comparables[].__atts[].__atts[].__g_id` | string | 19 | format: digits 14, text 5; in 19 of 66 elements |
| `avm.__root.comparables[].__atts[].__atts[].__t_idx` | int | 11 | in 11 of 66 elements |
| `avm.__root.comparables[].__atts[].__atts[].description` | string | 1 | format: text; in 1 of 66 elements |
| `avm.__root.comparables[].__atts[].__atts[].displayName` | string | 1 | format: text; in 1 of 66 elements |
| `avm.__root.comparables[].__atts[].__atts[].id` | string | 1 | format: text; in 1 of 66 elements |
| `avm.__root.comparables[].__atts[].__atts[].isCurrentlyAvailable` | bool | 1 | in 1 of 66 elements |
| `avm.__root.comparables[].__atts[].__atts[].isEnabled` | bool | 1 | in 1 of 66 elements |
| `avm.__root.comparables[].__atts[].__atts[].name` | string | 1 | format: text; in 1 of 66 elements |
| `avm.__root.comparables[].__atts[].__atts[].shortName` | string | 1 | format: text; in 1 of 66 elements |
| `avm.__root.comparables[].__atts[].__atts[].signId` | string | 1 | format: empty; in 1 of 66 elements |
| `avm.__root.comparables[].__atts[].__atts[].status` | int | 1 | in 1 of 66 elements |
| `avm.__root.comparables[].__atts[].__atts[].supportPhoneNumber` | string | 1 | format: text; in 1 of 66 elements |
| `avm.__root.comparables[].__atts[].__atts[].supportedEntryTypes` | array | 1 | empty array in 1 of 1; in 1 of 66 elements |
| `avm.__root.comparables[].__atts[].__atts[].suspendedReason` | int | 1 | in 1 of 66 elements |
| `avm.__root.comparables[].__atts[].__atts[].timeZone` | int | 1 | in 1 of 66 elements |
| `avm.__root.comparables[].__atts[].__atts[].tld` | string | 1 | format: text; in 1 of 66 elements |
| `avm.__root.comparables[].__atts[].__atts[].{*}` | string 47, array 18 | 65 | format: text 31, digits 16; in 65 of 66 elements |
| `avm.__root.comparables[].__atts[].__atts[].{*}[]` | object | 18 |  |
| `avm.__root.comparables[].__atts[].__atts[].{*}[].__g_id` | string | 18 | format: digits; in 18 of 18 elements |
| `avm.__root.comparables[].__atts[].__atts[].{*}[].isRedfin` | bool | 18 | in 18 of 18 elements |
| `avm.__root.comparables[].__atts[].__atts[].{*}[].lastSaleDate` | string | 18 | format: text; in 18 of 18 elements |
| `avm.__root.comparables[].__atts[].__atts[].{*}[].openHouseText` | string | 18 | format: empty; in 18 of 18 elements |
| `avm.__root.comparables[].__atts[].__atts[].{*}[].sashType` | int | 18 | in 18 of 18 elements |
| `avm.__root.comparables[].__atts[].__atts[].{*}[].sashTypeColor` | string | 18 | format: text; in 18 of 18 elements |
| `avm.__root.comparables[].__atts[].__atts[].{*}[].sashTypeId` | int | 18 | in 18 of 18 elements |
| `avm.__root.comparables[].__atts[].__atts[].{*}[].sashTypeName` | string | 18 | format: text; in 18 of 18 elements |
| `avm.__root.comparables[].__atts[].__g_id` | string | 24 | format: digits; in 24 of 24 elements |
| `avm.__root.comparables[].__atts[].__t_idx` | int | 18 | in 18 of 24 elements |
| `avm.__root.comparables[].__g_id` | string | 6 | format: digits; in 6 of 6 elements |
| `avm.__root.comparables[].__t_idx` | int | 6 | in 6 of 6 elements |
| `avm.__root.comparables[].servicePolicy` | int | 6 | in 6 of 6 elements |
| `avm.__types` | array | 1 |  |
| `avm.__types[]` | string | 10 | format: text |

#### `belowTheFold` (664 paths)

Type of `belowTheFold`: object.

| Path | JSON type | Occurrences | Notes |
|---|---|---|---|
| `belowTheFold.mlsDisclaimerInfo` | object | 1 |  |
| `belowTheFold.mlsDisclaimerInfo.lastUpdatedString` | string | 1 | format: text |
| `belowTheFold.mlsDisclaimerInfo.listingAgentName` | string | 1 | format: text |
| `belowTheFold.mlsDisclaimerInfo.listingAgentNumber` | string | 1 | format: text |
| `belowTheFold.mlsDisclaimerInfo.listingBrokerName` | string | 1 | format: text |
| `belowTheFold.mlsDisclaimerInfo.listingBrokerNumber` | string | 1 | format: text |
| `belowTheFold.mlsDisclaimerInfo.mlsDisclaimer` | string | 1 | format: text |
| `belowTheFold.mlsDisclaimerInfo.mlsDislcaimerPlainText` | string | 1 | format: text |
| `belowTheFold.mlsDisclaimerInfo.showDisclaimerInFooter` | bool | 1 |  |
| `belowTheFold.mlsDisclaimerInfo.showDisclaimerWithMlsInfo` | bool | 1 |  |
| `belowTheFold.propertyHistoryInfo` | object | 1 |  |
| `belowTheFold.propertyHistoryInfo.addressInfo` | object | 1 |  |
| `belowTheFold.propertyHistoryInfo.addressInfo.city` | string | 1 | format: text |
| `belowTheFold.propertyHistoryInfo.addressInfo.countryCode` | string | 1 | format: text |
| `belowTheFold.propertyHistoryInfo.addressInfo.isFMLS` | bool | 1 |  |
| `belowTheFold.propertyHistoryInfo.addressInfo.state` | string | 1 | format: text |
| `belowTheFold.propertyHistoryInfo.addressInfo.street` | string | 1 | format: text |
| `belowTheFold.propertyHistoryInfo.addressInfo.zip` | string | 1 | format: digits |
| `belowTheFold.propertyHistoryInfo.canSeeListing` | bool | 1 |  |
| `belowTheFold.propertyHistoryInfo.dataSourceId` | int | 1 |  |
| `belowTheFold.propertyHistoryInfo.definitions` | array | 1 |  |
| `belowTheFold.propertyHistoryInfo.definitions[]` | object | 1 |  |
| `belowTheFold.propertyHistoryInfo.definitions[].brief` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.propertyHistoryInfo.definitions[].link` | string | 1 | format: path; in 1 of 1 elements |
| `belowTheFold.propertyHistoryInfo.definitions[].slug` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.propertyHistoryInfo.definitions[].term` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.propertyHistoryInfo.displayTimeZone` | string | 1 | format: text |
| `belowTheFold.propertyHistoryInfo.events` | array | 1 |  |
| `belowTheFold.propertyHistoryInfo.events[]` | object | 26 |  |
| `belowTheFold.propertyHistoryInfo.events[].dataSourceDisplay` | object | 26 | in 26 of 26 elements |
| `belowTheFold.propertyHistoryInfo.events[].dataSourceDisplay.dataSourceDescription` | string | 20 | format: text; in 20 of 26 elements |
| `belowTheFold.propertyHistoryInfo.events[].dataSourceDisplay.dataSourceId` | int | 20 | in 20 of 26 elements |
| `belowTheFold.propertyHistoryInfo.events[].dataSourceDisplay.dataSourceName` | string | 20 | format: text; in 20 of 26 elements |
| `belowTheFold.propertyHistoryInfo.events[].dataSourceDisplay.shouldShowLargerLogo` | bool | 26 | in 26 of 26 elements |
| `belowTheFold.propertyHistoryInfo.events[].eventDate` | int | 26 | in 26 of 26 elements |
| `belowTheFold.propertyHistoryInfo.events[].eventDateString` | string | 3 | format: text; in 3 of 26 elements |
| `belowTheFold.propertyHistoryInfo.events[].eventDescription` | string | 26 | format: text; in 26 of 26 elements |
| `belowTheFold.propertyHistoryInfo.events[].eventSubDescription` | string | 6 | format: text; in 6 of 26 elements |
| `belowTheFold.propertyHistoryInfo.events[].historyEventType` | int | 26 | in 26 of 26 elements |
| `belowTheFold.propertyHistoryInfo.events[].isEventAdminOnly` | bool | 26 | in 26 of 26 elements |
| `belowTheFold.propertyHistoryInfo.events[].isPriceAdminOnly` | bool | 12 | in 12 of 26 elements |
| `belowTheFold.propertyHistoryInfo.events[].marketingRemarks` | array | 12 | in 12 of 26 elements |
| `belowTheFold.propertyHistoryInfo.events[].marketingRemarks[]` | object | 12 |  |
| `belowTheFold.propertyHistoryInfo.events[].marketingRemarks[].displayLevel` | int | 12 | in 12 of 12 elements |
| `belowTheFold.propertyHistoryInfo.events[].marketingRemarks[].marketingRemark` | string | 12 | format: text; in 12 of 12 elements |
| `belowTheFold.propertyHistoryInfo.events[].mlsDescription` | string | 9 | format: text; in 9 of 26 elements |
| `belowTheFold.propertyHistoryInfo.events[].price` | int | 9 | in 9 of 26 elements |
| `belowTheFold.propertyHistoryInfo.events[].priceDisplayLevel` | int | 12 | in 12 of 26 elements |
| `belowTheFold.propertyHistoryInfo.events[].source` | string | 26 | format: text; in 26 of 26 elements |
| `belowTheFold.propertyHistoryInfo.events[].sourceId` | string | 20 | format: digits; in 20 of 26 elements |
| `belowTheFold.propertyHistoryInfo.hasAdminContent` | bool | 1 |  |
| `belowTheFold.propertyHistoryInfo.hasLoginContent` | bool | 1 |  |
| `belowTheFold.propertyHistoryInfo.hasPropertyHistory` | bool | 1 |  |
| `belowTheFold.propertyHistoryInfo.historyHasHiddenRows` | bool | 1 |  |
| `belowTheFold.propertyHistoryInfo.isAdminOnlyView` | bool | 1 |  |
| `belowTheFold.propertyHistoryInfo.isFMLS` | bool | 1 |  |
| `belowTheFold.propertyHistoryInfo.isHistoryStillGrowing` | bool | 1 |  |
| `belowTheFold.propertyHistoryInfo.listingIsNull` | bool | 1 |  |
| `belowTheFold.propertyHistoryInfo.mediaBrowserInfoBySourceId` | object | 1 |  |
| `belowTheFold.propertyHistoryInfo.mediaBrowserInfoBySourceId.{*}` | object | 2 |  |
| `belowTheFold.propertyHistoryInfo.mediaBrowserInfoBySourceId.{*}.altTextForImage` | string | 2 | format: text |
| `belowTheFold.propertyHistoryInfo.mediaBrowserInfoBySourceId.{*}.assembledAddress` | string | 2 | format: text |
| `belowTheFold.propertyHistoryInfo.mediaBrowserInfoBySourceId.{*}.displayType` | int | 2 |  |
| `belowTheFold.propertyHistoryInfo.mediaBrowserInfoBySourceId.{*}.isHot` | bool | 2 |  |
| `belowTheFold.propertyHistoryInfo.mediaBrowserInfoBySourceId.{*}.photos` | array | 2 | empty array in 2 of 2 |
| `belowTheFold.propertyHistoryInfo.mediaBrowserInfoBySourceId.{*}.previousListingPhotosCount` | int | 2 |  |
| `belowTheFold.propertyHistoryInfo.mediaBrowserInfoBySourceId.{*}.scans` | array | 2 | empty array in 2 of 2 |
| `belowTheFold.propertyHistoryInfo.mediaBrowserInfoBySourceId.{*}.streetView` | object | 2 |  |
| `belowTheFold.propertyHistoryInfo.mediaBrowserInfoBySourceId.{*}.streetView.dataSourceId` | int | 2 |  |
| `belowTheFold.propertyHistoryInfo.mediaBrowserInfoBySourceId.{*}.streetView.displayLevel` | int | 2 |  |
| `belowTheFold.propertyHistoryInfo.mediaBrowserInfoBySourceId.{*}.streetView.latLong` | object | 2 |  |
| `belowTheFold.propertyHistoryInfo.mediaBrowserInfoBySourceId.{*}.streetView.latLong.latitude` | float | 2 |  |
| `belowTheFold.propertyHistoryInfo.mediaBrowserInfoBySourceId.{*}.streetView.latLong.longitude` | float | 2 |  |
| `belowTheFold.propertyHistoryInfo.mediaBrowserInfoBySourceId.{*}.streetView.streetViewAvailable` | bool | 2 |  |
| `belowTheFold.propertyHistoryInfo.mediaBrowserInfoBySourceId.{*}.streetView.streetViewUrl` | string | 2 | format: url (host: `maps.googleapis.com`) |
| `belowTheFold.propertyHistoryInfo.priceEstimates` | object | 1 |  |
| `belowTheFold.propertyHistoryInfo.priceEstimates.displayLevel` | int | 1 |  |
| `belowTheFold.propertyHistoryInfo.priceEstimates.priceHomeUrl` | string | 1 | format: path |
| `belowTheFold.propertyHistoryInfo.sectionPreviewText` | string | 1 | format: text |
| `belowTheFold.propertyHistoryInfo.showLogoInLists` | bool | 1 |  |
| `belowTheFold.propertyHistoryInfo.timelineDisplayLevel` | int | 1 |  |
| `belowTheFold.publicRecordsInfo` | object | 1 |  |
| `belowTheFold.publicRecordsInfo.addressInfo` | object | 1 |  |
| `belowTheFold.publicRecordsInfo.addressInfo.city` | string | 1 | format: text |
| `belowTheFold.publicRecordsInfo.addressInfo.countryCode` | string | 1 | format: text |
| `belowTheFold.publicRecordsInfo.addressInfo.isFMLS` | bool | 1 |  |
| `belowTheFold.publicRecordsInfo.addressInfo.state` | string | 1 | format: text |
| `belowTheFold.publicRecordsInfo.addressInfo.street` | string | 1 | format: text |
| `belowTheFold.publicRecordsInfo.addressInfo.zip` | string | 1 | format: digits |
| `belowTheFold.publicRecordsInfo.allTaxInfo` | array | 1 |  |
| `belowTheFold.publicRecordsInfo.allTaxInfo[]` | object | 11 |  |
| `belowTheFold.publicRecordsInfo.allTaxInfo[].rollYear` | int | 11 | in 11 of 11 elements |
| `belowTheFold.publicRecordsInfo.allTaxInfo[].taxableImprovementValue` | int | 3 | in 3 of 11 elements |
| `belowTheFold.publicRecordsInfo.allTaxInfo[].taxableLandValue` | int | 3 | in 3 of 11 elements |
| `belowTheFold.publicRecordsInfo.allTaxInfo[].taxesDue` | float | 11 | in 11 of 11 elements |
| `belowTheFold.publicRecordsInfo.basicInfo` | object | 1 |  |
| `belowTheFold.publicRecordsInfo.basicInfo.apn` | string | 1 | format: digits |
| `belowTheFold.publicRecordsInfo.basicInfo.baths` | float | 1 |  |
| `belowTheFold.publicRecordsInfo.basicInfo.beds` | int | 1 |  |
| `belowTheFold.publicRecordsInfo.basicInfo.displayTimeZone` | string | 1 | format: text |
| `belowTheFold.publicRecordsInfo.basicInfo.lotSqFt` | int | 1 |  |
| `belowTheFold.publicRecordsInfo.basicInfo.numStories` | float | 1 |  |
| `belowTheFold.publicRecordsInfo.basicInfo.propertyLastUpdatedDate` | int | 1 |  |
| `belowTheFold.publicRecordsInfo.basicInfo.propertyTypeName` | string | 1 | format: text |
| `belowTheFold.publicRecordsInfo.basicInfo.sqFtFinished` | int | 1 |  |
| `belowTheFold.publicRecordsInfo.basicInfo.totalSqFt` | int | 1 |  |
| `belowTheFold.publicRecordsInfo.basicInfo.yearBuilt` | int | 1 |  |
| `belowTheFold.publicRecordsInfo.basicInfo.yearRenovated` | int | 1 |  |
| `belowTheFold.publicRecordsInfo.countyIsActive` | bool | 1 |  |
| `belowTheFold.publicRecordsInfo.countyName` | string | 1 | format: text |
| `belowTheFold.publicRecordsInfo.countyUrl` | string | 1 | format: path |
| `belowTheFold.publicRecordsInfo.latestListingInfo` | object | 1 |  |
| `belowTheFold.publicRecordsInfo.latestListingInfo.baths` | float | 1 |  |
| `belowTheFold.publicRecordsInfo.latestListingInfo.beds` | int | 1 |  |
| `belowTheFold.publicRecordsInfo.latestListingInfo.lotSqFt` | int | 1 |  |
| `belowTheFold.publicRecordsInfo.latestListingInfo.numStories` | float | 1 |  |
| `belowTheFold.publicRecordsInfo.latestListingInfo.propertyTypeName` | string | 1 | format: text |
| `belowTheFold.publicRecordsInfo.latestListingInfo.totalSqFt` | int | 1 |  |
| `belowTheFold.publicRecordsInfo.latestListingInfo.yearBuilt` | int | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo` | object | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.baseMortgageRatesPageURL` | string | 1 | format: path |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.countyId` | int | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.countyName` | string | 1 | format: text |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.creditScore` | int | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.dataSourceId` | int | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.displayLevel` | int | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.downPaymentPercentage` | float | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.homeInsuranceData` | object | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.homeInsuranceData.countyName` | string | 1 | format: text |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.homeInsuranceData.hasPrivatePool` | bool | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.homeInsuranceData.homeInsuranceYearlyEstimate` | int | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.homeInsuranceData.yearBuilt` | int | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.homeInsuranceRate` | float | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.isCoop` | bool | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.listingPrice` | int | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.loanType` | int | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.mortgageConformingLoanInfo` | object | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.mortgageConformingLoanInfo.fourUnitLimit` | int | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.mortgageConformingLoanInfo.oneUnitLimit` | int | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.mortgageConformingLoanInfo.threeUnitLimit` | int | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.mortgageConformingLoanInfo.twoUnitLimit` | int | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.mortgageInsuranceRate` | float | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.mortgageRateInfo` | object | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.mortgageRateInfo.fhaThirtyYearFixed` | float | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.mortgageRateInfo.fifteenYearFixed` | float | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.mortgageRateInfo.isFromBankrate` | bool | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.mortgageRateInfo.thirtyYearFixed` | float | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.mortgageRateInfo.thirtyYearFixedJumbo` | float | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.mortgageRateInfo.twentyYearFixed` | float | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.mortgageRateInfo.vaThirtyYearFixed` | float | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.mortgageRatesPageLinkText` | string | 1 | format: text |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.propertyTaxRate` | float | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.stateId` | int | 1 |  |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.stateName` | string | 1 | format: text |
| `belowTheFold.publicRecordsInfo.mortgageCalculatorInfo.zipCode` | string | 1 | format: digits |
| `belowTheFold.publicRecordsInfo.sectionPreviewText` | string | 1 | format: text |
| `belowTheFold.publicRecordsInfo.taxInfo` | object | 1 |  |
| `belowTheFold.publicRecordsInfo.taxInfo.rollYear` | int | 1 |  |
| `belowTheFold.publicRecordsInfo.taxInfo.taxesDue` | float | 1 |  |
| `belowTheFold.schoolsAndDistrictsInfo` | object | 1 |  |
| `belowTheFold.schoolsAndDistrictsInfo.districtsServingThisHome` | array | 1 |  |
| `belowTheFold.schoolsAndDistrictsInfo.districtsServingThisHome[]` | object | 1 |  |
| `belowTheFold.schoolsAndDistrictsInfo.districtsServingThisHome[].districtId` | int | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsAndDistrictsInfo.districtsServingThisHome[].districtName` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.schoolsAndDistrictsInfo.districtsServingThisHome[].districtUrl` | string | 1 | format: url (host: other host); in 1 of 1 elements |
| `belowTheFold.schoolsAndDistrictsInfo.districtsServingThisHome[].elementaryChoiceSchoolsInDistrict` | array | 1 | empty array in 1 of 1; in 1 of 1 elements |
| `belowTheFold.schoolsAndDistrictsInfo.districtsServingThisHome[].hasChoiceSchools` | bool | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsAndDistrictsInfo.districtsServingThisHome[].highChoiceSchoolsInDistrict` | array | 1 | empty array in 1 of 1; in 1 of 1 elements |
| `belowTheFold.schoolsAndDistrictsInfo.districtsServingThisHome[].middleChoiceSchoolsInDistrict` | array | 1 | empty array in 1 of 1; in 1 of 1 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools` | array | 1 |  |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[]` | object | 5 |  |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].distanceInMiles` | string | 5 | format: decimal; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].elementary` | bool | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].fullAddress` | string | 5 | format: text; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].gradeRanges` | string | 5 | format: text; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].greatSchoolOverviewUrl` | string | 5 | format: url (host: `www.greatschools.org`); in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].greatSchoolsRating` | int | 2 | in 2 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].greatschoolParentReviewsUrl` | string | 5 | format: url (host: `www.greatschools.org`); in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].hasMultipleCatchmentAreas` | bool | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].high` | bool | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].id` | int | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].institutionType` | string | 5 | format: text; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].lastUpdatedDate` | string | 5 | format: text; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].middle` | bool | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].name` | string | 5 | format: text; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].numReviews` | int | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].numberOfStudents` | int | 4 | in 4 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].parentRating` | int | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolDistrict` | object | 2 | in 2 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolDistrict.address` | string | 2 | format: text; in 2 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolDistrict.city` | string | 2 | format: text; in 2 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolDistrict.districtName` | string | 2 | format: text; in 2 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolDistrict.greatschoolDistrictOverviewUrl` | string | 2 | format: url (host: `www.greatschools.org`); in 2 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolDistrict.id` | int | 2 | in 2 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolDistrict.latitude` | float | 2 | in 2 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolDistrict.longitude` | float | 2 | in 2 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolDistrict.stateCode` | string | 2 | format: text; in 2 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolDistrict.websiteUrl` | string | 2 | format: url (host: other host); in 2 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolDistrict.zip` | string | 2 | format: digits; in 2 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolGranularRatings` | array | 5 | empty array in 3 of 5; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolGranularRatings[]` | object | 7 |  |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolGranularRatings[].dataSourceId` | int | 7 | in 7 of 7 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolGranularRatings[].schoolGranularRatingCopyText` | string | 7 | format: text; in 7 of 7 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolGranularRatings[].schoolGranularRatingType` | string | 7 | format: text; in 7 of 7 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolGranularRatings[].schoolGranularRatingValue` | string | 7 | format: digits; in 7 of 7 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolGranularRatings[].schoolGranularRatingsDescription` | string | 7 | format: text; in 7 of 7 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolGranularRatings[].schoolId` | int | 7 | in 7 of 7 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolReviews` | array | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolReviews[]` | object | 24 |  |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolReviews[].datePosted` | string | 24 | format: text; in 24 of 24 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolReviews[].institutionGreatschoolId` | int | 24 | in 24 of 24 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolReviews[].lastUpdatedDate` | string | 24 | format: text; in 24 of 24 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolReviews[].maponicsId` | int | 24 | in 24 of 24 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolReviews[].review` | string | 24 | format: text; in 24 of 24 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolReviews[].reviewedBy` | string | 24 | format: text; in 24 of 24 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolReviews[].reviewerRating` | int | 24 | in 24 of 24 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolReviews[].schoolId` | int | 24 | in 24 of 24 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolReviews[].url` | string | 24 | format: url (host: `www.greatschools.org`); in 24 of 24 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].schoolUrl` | string | 5 | format: path; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].searchUrl` | string | 5 | format: path; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].servesHome` | bool | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].studentToTeacherRatio` | int | 2 | in 2 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.elementarySchools[].websiteUrl` | string | 4 | format: url (host: other host); in 4 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.hasChoiceDistricts` | bool | 1 |  |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools` | array | 1 |  |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[]` | object | 5 |  |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].distanceInMiles` | string | 5 | format: decimal; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].elementary` | bool | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].fullAddress` | string | 5 | format: text; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].gradeRanges` | string | 5 | format: text; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].greatSchoolOverviewUrl` | string | 5 | format: url (host: `www.greatschools.org`); in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].greatSchoolsRating` | int | 3 | in 3 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].greatschoolParentReviewsUrl` | string | 5 | format: url (host: `www.greatschools.org`); in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].hasMultipleCatchmentAreas` | bool | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].high` | bool | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].id` | int | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].institutionType` | string | 5 | format: text; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].lastUpdatedDate` | string | 5 | format: text; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].middle` | bool | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].name` | string | 5 | format: text; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].numReviews` | int | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].numberOfStudents` | int | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].parentRating` | int | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolDistrict` | object | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolDistrict.address` | string | 5 | format: text; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolDistrict.city` | string | 5 | format: text; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolDistrict.districtName` | string | 5 | format: text; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolDistrict.greatschoolDistrictOverviewUrl` | string | 5 | format: url (host: `www.greatschools.org`); in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolDistrict.id` | int | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolDistrict.latitude` | float | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolDistrict.longitude` | float | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolDistrict.stateCode` | string | 5 | format: text; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolDistrict.websiteUrl` | string | 5 | format: url (host: other host); in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolDistrict.zip` | string | 5 | format: digits; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolGranularRatings` | array | 5 | empty array in 1 of 5; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolGranularRatings[]` | object | 13 |  |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolGranularRatings[].dataSourceId` | int | 13 | in 13 of 13 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolGranularRatings[].schoolGranularRatingCopyText` | string | 13 | format: text; in 13 of 13 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolGranularRatings[].schoolGranularRatingType` | string | 13 | format: text; in 13 of 13 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolGranularRatings[].schoolGranularRatingValue` | string | 13 | format: digits; in 13 of 13 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolGranularRatings[].schoolGranularRatingsDescription` | string | 13 | format: text; in 13 of 13 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolGranularRatings[].schoolId` | int | 13 | in 13 of 13 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolReviews` | array | 5 | empty array in 2 of 5; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolReviews[]` | object | 13 |  |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolReviews[].datePosted` | string | 13 | format: text; in 13 of 13 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolReviews[].institutionGreatschoolId` | int | 13 | in 13 of 13 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolReviews[].lastUpdatedDate` | string | 13 | format: text; in 13 of 13 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolReviews[].maponicsId` | int | 13 | in 13 of 13 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolReviews[].review` | string | 13 | format: text; in 13 of 13 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolReviews[].reviewedBy` | string | 13 | format: text; in 13 of 13 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolReviews[].reviewerRating` | int | 13 | in 13 of 13 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolReviews[].schoolId` | int | 13 | in 13 of 13 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolReviews[].url` | string | 13 | format: url (host: `www.greatschools.org`); in 13 of 13 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].schoolUrl` | string | 5 | format: path; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].searchUrl` | string | 5 | format: path; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].servesHome` | bool | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].studentToTeacherRatio` | int | 3 | in 3 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.highSchools[].websiteUrl` | string | 4 | format: url (host: other host); in 4 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools` | array | 1 |  |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[]` | object | 5 |  |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].distanceInMiles` | string | 5 | format: decimal; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].elementary` | bool | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].fullAddress` | string | 5 | format: text; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].gradeRanges` | string | 5 | format: text; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].greatSchoolOverviewUrl` | string | 5 | format: url (host: `www.greatschools.org`); in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].greatSchoolsRating` | int | 1 | in 1 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].greatschoolParentReviewsUrl` | string | 5 | format: url (host: `www.greatschools.org`); in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].hasMultipleCatchmentAreas` | bool | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].high` | bool | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].id` | int | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].institutionType` | string | 5 | format: text; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].lastUpdatedDate` | string | 5 | format: text; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].middle` | bool | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].name` | string | 5 | format: text; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].numReviews` | int | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].numberOfStudents` | int | 4 | in 4 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].parentRating` | int | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolDistrict` | object | 2 | in 2 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolDistrict.address` | string | 2 | format: text; in 2 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolDistrict.city` | string | 2 | format: text; in 2 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolDistrict.districtName` | string | 2 | format: text; in 2 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolDistrict.greatschoolDistrictOverviewUrl` | string | 2 | format: url (host: `www.greatschools.org`); in 2 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolDistrict.id` | int | 2 | in 2 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolDistrict.latitude` | float | 2 | in 2 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolDistrict.longitude` | float | 2 | in 2 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolDistrict.stateCode` | string | 2 | format: text; in 2 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolDistrict.websiteUrl` | string | 2 | format: url (host: other host); in 2 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolDistrict.zip` | string | 2 | format: digits; in 2 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolGranularRatings` | array | 5 | empty array in 3 of 5; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolGranularRatings[]` | object | 5 |  |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolGranularRatings[].dataSourceId` | int | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolGranularRatings[].schoolGranularRatingCopyText` | string | 5 | format: text; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolGranularRatings[].schoolGranularRatingType` | string | 5 | format: text; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolGranularRatings[].schoolGranularRatingValue` | string | 5 | format: digits; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolGranularRatings[].schoolGranularRatingsDescription` | string | 5 | format: text; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolGranularRatings[].schoolId` | int | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolReviews` | array | 5 | empty array in 1 of 5; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolReviews[]` | object | 17 |  |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolReviews[].datePosted` | string | 17 | format: text; in 17 of 17 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolReviews[].institutionGreatschoolId` | int | 17 | in 17 of 17 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolReviews[].lastUpdatedDate` | string | 17 | format: text; in 17 of 17 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolReviews[].maponicsId` | int | 17 | in 17 of 17 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolReviews[].review` | string | 17 | format: text; in 17 of 17 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolReviews[].reviewedBy` | string | 17 | format: text; in 17 of 17 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolReviews[].reviewerRating` | int | 17 | in 17 of 17 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolReviews[].schoolId` | int | 17 | in 17 of 17 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolReviews[].url` | string | 17 | format: url (host: `www.greatschools.org`); in 17 of 17 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].schoolUrl` | string | 5 | format: path; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].searchUrl` | string | 5 | format: path; in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].servesHome` | bool | 5 | in 5 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].studentToTeacherRatio` | int | 1 | in 1 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.middleSchools[].websiteUrl` | string | 4 | format: url (host: other host); in 4 of 5 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP` | array | 1 |  |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[]` | object | 3 |  |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].distanceInMiles` | string | 3 | format: decimal; in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].elementary` | bool | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].fullAddress` | string | 3 | format: text; in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].gradeRanges` | string | 3 | format: text; in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].greatSchoolOverviewUrl` | string | 3 | format: url (host: `www.greatschools.org`); in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].greatSchoolsRating` | int | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].greatschoolParentReviewsUrl` | string | 3 | format: url (host: `www.greatschools.org`); in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].hasMultipleCatchmentAreas` | bool | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].high` | bool | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].id` | int | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].institutionType` | string | 3 | format: text; in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].lastUpdatedDate` | string | 3 | format: text; in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].middle` | bool | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].name` | string | 3 | format: text; in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].numReviews` | int | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].numberOfStudents` | int | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].parentRating` | int | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolDistrict` | object | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolDistrict.address` | string | 3 | format: text; in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolDistrict.city` | string | 3 | format: text; in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolDistrict.districtName` | string | 3 | format: text; in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolDistrict.greatschoolDistrictOverviewUrl` | string | 3 | format: url (host: `www.greatschools.org`); in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolDistrict.id` | int | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolDistrict.latitude` | float | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolDistrict.longitude` | float | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolDistrict.stateCode` | string | 3 | format: text; in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolDistrict.websiteUrl` | string | 3 | format: url (host: other host); in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolDistrict.zip` | string | 3 | format: digits; in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolGranularRatings` | array | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolGranularRatings[]` | object | 11 |  |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolGranularRatings[].dataSourceId` | int | 11 | in 11 of 11 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolGranularRatings[].schoolGranularRatingCopyText` | string | 11 | format: text; in 11 of 11 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolGranularRatings[].schoolGranularRatingType` | string | 11 | format: text; in 11 of 11 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolGranularRatings[].schoolGranularRatingValue` | string | 11 | format: digits; in 11 of 11 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolGranularRatings[].schoolGranularRatingsDescription` | string | 11 | format: text; in 11 of 11 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolGranularRatings[].schoolId` | int | 11 | in 11 of 11 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolReviews` | array | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolReviews[]` | object | 20 |  |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolReviews[].datePosted` | string | 20 | format: text; in 20 of 20 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolReviews[].institutionGreatschoolId` | int | 20 | in 20 of 20 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolReviews[].lastUpdatedDate` | string | 20 | format: text; in 20 of 20 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolReviews[].maponicsId` | int | 20 | in 20 of 20 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolReviews[].review` | string | 20 | format: text; in 20 of 20 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolReviews[].reviewedBy` | string | 20 | format: text; in 20 of 20 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolReviews[].reviewerRating` | int | 20 | in 20 of 20 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolReviews[].schoolId` | int | 20 | in 20 of 20 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolReviews[].url` | string | 20 | format: url (host: `www.greatschools.org`); in 20 of 20 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].schoolUrl` | string | 3 | format: path; in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].searchUrl` | string | 3 | format: path; in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].servesHome` | bool | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].studentToTeacherRatio` | int | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.schoolsToShowOnDP[].websiteUrl` | string | 3 | format: url (host: other host); in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.sectionPreviewText` | string | 1 | format: text |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools` | array | 1 |  |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[]` | object | 3 |  |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].distanceInMiles` | string | 3 | format: decimal; in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].elementary` | bool | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].fullAddress` | string | 3 | format: text; in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].gradeRanges` | string | 3 | format: text; in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].greatSchoolOverviewUrl` | string | 3 | format: url (host: `www.greatschools.org`); in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].greatSchoolsRating` | int | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].greatschoolParentReviewsUrl` | string | 3 | format: url (host: `www.greatschools.org`); in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].hasMultipleCatchmentAreas` | bool | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].high` | bool | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].id` | int | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].institutionType` | string | 3 | format: text; in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].lastUpdatedDate` | string | 3 | format: text; in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].middle` | bool | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].name` | string | 3 | format: text; in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].numReviews` | int | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].numberOfStudents` | int | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].parentRating` | int | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolDistrict` | object | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolDistrict.address` | string | 3 | format: text; in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolDistrict.city` | string | 3 | format: text; in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolDistrict.districtName` | string | 3 | format: text; in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolDistrict.greatschoolDistrictOverviewUrl` | string | 3 | format: url (host: `www.greatschools.org`); in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolDistrict.id` | int | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolDistrict.latitude` | float | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolDistrict.longitude` | float | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolDistrict.stateCode` | string | 3 | format: text; in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolDistrict.websiteUrl` | string | 3 | format: url (host: other host); in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolDistrict.zip` | string | 3 | format: digits; in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolGranularRatings` | array | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolGranularRatings[]` | object | 11 |  |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolGranularRatings[].dataSourceId` | int | 11 | in 11 of 11 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolGranularRatings[].schoolGranularRatingCopyText` | string | 11 | format: text; in 11 of 11 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolGranularRatings[].schoolGranularRatingType` | string | 11 | format: text; in 11 of 11 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolGranularRatings[].schoolGranularRatingValue` | string | 11 | format: digits; in 11 of 11 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolGranularRatings[].schoolGranularRatingsDescription` | string | 11 | format: text; in 11 of 11 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolGranularRatings[].schoolId` | int | 11 | in 11 of 11 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolReviews` | array | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolReviews[]` | object | 20 |  |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolReviews[].datePosted` | string | 20 | format: text; in 20 of 20 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolReviews[].institutionGreatschoolId` | int | 20 | in 20 of 20 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolReviews[].lastUpdatedDate` | string | 20 | format: text; in 20 of 20 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolReviews[].maponicsId` | int | 20 | in 20 of 20 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolReviews[].review` | string | 20 | format: text; in 20 of 20 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolReviews[].reviewedBy` | string | 20 | format: text; in 20 of 20 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolReviews[].reviewerRating` | int | 20 | in 20 of 20 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolReviews[].schoolId` | int | 20 | in 20 of 20 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolReviews[].url` | string | 20 | format: url (host: `www.greatschools.org`); in 20 of 20 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].schoolUrl` | string | 3 | format: path; in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].searchUrl` | string | 3 | format: path; in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].servesHome` | bool | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].studentToTeacherRatio` | int | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.servingThisHomeSchools[].websiteUrl` | string | 3 | format: url (host: other host); in 3 of 3 elements |
| `belowTheFold.schoolsAndDistrictsInfo.shouldHideSection` | bool | 1 |  |
| `belowTheFold.schoolsAndDistrictsInfo.totalSchoolsServiced` | int | 1 |  |
| `belowTheFold.schoolsInfo` | object | 1 |  |
| `belowTheFold.schoolsInfo.elementarySchools` | array | 1 |  |
| `belowTheFold.schoolsInfo.elementarySchools[]` | object | 1 |  |
| `belowTheFold.schoolsInfo.elementarySchools[].distanceInMiles` | string | 1 | format: decimal; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].elementary` | bool | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].fullAddress` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].gradeRanges` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].greatSchoolOverviewUrl` | string | 1 | format: url (host: `www.greatschools.org`); in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].greatSchoolsRating` | int | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].greatschoolParentReviewsUrl` | string | 1 | format: url (host: `www.greatschools.org`); in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].hasMultipleCatchmentAreas` | bool | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].high` | bool | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].id` | int | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].institutionType` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].lastUpdatedDate` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].middle` | bool | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].name` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].numReviews` | int | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].numberOfStudents` | int | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].parentRating` | int | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolDistrict` | object | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolDistrict.address` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolDistrict.city` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolDistrict.districtName` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolDistrict.greatschoolDistrictOverviewUrl` | string | 1 | format: url (host: `www.greatschools.org`); in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolDistrict.id` | int | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolDistrict.latitude` | float | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolDistrict.longitude` | float | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolDistrict.stateCode` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolDistrict.websiteUrl` | string | 1 | format: url (host: other host); in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolDistrict.zip` | string | 1 | format: digits; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolGranularRatings` | array | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolGranularRatings[]` | object | 4 |  |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolGranularRatings[].dataSourceId` | int | 4 | in 4 of 4 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolGranularRatings[].schoolGranularRatingCopyText` | string | 4 | format: text; in 4 of 4 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolGranularRatings[].schoolGranularRatingType` | string | 4 | format: text; in 4 of 4 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolGranularRatings[].schoolGranularRatingValue` | string | 4 | format: digits; in 4 of 4 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolGranularRatings[].schoolGranularRatingsDescription` | string | 4 | format: text; in 4 of 4 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolGranularRatings[].schoolId` | int | 4 | in 4 of 4 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolReviews` | array | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolReviews[]` | object | 7 |  |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolReviews[].datePosted` | string | 7 | format: text; in 7 of 7 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolReviews[].institutionGreatschoolId` | int | 7 | in 7 of 7 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolReviews[].lastUpdatedDate` | string | 7 | format: text; in 7 of 7 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolReviews[].maponicsId` | int | 7 | in 7 of 7 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolReviews[].review` | string | 7 | format: text; in 7 of 7 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolReviews[].reviewedBy` | string | 7 | format: text; in 7 of 7 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolReviews[].reviewerRating` | int | 7 | in 7 of 7 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolReviews[].schoolId` | int | 7 | in 7 of 7 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolReviews[].url` | string | 7 | format: url (host: `www.greatschools.org`); in 7 of 7 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].schoolUrl` | string | 1 | format: path; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].searchUrl` | string | 1 | format: path; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].servesHome` | bool | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].studentToTeacherRatio` | int | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.elementarySchools[].websiteUrl` | string | 1 | format: url (host: other host); in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools` | array | 1 |  |
| `belowTheFold.schoolsInfo.highSchools[]` | object | 1 |  |
| `belowTheFold.schoolsInfo.highSchools[].distanceInMiles` | string | 1 | format: decimal; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].elementary` | bool | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].fullAddress` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].gradeRanges` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].greatSchoolOverviewUrl` | string | 1 | format: url (host: `www.greatschools.org`); in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].greatSchoolsRating` | int | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].greatschoolParentReviewsUrl` | string | 1 | format: url (host: `www.greatschools.org`); in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].hasMultipleCatchmentAreas` | bool | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].high` | bool | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].id` | int | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].institutionType` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].lastUpdatedDate` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].middle` | bool | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].name` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].numReviews` | int | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].numberOfStudents` | int | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].parentRating` | int | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].schoolDistrict` | object | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].schoolDistrict.address` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].schoolDistrict.city` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].schoolDistrict.districtName` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].schoolDistrict.greatschoolDistrictOverviewUrl` | string | 1 | format: url (host: `www.greatschools.org`); in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].schoolDistrict.id` | int | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].schoolDistrict.latitude` | float | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].schoolDistrict.longitude` | float | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].schoolDistrict.stateCode` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].schoolDistrict.websiteUrl` | string | 1 | format: url (host: other host); in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].schoolDistrict.zip` | string | 1 | format: digits; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].schoolGranularRatings` | array | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].schoolGranularRatings[]` | object | 4 |  |
| `belowTheFold.schoolsInfo.highSchools[].schoolGranularRatings[].dataSourceId` | int | 4 | in 4 of 4 elements |
| `belowTheFold.schoolsInfo.highSchools[].schoolGranularRatings[].schoolGranularRatingCopyText` | string | 4 | format: text; in 4 of 4 elements |
| `belowTheFold.schoolsInfo.highSchools[].schoolGranularRatings[].schoolGranularRatingType` | string | 4 | format: text; in 4 of 4 elements |
| `belowTheFold.schoolsInfo.highSchools[].schoolGranularRatings[].schoolGranularRatingValue` | string | 4 | format: digits; in 4 of 4 elements |
| `belowTheFold.schoolsInfo.highSchools[].schoolGranularRatings[].schoolGranularRatingsDescription` | string | 4 | format: text; in 4 of 4 elements |
| `belowTheFold.schoolsInfo.highSchools[].schoolGranularRatings[].schoolId` | int | 4 | in 4 of 4 elements |
| `belowTheFold.schoolsInfo.highSchools[].schoolReviews` | array | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].schoolReviews[]` | object | 6 |  |
| `belowTheFold.schoolsInfo.highSchools[].schoolReviews[].datePosted` | string | 6 | format: text; in 6 of 6 elements |
| `belowTheFold.schoolsInfo.highSchools[].schoolReviews[].institutionGreatschoolId` | int | 6 | in 6 of 6 elements |
| `belowTheFold.schoolsInfo.highSchools[].schoolReviews[].lastUpdatedDate` | string | 6 | format: text; in 6 of 6 elements |
| `belowTheFold.schoolsInfo.highSchools[].schoolReviews[].maponicsId` | int | 6 | in 6 of 6 elements |
| `belowTheFold.schoolsInfo.highSchools[].schoolReviews[].review` | string | 6 | format: text; in 6 of 6 elements |
| `belowTheFold.schoolsInfo.highSchools[].schoolReviews[].reviewedBy` | string | 6 | format: text; in 6 of 6 elements |
| `belowTheFold.schoolsInfo.highSchools[].schoolReviews[].reviewerRating` | int | 6 | in 6 of 6 elements |
| `belowTheFold.schoolsInfo.highSchools[].schoolReviews[].schoolId` | int | 6 | in 6 of 6 elements |
| `belowTheFold.schoolsInfo.highSchools[].schoolReviews[].url` | string | 6 | format: url (host: `www.greatschools.org`); in 6 of 6 elements |
| `belowTheFold.schoolsInfo.highSchools[].schoolUrl` | string | 1 | format: path; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].searchUrl` | string | 1 | format: path; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].servesHome` | bool | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].studentToTeacherRatio` | int | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.highSchools[].websiteUrl` | string | 1 | format: url (host: other host); in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools` | array | 1 |  |
| `belowTheFold.schoolsInfo.middleSchools[]` | object | 1 |  |
| `belowTheFold.schoolsInfo.middleSchools[].distanceInMiles` | string | 1 | format: decimal; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].elementary` | bool | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].fullAddress` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].gradeRanges` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].greatSchoolOverviewUrl` | string | 1 | format: url (host: `www.greatschools.org`); in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].greatSchoolsRating` | int | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].greatschoolParentReviewsUrl` | string | 1 | format: url (host: `www.greatschools.org`); in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].hasMultipleCatchmentAreas` | bool | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].high` | bool | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].id` | int | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].institutionType` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].lastUpdatedDate` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].middle` | bool | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].name` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].numReviews` | int | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].numberOfStudents` | int | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].parentRating` | int | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].schoolDistrict` | object | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].schoolDistrict.address` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].schoolDistrict.city` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].schoolDistrict.districtName` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].schoolDistrict.greatschoolDistrictOverviewUrl` | string | 1 | format: url (host: `www.greatschools.org`); in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].schoolDistrict.id` | int | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].schoolDistrict.latitude` | float | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].schoolDistrict.longitude` | float | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].schoolDistrict.stateCode` | string | 1 | format: text; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].schoolDistrict.websiteUrl` | string | 1 | format: url (host: other host); in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].schoolDistrict.zip` | string | 1 | format: digits; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].schoolGranularRatings` | array | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].schoolGranularRatings[]` | object | 3 |  |
| `belowTheFold.schoolsInfo.middleSchools[].schoolGranularRatings[].dataSourceId` | int | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsInfo.middleSchools[].schoolGranularRatings[].schoolGranularRatingCopyText` | string | 3 | format: text; in 3 of 3 elements |
| `belowTheFold.schoolsInfo.middleSchools[].schoolGranularRatings[].schoolGranularRatingType` | string | 3 | format: text; in 3 of 3 elements |
| `belowTheFold.schoolsInfo.middleSchools[].schoolGranularRatings[].schoolGranularRatingValue` | string | 3 | format: digits; in 3 of 3 elements |
| `belowTheFold.schoolsInfo.middleSchools[].schoolGranularRatings[].schoolGranularRatingsDescription` | string | 3 | format: text; in 3 of 3 elements |
| `belowTheFold.schoolsInfo.middleSchools[].schoolGranularRatings[].schoolId` | int | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsInfo.middleSchools[].schoolReviews` | array | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].schoolReviews[]` | object | 7 |  |
| `belowTheFold.schoolsInfo.middleSchools[].schoolReviews[].datePosted` | string | 7 | format: text; in 7 of 7 elements |
| `belowTheFold.schoolsInfo.middleSchools[].schoolReviews[].institutionGreatschoolId` | int | 7 | in 7 of 7 elements |
| `belowTheFold.schoolsInfo.middleSchools[].schoolReviews[].lastUpdatedDate` | string | 7 | format: text; in 7 of 7 elements |
| `belowTheFold.schoolsInfo.middleSchools[].schoolReviews[].maponicsId` | int | 7 | in 7 of 7 elements |
| `belowTheFold.schoolsInfo.middleSchools[].schoolReviews[].review` | string | 7 | format: text; in 7 of 7 elements |
| `belowTheFold.schoolsInfo.middleSchools[].schoolReviews[].reviewedBy` | string | 7 | format: text; in 7 of 7 elements |
| `belowTheFold.schoolsInfo.middleSchools[].schoolReviews[].reviewerRating` | int | 7 | in 7 of 7 elements |
| `belowTheFold.schoolsInfo.middleSchools[].schoolReviews[].schoolId` | int | 7 | in 7 of 7 elements |
| `belowTheFold.schoolsInfo.middleSchools[].schoolReviews[].url` | string | 7 | format: url (host: `www.greatschools.org`); in 7 of 7 elements |
| `belowTheFold.schoolsInfo.middleSchools[].schoolUrl` | string | 1 | format: path; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].searchUrl` | string | 1 | format: path; in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].servesHome` | bool | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].studentToTeacherRatio` | int | 1 | in 1 of 1 elements |
| `belowTheFold.schoolsInfo.middleSchools[].websiteUrl` | string | 1 | format: url (host: other host); in 1 of 1 elements |
| `belowTheFold.schoolsInfo.sectionPreviewText` | string | 1 | format: text |
| `belowTheFold.schoolsInfo.servingThisHomeSchools` | array | 1 |  |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[]` | object | 3 |  |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].distanceInMiles` | string | 3 | format: decimal; in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].elementary` | bool | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].fullAddress` | string | 3 | format: text; in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].gradeRanges` | string | 3 | format: text; in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].greatSchoolOverviewUrl` | string | 3 | format: url (host: `www.greatschools.org`); in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].greatSchoolsRating` | int | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].greatschoolParentReviewsUrl` | string | 3 | format: url (host: `www.greatschools.org`); in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].hasMultipleCatchmentAreas` | bool | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].high` | bool | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].id` | int | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].institutionType` | string | 3 | format: text; in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].lastUpdatedDate` | string | 3 | format: text; in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].middle` | bool | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].name` | string | 3 | format: text; in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].numReviews` | int | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].numberOfStudents` | int | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].parentRating` | int | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolDistrict` | object | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolDistrict.address` | string | 3 | format: text; in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolDistrict.city` | string | 3 | format: text; in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolDistrict.districtName` | string | 3 | format: text; in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolDistrict.greatschoolDistrictOverviewUrl` | string | 3 | format: url (host: `www.greatschools.org`); in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolDistrict.id` | int | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolDistrict.latitude` | float | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolDistrict.longitude` | float | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolDistrict.stateCode` | string | 3 | format: text; in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolDistrict.websiteUrl` | string | 3 | format: url (host: other host); in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolDistrict.zip` | string | 3 | format: digits; in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolGranularRatings` | array | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolGranularRatings[]` | object | 11 |  |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolGranularRatings[].dataSourceId` | int | 11 | in 11 of 11 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolGranularRatings[].schoolGranularRatingCopyText` | string | 11 | format: text; in 11 of 11 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolGranularRatings[].schoolGranularRatingType` | string | 11 | format: text; in 11 of 11 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolGranularRatings[].schoolGranularRatingValue` | string | 11 | format: digits; in 11 of 11 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolGranularRatings[].schoolGranularRatingsDescription` | string | 11 | format: text; in 11 of 11 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolGranularRatings[].schoolId` | int | 11 | in 11 of 11 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolReviews` | array | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolReviews[]` | object | 20 |  |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolReviews[].datePosted` | string | 20 | format: text; in 20 of 20 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolReviews[].institutionGreatschoolId` | int | 20 | in 20 of 20 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolReviews[].lastUpdatedDate` | string | 20 | format: text; in 20 of 20 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolReviews[].maponicsId` | int | 20 | in 20 of 20 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolReviews[].review` | string | 20 | format: text; in 20 of 20 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolReviews[].reviewedBy` | string | 20 | format: text; in 20 of 20 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolReviews[].reviewerRating` | int | 20 | in 20 of 20 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolReviews[].schoolId` | int | 20 | in 20 of 20 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolReviews[].url` | string | 20 | format: url (host: `www.greatschools.org`); in 20 of 20 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].schoolUrl` | string | 3 | format: path; in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].searchUrl` | string | 3 | format: path; in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].servesHome` | bool | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].studentToTeacherRatio` | int | 3 | in 3 of 3 elements |
| `belowTheFold.schoolsInfo.servingThisHomeSchools[].websiteUrl` | string | 3 | format: url (host: other host); in 3 of 3 elements |
| `belowTheFold.schoolsInfo.shouldHideSection` | bool | 1 |  |
| `belowTheFold.schoolsInfo.totalSchoolsServiced` | int | 1 |  |

#### `customerConversionInfo` (113 paths)

Type of `customerConversionInfo`: object.

| Path | JSON type | Occurrences | Notes |
|---|---|---|---|
| `customerConversionInfo.askAQuestionExperienceType` | int | 1 |  |
| `customerConversionInfo.businessMarketId` | int | 1 |  |
| `customerConversionInfo.contactServiceType` | int | 1 |  |
| `customerConversionInfo.customerAgentStatus` | int | 1 |  |
| `customerConversionInfo.detailsPageContext` | int | 1 |  |
| `customerConversionInfo.experienceData` | object | 1 |  |
| `customerConversionInfo.experienceData.refundMessagingData` | object | 1 |  |
| `customerConversionInfo.experienceData.refundMessagingData.__att_names` | array | 1 |  |
| `customerConversionInfo.experienceData.refundMessagingData.__att_names[]` | array | 1 |  |
| `customerConversionInfo.experienceData.refundMessagingData.__att_names[][]` | string | 65 | format: text |
| `customerConversionInfo.experienceData.refundMessagingData.__root` | object | 1 |  |
| `customerConversionInfo.experienceData.refundMessagingData.__root.__g_id` | string | 1 | format: digits |
| `customerConversionInfo.experienceData.refundMessagingData.__root.agent` | object | 1 |  |
| `customerConversionInfo.experienceData.refundMessagingData.__root.agent.__atts` | array | 1 |  |
| `customerConversionInfo.experienceData.refundMessagingData.__root.agent.__atts[]` | string 6, int 14, float 5, bool 20, null 20 | 65 | format: text 5, digits 1 |
| `customerConversionInfo.experienceData.refundMessagingData.__root.agent.__g_id` | string | 1 | format: text |
| `customerConversionInfo.experienceData.refundMessagingData.__root.agent.__t_idx` | int | 1 |  |
| `customerConversionInfo.experienceData.refundMessagingData.__root.cbActionType` | int | 1 |  |
| `customerConversionInfo.experienceData.refundMessagingData.__root.phoneNumber` | string | 1 | format: text |
| `customerConversionInfo.experienceData.refundMessagingData.__root.phoneNumberUrl` | string | 1 | format: text |
| `customerConversionInfo.experienceData.refundMessagingData.__types` | array | 1 |  |
| `customerConversionInfo.experienceData.refundMessagingData.__types[]` | string | 1 | format: text |
| `customerConversionInfo.experienceType` | int | 1 |  |
| `customerConversionInfo.hasActivePartnerAgents` | bool | 1 |  |
| `customerConversionInfo.isServicedByRedfinAgent` | bool | 1 |  |
| `customerConversionInfo.listingPrice` | string | 1 | format: text |
| `customerConversionInfo.propertyType` | int | 1 |  |
| `customerConversionInfo.recommendedAgent` | object | 1 |  |
| `customerConversionInfo.recommendedAgent.__att_names` | array | 1 |  |
| `customerConversionInfo.recommendedAgent.__att_names[]` | array | 1 |  |
| `customerConversionInfo.recommendedAgent.__att_names[][]` | string | 65 | format: text |
| `customerConversionInfo.recommendedAgent.__root` | object | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.__atts` | array | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.__atts[]` | string 6, int 14, float 5, bool 20, null 20 | 65 | format: text 5, digits 1 |
| `customerConversionInfo.recommendedAgent.__root.__g_id` | string | 1 | format: digits |
| `customerConversionInfo.recommendedAgent.__root.__t_idx` | int | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.agentAverageResponseMinutes` | int | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.agentDealStats` | object | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.agentDealStats.__g_id` | string | 1 | format: digits |
| `customerConversionInfo.recommendedAgent.__root.agentDealStats.agentId` | int | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.agentDealStats.agentStatTitleDisplay` | object | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.agentDealStats.agentStatTitleDisplay.__g_id` | string | 1 | format: digits |
| `customerConversionInfo.recommendedAgent.__root.agentDealStats.averagePurchasePriceLastYear` | float | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.agentDealStats.averageSalePriceLastYear` | float | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.agentDealStats.averageTransactionPriceLastYear` | float | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.agentDealStats.highestPurchasePriceLastYear` | float | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.agentDealStats.highestSalePriceLastYear` | float | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.agentDealStats.highestTransactionPriceLastYear` | float | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.agentDealStats.highestTransactionPriceLifetime` | float | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.agentDealStats.homeTransactionsLastYear` | int | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.agentDealStats.homeTransactionsLifetime` | int | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.agentDealStats.homesPurchasedLastYear` | int | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.agentDealStats.homesSoldLastYear` | int | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.agentDealStats.isIncludingPreRedfinStats` | bool | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.agentDealStats.isLifetimeDisplay` | bool | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.agentDealStats.isPremier` | bool | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.agentDealStats.purchaseVolumeLastYear` | float | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.agentDealStats.salesVolumeLastYear` | float | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.agentDealStats.statDisplayGroup` | object | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.agentDealStats.statDisplayGroup.__g_id` | string | 1 | format: digits |
| `customerConversionInfo.recommendedAgent.__root.agentDealStats.statDisplayGroup.statDisplayList` | array | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.agentDealStats.statDisplayGroup.statDisplayList[]` | object | 3 |  |
| `customerConversionInfo.recommendedAgent.__root.agentDealStats.statDisplayGroup.statDisplayList[].__g_id` | string | 3 | format: digits; in 3 of 3 elements |
| `customerConversionInfo.recommendedAgent.__root.agentDealStats.statDisplayGroup.statDisplayList[].title` | string | 3 | format: text; in 3 of 3 elements |
| `customerConversionInfo.recommendedAgent.__root.agentDealStats.statDisplayGroup.statDisplayList[].value` | string | 3 | format: text 2, digits 1; in 3 of 3 elements |
| `customerConversionInfo.recommendedAgent.__root.agentDealStats.transactionVolumeLastYear` | float | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.agentDealStats.transactionVolumeLifetime` | float | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.agentType` | int | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.averageRating` | float | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.averageRatingForCustomerDisplay` | float | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.brokerageName` | string | 1 | format: empty |
| `customerConversionInfo.recommendedAgent.__root.businessMarket` | string | 1 | format: text |
| `customerConversionInfo.recommendedAgent.__root.businessMarketId` | int | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.clientDisplayablePhoneNumber` | string | 1 | format: text |
| `customerConversionInfo.recommendedAgent.__root.firstName` | string | 1 | format: text |
| `customerConversionInfo.recommendedAgent.__root.fullName` | string | 1 | format: text |
| `customerConversionInfo.recommendedAgent.__root.gender` | int | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.hasPhotos` | bool | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.isAgentTakingAutoSchedulingRequests` | bool | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.isTouringClientsOutsideOfServiceRegion` | bool | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.is_premier` | bool | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.jobTitle` | string | 1 | format: text |
| `customerConversionInfo.recommendedAgent.__root.lastName` | string | 1 | format: text |
| `customerConversionInfo.recommendedAgent.__root.licenseNumber` | string | 1 | format: text |
| `customerConversionInfo.recommendedAgent.__root.name` | string | 1 | format: text |
| `customerConversionInfo.recommendedAgent.__root.noPhoto` | bool | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.numReviews` | int | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.phoneNumber` | string | 1 | format: text |
| `customerConversionInfo.recommendedAgent.__root.phoneType` | string | 1 | format: text |
| `customerConversionInfo.recommendedAgent.__root.phoneUrl` | string | 1 | format: text |
| `customerConversionInfo.recommendedAgent.__root.photoUrl` | string | 1 | format: url (host: `ssl.cdn-redfin.com`) |
| `customerConversionInfo.recommendedAgent.__root.photoUrl120x120` | string | 1 | format: url (host: `ssl.cdn-redfin.com`) |
| `customerConversionInfo.recommendedAgent.__root.photoUrl150x150` | string | 1 | format: url (host: `ssl.cdn-redfin.com`) |
| `customerConversionInfo.recommendedAgent.__root.photoUrl270x360` | string | 1 | format: url (host: `ssl.cdn-redfin.com`) |
| `customerConversionInfo.recommendedAgent.__root.photoUrl320x230` | string | 1 | format: url (host: `ssl.cdn-redfin.com`) |
| `customerConversionInfo.recommendedAgent.__root.photoUrl500x500` | string | 1 | format: url (host: `ssl.cdn-redfin.com`) |
| `customerConversionInfo.recommendedAgent.__root.photoUrl640x460` | string | 1 | format: url (host: `ssl.cdn-redfin.com`) |
| `customerConversionInfo.recommendedAgent.__root.photoUrl74x110` | string | 1 | format: url (host: `ssl.cdn-redfin.com`) |
| `customerConversionInfo.recommendedAgent.__root.profileUrl` | string | 1 | format: path |
| `customerConversionInfo.recommendedAgent.__root.quote` | string | 1 | format: text |
| `customerConversionInfo.recommendedAgent.__root.teamEmail` | string | 1 | format: text |
| `customerConversionInfo.recommendedAgent.__root.teamId` | int | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.teamName` | string | 1 | format: text |
| `customerConversionInfo.recommendedAgent.__root.totalDealsInPastYear` | int | 1 |  |
| `customerConversionInfo.recommendedAgent.__root.twilioContactBoxPhone` | string | 1 | format: text |
| `customerConversionInfo.recommendedAgent.__types` | array | 1 |  |
| `customerConversionInfo.recommendedAgent.__types[]` | string | 1 | format: text |
| `customerConversionInfo.searchStatus` | int | 1 |  |
| `customerConversionInfo.servicePolicy` | int | 1 |  |
| `customerConversionInfo.serviceRegionId` | int | 1 |  |
| `customerConversionInfo.serviceRegionStatus` | int | 1 |  |
| `customerConversionInfo.serviceThreshold` | int | 1 |  |

#### `customerQualificationsForTouring` (8 paths)

Type of `customerQualificationsForTouring`: object.

| Path | JSON type | Occurrences | Notes |
|---|---|---|---|
| `customerQualificationsForTouring.numPreviousTours` | int | 1 |  |
| `customerQualificationsForTouring.shouldBlockFromTouring` | bool | 1 |  |
| `customerQualificationsForTouring.shouldShowGuidanceStage` | bool | 1 |  |
| `customerQualificationsForTouring.shouldShowQualificationQuestion` | bool | 1 |  |
| `customerQualificationsForTouring.shouldShowSellingQuestion` | bool | 1 |  |
| `customerQualificationsForTouring.shouldShowSmsVerification` | bool | 1 |  |
| `customerQualificationsForTouring.verificationAttempted` | bool | 1 |  |

#### `getDatePickerData` (46 paths)

Type of `getDatePickerData`: object.

| Path | JSON type | Occurrences | Notes |
|---|---|---|---|
| `getDatePickerData.__root` | object | 1 |  |
| `getDatePickerData.__root.__g_id` | string | 1 | format: digits |
| `getDatePickerData.__root.businessMarketId` | int | 1 |  |
| `getDatePickerData.__root.canShowStickyTour` | bool | 1 |  |
| `getDatePickerData.__root.datepickerShown` | bool | 1 |  |
| `getDatePickerData.__root.existingTours` | array | 1 | empty array in 1 of 1 |
| `getDatePickerData.__root.isDatepickerShown` | bool | 1 |  |
| `getDatePickerData.__root.isFirstTimeTourerWithUnconfirmedTour` | bool | 1 |  |
| `getDatePickerData.__root.isFirstTourSubmitted` | bool | 1 |  |
| `getDatePickerData.__root.isInPersonTourDisabled` | bool | 1 |  |
| `getDatePickerData.__root.isInStickyTourExperiment` | bool | 1 |  |
| `getDatePickerData.__root.isListingOnExistingTour` | bool | 1 |  |
| `getDatePickerData.__root.isListingOnExistingUnrepShowing` | bool | 1 |  |
| `getDatePickerData.__root.isListingRecentlyMarkedSold` | bool | 1 |  |
| `getDatePickerData.__root.isListingUnderContract` | bool | 1 |  |
| `getDatePickerData.__root.isNextTourTimeAfterTomorrow` | bool | 1 |  |
| `getDatePickerData.__root.isNextTourTimeToday` | bool | 1 |  |
| `getDatePickerData.__root.isNextTourTimeTomorrow` | bool | 1 |  |
| `getDatePickerData.__root.isOutsideBusinessHours` | bool | 1 |  |
| `getDatePickerData.__root.isRequestingPartnerAgent` | bool | 1 |  |
| `getDatePickerData.__root.listingAddress` | string | 1 | format: text |
| `getDatePickerData.__root.nextAvailableTourTime` | int | 1 |  |
| `getDatePickerData.__root.nextTourDisplayTimes` | array | 1 |  |
| `getDatePickerData.__root.nextTourDisplayTimes[]` | object | 3 |  |
| `getDatePickerData.__root.nextTourDisplayTimes[].__g_id` | string | 3 | format: digits; in 3 of 3 elements |
| `getDatePickerData.__root.nextTourDisplayTimes[].availabilityType` | int | 3 | in 3 of 3 elements |
| `getDatePickerData.__root.nextTourDisplayTimes[].date` | int | 3 | in 3 of 3 elements |
| `getDatePickerData.__root.servicePolicy` | int | 1 |  |
| `getDatePickerData.__root.serviceRegionId` | int | 1 |  |
| `getDatePickerData.__root.suggestedTourDurationInMins` | int | 1 |  |
| `getDatePickerData.__root.teamName` | string | 1 | format: text |
| `getDatePickerData.__root.teamNumberForDisplay` | string | 1 | format: text |
| `getDatePickerData.__root.teamRawNumber` | string | 1 | format: text |
| `getDatePickerData.__root.timeZoneStringId` | string | 1 | format: text |
| `getDatePickerData.__root.tourDays` | array | 1 |  |
| `getDatePickerData.__root.tourDays[]` | object | 14 |  |
| `getDatePickerData.__root.tourDays[].__g_id` | string | 14 | format: digits; in 14 of 14 elements |
| `getDatePickerData.__root.tourDays[].availabilityType` | int | 14 | in 14 of 14 elements |
| `getDatePickerData.__root.tourDays[].date` | int | 14 | in 14 of 14 elements |
| `getDatePickerData.__root.tourDays[].times` | array | 14 | in 14 of 14 elements |
| `getDatePickerData.__root.tourDays[].times[]` | object | 311 |  |
| `getDatePickerData.__root.tourDays[].times[].__g_id` | string | 311 | format: digits; in 311 of 311 elements |
| `getDatePickerData.__root.tourDays[].times[].availabilityType` | int | 311 | in 311 of 311 elements |
| `getDatePickerData.__root.tourDays[].times[].date` | int | 311 | in 311 of 311 elements |
| `getDatePickerData.__root.useAndroidMultiStageTourCheckout` | bool | 1 |  |

#### `hotMarketInfo` (4 paths)

Type of `hotMarketInfo`: object.

| Path | JSON type | Occurrences | Notes |
|---|---|---|---|
| `hotMarketInfo.isAboveThreshold` | bool | 1 |  |
| `hotMarketInfo.numberOfWeeks` | int | 1 |  |
| `hotMarketInfo.percentageOfHomesOffMarket` | int | 1 |  |

#### `mainHouseInfoPanelInfo` (89 paths)

Type of `mainHouseInfoPanelInfo`: object.

| Path | JSON type | Occurrences | Notes |
|---|---|---|---|
| `mainHouseInfoPanelInfo.mainHouseInfo` | object | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.alwaysShowAgentAttribution` | bool | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.buyingAgents` | array | 1 | empty array in 1 of 1 |
| `mainHouseInfoPanelInfo.mainHouseInfo.customerAgentIsPremier` | bool | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.customerAgentStatus` | int | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.doNotElevatePremierAgentCard` | bool | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.fullStreetAddress` | string | 1 | format: text |
| `mainHouseInfoPanelInfo.mainHouseInfo.hasOfferDeadlineInEffect` | bool | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.hotnessInfo` | object | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.hotnessInfo.hotnessMessageInfoWithTourLink` | object | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.hotnessInfo.hotnessMessageInfoWithTourLink.hotnessMessageAction` | string | 1 | format: text |
| `mainHouseInfoPanelInfo.mainHouseInfo.hotnessInfo.isHot` | bool | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.isAiChatEligible` | bool | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.isBDXEligible` | bool | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.isComingSoonListing` | bool | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.isDirectNewConstruction` | bool | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.isFMLS` | bool | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.isKeyListingEligible` | bool | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.isLikelyUnderContractOrRecentlySold` | bool | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.isNewConstruction` | bool | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.isOpendoorEligible` | bool | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.isRedesignEligible` | bool | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.isRedfinDirectSaleEligible` | bool | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.isRedfinDirectSaleListing` | bool | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.lastCheckedDate` | int | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.lastUpdatedDate` | int | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.listingAgents` | array | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.listingAgents[]` | object | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.listingAgents[].agentInfo` | object | 1 | in 1 of 1 elements |
| `mainHouseInfoPanelInfo.mainHouseInfo.listingAgents[].agentInfo.agentName` | string | 1 | format: text; in 1 of 1 elements |
| `mainHouseInfoPanelInfo.mainHouseInfo.listingAgents[].agentInfo.isAgentNameBlank` | bool | 1 | in 1 of 1 elements |
| `mainHouseInfoPanelInfo.mainHouseInfo.listingAgents[].agentInfo.isExternalAgent` | bool | 1 | in 1 of 1 elements |
| `mainHouseInfoPanelInfo.mainHouseInfo.listingAgents[].agentInfo.isPartnerAgent` | bool | 1 | in 1 of 1 elements |
| `mainHouseInfoPanelInfo.mainHouseInfo.listingAgents[].agentInfo.isRedfinAgent` | bool | 1 | in 1 of 1 elements |
| `mainHouseInfoPanelInfo.mainHouseInfo.listingAgents[].brokerName` | string | 1 | format: text; in 1 of 1 elements |
| `mainHouseInfoPanelInfo.mainHouseInfo.listingAgents[].isOpendoor` | bool | 1 | in 1 of 1 elements |
| `mainHouseInfoPanelInfo.mainHouseInfo.listingId` | int | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.mapNearbyHomesUrl` | string | 1 | format: path |
| `mainHouseInfoPanelInfo.mainHouseInfo.marketingRemarks` | array | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.marketingRemarks[]` | object | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.marketingRemarks[].displayLevel` | int | 1 | in 1 of 1 elements |
| `mainHouseInfoPanelInfo.mainHouseInfo.marketingRemarks[].marketingRemark` | string | 1 | format: text; in 1 of 1 elements |
| `mainHouseInfoPanelInfo.mainHouseInfo.mlsId` | string | 1 | format: digits |
| `mainHouseInfoPanelInfo.mainHouseInfo.mlsIdDisplayLevel` | int | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.mlsStatusDisplay` | object | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.mlsStatusDisplay.definition` | string | 1 | format: text |
| `mainHouseInfoPanelInfo.mainHouseInfo.mlsStatusDisplay.displayValue` | string | 1 | format: text |
| `mainHouseInfoPanelInfo.mainHouseInfo.mlsStatusDisplay.longerDefinitionToken` | string | 1 | format: text |
| `mainHouseInfoPanelInfo.mainHouseInfo.openHousesDisplayLevel` | int | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.propertyAddress` | object | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.propertyAddress.city` | string | 1 | format: text |
| `mainHouseInfoPanelInfo.mainHouseInfo.propertyAddress.countryCode` | string | 1 | format: text |
| `mainHouseInfoPanelInfo.mainHouseInfo.propertyAddress.directionalPrefix` | string | 1 | format: text |
| `mainHouseInfoPanelInfo.mainHouseInfo.propertyAddress.directionalSuffix` | string | 1 | format: empty |
| `mainHouseInfoPanelInfo.mainHouseInfo.propertyAddress.postalCode` | string | 1 | format: digits |
| `mainHouseInfoPanelInfo.mainHouseInfo.propertyAddress.stateOrProvinceCode` | string | 1 | format: text |
| `mainHouseInfoPanelInfo.mainHouseInfo.propertyAddress.streetName` | string | 1 | format: text |
| `mainHouseInfoPanelInfo.mainHouseInfo.propertyAddress.streetNumber` | string | 1 | format: digits |
| `mainHouseInfoPanelInfo.mainHouseInfo.propertyAddress.streetType` | string | 1 | format: text |
| `mainHouseInfoPanelInfo.mainHouseInfo.propertyAddress.unitType` | string | 1 | format: empty |
| `mainHouseInfoPanelInfo.mainHouseInfo.propertyAddress.unitValue` | string | 1 | format: empty |
| `mainHouseInfoPanelInfo.mainHouseInfo.propertyIsActivish` | bool | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.propertyIsPremier` | bool | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.remarksDisplayLevel` | int | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.searchStatus` | int | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.selectedAmenities` | array | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.selectedAmenities[]` | object | 11 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.selectedAmenities[].content` | string | 11 | format: text 8, digits 3; in 11 of 11 elements |
| `mainHouseInfoPanelInfo.mainHouseInfo.selectedAmenities[].displayLevel` | int | 1 | in 1 of 11 elements |
| `mainHouseInfoPanelInfo.mainHouseInfo.selectedAmenities[].header` | string | 11 | format: text; in 11 of 11 elements |
| `mainHouseInfoPanelInfo.mainHouseInfo.selectedAmenities[].url` | string | 1 | format: path; in 1 of 11 elements |
| `mainHouseInfoPanelInfo.mainHouseInfo.showClaimHomeLink` | bool | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.showKeyListing` | bool | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.showOffMarketWarning` | bool | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.showPriceHomeLink` | bool | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.source` | object | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.source.dataSourceDescription` | string | 1 | format: text |
| `mainHouseInfoPanelInfo.mainHouseInfo.source.dataSourceId` | int | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.source.dataSourceName` | string | 1 | format: text |
| `mainHouseInfoPanelInfo.mainHouseInfo.source.shouldShowLargerLogo` | bool | 1 |  |
| `mainHouseInfoPanelInfo.mainHouseInfo.streetAddress` | string | 1 | format: text |
| `mainHouseInfoPanelInfo.mainHouseInfo.timezone` | string | 1 | format: text |
| `mainHouseInfoPanelInfo.mainHouseInfo.url` | string | 1 | format: path |
| `mainHouseInfoPanelInfo.mainHouseInfo.videoOpenHouses` | array | 1 | empty array in 1 of 1 |
| `mainHouseInfoPanelInfo.openHouseInfo` | object | 1 |  |
| `mainHouseInfoPanelInfo.openHouseInfo.openHouseCalendarInformationMap` | object | 1 |  |
| `mainHouseInfoPanelInfo.openHouseInfo.openHouseConfirmationIdMap` | object | 1 |  |
| `mainHouseInfoPanelInfo.openHouseInfo.openHouseList` | array | 1 | empty array in 1 of 1 |

#### `neighborhoodStats` (14 paths)

Type of `neighborhoodStats`: object.

| Path | JSON type | Occurrences | Notes |
|---|---|---|---|
| `neighborhoodStats.walkScoreData` | object | 1 |  |
| `neighborhoodStats.walkScoreData.bikeScore` | object | 1 |  |
| `neighborhoodStats.walkScoreData.bikeScore.link` | string | 1 | format: url (host: `www.walkscore.com`) |
| `neighborhoodStats.walkScoreData.bikeScore.value` | float | 1 |  |
| `neighborhoodStats.walkScoreData.transitScore` | object | 1 |  |
| `neighborhoodStats.walkScoreData.transitScore.link` | string | 1 | format: url (host: `www.walkscore.com`) |
| `neighborhoodStats.walkScoreData.transitScore.value` | float | 1 |  |
| `neighborhoodStats.walkScoreData.walkScore` | object | 1 |  |
| `neighborhoodStats.walkScoreData.walkScore.color` | string | 1 | format: text |
| `neighborhoodStats.walkScoreData.walkScore.description` | string | 1 | format: text |
| `neighborhoodStats.walkScoreData.walkScore.link` | string | 1 | format: url (host: `www.walkscore.com`) |
| `neighborhoodStats.walkScoreData.walkScore.shortDescription` | string | 1 | format: text |
| `neighborhoodStats.walkScoreData.walkScore.value` | float | 1 |  |

#### `popularityInfo` (5 paths)

Type of `popularityInfo`: object.

| Path | JSON type | Occurrences | Notes |
|---|---|---|---|
| `popularityInfo.isFirstTour` | bool | 1 |  |
| `popularityInfo.isPopular` | bool | 1 |  |
| `popularityInfo.numHomeViews` | int | 1 |  |
| `popularityInfo.p90ViewThreshold` | int | 1 |  |

#### `priceDropInfo` (2 paths)

Type of `priceDropInfo`: object.

| Path | JSON type | Occurrences | Notes |
|---|---|---|---|
| `priceDropInfo.isEligible` | bool | 1 |  |

#### `tourInsights` (46 paths)

Type of `tourInsights`: object.

| Path | JSON type | Occurrences | Notes |
|---|---|---|---|
| `tourInsights.addressInfo` | object | 1 |  |
| `tourInsights.addressInfo.city` | string | 1 | format: text |
| `tourInsights.addressInfo.countryCode` | string | 1 | format: text |
| `tourInsights.addressInfo.isFMLS` | bool | 1 |  |
| `tourInsights.addressInfo.state` | string | 1 | format: text |
| `tourInsights.addressInfo.street` | string | 1 | format: text |
| `tourInsights.addressInfo.zip` | string | 1 | format: digits |
| `tourInsights.currentAgentFeedbackIds` | array | 1 | empty array in 1 of 1 |
| `tourInsights.dataSourceId` | int | 1 |  |
| `tourInsights.displayLevel` | int | 1 |  |
| `tourInsights.displayTimeZone` | string | 1 | format: text |
| `tourInsights.insightCreationPermission` | int | 1 |  |
| `tourInsights.isBlockedFromTouring` | bool | 1 |  |
| `tourInsights.noteCount` | int | 1 |  |
| `tourInsights.previousTourInsights` | array | 1 |  |
| `tourInsights.previousTourInsights[]` | object | 1 |  |
| `tourInsights.previousTourInsights[].agentEmail` | string | 1 | format: text; in 1 of 1 elements |
| `tourInsights.previousTourInsights[].agentFeedbackIds` | array | 1 | in 1 of 1 elements |
| `tourInsights.previousTourInsights[].agentFeedbackIds[]` | int | 1 |  |
| `tourInsights.previousTourInsights[].agentInfo` | object | 1 | in 1 of 1 elements |
| `tourInsights.previousTourInsights[].agentInfo.agentFirstName` | string | 1 | format: text; in 1 of 1 elements |
| `tourInsights.previousTourInsights[].agentInfo.agentId` | int | 1 | in 1 of 1 elements |
| `tourInsights.previousTourInsights[].agentInfo.agentName` | string | 1 | format: text; in 1 of 1 elements |
| `tourInsights.previousTourInsights[].agentInfo.agentPhotoUrl` | string | 1 | format: url (host: `ssl.cdn-redfin.com`); in 1 of 1 elements |
| `tourInsights.previousTourInsights[].agentInfo.agentUrl` | string | 1 | format: path; in 1 of 1 elements |
| `tourInsights.previousTourInsights[].agentInfo.inquirySource` | int | 1 | in 1 of 1 elements |
| `tourInsights.previousTourInsights[].agentInfo.isAssociateAgent` | bool | 1 | in 1 of 1 elements |
| `tourInsights.previousTourInsights[].agentInfo.isExternalAgent` | bool | 1 | in 1 of 1 elements |
| `tourInsights.previousTourInsights[].agentInfo.isPartnerAgent` | bool | 1 | in 1 of 1 elements |
| `tourInsights.previousTourInsights[].agentInfo.isPremierAgent` | bool | 1 | in 1 of 1 elements |
| `tourInsights.previousTourInsights[].agentInfo.isRedfinAgent` | bool | 1 | in 1 of 1 elements |
| `tourInsights.previousTourInsights[].agentInfo.linkType` | string | 1 | format: text; in 1 of 1 elements |
| `tourInsights.previousTourInsights[].agentRoleName` | string | 1 | format: text; in 1 of 1 elements |
| `tourInsights.previousTourInsights[].authorName` | string | 1 | format: text; in 1 of 1 elements |
| `tourInsights.previousTourInsights[].displayLevel` | int | 1 | in 1 of 1 elements |
| `tourInsights.previousTourInsights[].editable` | bool | 1 | in 1 of 1 elements |
| `tourInsights.previousTourInsights[].lastModified` | int | 1 | in 1 of 1 elements |
| `tourInsights.previousTourInsights[].note` | string | 1 | format: text; in 1 of 1 elements |
| `tourInsights.previousTourInsights[].noteId` | int | 1 | in 1 of 1 elements |
| `tourInsights.previousTourInsights[].responseMinutesToReturn` | int | 1 | in 1 of 1 elements |
| `tourInsights.previousTourInsights[].teamName` | string | 1 | format: text; in 1 of 1 elements |
| `tourInsights.primaryListingId` | int | 1 |  |
| `tourInsights.sectionPreviewText` | string | 1 | format: text |
| `tourInsights.showDisclaimer` | bool | 1 |  |
| `tourInsights.tourCount` | int | 1 |  |

## 8. Flood and climate responses

### 8.1 `GET /floodInfo` (`r5.json`)

| Path | JSON type |
|---|---|
| `$` | object |
| `$.status` | string |
| `$.message` | string |
| `$.data` | object |
| `$.data.fsid` | int |
| `$.data.floodFactor` | int |
| `$.data.environmentalRisk` | int |
| `$.data.riskDirection` | int |
| `$.data.femaZones` | array |
| `$.data.femaZones[]` | string |
| `$.data.historic` | array |
| `$.data.chance` | array |
| `$.data.chance[]` | object |
| `$.data.chance[].low` | float |
| `$.data.chance[].mid` | float |
| `$.data.chance[].high` | float |
| `$.data.chance[].year` | int |
| `$.data.chance[].threshold` | string |
| `$.data.cumulative` | array |
| `$.data.cumulative[]` | object |
| `$.data.cumulative[].low` | float |
| `$.data.cumulative[].mid` | float |
| `$.data.cumulative[].high` | float |
| `$.data.cumulative[].year` | int |
| `$.data.cumulative[].threshold` | string |
| `$.data.adaptation` | array |
| `$.data.depth` | object |
| `$.data.depth.low` | float |
| `$.data.depth.mid` | float |
| `$.data.depth.high` | float |
| `$.data.depth.year` | int |
| `$.data.depth.returnPeriod` | int |
| `$.data.quotes` | array |
| `$.data.quotes[]` | object |
| `$.data.quotes[].providerUrl` | string |
| `$.data.ffLink` | string |
| `$.data.lowInsurancePrice` | int |
| `$.data.highInsurancePrice` | int |
| `$.data.numberOfProviders` | int |
| `$.data.expandableHeading` | string |
| `$.data.expandableSummary` | object |
| `$.data.expandableSummary.value` | string |
| `$.data.yMax0` | int |
| `$.data.yMax5` | int |
| `$.data.yMax10` | int |
| `$.data.yMax15` | int |
| `$.data.yMax20` | int |
| `$.data.yMax25` | int |
| `$.data.yMax30` | int |

### 8.2 `GET /climateRisk` (`r6.json`)

| Path | JSON type |
|---|---|
| `$` | object |
| `$.status` | string |
| `$.message` | string |
| `$.regionType` | string |
| `$.regionId` | string |
| `$.regionName` | string |
| `$.data` | object |
| `$.data.fsid` | int |
| `$.data.county` | string |
| `$.data.flood` | object |
| `$.data.flood.link` | string |
| `$.data.flood.score` | int |
| `$.data.flood.scoreText` | string |
| `$.data.flood.regionalRiskChange` | float |
| `$.data.flood.nationalRiskChange` | float |
| `$.data.flood.propertiesAtRisk` | int |
| `$.data.flood.propertiesAffected` | int |
| `$.data.flood.percentagePropertiesAtRisk` | float |
| `$.data.flood.percentagePropertiesAffected` | float |
| `$.data.flood.totalProperties` | int |
| `$.data.fire` | object |
| `$.data.fire.link` | string |
| `$.data.fire.score` | int |
| `$.data.fire.scoreText` | string |
| `$.data.fire.propertiesAtRisk` | int |
| `$.data.fire.percentagePropertiesAtRisk` | float |
| `$.data.fire.totalProperties` | int |
| `$.data.heat` | object |
| `$.data.heat.link` | string |
| `$.data.heat.score` | int |
| `$.data.heat.scoreText` | string |
| `$.data.heat.hotTemperature` | int |
| `$.data.heat.hotDaysPercentChange` | float |
| `$.data.heat.hotDaysToday` | int |
| `$.data.heat.hotDaysFuture` | int |
| `$.data.heat.coolingEnergyPercentChange` | float |
| `$.data.heat.propertiesAtRisk` | int |
| `$.data.heat.percentagePropertiesAtRisk` | float |
| `$.data.heat.propertiesAtRiskLevel` | string |
| `$.data.heat.totalProperties` | int |
| `$.data.wind` | object |
| `$.data.wind.link` | string |
| `$.data.wind.score` | int |
| `$.data.wind.scoreText` | string |
| `$.data.wind.greatestWindRisk` | string |
| `$.data.wind.propertiesAtRisk` | int |
| `$.data.wind.percentagePropertiesAtRisk` | float |
| `$.data.wind.propertiesAtRiskLevel` | string |
| `$.data.wind.totalProperties` | int |

## 9. Open items

1. Meaning of `addressInfo.centroid.displayLevel` 5 (684 rows with coordinates). The coordinates can be approximate. L5 must decide whether to store or flag these points.
2. Meaning of `listingMetadata.searchStatus` 4 (sold search only). The L5 rule gives `unknown` and a warning.
3. `propertyType` codes 1 to 8, 10 and 13 are not confirmed. Design section 4.3 maps them only after a detail check.
4. The element keys of `openHouseList` in the detail response are not known. The sample list was empty.
5. Only one detail response exists. Key presence in other detail responses is not measured.

## 10. Method

A local Python script read the sample files with the standard `json` module. It walked each object and each array and recorded, for each path: the JSON type of each occurrence, the rows that had the key, the string format class and, for code keys and booleans, the value counts. It wrote no listing value to its output. The script and its output stayed in the session scratchpad. They are not in the repository, because they read the sample folder, which the owner deletes.
